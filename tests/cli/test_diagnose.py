"""Diagnosis: bounded, self-reporting, and never louder than the failure it explains.

The three properties are the ones asked for when this was commissioned, and each
fails silently if it is not asserted. A probe that blocks turns a failed item into
a hung run. A probe that cannot answer and says nothing is worse than no probe at
all, because "nothing owns this file" and "the tool is missing" reach a reader
identically. And a probe that raises replaces the failure being explained with its
own.
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import pytest

from dotfiles import diagnose
from dotfiles import processes
from dotfiles.coordinates import PackageManager


def answering(returncode: int, stdout: str = ''):
    """A stand-in for `processes.run` that reports what a probe would have got."""

    def ran(command, **_):
        return processes.Completed(tuple(command), returncode, stdout, stdout)

    return ran


def test_a_probe_that_cannot_run_says_why(monkeypatch: pytest.MonkeyPatch) -> None:
    """The distinction the whole module turns on: a missing tool is not the same
    answer as a file nothing owns, and both arrive as an empty string."""
    monkeypatch.setattr(diagnose.shutil, 'which', lambda _: None)

    owner, why = diagnose.package_owning(Path('/usr/bin/shellcheck'), PackageManager.PACMAN)

    assert owner == ''
    assert 'not installed here' in why


def test_a_probe_that_times_out_is_reported_rather_than_swallowed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Diagnosis runs when something is already wrong, so a probe that hangs must
    surface as a bounded failure rather than as a run that stopped."""
    monkeypatch.setattr(diagnose.shutil, 'which', lambda _: '/usr/bin/pacman')
    monkeypatch.setattr(processes, 'run', answering(processes.TIMED_OUT))

    owner, why = diagnose.package_owning(Path('/usr/bin/shellcheck'), PackageManager.PACMAN)

    assert owner == ''
    assert 'did not answer within' in why


def test_a_probe_that_raises_never_escapes(monkeypatch: pytest.MonkeyPatch) -> None:
    """A diagnosis that threw would replace the failure it was called to explain."""
    monkeypatch.setattr(diagnose.shutil, 'which', lambda _: '/usr/bin/pacman')

    def explode(*_args, **_kwargs):
        raise RuntimeError('the probe itself broke')

    monkeypatch.setattr(processes, 'run', explode)

    owner, why = diagnose.package_owning(Path('/usr/bin/shellcheck'), PackageManager.PACMAN)

    assert owner == ''
    assert 'RuntimeError' in why


def test_no_package_owning_a_file_is_an_answer_not_a_broken_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    """`pacman -Qo` exits 1 for a file no package owns. Reported as unavailable it
    told a reader the check had broken when it had succeeded and said no."""
    monkeypatch.setattr(diagnose.shutil, 'which', lambda _: '/usr/bin/pacman')
    monkeypatch.setattr(processes, 'run', answering(1))

    owner, why = diagnose.package_owning(Path('/home/chris/.local/bin/mypy'), PackageManager.PACMAN)

    assert owner == ''
    assert why == '', 'a clean "none" was reported as a failed probe'


