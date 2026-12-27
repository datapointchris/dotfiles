"""The rows with no shared mechanism behind them.

Nothing here needs a Mac or a WSL host. `$HOME` is a real seam and every external
command — `chflags`, `xcodebuild`, `xcode-select`, `cmd.exe`, `fc-cache` — is
found on `PATH`, so shadowing them by name is how each branch is reached. That is
also the honest shape: what these steps get wrong on a real machine is the exact
command and the exact file they write, and both are what is asserted.
"""

from __future__ import annotations

import json
import os
import plistlib
import shutil
import stat
import subprocess
from itertools import chain
from pathlib import Path

import pytest

from dotfiles import catalog
from dotfiles import paths
from dotfiles.privilege import Privilege
from dotfiles.providers import Kind
from dotfiles.providers import steps
from dotfiles.resources import Repair
from dotfiles.resources import Verdict
from dotfiles.session import Session

ANY_RUN = Session()
"""None of the rows tested here reads the run."""


def executable(directory: Path, name: str, script: str = '#!/bin/sh\nexit 0\n') -> Path:
    """See `executable` in tests/conftest.py for why this is copied rather than imported."""
    target = directory / name
    target.write_text(script)
    target.chmod(target.stat().st_mode | stat.S_IEXEC)
    return target


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv('HOME', str(tmp_path))
    return tmp_path


# ─────────────────────────────────────────────────────────────────────────────
# ~/Library and the screenshot directory
# ─────────────────────────────────────────────────────────────────────────────


def test_a_visible_library_folder_reports_nothing(home: Path) -> None:
    """Neither the UF_HIDDEN flag nor the FinderInfo xattr, which is the state
    `chflags nohidden` plus `xattr -d` leaves behind."""
    (home / 'Library').mkdir()

    assert steps.observe('library-visible', ANY_RUN).verdict is Verdict.MATCHED


def test_a_library_hidden_only_by_the_finder_attribute_is_drift(home: Path, fake_bin: Path) -> None:
    """The read goes through `xattr`, not `os.listxattr`, which CPython provides
    on Linux alone. On the one platform this row exists for, that raised
    `AttributeError` straight past the `OSError` guard, so every macOS run
    answered `system could not be examined` instead of examining it — and the
    suite could not see it, because on Linux the call succeeds and returns
    nothing.
    """
    (home / 'Library').mkdir()
    executable(fake_bin, 'xattr', f'#!/bin/sh\nprintf "{steps.FINDER_INFO}\\n"\n')

    state = steps.observe('library-visible', ANY_RUN)

    assert state.verdict is Verdict.STALE
    assert steps.FINDER_INFO in state.detail


def test_no_library_folder_is_unknown_rather_than_drifted(home: Path) -> None:
    state = steps.observe('library-visible', ANY_RUN)

    assert state.verdict is Verdict.UNKNOWN
    assert state.repair is Repair.NONE


def test_the_screenshot_directory_is_its_own_row(home: Path) -> None:
    """Not a side effect of the location key: a location pointing at a directory
    that does not exist is a screenshot that silently fails to save, and the two
    drift apart independently."""
    assert steps.observe('screenshot-directory', ANY_RUN).verdict is Verdict.MISSING
    assert steps.apply('screenshot-directory', Privilege(), ANY_RUN).ok
    assert steps.observe('screenshot-directory', ANY_RUN).verdict is Verdict.MATCHED


# ─────────────────────────────────────────────────────────────────────────────
# Xcode: its license, the active developer directory, and the iOS platform
# ─────────────────────────────────────────────────────────────────────────────

SDK_VERSION = '27.2'


