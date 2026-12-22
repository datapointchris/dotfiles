"""Getting a package manager onto the machine before anything asks it for a package.

Every command is an executable the test put on PATH, and Homebrew's installer is a script of
the test's own that a real `bash` runs. What each bootstrap decides about *root* is where all
three differ: Homebrew's installer and `makepkg` refuse to run as root and call sudo
themselves, so neither is handed a way to escalate, and flatpak comes from a manager that is.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest
from fake_upstreams import FakeUpstreams
from spies import install_spy
from spies import recorded

from dotfiles.privilege import Privilege
from dotfiles.providers import Kind
from dotfiles.providers import bootstrap

BASH = shutil.which('bash') or '/bin/bash'


@pytest.fixture
def argv(tmp_path: Path) -> Path:
    return tmp_path / 'argv'


# ─────────────────────────────────────────────────────────────────────────────
# Homebrew
# ─────────────────────────────────────────────────────────────────────────────

LEAVES_BREW = """
printf '%s\\n' "$NONINTERACTIVE" >> "$HOME/installs"
printf '#!/bin/sh\\n' > "$HOME/opt/homebrew/bin/brew"
/bin/chmod +x "$HOME/opt/homebrew/bin/brew"
"""


@pytest.fixture
def prefix(home: Path, fake_bin: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The second place a Mac's `brew` may be. Both are absolute paths that no variable moves."""
    (fake_bin / 'bash').symlink_to(BASH)
    directory = home / 'opt' / 'homebrew' / 'bin'
    directory.mkdir(parents=True)
    monkeypatch.setattr(bootstrap, 'BREW_PREFIXES', (home / 'nowhere', directory))
    return directory


def test_homebrew_is_installed_once_and_is_on_path_for_the_rest_of_the_run(home: Path, prefix: Path, upstreams: FakeUpstreams) -> None:
    """`brew install` is asked for one line later in this same process, and
    `/opt/homebrew/bin` is on no default PATH. Without `NONINTERACTIVE` the script blocks on
    "press RETURN", which on a scheduled install is forever."""
    upstreams.serve(bootstrap.BREW_INSTALLER, LEAVES_BREW.encode())

    assert bootstrap.homebrew().kind is Kind.APPLIED
    assert os.environ['PATH'].split(os.pathsep)[0] == str(prefix)
    assert bootstrap.homebrew().kind is Kind.UNCHANGED
    assert (home / 'installs').read_text() == '1\n'


@pytest.mark.parametrize(
    ('script', 'kind', 'said'),
    [
        (None, Kind.DOWNLOAD_FAILED, f'{bootstrap.BREW_INSTALLER}: ConnectError: no route to host'),
        ('exit 3', Kind.COMMAND_FAILED, 'exited 3'),
        ('exit 0', Kind.VERIFY_FAILED, 'left no brew in'),
    ],
    ids=['unreachable', 'script-failed', 'left-no-brew'],
)
def test_a_homebrew_that_did_not_arrive_says_why(prefix: Path, upstreams: FakeUpstreams, script: str | None, kind: Kind, said: str) -> None:
    """The first thing that runs on a fresh Mac, so the failure with the least context around
    it. Exit 0 is what the script reports, and a `brew` on disk is what the next step needs."""
    if script is None:
        upstreams.down.add('raw.githubusercontent.com')
    else:
        upstreams.serve(bootstrap.BREW_INSTALLER, script.encode())

    result = bootstrap.homebrew()

    assert (result.ok, result.kind) == (False, kind)
    assert said in result.detail


def test_every_declared_tap_is_registered_and_trusted_until_one_is_refused(home: Path, fake_bin: Path, argv: Path) -> None:
    """A formula in an unregistered tap is unresolvable, and one unresolvable formula aborts a
    batched `brew install` naming the wrong formula, so a refused tap stops the batch."""
    install_spy(fake_bin, argv, name='brew', does="if argv[-1] == 'refused/tap': sys.exit(1)")

    assert bootstrap.taps(('nikitabobko/tap',)).ok
    refused = bootstrap.taps(('refused/tap', 'never/reached'))

    assert (refused.ok, refused.kind) == (False, Kind.COMMAND_FAILED)
    assert 'refused/tap' in refused.detail
    assert recorded(argv) == [['tap', 'nikitabobko/tap'], ['trust', '--tap', 'nikitabobko/tap'], ['tap', 'refused/tap']]


# ─────────────────────────────────────────────────────────────────────────────
# The AUR
# ─────────────────────────────────────────────────────────────────────────────


