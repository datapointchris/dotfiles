"""Diagnosis: bounded, self-reporting, and never louder than the failure it explains.

Each of the three fails silently if it is not asserted. A probe that blocks turns a
failed item into a hung run. A probe that cannot answer and says nothing is worse than
no probe at all, because "nothing owns this file" and "the tool is missing" reach a
reader identically. And a probe that raises replaces the failure being explained with
its own.

`tests/install/test_provider_seams.py` holds each shape a `df` answer takes.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import spies

from dotfiles import diagnose
from dotfiles.coordinates import PackageManager


@pytest.mark.parametrize(
    ('pacman', 'why'),
    [
        pytest.param('exit 1', '', id='a clean none'),
        pytest.param(None, 'pacman is not', id='not installed'),
        pytest.param('exit 2', '2', id='its own failure'),
        pytest.param(r"printf '\377'", 'UnicodeDecodeError', id='raises'),
        pytest.param('exec /bin/sleep 5', '0.2s', id='never answers'),
    ],
)
def test_a_probe_that_got_no_answer_says_why_and_one_that_got_none_says_nothing(
    pacman: str | None, why: str, home: Path, fake_bin: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`pacman -Qo` exits 1 for a file that no package owns, and called unavailable that
    tells a reader the check broke when it succeeded and said no."""
    monkeypatch.setattr(diagnose, 'PROBE_TIMEOUT_SECONDS', 0.2)
    if pacman is not None:
        spies.executable(fake_bin, 'pacman', f'#!/bin/sh\n{pacman}\n')

    owner, said = diagnose.package_owning(Path('/usr/bin/shellcheck'), PackageManager.PACMAN)

    assert owner == ''
    assert why in said
    assert bool(said) is bool(why)


BREW, APT, PACMAN = PackageManager.BREW, PackageManager.APT, PackageManager.PACMAN


@pytest.mark.parametrize(
    ('binary', 'manager', 'asked', 'answer', 'removal'),
    [
        pytest.param(
            '~/.local/share/go/bin/mytool', BREW, '', '', ('go', 'rm ~/.local/share/go/bin/mytool', 'mytool'), id='go keeps no receipt'
        ),
        pytest.param(
            '~/.local/share/cargo/bin/fd',
            BREW,
            'cargo',
            'fd-find v10:\n    fd\nripgrep v14:\n    rg\n',
            ('cargo', 'cargo uninstall fd-find', 'fd-find'),
            id='crate',
        ),
        pytest.param(
            '~/.local/share/cargo/bin/stray',
            BREW,
            'cargo',
            'ripgrep v14:\n    rg\n',
            ('', 'rm ~/.local/share/cargo/bin/stray'),
            id='no crate',
        ),
        pytest.param(
            '~/.local/bin/keep', BREW, 'uv', 'safekeep v0.4.0\n- keep\n', ('uv', 'uv tool uninstall safekeep', 'safekeep'), id='uv tool'
        ),
        pytest.param('~/.local/bin/lazygit', BREW, 'uv', 'safekeep v0.4.0\n- keep\n', ('', 'rm ~/.local/bin/lazygit'), id='release binary'),
        pytest.param('/usr/bin/sc', PACMAN, 'pacman', 'shellcheck\n', ('pacman', 'sudo pacman -R shellcheck', 'shellcheck'), id='pacman'),
        pytest.param(
            '/usr/bin/sc', APT, 'dpkg-query', 'shellcheck: /usr/bin/sc\n', ('apt', 'sudo apt-get remove shellcheck', 'shellcheck'), id='apt'
        ),
        pytest.param('/usr/local/bin/stray', PACMAN, 'pacman', '', ('', 'rm /usr/local/bin/stray'), id='nobody owns it'),
    ],
)
def test_a_binary_is_removed_by_whatever_put_it_there(
    binary: str, manager: PackageManager, asked: str, answer: str, removal: tuple[str, ...], home: Path, fake_bin: Path, tmp_path: Path
) -> None:
    """The directory names the mechanism, and the mechanism is asked for the package: `cargo
    uninstall fd` fails, because the crate is `fd-find`. A file that nothing claims still
    gets a command, because a stray is the case the row exists for."""
    if asked:
        spies.install_spy(fake_bin, tmp_path / 'argv', name=asked, said=answer)
    path = home / binary[2:] if binary.startswith('~/') else Path(binary)

    assert diagnose.removal_of(path, manager, home) == diagnose.Removal(*removal)