@pytest.fixture
def xcode(fake_bin: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The active Xcode, offering license EA2701, which this Mac has accepted.

    Its `xcodebuild` logs each call to `calls` beside it, and writes the record on `-license accept`.
    """
    developer = tmp_path / 'Xcode.app' / 'Contents' / 'Developer'
    (developer.parent / 'Resources').mkdir(parents=True)
    (developer.parent / 'Resources' / 'LicenseInfo.plist').write_bytes(plistlib.dumps({'licenseID': 'EA2701', 'licenseType': 'GM'}))
    record = tmp_path / 'com.apple.dt.Xcode.plist'
    accepted = tmp_path / 'accepted.plist'
    accepted.write_bytes(plistlib.dumps({'IDELastGMLicenseAgreedTo': 'EA2701'}))
    shutil.copy(accepted, record)
    monkeypatch.setattr(steps, 'XCODE_DEVELOPER', developer)
    monkeypatch.setattr(steps, 'XCODE_LICENSE_RECORD', record)
    executable(fake_bin, 'xcode-select', f'#!/bin/sh\nprintf "%s\\n" "{developer}"\n')
    executable(
        fake_bin,
        'xcodebuild',
        f'#!/bin/sh\n[ "$1" = "-version" ] && exit 0\nprintf "%s\\n" "$*" >> {tmp_path / "calls"}\n'
        f'[ "$*" = "-license accept" ] && cp {accepted} {record}\nexit 0\n',
    )
    return developer


def simulators(fake_bin: Path, *runtimes: dict[str, object], status: int = 0) -> None:
    """An `xcrun` whose iOS Simulator SDK is `SDK_VERSION`, listing `runtimes` and exiting `status`."""
    listing = json.dumps({'runtimes': list(runtimes)})
    executable(
        fake_bin, 'xcrun', f'#!/bin/sh\n[ "$1" = "--sdk" ] && echo {SDK_VERSION} && exit 0\nprintf \'%s\' \'{listing}\'\nexit {status}\n'
    )


def ios_runtime(version: str, *, available: bool = True, platform: str = 'iOS') -> dict[str, object]:
    return {
        'identifier': f'com.apple.CoreSimulator.SimRuntime.{platform}-{version.replace(".", "-")}',
        'version': version,
        'isAvailable': available,
    }


def test_no_xcodebuild_means_there_is_no_license_to_accept(fake_bin: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The cheap question first. A machine with no command line tools must not
    report an unanswerable row for something it does not have."""
    monkeypatch.setenv('PATH', str(fake_bin))

    assert steps.observe('xcode-license', ANY_RUN).verdict is Verdict.MATCHED


def test_command_line_tools_alone_need_no_license(fake_bin: Path) -> None:
    """The second cheap question, and the one that settles it on every Mac in
    this fleet: `xcode-select -p` pointing at the CLT is not a full Xcode."""
    executable(fake_bin, 'xcodebuild')
    executable(fake_bin, 'xcode-select', f'#!/bin/sh\nprintf "%s\\n" "{steps.COMMAND_LINE_TOOLS}"\n')

    assert steps.observe('xcode-license', ANY_RUN).verdict is Verdict.MATCHED


@pytest.mark.parametrize('row', ['xcode-license', 'xcode-developer-directory'])
def test_a_full_xcode_compares_the_license_it_offers_with_the_one_accepted(xcode: Path, row: str) -> None:
    """Read without root, so an apply accepts the license that an Xcode update brings.

    The developer directory reads it too. macOS selects a newly installed Xcode by
    itself, so the selection alone would match while its `git` still refuses to run.
    """
    for accepted, verdict in (('EA2601', Verdict.MISSING), ('EA2701', Verdict.MATCHED)):
        steps.XCODE_LICENSE_RECORD.write_bytes(plistlib.dumps({'IDELastGMLicenseAgreedTo': accepted}))
        assert steps.observe(row, ANY_RUN).verdict is verdict


def test_xcode_becomes_the_developer_directory_only_after_its_license_is_accepted(
    fake_bin: Path, tmp_path: Path, granted: Privilege, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Once Xcode is active, `git` and every other shim refuse to run until its license is accepted."""
    log = tmp_path / 'calls'
    developer = tmp_path / 'Xcode.app' / 'Contents' / 'Developer'
    (developer / 'usr' / 'bin').mkdir(parents=True)
    monkeypatch.setattr(steps, 'XCODE_DEVELOPER', developer)
    executable(developer / 'usr' / 'bin', 'xcodebuild', f'#!/bin/sh\nprintf "xcodebuild %s\\n" "$*" >> {log}\n')
    executable(fake_bin, 'xcode-select', f'#!/bin/sh\nprintf "xcode-select %s\\n" "$*" >> {log}\n')

    assert steps.apply('xcode-developer-directory', granted, ANY_RUN).ok
    assert log.read_text().splitlines() == [
        'xcodebuild -license accept',
        'xcodebuild -runFirstLaunch',
        f'xcode-select --switch {developer}',
    ]


def test_after_an_xcode_update_only_an_available_ios_runtime_at_its_sdk_version_counts(xcode: Path, fake_bin: Path) -> None:
    """A failed listing is unknown rather than missing, so a hung simulator service starts no download."""
    for runtimes, status, verdict in (
        ([ios_runtime('27.0')], 0, Verdict.MISSING),
        ([ios_runtime(SDK_VERSION, platform='watchOS')], 0, Verdict.MISSING),
        ([ios_runtime(SDK_VERSION, available=False)], 0, Verdict.MISSING),
        ([ios_runtime('27.0'), ios_runtime(SDK_VERSION)], 0, Verdict.MATCHED),
        ([], 1, Verdict.UNKNOWN),
    ):
        simulators(fake_bin, *runtimes, status=status)
        assert steps.observe('xcode-ios-platform', ANY_RUN).verdict is verdict


def test_the_ios_step_accepts_a_pending_license_before_it_decides_to_download(
    xcode: Path, fake_bin: Path, tmp_path: Path, granted: Privilege
) -> None:
    """Where the license was all that was owed, the runtime already matches, so nothing downloads."""
    steps.XCODE_LICENSE_RECORD.write_bytes(plistlib.dumps({'IDELastGMLicenseAgreedTo': 'EA2601'}))
    simulators(fake_bin, ios_runtime(SDK_VERSION))

    assert steps.apply('xcode-ios-platform', granted, ANY_RUN).ok
    assert (tmp_path / 'calls').read_text().splitlines() == ['-license accept', '-runFirstLaunch']

    simulators(fake_bin, ios_runtime('27.0'))
    assert steps.apply('xcode-ios-platform', granted, ANY_RUN).ok
    assert (tmp_path / 'calls').read_text().splitlines()[2:] == ['-downloadPlatform iOS']


def test_accepting_the_license_escalates_and_then_runs_first_launch(fake_bin: Path, tmp_path: Path, granted: Privilege) -> None:
    log = tmp_path / 'calls'
    executable(fake_bin, 'xcodebuild', f'#!/bin/sh\nprintf "%s\\n" "$*" >> {log}\nexit 0\n')

    assert steps.apply('xcode-license', granted, ANY_RUN).ok
    assert log.read_text().splitlines() == ['-license accept', '-runFirstLaunch']


def test_a_declined_password_leaves_the_license_alone(fake_bin: Path, tmp_path: Path) -> None:
    log = tmp_path / 'calls'
    executable(fake_bin, 'sudo', '#!/bin/sh\nexit 1\n')
    executable(fake_bin, 'xcodebuild', f'#!/bin/sh\nprintf "%s\\n" "$*" >> {log}\nexit 0\n')
    privilege = Privilege()

    result = steps.apply('xcode-license', privilege, ANY_RUN)

    assert not result.ok
    assert result.kind is Kind.PRIVILEGE_UNAVAILABLE
    assert not log.exists()


# ─────────────────────────────────────────────────────────────────────────────
# OrbStack's docker plugins
# ─────────────────────────────────────────────────────────────────────────────


@pytest.fixture
def orbstack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """OrbStack installed, and `$DOCKER_CONFIG` pointed somewhere writable.

    `DOCKER_CONFIG` is docker's own knob and the one the code reads, so this is a
    real seam rather than a patch.
    """
    plugins = tmp_path / 'xbin'
    plugins.mkdir()
    monkeypatch.setattr(steps, 'ORBSTACK_PLUGINS', plugins)
    monkeypatch.setenv('DOCKER_CONFIG', str(tmp_path / 'docker'))
    return plugins


def test_an_orbstack_that_has_not_been_installed_yet_is_still_planned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The app arrives at SYSTEM_APPS and this row is decided at SYSTEM_CONFIG of
    the same run, so reading `/Applications` answers about the machine before the
    run. Short-circuiting to MATCHED there is a fresh Mac reporting a converged
    docker config that points nowhere.
    """
    monkeypatch.setattr(steps, 'ORBSTACK_PLUGINS', tmp_path / 'absent')
    monkeypatch.setenv('DOCKER_CONFIG', str(tmp_path / 'docker'))

    assert steps.observe('orbstack-docker-plugins', ANY_RUN).verdict is Verdict.MISSING


def test_a_fresh_machine_has_no_docker_config_and_gets_one(orbstack: Path) -> None:
    assert steps.observe('orbstack-docker-plugins', ANY_RUN).verdict is Verdict.MISSING
    assert steps.apply('orbstack-docker-plugins', Privilege(), ANY_RUN).ok
    assert steps.observe('orbstack-docker-plugins', ANY_RUN).verdict is Verdict.MATCHED


def test_merging_keeps_whatever_else_docker_had(orbstack: Path, tmp_path: Path) -> None:
    """The file is docker's, not this repo's: it carries credential helpers and
    proxies, and rewriting it wholesale would discard them."""
    config = tmp_path / 'docker' / 'config.json'
    config.parent.mkdir()
    config.write_text(json.dumps({'credsStore': 'osxkeychain', 'cliPluginsExtraDirs': ['/opt/other']}))

    assert steps.apply('orbstack-docker-plugins', Privilege(), ANY_RUN).ok
    written = json.loads(config.read_text())
    assert written['credsStore'] == 'osxkeychain'
    assert written['cliPluginsExtraDirs'] == ['/opt/other', str(orbstack)]


def test_a_config_that_is_not_json_is_refused_rather_than_replaced(orbstack: Path, tmp_path: Path) -> None:
    """Merging means rewriting, and rewriting a file this repo cannot parse would
    throw away whatever it holds."""
    config = tmp_path / 'docker' / 'config.json'
    config.parent.mkdir()
    config.write_text('not json at all')

    state = steps.observe('orbstack-docker-plugins', ANY_RUN)

    assert state.verdict is Verdict.UNKNOWN
    assert state.repair is Repair.NONE

    refused = steps.apply('orbstack-docker-plugins', Privilege(), ANY_RUN)
    assert not refused.ok
    assert refused.kind is Kind.TARGET_UNUSABLE
    assert config.read_text() == 'not json at all'


# ─────────────────────────────────────────────────────────────────────────────
# Windows fonts
# ─────────────────────────────────────────────────────────────────────────────


def windows_cmd(script: str) -> None:
    """A `cmd.exe` at its path under the stand-in mount, and none on PATH, as `appendWindowsPath=false` leaves it."""
    executable(steps.WINDOWS_MOUNT / 'Windows' / 'System32', 'cmd.exe', script)


@pytest.fixture
def windows(tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    mount = tmp_path / 'mnt-c'
    fonts = mount / 'Users' / 'chris.birch' / 'AppData' / 'Local' / 'Microsoft' / 'Windows' / 'Fonts'
    fonts.mkdir(parents=True)
    (mount / 'Windows' / 'System32').mkdir(parents=True)
    monkeypatch.setattr(steps, 'WINDOWS_MOUNT', mount)
    windows_cmd('#!/bin/sh\nprintf "chris.birch\\r\\n"\n')
    return fonts


def test_no_windows_filesystem_is_nothing_to_do_rather_than_an_error(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A container or a plain Linux box at the wsl host coordinate. Erroring here
    put an [ERROR] in every Docker rehearsal, which is how a real error comes to
    be scrolled past."""
    monkeypatch.setattr(steps, 'WINDOWS_MOUNT', tmp_path / 'absent')

    assert steps.observe('windows-fonts', ANY_RUN).verdict is Verdict.MATCHED


def test_the_font_directory_is_written_and_then_matches(windows: Path, home: Path) -> None:
    assert steps.observe('windows-fonts', ANY_RUN).verdict is Verdict.MISSING
    assert steps.apply('windows-fonts', Privilege(), ANY_RUN).ok

    written = (home / steps.FONTCONFIG).read_text()
    assert f'<dir>{windows}</dir>' in written
    assert steps.observe('windows-fonts', ANY_RUN).verdict is Verdict.MATCHED


def test_a_converged_machine_never_asks_windows_for_the_account(windows: Path, home: Path, tmp_path: Path) -> None:
    """This observe runs on the ten-minute timer, and asking forks `cmd.exe`.

    A Linux process spawning `cmd.exe` to read `%USERNAME%` is user-discovery
    behavior, and at a fixed interval it stops being an event and becomes a
    pattern. The account cannot change without the directory it names changing
    too, so a file still pointing at a real directory is the whole answer.
    """
    assert steps.apply('windows-fonts', Privilege(), ANY_RUN).ok

    asked = tmp_path / 'cmd-was-called'
    windows_cmd(f'#!/bin/sh\ntouch {asked}\nprintf "chris.birch\\r\\n"\n')

    assert steps.observe('windows-fonts', ANY_RUN).verdict is Verdict.MATCHED
    assert not asked.exists(), 'a converged machine forked cmd.exe to re-learn an account that had not changed'


def test_a_fonts_conf_pointing_somewhere_else_is_stale(windows: Path, home: Path) -> None:
    """The Windows username can change — a re-imaged work laptop, a domain
    rename — and a config pointing at the old path silently finds no fonts."""
    target = home / steps.FONTCONFIG
    target.parent.mkdir(parents=True)
    target.write_text('<fontconfig><dir>/mnt/c/Users/someone-else/Fonts</dir></fontconfig>\n')

    assert steps.observe('windows-fonts', ANY_RUN).verdict is Verdict.STALE


def test_a_windows_that_will_not_name_its_user_is_unknown(windows: Path) -> None:
    """`cmd.exe` echoing the unexpanded variable back is what a broken interop
    looks like, and building `/mnt/c/Users/%USERNAME%/...` from it would write a
    config pointing at a path that cannot exist. Matched would claim fonts that
    nothing checked."""
    windows_cmd('#!/bin/sh\nprintf "%%USERNAME%%\\r\\n"\n')

    state = steps.observe('windows-fonts', ANY_RUN)

    assert state.verdict is Verdict.UNKNOWN
    assert state.repair is Repair.NONE


# ─────────────────────────────────────────────────────────────────────────────
# Windows Terminal's resize keys
# ─────────────────────────────────────────────────────────────────────────────


def test_unbinding_the_resize_keys_keeps_what_theme_font_and_the_terminal_wrote(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mount = tmp_path / 'mnt-c'
    monkeypatch.setattr(steps, 'WINDOWS_MOUNT', mount)
    settings = mount / 'Users' / 'chris.birch' / steps.WINDOWS_TERMINAL_SETTINGS[0]
    settings.parent.mkdir(parents=True)
    original = {
        '$schema': 'https://aka.ms/terminal-profiles-schema',
        'actions': [{'command': {'action': 'copy', 'singleLine': False}, 'id': 'User.copy.644BA8F2'}],
        'keybindings': [{'id': 'User.copy.644BA8F2', 'keys': 'ctrl+c'}, {'id': 'Terminal.ScrollUp', 'keys': 'ctrl+shift+up'}],
        'profiles': {'defaults': {'font': {'face': 'JetBrainsMono Nerd Font', 'size': 11}, 'opacity': 90}, 'list': []},
        'schemes': [{'name': 'Rosé Pine'}],
    }
    settings.write_text(json.dumps(original, indent=4), encoding='utf-8-sig')

    assert steps.observe('windows-terminal-resize-keys', ANY_RUN).verdict is Verdict.MISSING
    assert steps.apply('windows-terminal-resize-keys', Privilege(), ANY_RUN).ok

    written = json.loads(settings.read_text())
    assert written['keybindings'] == [
        {'id': 'User.copy.644BA8F2', 'keys': 'ctrl+c'},
        {'id': None, 'keys': 'ctrl+shift+up'},
        {'id': None, 'keys': 'ctrl+shift+down'},
    ]
    assert {key: value for key, value in written.items() if key != 'keybindings'} == {
        key: value for key, value in original.items() if key != 'keybindings'
    }
    assert steps.observe('windows-terminal-resize-keys', ANY_RUN).verdict is Verdict.MATCHED


# ─────────────────────────────────────────────────────────────────────────────
# MacPorts select groups
# ─────────────────────────────────────────────────────────────────────────────

FAKE_PORT = """#!/bin/sh
case "$*" in
  "-q select --summary") printf '%s\\n' 'kubectl  none    kubectl1.38 none' 'postgresql none postgresql18 none' \\
    'python3  none    python313 none' 'ruby     ruby40  ruby40 none' ;;
  "-q echo requested") printf 'kubectl-1.38\\npostgresql18\\nruby40\\n' ;;
  provides*) shift; for f in "$@"; do case "$f" in
    *kubectl1.38) echo "$f is provided by: kubectl-1.38" ;;
    *postgresql18) echo "$f is provided by: postgresql_select-18" ;;
    *python313) echo "$f is provided by: python313" ;;
  esac; done ;;
