"""Asking a package manager what it has and is behind on, and every transaction it runs.

The seam is the real binary, shadowed on PATH. What breaks here is a manager's output
convention, and each has its own: `checkupdates` reports an empty result as a failure, apt
names a package behind only on the `Inst` lines of an upgrade simulation, and `mas` answers
with numeric ids. `sudo` is an executable too, so what a transaction escalates is read from
what that program was handed.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from spies import install_spy
from spies import recorded

from dotfiles.privilege import Authorization
from dotfiles.privilege import Privilege
from dotfiles.privilege import refusal
from dotfiles.providers import Kind
from dotfiles.providers import Result
from dotfiles.providers import syspkg

# ─────────────────────────────────────────────────────────────────────────────
# Transactions
# ─────────────────────────────────────────────────────────────────────────────

VERBS = {'install': syspkg.install, 'uninstall': syspkg.uninstall}
WHOLE_MACHINE = {'refresh': syspkg.refresh, 'upgrade': syspkg.upgrade}


def transact(verb: str, manager: str, privilege: Privilege) -> Result:
    if verb in WHOLE_MACHINE:
        return WHOLE_MACHINE[verb](manager, privilege)
    return VERBS[verb](manager, ['ripgrep', 'fd'], privilege)


@pytest.fixture
def escalated(home: Path, fake_bin: Path, tmp_path: Path) -> Path:
    """The record of a `sudo` that grants root to anyone and runs what it was handed."""
    record = tmp_path / 'sudo-argv'
    install_spy(fake_bin, record, name='sudo', does="argv[0] == '-n' or os.execvp(argv[0], argv)")
    return record


@pytest.mark.parametrize(
    ('verb', 'manager', 'command', 'escalates'),
    [
        ('install', 'pacman', 'pacman -S --needed --noconfirm ripgrep fd', True),
        ('install', 'aur', 'yay -S --needed --noconfirm ripgrep fd', False),
        ('install', 'apt', 'apt-get install -y ripgrep fd', True),
        ('install', 'brew', 'brew install --quiet ripgrep fd', False),
        ('install', 'cask', 'brew install --quiet --cask --adopt ripgrep fd', False),
        ('install', 'mas', 'mas install ripgrep fd', False),
        ('install', 'flatpak', 'flatpak install -y flathub ripgrep fd', False),
        ('refresh', 'pacman', 'pacman -Syu --noconfirm', True),
        ('refresh', 'apt', 'apt-get update', True),
        ('upgrade', 'pacman', 'pacman -Syu --noconfirm', True),
        ('upgrade', 'apt', 'apt-get upgrade -y', True),
        ('upgrade', 'brew', 'brew upgrade', False),
        ('uninstall', 'pacman', 'pacman -R --noconfirm ripgrep fd', True),
        ('uninstall', 'apt', 'dpkg --remove ripgrep fd', True),
        ('uninstall', 'brew', 'brew uninstall --force ripgrep fd', False),
    ],
)
def test_a_transaction_asks_nobody_escalates_only_where_it_must_and_is_streamed(
    fake_bin: Path,
    escalated: Path,
    tmp_path: Path,
    capfd: pytest.CaptureFixture[str],
    verb: str,
    manager: str,
    command: str,
    escalates: bool,
) -> None:
    """`sudo brew` is an error message and `sudo yay` is a build running as root, so which
    manager escalates is written out here rather than read off `ESCALATES`.

    Unattended, pacman without `--noconfirm` stops at a prompt that nobody answers.
    `apt-get remove -y` takes reverse dependencies with the name, and brew exits 0 from
    refusing a pinned formula. A silent transaction over a whole machine reads as a hung run.
    """
    binary, *arguments = command.split()
    asked = tmp_path / 'argv'
    install_spy(fake_bin, asked, name=binary, said='narrating\n')

    result = transact(verb, manager, Privilege())

    assert (result.ok, result.kind) == (True, Kind.APPLIED), result.detail
    assert recorded(asked) == [arguments]
    assert recorded(escalated) == ([['-n', 'true'], command.split()] if escalates else [])
    assert 'narrating' in capfd.readouterr().err


@pytest.mark.parametrize('verb', ['install', 'refresh', 'upgrade', 'uninstall'])
def test_a_machine_that_cannot_escalate_reports_a_refusal_and_runs_nothing(
    home: Path, fake_bin: Path, unprivileged: Privilege, tmp_path: Path, verb: str
) -> None:
    """A box with no sudo installs everything unprivileged and reports the rest, where an
    exception escaping would end the walk."""
    install_spy(fake_bin, tmp_path / 'argv', name='pacman')

    result = transact(verb, 'pacman', unprivileged)

    assert (result.ok, result.kind) == (False, Kind.PRIVILEGE_UNAVAILABLE)
    assert result.detail == refusal(Authorization.UNAVAILABLE)
    assert recorded(tmp_path / 'argv') == []


@pytest.mark.parametrize(
    ('verb', 'manager', 'binary'),
    [('install', 'apt', 'apt-get'), ('install', 'brew', 'brew'), ('refresh', 'apt', 'apt-get'), ('upgrade', 'apt', 'apt-get')]
    + [('uninstall', 'brew', 'brew')],
)
def test_a_transaction_that_exits_non_zero_carries_its_status(
    fake_bin: Path, escalated: Path, tmp_path: Path, verb: str, manager: str, binary: str
) -> None:
    """The status is what separates "apt could not resolve that" from "apt was never run". A
    failed removal stops the install that it was clearing the way for."""
    install_spy(fake_bin, tmp_path / 'argv', name=binary, code=100)

    result = transact(verb, manager, Privilege())

    assert (result.ok, result.kind) == (False, Kind.COMMAND_FAILED)
    assert 'exited 100' in result.detail


@pytest.mark.parametrize(
    ('manager', 'unit', 'stopped', 'asked'),
    [
        pytest.param('pacman', 'syncthing.service', ['syncthing.service'], [], id='systemd'),
        pytest.param('pacman', '', [], [], id='no-unit'),
        pytest.param('brew', '', [], [['services', 'stop', 'syncthing']], id='homebrew'),
    ],
)
def test_a_package_has_its_service_stopped_before_it_is_removed(
    home: Path,
    fake_bin: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    manager: str,
    unit: str,
    stopped: list[str],
    asked: list[list[str]],
) -> None:
    """Neither `pacman -R` nor `brew uninstall` stops a running daemon, so the process would
    outlive its package holding the ports its replacement needs. Homebrew names its own
    labels, so `brew services` is what knows them. A blank unit must not reach `systemctl`."""
    disabled: list[str] = []
    monkeypatch.setattr(syspkg.systemd, 'disable', disabled.append)
    install_spy(fake_bin, tmp_path / 'systemctl-argv', name='systemctl')
    install_spy(fake_bin, tmp_path / 'brew-argv', name='brew')

    syspkg.stop_service(manager, 'syncthing', unit)

    assert disabled == stopped
    assert recorded(tmp_path / 'brew-argv') == asked


@pytest.mark.parametrize('code', [0, 1, None], ids=['answers', 'is-broken', 'is-absent'])
def test_a_manager_is_available_only_when_its_binary_answers(home: Path, fake_bin: Path, tmp_path: Path, code: int | None) -> None:
    """A cask is a brew formula, so a machine with brew has casks and one without has neither."""
    if code is not None:
        install_spy(fake_bin, tmp_path / 'argv', name='brew', code=code)

    assert (syspkg.available('brew'), syspkg.available('cask')) == (code == 0, code == 0)


# ─────────────────────────────────────────────────────────────────────────────
# Currency
# ─────────────────────────────────────────────────────────────────────────────


def answering(fake_bin: Path, record: Path, name: str, *, said: str = '', to_stderr: str = '', code: int = 0, does: str = '') -> None:
    """A manager that answers `--version`, which is how `outdated` tells that one is installed."""
    probe = "if argv == ['--version']: sys.exit()\n"
    install_spy(fake_bin, record, name=name, said=said, code=code, does=f'{probe}sys.stderr.write({to_stderr!r})\n{does}')


@pytest.mark.parametrize(
    ('manager', 'binary', 'said', 'to_stderr', 'code', 'behind'),
    [
        pytest.param('pacman', 'checkupdates', 'curl 8.5 -> 8.6\nlinux 6.9 -> 6.10\n', '', 0, {'curl', 'linux'}, id='pacman'),
        pytest.param('pacman', 'checkupdates', '', '', 2, set(), id='pacman-current'),
        pytest.param('pacman', 'checkupdates', '', '==> ERROR: Cannot fetch updates\n', 1, None, id='pacman-failed'),
        pytest.param('brew', 'brew', 'ollama\n', '✔︎ Cask copilot-money\n', 0, {'ollama'}, id='brew-narrating'),
        pytest.param('brew', 'brew', '', '', 1, None, id='brew-failed-in-silence'),
        pytest.param('mas', 'mas', '497799835 Xcode (15.0 -> 15.1)\n', '', 0, {'497799835'}, id='mas-by-id'),
        pytest.param('mas', 'nothing-installed', '', '', 0, None, id='not-installed'),
    ],
)
def test_what_is_behind_is_read_in_each_managers_own_convention(
    home: Path, fake_bin: Path, tmp_path: Path, manager: str, binary: str, said: str, to_stderr: str, code: int, behind: set[str] | None
) -> None:
    """None is "could not say" and an empty set is "nothing is behind". Read as one another, a
    current Arch box is unmeasurable, or an unmeasured one is current.

    A `pacman` that would answer is on PATH throughout, because `pacman -Qu` reports what was
    behind at the last sync and nothing published since.
    """
    answering(fake_bin, tmp_path / 'argv', 'pacman', said='stale-answer 1.0 -> 2.0\n')
    answering(fake_bin, tmp_path / 'argv', binary, said=said, to_stderr=to_stderr, code=code)

    assert syspkg.outdated(manager) == behind


def test_a_currency_read_that_never_answers_is_not_read_as_nothing_behind(
    home: Path, fake_bin: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A read that hit its deadline exits non-zero in silence too, which is how `checkupdates`
    says that nothing is behind. A firewalled Arch box would read as current."""
    monkeypatch.setattr(syspkg, 'CURRENCY_SECONDS', 0.2)
    answering(fake_bin, tmp_path / 'argv', 'checkupdates', does='import time; time.sleep(5)')

    assert syspkg.outdated('pacman') is None