@pytest.mark.parametrize(
    ('manager', 'stdout', 'expected'),
    [
        (PackageManager.PACMAN, 'shellcheck\n', 'shellcheck'),
        (PackageManager.APT, 'shellcheck: /usr/bin/shellcheck\n', 'shellcheck'),
    ],
)
def test_each_manager_answers_in_its_own_shape(
    manager: PackageManager, stdout: str, expected: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """dpkg answers `package: /path` and pacman the name alone, so one parser for
    both would be wrong for one of them."""
    monkeypatch.setattr(diagnose.shutil, 'which', lambda _: '/usr/bin/tool')
    monkeypatch.setattr(processes, 'run', answering(0, stdout))

    owner, why = diagnose.package_owning(Path('/usr/bin/shellcheck'), manager)

    assert (owner, why) == (expected, '')


@pytest.mark.parametrize('manager', list(PackageManager))
def test_every_manager_can_generate_a_removal(manager: PackageManager) -> None:
    """The advice is read on every platform this repo installs, so a hardcoded
    `pacman` line would be wrong on all but one of them."""
    assert 'shellcheck' in diagnose.removal_command('shellcheck', manager)


def test_a_go_binary_is_removed_with_rm_because_go_keeps_no_receipt(tmp_path: Path) -> None:
    """`go install` writes a binary and records nothing, so there is no uninstall
    subcommand to name and `rm` is the only true answer."""
    removal = diagnose.removal_of(tmp_path / 'go' / 'bin' / 'mytool', PackageManager.BREW, tmp_path)

    assert removal.mechanism == 'go'
    assert removal.command == 'rm ~/go/bin/mytool'
    assert removal.package == 'mytool', 'a `go:` supersedes row matches on the binary name'


def test_a_cargo_binary_names_its_crate_rather_than_itself(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """`cargo uninstall fd` fails: the crate is `fd-find`. Guessing the crate from
    the binary would print a command that does not work."""
    monkeypatch.setattr(diagnose.shutil, 'which', lambda _: '/usr/bin/cargo')
    monkeypatch.setattr(processes, 'run', answering(0, 'fd-find v10.2.0:\n    fd\nripgrep v14.1.1:\n    rg\n'))

    removal = diagnose.removal_of(tmp_path / '.cargo' / 'bin' / 'fd', PackageManager.BREW, tmp_path)

    assert removal == diagnose.Removal('cargo', 'cargo uninstall fd-find', 'fd-find')


def test_a_cargo_binary_no_crate_claims_falls_back_to_the_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A name cargo does not list is a file somebody put there, and removing the
    file is what works on it."""
    monkeypatch.setattr(diagnose.shutil, 'which', lambda _: '/usr/bin/cargo')
    monkeypatch.setattr(processes, 'run', answering(0, 'ripgrep v14.1.1:\n    rg\n'))

    removal = diagnose.removal_of(tmp_path / '.cargo' / 'bin' / 'stray', PackageManager.BREW, tmp_path)

    assert removal == diagnose.Removal('', 'rm ~/.cargo/bin/stray')


def test_a_scoped_npm_package_keeps_both_segments(tmp_path: Path) -> None:
    """`@taplo/cli` ships a binary called `taplo`, so the package cannot be read
    off the name — only off the symlink."""
    package = tmp_path / '.local' / 'share' / 'npm' / 'lib' / 'node_modules' / '@taplo' / 'cli'
    package.mkdir(parents=True)
    (package / 'taplo.js').write_text('')
    binary = tmp_path / '.local' / 'share' / 'npm' / 'bin' / 'taplo'
    binary.parent.mkdir(parents=True)
    binary.symlink_to(package / 'taplo.js')

    removal = diagnose.removal_of(binary, PackageManager.BREW, tmp_path)

    assert removal == diagnose.Removal('npm', 'npm uninstall -g @taplo/cli', '@taplo/cli')


def test_a_uv_tool_is_told_apart_from_a_release_binary_beside_it(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """`~/.local/bin` is filled by uv tools and release binaries alike, so the
    mechanism cannot be read off the path and uv is asked. A file uv does not
    claim is not uv's, so its row says `installed by` nothing."""
    monkeypatch.setattr(diagnose.shutil, 'which', lambda _: '/usr/bin/uv')
    monkeypatch.setattr(processes, 'run', answering(0, 'safekeep v0.4.0\n- safekeep\n'))

    tool = diagnose.removal_of(tmp_path / '.local' / 'bin' / 'safekeep', PackageManager.BREW, tmp_path)
    release = diagnose.removal_of(tmp_path / '.local' / 'bin' / 'lazygit', PackageManager.BREW, tmp_path)

    assert tool == diagnose.Removal('uv', 'uv tool uninstall safekeep', 'safekeep')
    assert release == diagnose.Removal('', 'rm ~/.local/bin/lazygit')


def test_a_binary_outside_every_language_directory_falls_to_the_os_manager(tmp_path: Path) -> None:
    """The OS manager owns what the language directories do not, and it already
    knows the command that removes one of its packages. brew's owner is the
    formula its link resolves into."""
    formula = tmp_path / 'Cellar' / 'shellcheck' / '0.10.0' / 'bin'
    formula.mkdir(parents=True)
    (formula / 'shellcheck').touch()
    (tmp_path / 'bin').mkdir()
    (tmp_path / 'bin' / 'shellcheck').symlink_to(formula / 'shellcheck')

    removal = diagnose.removal_of(tmp_path / 'bin' / 'shellcheck', PackageManager.BREW, tmp_path)

    assert removal == diagnose.Removal('brew', 'brew uninstall shellcheck', 'shellcheck')
    assert removal.path == str(tmp_path / 'bin' / 'shellcheck')


def test_a_binary_no_manager_claims_is_still_given_a_command(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A stray nobody owns is the case the row exists for, so it must not be the
    one that ends without something to type."""
    monkeypatch.setattr(diagnose.shutil, 'which', lambda _: '/usr/bin/pacman')
    monkeypatch.setattr(processes, 'run', answering(1, ''))

    removal = diagnose.removal_of(Path('/usr/local/bin/stray'), PackageManager.PACMAN, tmp_path)

    assert removal.command == 'rm /usr/local/bin/stray'


def test_the_diagnosis_puts_the_command_before_what_it_could_not_check() -> None:
    """A reader scanning for the thing to type should not have to pass a list of
    probes that failed to get to it."""
    found = diagnose.Diagnosis(cause='held by ntfy', fix='systemctl --user stop ntfy', unavailable=('the unit: no /proc',))

    assert found.lines() == ('held by ntfy', 'run: systemctl --user stop ntfy', 'could not check — the unit: no /proc')


def test_an_empty_diagnosis_is_falsey() -> None:
    """So a caller can skip the rows entirely rather than printing an empty one."""
    assert not diagnose.Diagnosis()
    assert diagnose.Diagnosis(unavailable=('lsof is missing',))


@pytest.fixture
def lsof_timeout_lifted(monkeypatch: pytest.MonkeyPatch) -> None:
    """Real `lsof` walks every process, so a loaded box outlasts the production bound."""
    monkeypatch.setattr(diagnose, 'PROBE_TIMEOUT_SECONDS', 60.0)


def unavailable_probe() -> str:
    """What is missing here that the holder fixture needs, or '' when nothing is."""
    if not diagnose.shutil.which('lsof'):
        return 'lsof is what this probe uses, and it is not installed here'
    if sys.platform == 'darwin' and not diagnose.shutil.which('codesign'):
        return 'codesign is what makes a copied system binary runnable on macOS'
    return ''


def held_binary(tmp_path: Path) -> tuple[Path, subprocess.Popen[bytes]]:
    """A file a live process is executing, which is the state both probes read.

    The copy is re-signed on macOS because `/bin/sleep` is an Apple *platform*
    binary — signed `com.apple.sleep`, carrying a platform identifier — and the
    kernel SIGKILLs it the instant it is executed from anywhere but the signed
    system volume. A copy that dies on exec holds nothing, so `lsof` answers
    correctly with nothing and the assertion below has no subject. Linux runs the
    copy untouched.

    The copy keeps the name `sleep`. On Ubuntu `/bin/sleep` is the uutils
    multi-call binary, which picks its utility from the name of the file it runs
    and exits at once under any other.
    """
    held = tmp_path / 'sleep'
    held.write_bytes(Path('/bin/sleep').read_bytes())
    held.chmod(0o755)
    if sys.platform == 'darwin':
        subprocess.run(['codesign', '--sign', '-', '--force', str(held)], check=True, capture_output=True)
    child = subprocess.Popen([str(held), '60'])
    time.sleep(0.2)
    return held, child


@pytest.mark.usefixtures('lsof_timeout_lifted')
def test_the_process_holding_a_running_binary_is_named(tmp_path: Path) -> None:
    """The ntfy case, which took three commands by hand: the message named the
    path and nothing said what was holding it."""
    if missing := unavailable_probe():
        pytest.skip(missing)

    held, child = held_binary(tmp_path)
    try:
        holder, why = diagnose.process_holding(held)
        assert why == ''
        assert str(child.pid) in holder
    finally:
        child.kill()
        child.wait()


@pytest.mark.usefixtures('lsof_timeout_lifted')
def test_nothing_holding_a_file_is_an_answer_too(tmp_path: Path) -> None:
    """Distinct from a probe that could not run, which is the pairing this asserts."""
    if not diagnose.shutil.which('lsof'):
        pytest.skip('lsof is what this probe uses, and it is not installed here')

    idle = tmp_path / 'idle'
    idle.write_text('nothing is executing this')

    holder, why = diagnose.process_holding(idle)

    assert (holder, why) == ('', '')


def test_an_unrecognized_failure_is_returned_untouched() -> None:
    """The common case, and it must stay free: no probe runs until a known
    failure is matched, so an unfamiliar message costs one regex."""
    message = 'go: module example.com/x@latest found, but does not contain package'

    assert diagnose.explain('go/x', message) == message


def test_a_known_failure_with_no_path_is_returned_untouched() -> None:
    """Every probe here takes a path. Matching the words and then guessing at a
    subject would produce a confident answer about the wrong file."""
    message = 'Permission denied'

    assert diagnose.explain('ghrelease/x', message) == message


@pytest.mark.usefixtures('lsof_timeout_lifted')
def test_a_busy_binary_is_explained_and_the_unit_named(tmp_path: Path) -> None:
    """The ntfy case end to end. The provider's message is kept as the first
    line, because it is what the run actually reported."""
    if missing := unavailable_probe():
        pytest.skip(missing)

    held, child = held_binary(tmp_path)
    try:
        message = f"[Errno 26] Text file busy: '{held}'"
        explained = diagnose.explain('ghrelease/held', message).splitlines()

        assert explained[0] == message
        assert 'is being executed by' in explained[1]
        assert str(child.pid) in explained[1]
    finally:
        child.kill()
        child.wait()


def test_a_permission_failure_names_who_owns_the_path(tmp_path: Path) -> None:
    """`stat` answers in one bounded call what otherwise sends a reader to `ls -l`."""
    target = tmp_path / 'owned'
    target.write_text('x')

    explained = diagnose.explain('ghrelease/x', f"[Errno 13] Permission denied: '{target}'").splitlines()

    assert len(explained) > 1
    assert 'may not write it' in explained[1]


def test_a_full_filesystem_names_its_mount_point_through_the_front_door(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The third `WRITE_FAILURES` marker, driven the way the other two already are.

    `explain` matches the strerror text rather than the errno, because the number
    is not always in what a provider caught. What `no_space` does with each shape
    of `df` answer is
    `tests/install/test_provider_seams.py::test_a_full_filesystem_is_named_when_df_answers_in_the_shape_it_was_asked_for`.
    """
    target = tmp_path / 'bundle.tar.gz'
    monkeypatch.setattr(processes, 'run', answering(0, 'Mounted on Avail\n/home 0'))

    explained = diagnose.explain('ghrelease/x', f"[Errno 28] No space left on device: '{target}'").splitlines()

    assert explained[0].startswith('[Errno 28]')
    assert explained[1] == f'/home is full (0 available), so {target.name} could not be written'


def test_a_transient_scope_is_never_offered_as_a_thing_to_stop(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A `.scope` is a cgroup around whatever a session started — a tmux pane, a
    shell's child — not a unit anyone manages. `systemctl stop` on one kills the
    pane it names, which is worse than the failure being explained.

    A binary held by a process spawned in tmux is reported under
    `tmux-spawn-<uuid>.scope`, and offering that as a thing to stop kills the pane.
    """
    target = tmp_path / 'held'
    target.write_text('x')
    monkeypatch.setattr(diagnose, 'process_holding', lambda _: ('held (pid 4242)', ''))
    monkeypatch.setattr(diagnose, 'unit_running', lambda _: ('tmux-spawn-abc.scope', ''))

    explained = diagnose.explain('ghrelease/held', f"[Errno 26] Text file busy: '{target}'")

    assert 'tmux-spawn-abc.scope' in explained, 'the scope is still worth naming'
    assert 'systemctl --user stop' not in explained
    assert 'kill 4242' in explained


def test_a_real_service_still_gets_the_systemctl_command(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The ntfy case, which is what the fix command exists for."""
    target = tmp_path / 'ntfy'
    target.write_text('x')
    monkeypatch.setattr(diagnose, 'process_holding', lambda _: ('ntfy (pid 784)', ''))
    monkeypatch.setattr(diagnose, 'unit_running', lambda _: ('ntfy-client.service', ''))

    explained = diagnose.explain('ghrelease/ntfy', f"[Errno 26] Text file busy: '{target}'")

    assert 'systemctl --user stop ntfy-client.service' in explained