@pytest.fixture
def aur(home: Path, fake_bin: Path, argv: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A machine that can build yay: git makes the checkout, and makepkg leaves a yay behind."""
    install_spy(fake_bin, argv, name='git', does='os.mkdir(argv[-1])')
    leaves_yay = f"""
        import pathlib
        pathlib.Path({str(argv.with_name('build'))!r}).write_text(os.environ['GNUPGHOME'] + ' ' + os.getcwd())
        yay = pathlib.Path({str(fake_bin / 'yay')!r})
        yay.touch(0o755)
    """
    install_spy(fake_bin, argv, name='makepkg', does=leaves_yay)
    return fake_bin


@pytest.mark.parametrize('data_home', ['data', None])
def test_yay_is_built_once_beside_the_keyring_makepkg_verifies_with(
    home: Path, aur: Path, argv: Path, monkeypatch: pytest.MonkeyPatch, data_home: str | None
) -> None:
    """There is no other way to get an AUR helper, since it is itself an AUR package. A
    missing GNUPGHOME fails the signature check, and it is under XDG because `.zshrc` puts it there."""
    if data_home:
        monkeypatch.setenv('XDG_DATA_HOME', str(home / data_home))
    else:
        monkeypatch.delenv('XDG_DATA_HOME')

    assert bootstrap.aur().kind is Kind.APPLIED
    assert bootstrap.aur().kind is Kind.UNCHANGED

    clone, build = recorded(argv)
    *flags, checkout = clone
    assert flags == ['clone', '--depth', '1', bootstrap.YAY_REPO]
    assert build == ['-si', '--noconfirm']
    keyring = home / (data_home or '.local/share') / 'gnupg'
    assert argv.with_name('build').read_text() == f'{keyring} {checkout}'
    assert keyring.stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize(
    ('missing', 'kind', 'said', 'reached'),
    [
        ('keyring', Kind.WRITE_FAILED, 'could not prepare', 0),
        ('makepkg', Kind.PREREQUISITE_MISSING, 'base-devel', 0),
        ('clone', Kind.DOWNLOAD_FAILED, 'could not clone', 1),
        ('build', Kind.COMMAND_FAILED, 'exited 1 building yay', 2),
    ],
)
def test_a_machine_that_cannot_build_yay_says_what_stopped_it(
    home: Path, aur: Path, argv: Path, missing: str, kind: Kind, said: str, reached: int
) -> None:
    if missing == 'keyring':
        (home / '.local' / 'share').write_text('a file where the directory goes')
    elif missing == 'makepkg':
        (aur / 'makepkg').unlink()
    elif missing == 'clone':
        install_spy(aur, argv, name='git', code=1)
    else:
        install_spy(aur, argv, name='makepkg', code=1)

    result = bootstrap.aur()

    assert (result.ok, result.kind) == (False, kind)
    assert said in result.detail
    assert len(recorded(argv)) == reached


# ─────────────────────────────────────────────────────────────────────────────
# Flathub
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ('present', 'bus', 'pacman', 'remote', 'kind'),
    [
        pytest.param(True, True, 0, 0, Kind.APPLIED, id='flatpak-present'),
        pytest.param(False, True, 0, 0, Kind.APPLIED, id='flatpak-absent'),
        pytest.param(False, True, 1, 0, Kind.PREREQUISITE_MISSING, id='not-installable'),
        pytest.param(True, False, 0, 0, Kind.UNSUPPORTED_HERE, id='no-bus'),
        pytest.param(True, True, 0, 1, Kind.COMMAND_FAILED, id='remote-refused'),
    ],
)
def test_flathub_is_added_before_any_app_names_it(
    home: Path,
    fake_bin: Path,
    granted: Privilege,
    argv: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    present: bool,
    bus: bool,
    pacman: int,
    remote: int,
    kind: Kind,
) -> None:
    """flatpak is the manager, so the machine's own manager installs it, and only where an app
    is planned. It talks to D-Bus, and a container has no bus, which is not a failed install."""
    socket = tmp_path / 'system_bus_socket'
    monkeypatch.setattr(bootstrap, 'SYSTEM_BUS', socket)
    if bus:
        socket.touch()
    flatpak = install_spy(fake_bin, argv, name='flatpak', code=remote)
    if not present:
        flatpak = flatpak.rename(tmp_path / 'packaged')
    installs = tmp_path / 'installs'
    does = f'{pacman} or os.rename({str(flatpak)!r}, {str(fake_bin / "flatpak")!r})'
    install_spy(fake_bin, installs, name='pacman', code=pacman, does=does)

    result = bootstrap.flathub('pacman', granted)

    assert (result.ok, result.kind) == (kind is Kind.APPLIED, kind), result.detail
    assert [asked[-1] for asked in recorded(installs)] == ([] if present else ['flatpak'])
    reached = kind in (Kind.APPLIED, Kind.COMMAND_FAILED)
    assert recorded(argv) == ([['remote-add', '--if-not-exists', 'flathub', bootstrap.FLATHUB]] if reached else [])
