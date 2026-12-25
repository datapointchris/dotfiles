"""Getting a package manager onto the machine before anything asks it for a package.

Every command is an executable the test put on PATH. What each bootstrap decides about *root*
is where all three differ: Homebrew's installer needs a person at its password prompt, so it is
named rather than run, `makepkg` refuses to run as root and calls sudo itself, and flatpak comes
from a manager that is handed a way to escalate.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from spies import install_spy
from spies import recorded

from dotfiles.privilege import Privilege
from dotfiles.providers import Kind
from dotfiles.providers import bootstrap


@pytest.fixture
def argv(tmp_path: Path) -> Path:
    return tmp_path / 'argv'


# ─────────────────────────────────────────────────────────────────────────────
# Homebrew
# ─────────────────────────────────────────────────────────────────────────────


def test_a_missing_homebrew_names_its_installer_and_a_placed_one_joins_path(
    home: Path, fake_bin: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`brew install` is asked for one line later in this same process, and `/opt/homebrew/bin`
    is on no default PATH. Until a person runs the installer, the refusal is the next step."""
    prefix = home / 'opt' / 'homebrew' / 'bin'
    prefix.mkdir(parents=True)
    monkeypatch.setattr(bootstrap, 'BREW_PREFIXES', (home / 'nowhere', prefix))

    refused = bootstrap.homebrew()
    assert (refused.ok, refused.kind) == (False, Kind.PREREQUISITE_MISSING)
    assert bootstrap.BREW_INSTALL_COMMAND in refused.detail

    (prefix / 'brew').write_text('#!/bin/sh\n')
    (prefix / 'brew').chmod(0o755)
    assert bootstrap.homebrew().kind is Kind.UNCHANGED
    assert os.environ['PATH'].split(os.pathsep)[0] == str(prefix)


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
    # getcwd resolves macOS's /var symlink to /private/var, and the clone's argument keeps it
    assert argv.with_name('build').read_text() == f'{keyring} {Path(checkout).resolve()}'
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