esac
"""


def test_only_a_requested_ports_option_is_pending_where_its_group_has_none(fake_bin: Path) -> None:
    """kubectl-1.38 was asked for and its group has nothing chosen, so plain kubectl
    is off PATH. postgresql18 was asked for, though postgresql_select-18 owns its
    option's file. python313 arrived as a dependency, and choosing it would replace the
    python3 every other tool resolves. ruby's group already has its option."""
    executable(fake_bin, 'port', FAKE_PORT)

    state = steps.observe('port-selections', ANY_RUN)

    assert state.verdict is Verdict.MISSING
    assert state.detail == 'kubectl has kubectl1.38 installed and none selected, postgresql has postgresql18 installed and none selected'


# ─────────────────────────────────────────────────────────────────────────────
# libpq, linked so that psql exists
# ─────────────────────────────────────────────────────────────────────────────


def brew(fake_bin: Path, *, has_libpq: bool = True) -> None:
    """A `brew` that answers `list libpq` however this test says the machine is."""
    executable(fake_bin, 'brew', f'#!/bin/sh\nexit {0 if has_libpq else 1}\n')


def test_no_libpq_is_nothing_to_link_rather_than_drift(fake_bin: Path) -> None:
    """The same shape as OrbStack's row: this is about linking a formula, and a
    formula that is not installed is not a machine with something wrong with it."""
    brew(fake_bin, has_libpq=False)

    assert steps.observe('psql-linked', ANY_RUN).verdict is Verdict.MATCHED


