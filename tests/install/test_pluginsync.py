"""The two plugin managers: what can be asked of each, and how each is run.

A real `tmux` with TPM stubbed, because the stub stands in for the one thing that would
otherwise need a network, and the server isolation cannot be asserted against a fake tmux. TPM
shells out to a bare `tmux`, where `$TMUX` outranks `TMUX_TMPDIR`. Left set, the throwaway
session and the `kill-server` that cleans it up both land on the user's live server.

The lazy half is mostly the lockfile, because asking lazy would install fifty plugins.
"""

from __future__ import annotations

import dataclasses as dc
import shutil
import stat
import subprocess
import time
from pathlib import Path

import pytest
from spies import install_spy
from spies import recorded

from dotfiles.providers import Kind
from dotfiles.providers import pluginsync

needs_tmux = pytest.mark.interpreter('tmux')
"""The same marker `tests/shell` uses, so the same gate covers this.

A plain `skipif` would be silently skipped on a CI runner with no tmux, which is
the exact failure `--require-interpreters` exists to stop — and these are the only
tests that drive a real interpreter from outside `tests/shell`.
"""


@dc.dataclass(frozen=True, slots=True)
class Tmux:
    home: Path

    @property
    def config(self) -> Path:
        return self.home / '.config' / 'tmux' / 'tmux.conf'

    @property
    def plugins(self) -> Path:
        return self.home / '.config' / 'tmux' / 'plugins'

    def stub_tpm(self, body: str) -> None:
        installer = self.plugins / 'tpm' / 'bin' / 'install_plugins'
        installer.write_text(f'#!/usr/bin/env bash\n{body}')
        installer.chmod(installer.stat().st_mode | stat.S_IEXEC)

    def sync(self):
        return pluginsync.sync_tmux(self.home, self.plugins)


@pytest.fixture
def tmux(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Tmux:
    """`$HOME` moves with it, because a real tmux server reads its config from there."""
    home = tmp_path / 'home'
    monkeypatch.setenv('HOME', str(home))
    (home / '.config' / 'tmux' / 'plugins' / 'tpm' / 'bin').mkdir(parents=True)
    (home / '.config' / 'tmux' / 'tmux.conf').write_text("set -g @plugin 'tmux-plugins/tmux-yank'\n")
    return Tmux(home)


# ─────────────────────────────────────────────────────────────────────────────
# Reading the list TPM reads
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ('config', 'names'),
    [
        pytest.param(
            "set -g @plugin 'tmux-plugins/tmux-yank'\n"
            'set-option -g @plugin "tmux-plugins/tmux-cpu"\n'
            '  set -g @plugin tmux-plugins/tmux-sidebar\n'
            '# set -g @plugin tmux-plugins/commented-out\n',
            ('tmux-yank', 'tmux-cpu', 'tmux-sidebar'),
            id='every-quoting',
        ),
        pytest.param(
            "set -g @plugin 'git://github.com/tmux-plugins/tmux-yank.git'\n"
            "set -g @plugin 'tmux-plugins/tmux-yank.git'\n"
            "set -g @plugin 'tmux-plugins/tmux-yank'\n"
            "set -g @plugin 'someone/tmux-yank#a-branch'\n",
            ('tmux-yank',),
            id='every-spelling-of-one-plugin',
        ),
        pytest.param(
            "set -g @plugin 'tmux-plugins/tmux-yank'\nsource-file ~/.config/tmux/extra.conf\n",
            ('tmux-yank', 'tmux-cpu'),
            id='sourced-file',
        ),
        pytest.param(None, (), id='no-config'),
    ],
)
def test_the_declared_plugins_are_the_directories_tpm_would_clone(tmux: Tmux, config: str | None, names: tuple[str, ...]) -> None:
    """TPM takes field four of any `set` line, splits off a `#branch`, and names the directory
    by the basename minus `.git`. It reads one level of sourced files. A machine whose symlink
    pass has not run has no config yet, which declares nothing."""
    (tmux.home / '.config' / 'tmux' / 'extra.conf').write_text("set -g @plugin 'tmux-plugins/tmux-cpu'\n")
    tmux.config.unlink() if config is None else tmux.config.write_text(config)

    assert pluginsync.declared(tmux.home) == names