SIMULATION = """Calculating upgrade...
The following upgrades have been deferred due to phasing:
  tmux
Inst curl [8.4.0] (8.5.0 Ubuntu:24.04/noble-updates [amd64])
Conf curl (8.5.0 Ubuntu:24.04/noble-updates [amd64])
"""
"""What `apt-get -s upgrade` prints where one package is behind and Ubuntu phases another out to other machines first."""


@pytest.mark.parametrize(
    ('refuses', 'behind', 'reached'), [('', {'curl'}, 2), ('update', None, 1), ('-s', None, 2)], ids=['answers', 'no-refresh', 'no-answer']
)
def test_apt_currency_is_read_against_an_index_this_run_refreshed(
    home: Path, fake_bin: Path, tmp_path: Path, refuses: str, behind: set[str] | None, reached: int
) -> None:
    """apt answers from whenever `/var/lib/apt/lists` was last updated as root, so both
    commands carry the redirect to a private copy. One without it reads the stale index or
    writes the machine's. A refresh that failed is a non-answer, because an empty index
    reports nothing behind."""
    does = f"if argv[0] == {refuses!r}: sys.exit(100)\nif argv[0] == 'update': sys.exit()"
    answering(fake_bin, tmp_path / 'argv', 'apt-get', said=SIMULATION, does=does)

    assert syspkg.outdated('apt') == behind

    handed = recorded(tmp_path / 'argv')[1:]
    assert [argv[0] for argv in handed] == ['update', '-s'][:reached]
    for argv in handed:
        assert [part.partition('=')[0] for part in argv[-4:]] == ['-o', 'Dir::State::lists', '-o', 'Dir::Cache']


def test_every_manager_has_a_row_in_every_table_it_is_looked_up_in() -> None:
    """A manager missing from one fails later than the commit that added it: absent from
    OUTDATED it is unmeasurable for good, and absent from UPGRADE or UNINSTALL it raises
    inside a repair."""
    assert set(syspkg.OUTDATED) == set(syspkg.UPGRADE) == set(syspkg.INSTALL)
    assert set(syspkg.UNINSTALL) == set(syspkg.REMOVE)
    assert set(syspkg.UNINSTALL) >= syspkg.REMOVES_AS_ROOT


def test_the_networked_reads_are_the_ones_with_no_local_index_worth_reading() -> None:
    """Membership decides what a run declining the network skips. `pacman` and `apt` do have a
    local index, which is as old as the last sync, so each read refreshes a private copy first.
    brew and its casks read a local tap clone, and nobody has measured that on a Mac."""
    assert {'apt', 'aur', 'flatpak', 'mas', 'pacman'} == syspkg.NETWORKED