def test_an_installed_but_unlinked_libpq_is_the_drift_this_row_exists_for(fake_bin: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keg-only means brew installed the files and deliberately linked nothing, so
    the Mac has libpq and no psql — which is the state nothing reported before."""
    brew(fake_bin, has_libpq=True)
    monkeypatch.setattr(steps.shutil, 'which', lambda name: None if name == 'psql' else f'/usr/bin/{name}')

    state = steps.observe('psql-linked', ANY_RUN)

    assert state.verdict is Verdict.MISSING
    assert 'keg-only' in state.detail


def test_a_resolvable_psql_is_converged(fake_bin: Path) -> None:
    brew(fake_bin, has_libpq=True)
    executable(fake_bin, 'psql')

    assert steps.observe('psql-linked', ANY_RUN).verdict is Verdict.MATCHED


def test_no_brew_yet_is_repairable_and_the_repair_is_what_refuses(fake_bin: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """brew arrives at SYSTEM in the run this row is decided at SYSTEM_CONFIG of.

    It answered UNKNOWN and `Repair.NONE`, which is a fact about the machine
    before the run stated as a fact about the machine — so a fresh Mac planned
    nothing and finished with psql on no PATH. Repairable at plan time, refused
    at execute time if brew still is not there: the same split
    `pluginsync.blocked` makes for TPM.
    """
    monkeypatch.setattr(steps.shutil, 'which', lambda name: None)

    state = steps.observe('psql-linked', ANY_RUN)
    assert state.verdict is Verdict.MISSING
    assert state.repair is Repair.AUTOMATIC

    refused = steps.apply('psql-linked', Privilege(offer=False), ANY_RUN)
    assert not refused.ok
    assert refused.refused, 'a stage that has not run is not this run failing'
    assert refused.kind is Kind.PREREQUISITE_MISSING


def test_linking_forces_because_keg_only_is_what_declines_without_it(fake_bin: Path, tmp_path: Path) -> None:
    """A bare `brew link libpq` refuses a keg-only formula and exits 0, which would
    report a successful repair that changed nothing."""
    log = tmp_path / 'brew.log'
    executable(fake_bin, 'brew', f'#!/bin/sh\necho "$@" >> {log}\nexit 0\n')

    assert steps.apply('psql-linked', Privilege(offer=False), ANY_RUN).ok
    assert log.read_text().splitlines()[-1] == 'link --force libpq'


# ─────────────────────────────────────────────────────────────────────────────
# The unattended /etc/hosts write
# ─────────────────────────────────────────────────────────────────────────────

NOT_ROOT = pytest.mark.skipif(os.geteuid() == 0, reason='root writes /etc/hosts without sudo, so the grant is never read')


@NOT_ROOT
def test_a_listed_nopasswd_rule_for_tee_on_etc_hosts_is_the_grant(fake_bin: Path) -> None:
    listing = 'User chris may run the following commands on box:\n    (ALL : ALL) ALL\n    (root) NOPASSWD: /usr/bin/tee /etc/hosts\n'
    executable(fake_bin, 'sudo', f'#!/bin/sh\n[ "$*" = "-n -l" ] || exit 1\nprintf "%s" "{listing}"\n')

    assert steps.observe('etc-hosts-sudo-grant', ANY_RUN).verdict is Verdict.MATCHED


@NOT_ROOT
def test_a_sudo_that_asks_for_a_password_is_a_missing_grant(fake_bin: Path) -> None:
    executable(fake_bin, 'sudo', '#!/bin/sh\necho "sudo: a password is required" >&2\nexit 1\n')

    state = steps.observe('etc-hosts-sudo-grant', ANY_RUN)

    assert state.verdict is Verdict.MISSING
    assert state.repair is Repair.AUTOMATIC


def test_the_grant_is_parsed_by_visudo_before_it_is_installed(fake_bin: Path, tmp_path: Path, granted: Privilege) -> None:
    """One unparseable drop-in stops sudo running at all. The staged file is read
    by each fake as it is handed over, because it is deleted once the write ends."""
    log = tmp_path / 'calls'
    for name in ('visudo', 'install'):
        executable(fake_bin, name, f'#!/bin/sh\necho "{name} $*" >> {log}\ncat "$3" >> {log}\n')

    assert steps.apply('etc-hosts-sudo-grant', granted, ANY_RUN).ok
    calls = log.read_text().splitlines()
    rule = f'{steps.current_user()} ALL=(root) NOPASSWD: /usr/bin/tee /etc/hosts'
    assert calls[0].startswith('visudo -c -f ')
    assert calls[1] == rule
    assert calls[2].startswith('install -m 0440 ') and calls[2].endswith(' /etc/sudoers.d/etc-hosts')
    assert calls[3] == rule


def test_a_rule_visudo_refuses_is_never_installed(fake_bin: Path, tmp_path: Path, granted: Privilege) -> None:
    log = tmp_path / 'calls'
    executable(fake_bin, 'visudo', '#!/bin/sh\necho "syntax error" >&2\nexit 1\n')
    executable(fake_bin, 'install', f'#!/bin/sh\necho "install $*" >> {log}\n')

    result = steps.apply('etc-hosts-sudo-grant', granted, ANY_RUN)

    assert not result.ok
    assert 'visudo refused' in result.detail
    assert not log.exists()


# ─────────────────────────────────────────────────────────────────────────────
# The hooks git copies into every clone
# ─────────────────────────────────────────────────────────────────────────────

GIT = shutil.which('git') or 'git'


def git(cwd: Path, *argv: str, path: str | None = None) -> subprocess.CompletedProcess[str]:
    """git with no system or global config, and the template directory the step writes."""
    env = {**os.environ, 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull}
    if path is not None:
        env['PATH'] = path
    identity = ('-c', 'user.name=test', '-c', 'user.email=test@example.com')
    template = ('-c', f'init.templateDir={Path.home() / steps.GIT_TEMPLATE_DIR}')
    return subprocess.run([GIT, *identity, *template, '-C', str(cwd), *argv], capture_output=True, text=True, env=env, check=False)


@pytest.fixture
def templated_repo(home: Path, tmp_path: Path) -> Path:
    assert steps.apply('git-template-hooks', Privilege(), ANY_RUN).ok
    assert git(tmp_path, 'init', '-q', 'repo').returncode == 0
    return tmp_path / 'repo'


def test_a_hook_linked_to_its_source_is_drift_and_is_replaced_by_a_file(home: Path) -> None:
    """git copies a symlinked template into the clone as a symlink, and
    `pre-commit install` there would write through it into this repo."""
    pre_commit, _ = steps.template_hooks()
    pre_commit.parent.mkdir(parents=True)
    pre_commit.symlink_to(steps.template_hook_source())
    assert steps.observe('git-template-hooks', ANY_RUN).verdict is Verdict.STALE

    assert steps.apply('git-template-hooks', Privilege(), ANY_RUN).ok

    assert steps.observe('git-template-hooks', ANY_RUN).verdict is Verdict.MATCHED
    assert not pre_commit.is_symlink()


def test_a_new_repo_runs_pre_commit_only_where_it_has_a_trusted_config(templated_repo: Path, fake_bin: Path, tmp_path: Path) -> None:
    """A pre-commit that fails the commit-msg stage, so a commit that succeeds is
    one the hooks let through. No config never reaches pre-commit, and neither
    does a config in an untrusted repo. A trusted config reaches it at both
    stages. A config on a machine without pre-commit commits rather than
    blocking."""
    log = tmp_path / 'pre-commit.log'
    executable(fake_bin, 'pre-commit', f'#!/bin/sh\necho "$1 $3" >> {log}\n[ "$3" != --hook-type=commit-msg ]\n')
    for stage in steps.TEMPLATE_HOOK_STAGES:
        copied = templated_repo / '.git' / 'hooks' / stage
        assert stat.S_ISREG(copied.lstat().st_mode) and os.access(copied, os.X_OK)

    assert git(templated_repo, 'commit', '--allow-empty', '-m', 'no config').returncode == 0
    assert not log.exists()

    (templated_repo / '.pre-commit-config.yaml').write_text('repos: []\n')
    assert git(templated_repo, 'commit', '--allow-empty', '-m', 'untrusted').returncode == 0
    assert not log.exists()

    assert git(templated_repo, 'config', 'dotfiles.runRepoHooks', 'true').returncode == 0
    assert git(templated_repo, 'commit', '--allow-empty', '-m', 'config').returncode != 0
    assert log.read_text().splitlines() == ['hook-impl --hook-type=pre-commit', 'hook-impl --hook-type=commit-msg']

    nothing_on_path = tmp_path / 'empty'
    nothing_on_path.mkdir()
    assert git(templated_repo, 'commit', '--allow-empty', '-m', 'no pre-commit', path=str(nothing_on_path)).returncode == 0


def test_replacing_the_template_rewrites_its_copies_in_clones_and_leaves_edits(home: Path, tmp_path: Path) -> None:
    """git copies the template at clone time, so a clone made before a change
    keeps the old hook until the step rewrites it."""
    old = b'#!/bin/sh\n# an earlier template\n'
    for hook in steps.template_hooks():
        steps.write_executable(hook, old)
    for name in ('copied', 'edited'):
        assert git(home, 'init', '-q', name).returncode == 0
    edited = home / 'edited' / '.git' / 'hooks' / 'pre-commit'
    edited.write_bytes(old + b'echo mine\n')

    assert steps.apply('git-template-hooks', Privilege(), ANY_RUN).ok

    source = steps.template_hook_source().read_bytes()
    for stage in steps.TEMPLATE_HOOK_STAGES:
        assert (home / 'copied' / '.git' / 'hooks' / stage).read_bytes() == source
    assert edited.read_bytes() == old + b'echo mine\n'


@pytest.mark.skipif(shutil.which('pre-commit') is None, reason='needs pre-commit, whose install is what reads the marker')
def test_pre_commit_install_takes_the_template_hook_as_its_own(templated_repo: Path) -> None:
    """A hook pre-commit does not recognize is moved to <stage>.legacy and run as
    well as pre-commit's own, so every check would run twice."""
    stages = list(chain.from_iterable(('-t', stage) for stage in steps.TEMPLATE_HOOK_STAGES))
    env = {**os.environ, 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull}
    subprocess.run(['pre-commit', 'install', *stages], cwd=templated_repo, env=env, check=True, capture_output=True)

    assert not list((templated_repo / '.git' / 'hooks').glob('*.legacy'))


# ─────────────────────────────────────────────────────────────────────────────
# The declaration against the code
# ─────────────────────────────────────────────────────────────────────────────


def declared() -> tuple[catalog.Entry, ...]:
    return catalog.load(paths.packages_file()).section('steps')


def test_every_declared_step_has_a_pair_of_functions() -> None:
    """One direction of the `custom_installers` rule, and the one that matters: a
    row nothing implements reads as converged."""
    names = {entry.name for entry in declared()}

    assert names <= set(steps.STEPS), f'steps rows with no function: {sorted(names - set(steps.STEPS))}'


DECLARED_BY_AN_OVERLAY = {'etc-hosts-sudo-grant', 'theme-history-synced', 'font-history-synced', 'vivaldi-extensions-profile'}
"""Steps whose function base ships and whose row only an overlay declares, because only its boxes want it."""


def test_every_function_is_a_declared_step() -> None:
    """The other direction. A function nothing declares is dead code that reads
    as maintained."""
    names = {entry.name for entry in declared()} | DECLARED_BY_AN_OVERLAY

    assert set(steps.STEPS) <= names, f'functions nothing declares: {sorted(set(steps.STEPS) - names)}'


def test_a_step_with_no_function_says_so_rather_than_passing() -> None:
    state = steps.observe('invented', ANY_RUN)

    assert state.verdict is Verdict.UNKNOWN
    assert state.repair is Repair.NONE


def test_the_windows_font_path_is_asked_of_windows_not_read_from_the_environment() -> None:
    """`WINDOWS_USER` is declared in flags.yml but lives below the OVERRIDES
    marker in ~/.env and is set by hand, so it is absent during the very first
    install — the run that needs this most."""
    source = (paths.repo_root() / 'src' / 'dotfiles' / 'providers' / 'steps.py').read_text()

    assert "os.environ.get('WINDOWS_USER')" not in source
    assert 'cmd.exe' in source


def test_the_step_module_never_imports_the_environment_for_a_home(home: Path) -> None:
    """Every path here goes through `Path.home()`, which honors `$HOME` — which
    is why these tests can run without a Mac and why a systemd timer running
    `check` reads the same files an interactive shell would."""
    assert steps.screenshot_directory() == home / 'Desktop' / 'screenshots'
    assert os.environ['HOME'] == str(home)