def test_a_checkout_from_another_repository_or_branch_is_replaced(tmux: Tmux) -> None:
    """TPM counts a plugin installed by its directory alone, so moving a line to a
    fork of the same name would leave upstream running. A checkout pinned by hand to
    a detached HEAD is left as it is."""

    def checkout(name: str, url: str, head: str) -> None:
        git = tmux.plugins / name / '.git'
        git.mkdir(parents=True)
        (git / 'config').write_text(f'[core]\n\tbare = false\n[remote "origin"]\n\turl = {url}\n')
        (git / 'HEAD').write_text(f'{head}\n')

    tmux.config.write_text(
        "set -g @plugin 'someone/tmux-resurrect#fix-restore'\n"
        "set -g @plugin 'tmux-plugins/tmux-yank'\n"
        "set -g @plugin 'someone/tmux-cpu#pinned-branch'\n"
        "set -g @plugin 'someone/tmux-sidebar#wanted'\n"
        "set -g @plugin 'someone/tmux-open#0123456789abcdef0123456789abcdef01234567'\n"
    )
    checkout('tmux-resurrect', 'https://git::@github.com/tmux-plugins/tmux-resurrect', 'ref: refs/heads/master')
    checkout('tmux-yank', 'https://git::@github.com/tmux-plugins/tmux-yank', 'ref: refs/heads/master')
    checkout('tmux-cpu', 'https://git::@github.com/someone/tmux-cpu', '0123456789abcdef0123456789abcdef01234567')
    checkout('tmux-sidebar', 'git@github.com:someone/tmux-sidebar.git', 'ref: refs/heads/other')
    checkout('tmux-open', 'https://git::@github.com/someone/tmux-open', 'ref: refs/heads/master')

    assert pluginsync.replaced(tmux.home, tmux.plugins) == ('tmux-resurrect', 'tmux-sidebar')


def upstream(path: Path, count: int) -> list[str]:
    """A plugin repository with `count` commits, oldest first."""
    subprocess.run(['git', 'init', '--quiet', str(path)], check=True)
    for number in range(count):
        subprocess.run(
            ['git', '-C', str(path), '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', '-c', 'commit.gpgsign=false']
            + ['commit', '--quiet', '--allow-empty', '-m', str(number)],
            check=True,
        )
    log = subprocess.run(['git', '-C', str(path), 'rev-list', '--reverse', 'HEAD'], capture_output=True, text=True, check=True)
    return log.stdout.split()


def test_a_pinned_plugin_is_cloned_at_its_commit_and_follows_the_pin(tmux: Tmux, tmp_path: Path) -> None:
    """TPM passes what follows `#` to `git clone -b`, which takes no commit, so the
    pin is dotfiles' to hold."""
    source = tmp_path / 'tmux-pinned'
    first, second = upstream(source, 2)
    checkout = tmux.plugins / 'tmux-pinned'

    tmux.config.write_text(f"set -g @plugin 'file://{source}#{first}'\n")
    assert pluginsync.hold_pins(tmux.home, tmux.plugins) == []
    assert pluginsync.held_commit(checkout) == first

    tmux.config.write_text(f"set -g @plugin 'file://{source}#{second}'\n")
    assert pluginsync.off_pin(tmux.home, tmux.plugins) == ('tmux-pinned',)
    assert pluginsync.hold_pins(tmux.home, tmux.plugins) == []
    assert pluginsync.held_commit(checkout) == second


@needs_tmux
def test_a_replaced_checkout_comes_back_when_its_replacement_never_arrives(tmux: Tmux) -> None:
    """A clone that fails would otherwise leave tmux with no plugin where it had a
    working one."""
    git = tmux.plugins / 'tmux-yank' / '.git'
    git.mkdir(parents=True)
    (git / 'config').write_text('[remote "origin"]\n\turl = https://git::@github.com/someone/tmux-yank\n')
    (git / 'HEAD').write_text('ref: refs/heads/master\n')
    tmux.stub_tpm('exit 1\n')

    result = tmux.sync()

    assert not result.ok
    assert 'tmux-yank could not be cloned' in result.detail
    assert pluginsync.origin(tmux.plugins / 'tmux-yank')[0].endswith('someone/tmux-yank')
    assert [entry.name for entry in tmux.plugins.parent.iterdir() if entry.name.startswith('.dotfiles-replaced-')] == []


def test_a_checkout_is_what_counts_as_a_plugin_and_a_bare_directory_does_not(tmux: Tmux) -> None:
    """TPM's own test is `[ -d ] && cd && git remote`, so an interrupted clone leaves a
    directory that satisfies the first half and nothing else. dotfiles clones tpm, never TPM."""
    for name in ('tpm', 'tmux-yank', 'tmux-fzf'):
        (tmux.plugins / name / '.git').mkdir(parents=True)
    (tmux.plugins / 'half-cloned').mkdir()

    assert pluginsync.uninstalled(('tmux-yank', 'half-cloned'), tmux.plugins) == ('half-cloned',)
    assert pluginsync.undeclared(('tmux-yank',), tmux.plugins) == ('tmux-fzf',)