def test_a_homebrew_binary_is_removed_as_the_formula_its_link_resolves_into(tmp_path: Path) -> None:
    formula = tmp_path / 'Cellar' / 'shellcheck' / '0.10.0' / 'bin' / 'sc'
    formula.parent.mkdir(parents=True)
    formula.touch()
    (tmp_path / 'bin').mkdir()
    (tmp_path / 'bin' / 'sc').symlink_to(formula)

    removal = diagnose.removal_of(tmp_path / 'bin' / 'sc', BREW, tmp_path)

    assert removal == diagnose.Removal('brew', 'brew uninstall shellcheck', 'shellcheck')
    assert removal.path == str(tmp_path / 'bin' / 'sc')


BUSY = "[Errno 26] Text file busy: '/home/me/.local/bin/ntfy'"
PAST_ANY_PID = '99999999'


@pytest.mark.parametrize(
    ('unit', 'command'),
    [
        pytest.param('ntfy-client.service', 'systemctl --user stop ntfy-client.service', id='a service'),
        pytest.param('tmux-spawn-abc.scope', f'kill {PAST_ANY_PID}', id='a tmux pane'),
    ],
)
def test_a_busy_binary_names_its_unit_and_offers_to_stop_only_a_service(
    unit: str, command: str, home: Path, fake_bin: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A `.scope` is a cgroup around whatever a session started. `systemctl stop` on one
    kills the pane it names, which is worse than the failure being explained."""
    spies.install_spy(fake_bin, tmp_path / 'argv', name='lsof', said=f'{PAST_ANY_PID}\n7\n')
    spies.install_spy(fake_bin, tmp_path / 'argv', name='ps', said='ntfy\n')
    monkeypatch.setattr(diagnose, 'unit_running', lambda pid: (unit, ''))

    message, cause, fix = diagnose.explain('ghrelease/ntfy', BUSY).splitlines()

    assert message == BUSY
    assert f'ntfy (pid {PAST_ANY_PID})' in cause
    assert unit in cause
    assert command in fix


@pytest.mark.parametrize(
    ('lsof', 'kill', 'unasked'),
    [
        pytest.param({'said': PAST_ANY_PID}, True, ['ps', f'/proc/{PAST_ANY_PID}/cgroup'], id='held, by a process gone since'),
        pytest.param({'code': 1}, False, [], id='held by nothing now'),
    ],
)
def test_a_busy_binary_gives_the_command_before_what_it_could_not_check(
    lsof: dict, kill: bool, unasked: list[str], home: Path, fake_bin: Path, tmp_path: Path
) -> None:
    """A reader scanning for the thing to type should not have to pass a list of probes
    that failed to get to it. lsof exits 1 where nothing holds the file, which is an answer."""
    spies.install_spy(fake_bin, tmp_path / 'argv', name='lsof', **lsof)

    _message, cause, *rest = diagnose.explain('ghrelease/ntfy', BUSY).splitlines()

    assert '/home/me/.local/bin/ntfy' in cause
    assert (f'kill {PAST_ANY_PID}' in rest.pop(0)) if kill else rest == []
    assert [named in line for named, line in zip(unasked, rest, strict=True)] == [True] * len(unasked)
    assert spies.recorded(tmp_path / 'argv') == [['-t', '-w', '--', '/home/me/.local/bin/ntfy']]


@pytest.mark.parametrize(
    ('strerror', 'program', 'said', 'named'),
    [
        ('[Errno 13] Permission denied', 'stat', 'root:wheel 644', 'root:wheel 644'),
        ('[Errno 28] No space left on device', 'df', 'Mounted on Avail\n/home 0', '/home is full (0 available)'),
    ],
)
def test_a_write_that_failed_is_explained_by_what_the_machine_says_of_the_path(
    strerror: str, program: str, said: str, named: str, home: Path, fake_bin: Path, tmp_path: Path
) -> None:
    """Matched on the strerror text, because the number is not always in what a provider caught."""
    spies.install_spy(fake_bin, tmp_path / 'argv', name=program, said=said)

    message, cause = diagnose.explain('ghrelease/x', f"{strerror}: '/srv/bundle.tar.gz'").splitlines()

    assert message == f"{strerror}: '/srv/bundle.tar.gz'"
    assert named in cause


def test_a_failure_with_nothing_to_ask_about_is_returned_untouched() -> None:
    """Matching the words and then guessing at a path would produce a confident answer
    about the wrong file."""
    for message in ('go: module example.com/x@latest found, but does not contain package', 'Permission denied'):
        assert diagnose.explain('go/x', message) == message