# ─────────────────────────────────────────────────────────────────────────────
# Running TPM
# ─────────────────────────────────────────────────────────────────────────────


@needs_tmux
def test_tpm_runs_on_a_throwaway_server_that_was_told_the_plugin_path(
    tmux: Tmux, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A server running from before the config was linked leaves the path unset, and TPM then
    aborts naming the one thing that is usually fine.

    A bogus `$TMUX` proves the unset happened: were it honored, tmux would fail to reach that
    socket entirely. TPM's line about itself stays off the screen, because tpm.sh already
    logged its own bootstrap.
    """
    monkeypatch.setenv('TMUX', '/nonexistent/socket,1,0')
    monkeypatch.setenv('TMUX_PANE', '%99')
    tmux.stub_tpm(
        'tmux show-environment -g TMUX_PLUGIN_MANAGER_PATH\n'
        'echo "TMUX=[${TMUX:-unset}] TMUX_PANE=[${TMUX_PANE:-unset}]"\n'
        'tmux list-sessions\n'
        'echo \'Already installed "tpm"\'\n'
    )

    result = tmux.sync()

    assert result.ok, result.detail
    shown = capsys.readouterr().err
    assert f'TMUX_PLUGIN_MANAGER_PATH={tmux.plugins}/' in shown
    assert 'TMUX=[unset] TMUX_PANE=[unset]' in shown
    assert pluginsync.SESSION in shown
    assert 'Already installed "tpm"' not in shown


def processes_naming(text: str) -> list[str]:
    return subprocess.run(['pgrep', '-f', text], capture_output=True, text=True, check=False).stdout.split()


@needs_tmux
def test_a_server_that_never_answers_kill_server_is_still_reaped(tmux: Tmux, monkeypatch) -> None:
    """A blocking `run-shell` occupies the command queue `kill-server` arrives on,
    so the request is never processed and the client still exits 0.

    What the survivor costs is paid elsewhere: `tmux-continuum` counts processes
    named `tmux` to decide whether it is the only server, and declines to arm its
    autosave when the count is above one. One leak stops the user's real sessions
    being snapshotted at all.
    """
    monkeypatch.setattr(pluginsync, 'REAP_TIMEOUT', 2.0)
    wedged = tmux.home / 'wedged-socket'
    blocker = tmux.home / 'block-the-queue.sh'
    blocker.write_text('#!/usr/bin/env bash\nwhile true; do sleep 1; done\n')
    blocker.chmod(blocker.stat().st_mode | stat.S_IEXEC)
    tmux.stub_tpm(
        f'socket="$TMUX_TMPDIR/tmux-$(id -u)/default"\n'
        f'printf %s "$socket" > {wedged}\n'
        f'tmux -S "$socket" run-shell {blocker} >/dev/null 2>&1 &\n'
        f'sleep 1\n'
        f'exit 0\n'
    )

    try:
        assert tmux.sync().ok
        socket = wedged.read_text()
        # `SIGKILL` returns before the process is gone, so a loaded box still lists one for a moment.
        deadline = time.monotonic() + 5
        while (survivors := processes_naming(socket)) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert survivors == [], f'{socket} still has processes'
    finally:
        for pattern in (wedged.read_text(), str(blocker)):
            subprocess.run(['pkill', '-9', '-f', pattern], check=False)


@needs_tmux
def test_a_failure_carries_what_tpm_said_and_what_it_was_reading(tmux: Tmux) -> None:
    """TPM writes its progress, and its failures, to stdout. Read on another machine days
    later, "TPM failed" is undiagnosable without which tmux and which config it was reading."""
    tmux.stub_tpm('echo "fatal: unable to access github.com"\necho "FATAL: not configured in tmux.conf" >&2\nexit 128\n')

    result = tmux.sync()

    assert (result.ok, result.kind) == (False, Kind.COMMAND_FAILED)
    assert 'TPM plugin installation failed (exit 128)' in result.detail
    assert 'fatal: unable to access github.com' in result.detail
    assert 'FATAL: not configured in tmux.conf' in result.detail
    assert 'tmux: tmux ' in result.detail
    assert f'{tmux.config} (present)' in result.detail


@needs_tmux
@pytest.mark.parametrize(('missing', 'said'), [('tpm', 'TPM is not at'), ('config', 'no plugin list to read')])
def test_what_an_earlier_stage_owes_tpm_is_a_missing_prerequisite(tmux: Tmux, missing: str, said: str) -> None:
    """Without a config TPM installs nothing and exits 0, a success that deploys no plugins.
    Marked, because "no tmux" is answered before either."""
    tmux.stub_tpm('exit 0\n')
    shutil.rmtree(tmux.plugins / 'tpm') if missing == 'tpm' else tmux.config.unlink()

    result = tmux.sync()

    assert (result.ok, result.kind) == (False, Kind.PREREQUISITE_MISSING)
    assert said in result.detail


# ─────────────────────────────────────────────────────────────────────────────
# lazy.nvim, whose record is read and whose sync is a headless nvim
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ('lockfile', 'recorded_as', 'unsynced'),
    [
        pytest.param(None, None, (), id='lazy-never-ran'),
        pytest.param('{"gitsigns.nvim": {"branch"', None, (), id='half-written'),
        pytest.param(
            '{"gitsigns.nvim": {"commit": "a"}, "blink.cmp": {"commit": "b"}}',
            ('blink.cmp', 'gitsigns.nvim'),
            ('gitsigns.nvim',),
            id='one-not-on-disk',
        ),
    ],
)
def test_the_record_is_what_lazy_wrote_down_and_is_compared_with_the_disk(
    tmp_path: Path, lockfile: str | None, recorded_as: tuple[str, ...] | None, unsynced: tuple[str, ...]
) -> None:
    """None rather than an empty tuple, because a fresh install is the case the sync exists
    for. lazy rewrites this file, so a run interrupted mid-write leaves half of one."""
    (tmp_path / pluginsync.LAZY_STATE / 'blink.cmp').mkdir(parents=True)
    if lockfile is not None:
        (tmp_path / pluginsync.LAZY_LOCK).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / pluginsync.LAZY_LOCK).write_text(lockfile)

    assert pluginsync.recorded(tmp_path) == recorded_as
    assert pluginsync.unsynced(tmp_path) == unsynced


def test_the_headless_sync_tells_lazy_not_to_wait_and_nvim_to_quit(home: Path, fake_bin: Path, tmp_path: Path) -> None:
    """Without the bang lazy waits for a keypress, and without `-c qa` nvim never exits.
    Either way an apply stops on this row and reports nothing."""
    install_spy(fake_bin, tmp_path / 'argv', name='nvim')

    assert pluginsync.sync_nvim().kind is Kind.APPLIED
    assert recorded(tmp_path / 'argv') == [['--headless', '-c', 'Lazy! sync', '-c', 'qa']]


@pytest.mark.parametrize(
    ('nvim', 'kind', 'said'),
    [
        pytest.param(None, Kind.PREREQUISITE_MISSING, 'dotfiles packages apply', id='no-nvim'),
        pytest.param('E5108: Error executing lua .../blink.cmp/init.lua:12', Kind.COMMAND_FAILED, 'blink.cmp/init.lua:12', id='lua-error'),
        pytest.param('', Kind.COMMAND_FAILED, 'lazy exited 3', id='silent'),
    ],
)
def test_a_sync_that_failed_names_its_cause(home: Path, fake_bin: Path, tmp_path: Path, nvim: str | None, kind: Kind, said: str) -> None:
    """An earlier stage of the same run owes this one the binary. nvim exits having printed
    nothing when it dies before lazy loads, and an empty detail would be no evidence at all."""
    if nvim is not None:
        install_spy(fake_bin, tmp_path / 'argv', name='nvim', does=f'sys.stderr.write({nvim!r})', code=3)

    result = pluginsync.sync_nvim()

    assert (result.ok, result.kind) == (False, kind)
    assert said in result.detail


@pytest.mark.parametrize(
    ('line', 'shown'),
    [
        ('gitsigns.nvim | Running task install\n', '  gitsigns.nvim\n'),
        ('\033[35mgitsigns.nvim\033[0m \033[2m| Running task install\033[0m\n', '  gitsigns.nvim\n'),
        ('\033[31mfatal: unable to access\033[0m\n', None),
    ],
    ids=['task', 'colored-task', 'git-spew'],
)
def test_only_the_line_lazy_starts_a_task_with_reaches_the_screen(line: str, shown: str | None) -> None:
    """lazy colors its own prefix, so the escape codes have to go before the ` | ` can be
    seen. Otherwise a fresh machine clones fifty repos with an empty screen."""
    assert pluginsync.lazy_line(line) == shown


def test_a_long_list_is_named_in_part_and_counted_in_full() -> None:
    """A fresh machine is missing every plugin lazy knows about."""
    assert pluginsync.listed(('a', 'b', 'c', 'd', 'e', 'f')) == 'a, b, c, d and 2 more'
    assert pluginsync.listed(('a', 'b')) == 'a, b'
