"""Machine state with no shared mechanism behind it: one pair of functions per row.

`~/Library` being visible is a file flag plus an extended attribute. The
screenshot directory existing is a directory existing. The Xcode license is
read from two plists, because `xcodebuild` reads it only as root. OrbStack's plugin
directory is a JSON merge into a user config. libpq is a formula Homebrew
installs and deliberately does not link. The Windows font path is discovered by
asking Windows across a filesystem boundary only a WSL machine can see. Windows Terminal's settings are a JSON
merge across that same boundary, into a file `theme`, `font` and the terminal
itself also rewrite. The hooks git copies into each clone are written as real
executable files, because git copies a symlinked template as a symlink. The
/etc/hosts grant is a sudoers rule only root can read, so it is observed through
what sudo will list instead. The scheduled check is a systemd user timer or a
LaunchAgent, and lives in `providers/schedule.py` because it is the only one
long enough to crowd the others out.

This is the shape `custom_installers` settled on and for the same reason: the
declaration names *which*, this module says *how*, and a test asserts the two
sets match in both directions. A `check:`/`apply:` argv pair in the YAML would be
a command language invented for a handful of rows, and most of them would not fit
it.

Every function here observes without escalating. Where the direct read needs
root, as `xcodebuild -license status` does, a row reads a record that needs no
root, or reports `UNKNOWN` with the reason. It never reaches for a password
from the half of the run that must never prompt.
"""

from __future__ import annotations

import contextlib
import json
import os
import plistlib
import re
import shutil
import stat
import tempfile
import time
import uuid
from collections.abc import Callable
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING

from dotfiles import coordinates as axes
from dotfiles import paths
from dotfiles.catalog import Catalog
from dotfiles.catalog import CatalogError
from dotfiles.catalog import ManagedFile
from dotfiles.privilege import Escalates
from dotfiles.privilege import PrivilegeUnavailable
from dotfiles.privilege import passwordless
from dotfiles.privilege import refusal
from dotfiles.processes import Completed
from dotfiles.processes import Output
from dotfiles.processes import run
from dotfiles.providers import Kind
from dotfiles.providers import Result
from dotfiles.providers import schedule
from dotfiles.providers import toolchain
from dotfiles.providers.sysconfig import State
from dotfiles.providers.sysconfig import current_user
from dotfiles.resources import Repair
from dotfiles.resources import Verdict

if TYPE_CHECKING:
    from dotfiles.context import MachineContext

FINDER_INFO = 'com.apple.FinderInfo'
ORBSTACK_PLUGINS = Path('/Applications/OrbStack.app/Contents/MacOS/xbin')
COMMAND_LINE_TOOLS = '/Library/Developer/CommandLineTools'
XCODE_DEVELOPER = Path('/Applications/Xcode.app/Contents/Developer')
XCODE_LICENSE_RECORD = Path('/Library/Preferences/com.apple.dt.Xcode.plist')
IOS_RUNTIME = 'com.apple.CoreSimulator.SimRuntime.iOS-'
XCRUN_SECONDS = 60
"""How long an `xcrun` probe may take, so a hung CoreSimulator service cannot hang a scheduled check."""


# ─────────────────────────────────────────────────────────────────────────────
# ~/Library visible
# ─────────────────────────────────────────────────────────────────────────────


def library_visible() -> State:
    """`~/Library` is hidden by two mechanisms and needs both undone.

    `UF_HIDDEN` is what `chflags nohidden` clears; the `FinderInfo` extended
    attribute carries a second hidden bit Finder honors on its own. Clearing one
    leaves the folder hidden, which is why the script ran two commands.
    """
    library = Path.home() / 'Library'
    if not library.is_dir():
        return State(Verdict.UNKNOWN, 'no ~/Library on this machine', repair=Repair.NONE)

    by = [reason for reason, held in (('the UF_HIDDEN flag', hidden_flag(library)), (FINDER_INFO, finder_info(library))) if held]
    if not by:
        return State(Verdict.MATCHED)
    return State(Verdict.STALE, f'~/Library is hidden by {" and ".join(by)}')


def hidden_flag(path: Path) -> bool:
    """`st_flags` is a BSD field, so it is absent on Linux and on any filesystem
    that does not carry one — where nothing hid the folder either."""
    return bool(getattr(path.stat(), 'st_flags', 0) & stat.UF_HIDDEN)


def finder_info(path: Path) -> bool:
    """Read through `xattr`, not `os.listxattr`, which is Linux-only.

    On macOS, the one platform this row exists for, `os.listxattr` raises
    `AttributeError`, which an `OSError` guard does not catch, and the whole
    system resource reads unexaminable. `show_library` writes through `xattr`
    as well, so the read and the write share one mechanism.
    """
    listed = run(['xattr', str(path)], output=Output.QUIET)
    return listed.ok and FINDER_INFO in listed.stdout.split()


def show_library() -> Result:
    library = Path.home() / 'Library'
    cleared = run(['chflags', 'nohidden', str(library)], output=Output.QUIET)
    if not cleared.ok:
        return Result(False, f'chflags failed: {cleared.transcript.strip()}', kind=Kind.COMMAND_FAILED)
    # Absent on a folder nobody has hidden by hand, so a failure here is not one.
    run(['xattr', '-d', FINDER_INFO, str(library)], output=Output.QUIET)
    return Result(True, '~/Library is visible', kind=Kind.APPLIED)


# ─────────────────────────────────────────────────────────────────────────────
# The screenshot directory
# ─────────────────────────────────────────────────────────────────────────────


def screenshot_directory() -> Path:
    return Path.home() / 'Desktop' / 'screenshots'


def screenshots_exist() -> State:
    """The directory `com.apple.screencapture location` points at.

    Its own row rather than a side effect of that entry, because a location key
    pointing at a directory that does not exist is a screenshot that silently
    fails to save — and the two can drift apart independently.
    """
    if screenshot_directory().is_dir():
        return State(Verdict.MATCHED)
    return State(Verdict.MISSING, f'{screenshot_directory()} does not exist')


def make_screenshots() -> Result:
    screenshot_directory().mkdir(parents=True, exist_ok=True)
    return Result(True, f'{screenshot_directory()} created', kind=Kind.APPLIED)


# ─────────────────────────────────────────────────────────────────────────────
# Xcode: its license, the active developer directory, and the iOS platform
# ─────────────────────────────────────────────────────────────────────────────


def xcode_license() -> State:
    """The license the active Xcode offers, against the one this Mac last accepted.

    `xcodebuild -license status` needs root, so this reads two plists instead.
    The app's `LicenseInfo.plist` names the license it offers. The record under
    `/Library/Preferences` names the last one accepted, keyed as the xcode-install
    gem writes it. No `xcodebuild` at all, or an active developer directory that
    is the Command Line Tools, means there is no license to accept.
    """
    if not xcodebuild_present():
        return State(Verdict.MATCHED, 'no Xcode command line tools, so no license to accept')

    selected = run(['xcode-select', '-p'], output=Output.QUIET)
    if selected.ok and selected.stdout.strip() == COMMAND_LINE_TOOLS:
        return State(Verdict.MATCHED, 'Command Line Tools only, which needs no license')

    offered = plist_at(Path(selected.stdout.strip()).parent / 'Resources' / 'LicenseInfo.plist')
    if 'licenseID' not in offered:
        return State(Verdict.UNKNOWN, f'no license named beside {selected.stdout.strip() or "the developer directory"}', repair=Repair.NONE)
    kind = 'GM' if offered.get('licenseType') == 'GM' else 'Beta'
    if plist_at(XCODE_LICENSE_RECORD).get(f'IDELast{kind}LicenseAgreedTo') == offered['licenseID']:
        return State(Verdict.MATCHED)
    return State(Verdict.MISSING, f'Xcode license {offered["licenseID"]} not accepted')


def plist_at(path: Path) -> dict[str, object]:
    """A plist's top-level keys, or none where the file is absent or unreadable."""
    with contextlib.suppress(OSError, plistlib.InvalidFileException, ValueError):
        loaded = plistlib.loads(path.read_bytes())
        if isinstance(loaded, dict):
            return loaded
    return {}


def xcodebuild_present() -> bool:
    return run(['xcodebuild', '-version'], output=Output.QUIET).returncode != 127


def accept_xcode_license(privilege: Escalates, xcodebuild: str = 'xcodebuild') -> Result:
    """Accept, then run the first-launch setup the license gates.

    `-runFirstLaunch` is unprivileged and frequently a no-op; it fails on an
    installation that has already done it, which is not a failure of this row.
    """
    try:
        accepted = privilege.run([xcodebuild, '-license', 'accept'], reason='accept the Xcode license')
    except PrivilegeUnavailable:
        return Result(False, refusal(privilege.state), kind=Kind.PRIVILEGE_UNAVAILABLE)
    if not accepted.ok:
        return Result(False, f'xcodebuild -license accept failed: {accepted.transcript.strip()}', kind=Kind.COMMAND_FAILED)

    run([xcodebuild, '-runFirstLaunch'], output=Output.QUIET)
    return Result(True, 'Xcode license accepted', kind=Kind.APPLIED)


def xcode_selected() -> State:
    selected = run(['xcode-select', '-p'], output=Output.QUIET)
    if selected.ok and Path(selected.stdout.strip()) == XCODE_DEVELOPER:
        return State(Verdict.MATCHED)
    return State(Verdict.MISSING, f'the active developer directory is {selected.stdout.strip() or "unset"}, not {XCODE_DEVELOPER}')


def xcode_ready() -> State:
    """Xcode as the active developer directory, with the license it offers accepted.

    The license as well as the selection, because macOS makes an Xcode in
    /Applications the developer directory by itself where nothing chose one. The
    selection then reads as matched while that Xcode's `git` still refuses to run.
    """
    if (selected := xcode_selected()).verdict is not Verdict.MATCHED:
        return selected
    return xcode_license()


def select_xcode(privilege: Escalates) -> Result:
    """Accept Xcode's license through its own `xcodebuild`, then make it the active developer directory.

    In that order, because once Xcode is active, `git` and every other shim in
    `/usr/bin` refuse to run until its license is accepted.
    """
    if not XCODE_DEVELOPER.is_dir():
        return Result(False, f'no {XCODE_DEVELOPER}: the Xcode mas_apps row installs it', kind=Kind.PREREQUISITE_MISSING, refused=True)
    accepted = accept_xcode_license(privilege, str(XCODE_DEVELOPER / 'usr' / 'bin' / 'xcodebuild'))
    if not accepted.ok:
        return accepted
    try:
        switched = privilege.run(['xcode-select', '--switch', str(XCODE_DEVELOPER)], reason='make Xcode the active developer directory')
    except PrivilegeUnavailable:
        return Result(False, refusal(privilege.state), kind=Kind.PRIVILEGE_UNAVAILABLE)
    if not switched.ok:
        return Result(False, f'xcode-select --switch failed: {switched.transcript.strip()}', kind=Kind.COMMAND_FAILED)
    return Result(True, f'{XCODE_DEVELOPER} is the active developer directory, with its license accepted', kind=Kind.APPLIED)


def accept_pending_xcode_license(privilege: Escalates) -> Result | None:
    """Accept the active Xcode's license where this Mac has not accepted it yet, or None where none is owed.

    An Xcode update brings a new license, and until it is accepted, `brew`,
    `xcrun` and every compiler shim refuse to run.
    """
    if xcode_license().verdict is not Verdict.MISSING:
        return None
    return accept_xcode_license(privilege)


def make_xcode_ready(privilege: Escalates) -> Result | None:
    """Xcode as the active developer directory with its license accepted, or None where it already is.

    Each Xcode step calls this before its own work, so none depends on the
    order in which the plan runs them.
    """
    if xcode_selected().verdict is not Verdict.MATCHED:
        return select_xcode(privilege)
    return accept_pending_xcode_license(privilege)


def ios_platform() -> State:
    """An available iOS simulator runtime at the version of the active Xcode's iOS Simulator SDK.

    Xcode downloads each platform apart from itself, and an update leaves the
    last release's runtime installed. So a runtime of another version leaves
    Xcode unable to build for iOS.
    """
    if xcode_selected().verdict is not Verdict.MATCHED:
        return State(Verdict.MISSING, f'{XCODE_DEVELOPER} is not the active developer directory, so no iOS platform is installed for it')
    if xcode_license().verdict is Verdict.MISSING:
        return State(Verdict.STALE, "the active Xcode's license is not accepted, so xcrun cannot list its runtimes")

    sdk = run(['xcrun', '--sdk', 'iphonesimulator', '--show-sdk-version'], output=Output.QUIET, timeout=XCRUN_SECONDS)
    listed = run(['xcrun', 'simctl', 'list', 'runtimes', '--json'], output=Output.QUIET, timeout=XCRUN_SECONDS)
    runtimes = simulator_runtimes(listed.stdout) if listed.ok else None
    if not sdk.ok or runtimes is None:
        failed = listed if sdk.ok else sdk
        return State(Verdict.UNKNOWN, f'xcrun exited {failed.returncode}: {failed.transcript.strip()}', repair=Repair.NONE)

    wanted = version_prefix(sdk.stdout.strip())
    if any(
        str(runtime.get('identifier', '')).startswith(IOS_RUNTIME)
        and runtime.get('isAvailable')
        and version_prefix(str(runtime.get('version', ''))) == wanted
        for runtime in runtimes
    ):
        return State(Verdict.MATCHED)
    return State(Verdict.MISSING, f'xcrun simctl lists no available iOS {sdk.stdout.strip()} simulator runtime')


def simulator_runtimes(listing: str) -> list[dict[str, object]] | None:
    """The runtimes `xcrun simctl list runtimes --json` names, or None where its output is not that listing."""
    with contextlib.suppress(ValueError):
        loaded = json.loads(listing)
        if isinstance(loaded, dict) and isinstance(loaded.get('runtimes'), list):
            return [runtime for runtime in loaded['runtimes'] if isinstance(runtime, dict)]
    return None


def version_prefix(version: str) -> tuple[str, ...]:
    """A version's major and minor parts, which an SDK and the runtime built for it share."""
    return tuple(version.split('.')[:2])


def download_ios_platform(privilege: Escalates) -> Result:
    """Make Xcode ready, then download the iOS platform that matches its SDK.

    Where an accepted license was all that was owed, the runtime may already
    match, so nothing downloads.
    """
    if (readied := make_xcode_ready(privilege)) is not None and not readied.ok:
        return readied
    if ios_platform().verdict is Verdict.MATCHED:
        return Result(True, 'the iOS simulator runtime matches the active SDK', kind=Kind.APPLIED)
    downloaded = run(['xcodebuild', '-downloadPlatform', 'iOS'])
    if not downloaded.ok:
        return Result(
            False,
            f'xcodebuild -downloadPlatform iOS exited {downloaded.returncode}: {downloaded.transcript.strip()}',
            kind=Kind.COMMAND_FAILED,
        )
    return Result(True, 'the iOS platform and its simulator runtime downloaded', kind=Kind.APPLIED)


# ─────────────────────────────────────────────────────────────────────────────
# OrbStack's docker CLI plugins
# ─────────────────────────────────────────────────────────────────────────────


def docker_config() -> Path:
    """`$DOCKER_CONFIG` where it is set, which is the knob docker itself reads."""
    declared = os.environ.get('DOCKER_CONFIG')
    return (Path(declared) if declared else Path.home() / '.config' / 'docker') / 'config.json'


def orbstack_plugins() -> State:
    """OrbStack ships docker, compose and buildx; only the plugin path is ours.

    Read against docker's config and never against `/Applications`. OrbStack is a
    declared cask installed at `SYSTEM_APPS` and this row is decided at
    `SYSTEM_CONFIG` of the same run, so the app's absence answers about the
    machine before the run — and a fresh Mac would report converged with docker
    pointing nowhere.

    The write costs nothing where the directory turns out not to exist, because
    docker ignores a `cliPluginsExtraDirs` entry it cannot read. That is what
    makes reading the config cheaper than teaching the row to ask what the plan
    holds.
    """
    config = read_docker_config()
    if config is None:
        return State(Verdict.UNKNOWN, f'{docker_config()} is not readable JSON', repair=Repair.NONE)
    if str(ORBSTACK_PLUGINS) in plugin_directories(config):
        return State(Verdict.MATCHED)
    return State(Verdict.MISSING, f'{docker_config()} does not list {ORBSTACK_PLUGINS}')


def plugin_directories(config: dict[str, object]) -> list[str]:
    """Whatever is already there, or nothing where the key holds something else.

    The key is docker's, not this repo's, so it may hold anything — and a list of
    other people's plugin directories has to survive being merged into.
    """
    declared = config.get('cliPluginsExtraDirs')
    return [str(entry) for entry in declared] if isinstance(declared, list) else []


def read_docker_config() -> dict[str, object] | None:
    """The existing config, `{}` where there is none, None where it is unusable.

    A file that is not JSON is the one case worth refusing: merging into it means
    rewriting it, and rewriting a config this repo cannot parse would discard
    whatever else it holds.
    """
    path = docker_config()
    if not path.is_file():
        return {}
    try:
        loaded = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return None
    return loaded if isinstance(loaded, dict) else None


def add_orbstack_plugins() -> Result:
    config = read_docker_config()
    if config is None:
        return Result(False, f'{docker_config()} is not readable JSON, so nothing was written', kind=Kind.TARGET_UNUSABLE)

    config['cliPluginsExtraDirs'] = [*plugin_directories(config), str(ORBSTACK_PLUGINS)]

    path = docker_config()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(config, indent=2) + '\n')
    return Result(True, f'{path} points at OrbStack plugins', kind=Kind.APPLIED)


# ─────────────────────────────────────────────────────────────────────────────
# Windows fonts, seen from WSL
# ─────────────────────────────────────────────────────────────────────────────

FONTCONFIG = Path('.config') / 'fontconfig' / 'fonts.conf'

WINDOWS_MOUNT = Path('/mnt/c')


def windows_variable(name: str) -> str | None:
    """`%name%` as Windows expands it, or None where Windows will not answer.

    `cmd.exe` is run by its path under the mount rather than found on PATH.
    `appendWindowsPath=false`, which `wsl-tools` recommends, takes it off PATH
    while leaving interop able to run it. Echoed back unexpanded, or not run at
    all because `[interop] enabled=false`, it has not answered.
    """
    cmd = WINDOWS_MOUNT / 'Windows' / 'System32' / 'cmd.exe'
    asked = run([str(cmd), '/C', f'echo %{name}%'], output=Output.QUIET)
    value = asked.stdout.strip() if asked.ok else ''
    return value if value and value != f'%{name}%' else None


WINDOWS_SILENT = 'Windows did not answer through /mnt/c/Windows/System32/cmd.exe; `[interop] enabled=false` in /etc/wsl.conf is one cause'


def windows_fonts_directory() -> Path | None:
    """Where Windows puts a non-admin user's fonts, or None if it cannot be found.

    The username is asked of Windows rather than read from `$WINDOWS_USER`,
    despite that being declared in `flags.yml`. That value lives below the
    OVERRIDES marker in `~/.env` and is set by hand, so it is absent during the
    very first install — which is the run that needs this most.
    """
    if not WINDOWS_MOUNT.is_dir():
        return None
    user = windows_variable('USERNAME')
    if user is None:
        return None
    return WINDOWS_MOUNT / 'Users' / user / 'AppData' / 'Local' / 'Microsoft' / 'Windows' / 'Fonts'


def fontconfig_content(fonts: Path) -> str:
    return (
        '<?xml version="1.0"?>\n'
        '<!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">\n'
        '<fontconfig>\n'
        '  <!-- Add Windows user-installed fonts directory (WSL) -->\n'
        f'  <dir>{fonts}</dir>\n'
        '</fontconfig>\n'
    )


FONT_DIR_ELEMENT = re.compile(r'<dir>([^<]*)</dir>')


def fonts_dir_in(written: str) -> Path | None:
    """The directory a deployed fontconfig already points at."""
    found = FONT_DIR_ELEMENT.search(written)
    return Path(found.group(1)) if found else None


def windows_fonts() -> State:
    """Nothing to do without a mounted Windows filesystem, and that is not drift.

    A container or a plain Linux box at the wsl host coordinate has no `/mnt/c`.

    **A converged machine is answered off its own file, and never by asking
    Windows.** `windows_fonts_directory` starts `cmd.exe` to read `%USERNAME%`, and
    this observe also runs on the timer `providers/schedule.py` installs. Endpoint
    monitoring reads that on a fixed interval as user discovery. So the account is
    asked for only when the file is absent, points at a directory that does not
    exist, or does not match what this repo would write.
    """
    if not WINDOWS_MOUNT.is_dir():
        return State(Verdict.MATCHED, 'no Windows filesystem to take fonts from')

    target = Path.home() / FONTCONFIG
    deployed = target.read_text() if target.is_file() else ''
    already = fonts_dir_in(deployed)
    if already is not None and already.is_dir() and deployed == fontconfig_content(already):
        return State(Verdict.MATCHED)

    fonts = windows_fonts_directory()
    if fonts is None:
        return State(Verdict.UNKNOWN, WINDOWS_SILENT, repair=Repair.NONE)
    if not fonts.is_dir():
        return State(Verdict.MATCHED, f'{fonts} does not exist; Windows creates it on the first non-admin font install')
    return State(Verdict.MISSING if not deployed else Verdict.STALE, f'{target} does not point at {fonts}')


def write_fontconfig() -> Result:
    fonts = windows_fonts_directory()
    if fonts is None or not fonts.is_dir():
        return Result(False, 'no Windows fonts directory to point at', kind=Kind.UNSUPPORTED_HERE)

    target = Path.home() / FONTCONFIG
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(fontconfig_content(fonts))
    # The file is only useful once fontconfig has read it; a machine without
    # fc-cache still gets a correct config for whatever reads it next.
    run(['fc-cache', '-f'], output=Output.QUIET)
    return Result(True, f'{target} points at {fonts}', kind=Kind.APPLIED)


# ─────────────────────────────────────────────────────────────────────────────
# Windows Terminal's scroll keys, handed back to tmux
# ─────────────────────────────────────────────────────────────────────────────

RESIZE_CHORDS = ('ctrl+shift+up', 'ctrl+shift+down')
"""tmux.conf and nvim's keymaps resize on these, and Windows Terminal scrolls on them by default."""

WINDOWS_TERMINAL_SETTINGS = (
    Path('AppData/Local/Packages/Microsoft.WindowsTerminal_8wekyb3d8bbwe/LocalState/settings.json'),
    Path('AppData/Local/Packages/Microsoft.WindowsTerminalPreview_8wekyb3d8bbwe/LocalState/settings.json'),
    Path('AppData/Local/Microsoft/Windows Terminal/settings.json'),
)
"""The Store install, the Preview install and the unpackaged one, under a Windows profile."""


def windows_terminal_settings() -> list[Path]:
    """Every settings file under a profile this account can read, found without asking Windows who it is."""
    try:
        profiles = sorted((WINDOWS_MOUNT / 'Users').iterdir())
    except OSError:
        return []
    found = []
    for profile in profiles:
        for relative in WINDOWS_TERMINAL_SETTINGS:
            try:
                if (profile / relative).is_file():
                    found.append(profile / relative)
            except OSError:
                continue
    return found


def read_windows_terminal_settings(path: Path) -> dict[str, object] | None:
    """None where the file is not plain JSON, since rewriting it would drop its comments."""
    try:
        loaded = json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return loaded if isinstance(loaded, dict) else None


def unbinding(entry: object, chord: str) -> bool:
    return isinstance(entry, dict) and entry.get('keys') == chord and 'id' in entry and entry['id'] in {None, 'unbound'}


def chords_still_bound(settings: dict[str, object]) -> list[str]:
    declared = settings.get('keybindings')
    entries = declared if isinstance(declared, list) else []
    return [chord for chord in RESIZE_CHORDS if not any(unbinding(entry, chord) for entry in entries)]


def windows_terminal_resize_keys() -> State:
    settings_files = windows_terminal_settings()
    if not settings_files:
        return State(Verdict.MATCHED, 'no Windows Terminal settings file to unbind keys in')
    for path in settings_files:
        settings = read_windows_terminal_settings(path)
        if settings is None:
            return State(Verdict.UNKNOWN, f'{path} is not plain JSON', repair=Repair.NONE)
        bound = chords_still_bound(settings)
        if bound:
            return State(Verdict.MISSING, f'{path} leaves {", ".join(bound)} to Windows Terminal scrolling')
    return State(Verdict.MATCHED)


def unbind_windows_terminal_resize_keys() -> Result:
    """Replace any entry for the two chords with an unbinding, and keep every other key.

    `theme` and `font` rewrite this same file for its schemes and fonts, and
    Windows Terminal rewrites it from its settings UI, so the merge leaves
    everything outside `keybindings` exactly as it found it. The write goes
    through a rename because Windows Terminal reloads the file the moment it
    changes.
    """
    written = []
    for path in windows_terminal_settings():
        settings = read_windows_terminal_settings(path)
        if settings is None:
            return Result(False, f'{path} is not plain JSON, so nothing was written', kind=Kind.TARGET_UNUSABLE)
        if not chords_still_bound(settings):
            continue
        declared = settings.get('keybindings')
        kept = (
            [entry for entry in declared if not (isinstance(entry, dict) and entry.get('keys') in RESIZE_CHORDS)]
            if isinstance(declared, list)
            else []
        )
        settings['keybindings'] = [*kept, *({'id': None, 'keys': chord} for chord in RESIZE_CHORDS)]
        staged = path.with_name(f'{path.name}.dotfiles-tmp')
        try:
            staged.write_text(json.dumps(settings, indent=4, ensure_ascii=False) + '\n', encoding='utf-8')
            staged.replace(path)
        except OSError as error:
            return Result(False, f'could not write {path}: {error}', kind=Kind.WRITE_FAILED)
        written.append(str(path))
    if not written:
        return Result(True, 'no Windows Terminal settings file needed the keys unbound', kind=Kind.APPLIED)
    return Result(True, f'{", ".join(written)} hands {", ".join(RESIZE_CHORDS)} to the shell', kind=Kind.APPLIED)


# ─────────────────────────────────────────────────────────────────────────────
# The hooks git copies into every clone
# ─────────────────────────────────────────────────────────────────────────────

GIT_TEMPLATE_DIR = Path('.local') / 'share' / 'git' / 'templates'
"""Below the home directory, and the path `init.templateDir` names in
common.gitconfig. Fixed rather than read from `$XDG_DATA_HOME`, because git
expands no variable in a config path and the two have to agree."""

TEMPLATE_HOOK_STAGES = ('pre-commit', 'commit-msg')
"""The stages every pre-commit config here runs at. The hook reads its stage from
its own name, so one source is written once per stage."""


def template_hook_source() -> Path:
    return paths.install_dir() / 'git' / 'template-hook'


def template_hooks() -> tuple[Path, ...]:
    hooks = Path.home() / GIT_TEMPLATE_DIR / 'hooks'
    return tuple(hooks / stage for stage in TEMPLATE_HOOK_STAGES)


def template_hook_fault(hook: Path, wanted: bytes) -> str:
    """Why one installed hook is not the source, empty when it is.

    A link is a fault even when it resolves to the source. git copies a template
    symlink into the clone as a symlink, so `pre-commit install` in that clone
    would write through it.
    """
    try:
        mode = hook.lstat().st_mode
    except FileNotFoundError:
        return 'is missing'
    if stat.S_ISLNK(mode):
        return 'is a symlink, which git would copy into each clone as one'
    if not stat.S_ISREG(mode) or hook.read_bytes() != wanted:
        return f'differs from {template_hook_source().name}'
    if not mode & stat.S_IXUSR:
        return 'is not executable, so git would skip it'
    return ''


def git_template_hooks() -> State:
    wanted = template_hook_source().read_bytes()
    faults = [(hook, fault) for hook in template_hooks() if (fault := template_hook_fault(hook, wanted))]
    if not faults:
        return State(Verdict.MATCHED)
    detail = '; '.join(f'{hook} {fault}' for hook, fault in faults)
    if all(fault == 'is missing' for _, fault in faults):
        return State(Verdict.MISSING, detail)
    return State(Verdict.STALE, detail)


def write_executable(target: Path, content: bytes) -> None:
    """Stage beside the target, then rename over it, so a link at the target is
    replaced and a failed write leaves the target as it was."""
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, staged = tempfile.mkstemp(dir=target.parent, prefix=f'.{target.name}.')
    try:
        with os.fdopen(handle, 'wb') as staging:
            staging.write(content)
        os.chmod(staged, 0o755)
        os.replace(staged, target)
    except BaseException:
        Path(staged).unlink(missing_ok=True)
        raise


def held_template(hook: Path) -> bytes | None:
    try:
        return hook.read_bytes() if stat.S_ISREG(hook.lstat().st_mode) else None
    except OSError:
        return None


SWEEP_SKIPS = ('Library', '.Trash')
"""Directories directly under the home directory the sweep never enters. macOS
keeps other apps' data and iCloud Drive in `~/Library`, behind privacy prompts,
and no clone is committed in either."""


def clone_hooks_holding(contents: set[bytes], root: Path) -> tuple[list[Path], int]:
    """Every pre-commit and commit-msg hook in a `.git` under `root` whose bytes
    are one of `contents`, and how many directories could not be read.

    A walk of the whole tree, because a clone can sit anywhere, and in Python
    because the step runs before any search tool is installed. It costs seconds
    on a full home directory, so only an apply that is replacing the template
    pays it. A worktree's `.git` is a file, and its hooks are its primary's.
    """
    sizes = {len(content) for content in contents}
    skipped = {str(root / name) for name in SWEEP_SKIPS}
    found: list[Path] = []
    unreadable = 0
    pending = [str(root)]
    while pending:
        try:
            with os.scandir(pending.pop()) as listing:
                directories = [entry for entry in listing if entry.is_dir(follow_symlinks=False)]
        except OSError:
            unreadable += 1
            continue
        for directory in directories:
            if directory.path in skipped:
                continue
            if directory.name != '.git':
                pending.append(directory.path)
                continue
            for stage in TEMPLATE_HOOK_STAGES:
                hook = Path(directory.path, 'hooks', stage)
                with contextlib.suppress(OSError):
                    if hook.lstat().st_size in sizes and held_template(hook) in contents:
                        found.append(hook)
    return found, unreadable


def write_git_template_hooks() -> Result:
    """Write each hook as a regular executable file, replacing a link rather than
    writing through it.

    git copied the template into every clone made since it was written, and a
    clone keeps its copy when the template changes. So every clone hook still
    holding what the template held gets the new source. A hook holding anything
    else stays: pre-commit's own, an edit, or a copy of an older template.

    The template is written first, so a copy the user cannot write costs only
    that clone. Such a copy is named in the result, which is partial rather than
    failed, because no later apply could write it either.
    """
    source = template_hook_source().read_bytes()
    retired = {held for hook in template_hooks() if (held := held_template(hook)) is not None and held != source}
    for hook in template_hooks():
        try:
            write_executable(hook, source)
        except OSError as error:
            return Result(False, f'could not write {hook}: {error}', kind=Kind.WRITE_FAILED)
    written = f'{", ".join(TEMPLATE_HOOK_STAGES)} written to {template_hooks()[0].parent}'
    if not retired:
        return Result(True, written, kind=Kind.APPLIED)

    copies, unreadable = clone_hooks_holding(retired, Path.home())
    stuck = []
    for copy in copies:
        try:
            write_executable(copy, source)
        except OSError as error:
            stuck.append(f'{copy} ({error.strerror})')
    detail = f'{written}; {len(copies) - len(stuck)} copies in clones rewritten from the old template'
    if unreadable:
        detail += f'; {unreadable} directories under {Path.home()} could not be read, so clones there were not checked'
    if stuck:
        detail += f'; {len(stuck)} copies still run any repo config, because they could not be written: {", ".join(stuck)}'
    return Result(True, detail, kind=Kind.PARTIALLY_APPLIED if stuck else Kind.APPLIED)


USR_LOCAL_GO = Path('/usr/local/go')
"""Where older installs of this repo unpacked go.dev's tarball, as root."""


def usr_local_go_removed() -> State:
    """Whether the root-owned Go in /usr/local/go is still there. No PATH from this repo names it."""
    if not USR_LOCAL_GO.exists():
        return State(Verdict.MATCHED)
    return State(Verdict.STALE, f'{USR_LOCAL_GO} still holds a Go that nothing runs, beside {toolchain.go_root()}')


def remove_usr_local_go(privilege: Escalates) -> Result:
    """Remove the old tree, once the home Go runs, so a box is never left with no Go."""
    home_go = toolchain.go_root() / 'bin' / 'go'
    if not home_go.is_file():
        return Result(
            False,
            f'{home_go} is not installed, and the toolchains stage that installs it has not run',
            kind=Kind.PREREQUISITE_MISSING,
            refused=True,
        )
    try:
        removed = privilege.run(
            ['rm', '-rf', str(USR_LOCAL_GO)], reason=f'remove the Go in {USR_LOCAL_GO}, which now installs under the home'
        )
    except PrivilegeUnavailable:
        return Result(False, refusal(privilege.state), kind=Kind.PRIVILEGE_UNAVAILABLE)
    if not removed.ok:
        return Result(False, f'could not remove {USR_LOCAL_GO}: {removed.transcript.strip()}', kind=Kind.WRITE_FAILED)
    return Result(True, f'{USR_LOCAL_GO} removed', kind=Kind.APPLIED)


DOCKER_PRUNE_UNITS = (
    Path('/etc/systemd/system/docker-prune.timer'),
    Path('/etc/systemd/system/docker-prune.service'),
    Path('/etc/systemd/system/timers.target.d/docker-prune.conf'),
)
"""Root's daily Docker prune, whose work machine-cleanup's Docker cleaners do as this account."""


def docker_prune_units_removed() -> State:
    """Whether root's docker-prune units are still on the box."""
    left = [path for path in DOCKER_PRUNE_UNITS if path.exists()]
    if not left:
        return State(Verdict.MATCHED)
    return State(Verdict.STALE, f'{", ".join(map(str, left))} still prune Docker as root, beside machine-cleanup')


def remove_docker_prune_units(privilege: Escalates) -> Result:
    """Stop the timer before its files go, so the manager never holds a timer with nothing on disk behind it."""
    reason = "remove root's docker-prune units, which machine-cleanup replaces"
    try:
        privilege.run(['systemctl', 'disable', '--now', 'docker-prune.timer'], reason=reason)
        removed = privilege.run(['rm', '-f', *map(str, DOCKER_PRUNE_UNITS)], reason=reason)
        if removed.ok:
            removed = privilege.run(['systemctl', 'daemon-reload'], reason=reason)
    except PrivilegeUnavailable:
        return Result(False, refusal(privilege.state), kind=Kind.PRIVILEGE_UNAVAILABLE)
    if not removed.ok:
        return Result(False, f'could not remove the docker-prune units: {removed.transcript.strip()}', kind=Kind.WRITE_FAILED)
    return Result(True, 'docker-prune.timer disabled and its units removed', kind=Kind.APPLIED)


# ─────────────────────────────────────────────────────────────────────────────
# libpq, which Homebrew installs without linking
# ─────────────────────────────────────────────────────────────────────────────

KEG_ONLY = 'libpq'


def psql_linked() -> State:
    """Whether `psql` resolves, which is the whole point of installing libpq.

    libpq is keg-only: Homebrew installs it and deliberately puts nothing on PATH,
    because its binaries collide with the `postgresql` formula's. So a Mac that
    declared `psql` gets the files and no command, and nothing says so.

    A step rather than a branch at the end of the brew install, which is where
    `system-packages.sh` had it. The link is machine state — it survives, it can
    be undone by a later `brew unlink`, and a run that installs nothing should
    still notice it is missing. Only a declared row gets checked on a converged
    machine; a post-install branch runs exactly when something else is installing.
    """
    if shutil.which('psql'):
        return State(Verdict.MATCHED, f'psql resolves to {shutil.which("psql")}')
    if not shutil.which('brew'):
        return State(Verdict.MISSING, 'brew is not on PATH yet, so libpq cannot be linked')
    # Nothing to link is not a machine with something wrong with it — the same
    # shape as the OrbStack row. `link_psql` refuses this state rather than
    # failing on it, so reporting drift here would raise a finding whose only
    # repair declines to run.
    if not run(['brew', 'list', KEG_ONLY], output=Output.QUIET).ok:
        return State(Verdict.MATCHED, f'{KEG_ONLY} is not installed, so there is nothing to link')
    return State(Verdict.MISSING, f'{KEG_ONLY} is installed but keg-only, so psql is on no PATH')


def link_psql() -> Result:
    """`--force`, which is what keg-only means: without it brew declines and exits 0.

    Refuses rather than fails where brew or the formula is still absent. Both
    arrive at `SYSTEM` in the same run this is decided at `SYSTEM_CONFIG` of, so
    their absence is a stage that has not run yet rather than a machine that
    cannot have them — and a failure would exit the run non-zero for it.
    """
    if not shutil.which('brew'):
        return Result(False, 'brew is not installed, and the stage that supplies it has not', kind=Kind.PREREQUISITE_MISSING, refused=True)
    if not run(['brew', 'list', KEG_ONLY], output=Output.QUIET).ok:
        return Result(
            False, f'{KEG_ONLY} is not installed, and the stage that supplies it has not', kind=Kind.PREREQUISITE_MISSING, refused=True
        )

    linked = run(['brew', 'link', '--force', KEG_ONLY], output=Output.QUIET)
    if not linked.ok:
        return Result(False, f'brew link --force {KEG_ONLY} exited {linked.returncode}', kind=Kind.COMMAND_FAILED)
    return Result(True, f'{KEG_ONLY} linked, so psql is on PATH', kind=Kind.APPLIED)


# ─────────────────────────────────────────────────────────────────────────────
# MacPorts select groups
# ─────────────────────────────────────────────────────────────────────────────

PORT_SELECT_DIR = Path('/opt/local/etc/select')
"""Where each port that joins a select group registers its option, as a file the port owns."""

PROVIDED_BY = ' is provided by: '


def port_binary() -> str | None:
    """`port`, on PATH or where its installer put it, which a launchd agent's PATH may not name."""
    return shutil.which('port') or (str(axes.MACPORTS_PORT) if axes.MACPORTS_PORT.is_file() else None)


def pending_port_selections(port: str) -> dict[str, str] | None:
    """Each select group with nothing chosen, mapped to the one option a requested port registered.

    A versioned port, such as `kubectl-1.38` or `ruby40`, installs its command under a
    versioned name and joins a group. The plain `kubectl` or `ruby` reaches PATH only
    once `port select --set` chooses it. Only an option that a requested port owns, or
    one named for a requested port, counts. So `python313`, pulled in as a dependency,
    never takes over `python3`. The name covers `postgresql18`, whose option file
    belongs to `postgresql_select-18`.

    A group holding two requested options is left alone, because no declaration says
    which one the box wants. None means MacPorts could not be asked.
    """
    summary = run([port, '-q', 'select', '--summary'], output=Output.QUIET)
    requested = run([port, '-q', 'echo', 'requested'], output=Output.QUIET)
    if not summary.ok or not requested.ok:
        return None
    # Each row is `<group> <selected> <option>... none`, and quiet mode prints no header.
    unselected = {
        fields[0]: [option for option in fields[2:] if option != 'none']
        for fields in (line.split() for line in summary.stdout.splitlines())
        if len(fields) >= 2 and fields[1] == 'none'
    }
    files = {str(PORT_SELECT_DIR / group / option): (group, option) for group, options in unselected.items() for option in options}
    if not files:
        return {}
    # Not quiet: quiet mode prints the port alone and skips an unowned file, so its
    # lines could not be matched back to the files asked about.
    provided = run([port, 'provides', *files], output=Output.QUIET)
    owners = {path: owner.strip() for path, _, owner in (line.partition(PROVIDED_BY) for line in provided.stdout.splitlines()) if owner}
    wanted = set(requested.stdout.split())
    chosen: dict[str, list[str]] = {}
    for path, (group, option) in files.items():
        if owners.get(path) in wanted or option in wanted:
            chosen.setdefault(group, []).append(option)
    return {group: options[0] for group, options in chosen.items() if len(options) == 1}


def port_selections() -> State:
    port = port_binary()
    if port is None:
        return State(Verdict.MISSING, 'MacPorts is not installed yet, so no port has a command to select')
    pending = pending_port_selections(port)
    if pending is None:
        return State(Verdict.UNKNOWN, 'port select --summary or port echo requested failed, so the select groups are unknown')
    if not pending:
        return State(Verdict.MATCHED, 'every requested port in a select group has its option chosen')
    named = ', '.join(f'{group} has {option} installed and none selected' for group, option in sorted(pending.items()))
    return State(Verdict.MISSING, named)


def select_ports(privilege: Escalates) -> Result:
    """`port select --set` for each pending group. MacPorts writes the links in `/opt/local/bin` as root."""
    port = port_binary()
    if port is None:
        return Result(
            False, 'MacPorts is not installed, and the stage that supplies it has not run', kind=Kind.PREREQUISITE_MISSING, refused=True
        )
    pending = pending_port_selections(port)
    if pending is None:
        return Result(False, 'port select --summary or port echo requested failed', kind=Kind.COMMAND_FAILED)
    for group, option in sorted(pending.items()):
        try:
            chosen = privilege.run([port, 'select', '--set', group, option], reason=f'select {option} for {group}')
        except PrivilegeUnavailable:
            return Result(False, refusal(privilege.state), kind=Kind.PRIVILEGE_UNAVAILABLE)
        if not chosen.ok:
            return Result(False, f'port select --set {group} {option} exited {chosen.returncode}', kind=Kind.COMMAND_FAILED)
    selected = ', '.join(f'{option} for {group}' for group, option in sorted(pending.items()))
    return Result(True, f'selected {selected}' if pending else 'nothing left to select', kind=Kind.APPLIED if pending else Kind.UNCHANGED)


# ─────────────────────────────────────────────────────────────────────────────
# The unattended /etc/hosts write
# ─────────────────────────────────────────────────────────────────────────────

HOSTS_WRITE = ('/usr/bin/tee', '/etc/hosts')
"""The one command the grant names, by full path, because sudoers matches by path."""

HOSTS_GRANT = Path('/etc/sudoers.d/etc-hosts')


def hosts_write_granted() -> State:
    """The grant's effect, read from sudo, rather than the file that makes it.

    The file is unreadable without root, and the effect is the question anyway:
    a rule elsewhere granting everything NOPASSWD answers it as well.
    """
    if os.geteuid() == 0:
        return State(Verdict.MATCHED, 'this account is root, so /etc/hosts is written without sudo')
    if passwordless(HOSTS_WRITE):
        return State(Verdict.MATCHED)
    return State(Verdict.MISSING, f'sudo asks for a password before {" ".join(HOSTS_WRITE)}')


def grant_hosts_write(privilege: Escalates) -> Result:
    """Install the rule after `visudo` has parsed it.

    One unparseable file in /etc/sudoers.d stops sudo running at all, which on a
    desk is a machine nobody can repair without booting something else. So the
    staged file is checked first, and nothing is installed if the check refuses.
    `visudo` runs through sudo because Debian keeps it in /usr/sbin, which is on
    root's secure_path and not on an account's own PATH.
    """
    rule = f'{current_user()} ALL=(root) NOPASSWD: {" ".join(HOSTS_WRITE)}\n'
    staged = Path(tempfile.mkstemp(prefix='dotfiles-sudoers-')[1])
    try:
        staged.write_text(rule)
        parsed = privilege.run(['visudo', '-c', '-f', str(staged)], reason=f'check the rule for {HOSTS_GRANT}')
        if not parsed.ok:
            return Result(
                False, f'visudo refused the rule, so {HOSTS_GRANT} was not written: {parsed.transcript.strip()}', kind=Kind.COMMAND_FAILED
            )
        installed = privilege.run(['install', '-m', '0440', str(staged), str(HOSTS_GRANT)], reason=f'write {HOSTS_GRANT}')
    except PrivilegeUnavailable:
        return Result(False, refusal(privilege.state), kind=Kind.PRIVILEGE_UNAVAILABLE)
    finally:
        staged.unlink(missing_ok=True)
    if not installed.ok:
        return Result(False, f'could not write {HOSTS_GRANT}: {installed.transcript.strip()}', kind=Kind.WRITE_FAILED)
    return Result(True, f'{HOSTS_GRANT} written', kind=Kind.APPLIED)


# ─────────────────────────────────────────────────────────────────────────────
# macOS: what an app's own settings window would otherwise hold
# ─────────────────────────────────────────────────────────────────────────────


def jxa(script: str) -> Completed:
    """JavaScript for Automation, which reaches LaunchServices and AppKit with no
    compiled helper and no package to declare."""
    return run(['osascript', '-l', 'JavaScript', '-e', script], output=Output.QUIET)


def app_installed(bundle_id: str) -> bool:
    lookup = f'$.NSWorkspace.sharedWorkspace.URLForApplicationWithBundleIdentifier("{bundle_id}")'
    found = jxa(f'ObjC.import("AppKit"); {lookup}.isNil() ? "absent" : "present"')
    return found.ok and found.stdout.strip() == 'present'


STARTUP_MUTE = 'StartupMute'
MUTED = '%01'


def startup_chime_muted() -> State:
    """The NVRAM variable that *Play sound on startup* in Sound settings writes.

    NVRAM outlives the OS, so an erase-and-reinstall brings the chime back even on
    a Mac where it was turned off before.
    """
    read = run(['nvram', STARTUP_MUTE], output=Output.QUIET)
    value = read.stdout.split()[-1] if read.ok and read.stdout.split() else ''
    if value == MUTED:
        return State(Verdict.MATCHED)
    if value:
        return State(Verdict.STALE, f'{STARTUP_MUTE} is {value}, so the Mac plays its chime at startup')
    return State(Verdict.MISSING, f'NVRAM holds no {STARTUP_MUTE}, so the Mac plays its chime at startup')


def mute_startup_chime(privilege: Escalates) -> Result:
    try:
        written = privilege.run(['nvram', f'{STARTUP_MUTE}={MUTED}'], reason='mute the startup chime')
    except PrivilegeUnavailable:
        return Result(False, refusal(privilege.state), kind=Kind.PRIVILEGE_UNAVAILABLE)
    if not written.ok:
        return Result(False, f'nvram {STARTUP_MUTE}={MUTED} failed: {written.transcript.strip()}', kind=Kind.COMMAND_FAILED)
    return Result(True, 'startup chime muted', kind=Kind.APPLIED)


VIVALDI = 'com.vivaldi.Vivaldi'
WEB_SCHEMES = ('http', 'https')


def web_handlers() -> dict[str, str | None] | None:
    script = (
        'ObjC.import("CoreServices"); JSON.stringify(Object.fromEntries('
        f'{json.dumps(list(WEB_SCHEMES))}.map(s => {{ const h = ObjC.castRefToObject($.LSCopyDefaultHandlerForURLScheme($(s)));'
        ' return [s, h.isNil() ? null : h.js]; })))'
    )
    read = jxa(script)
    if not read.ok:
        return None
    with contextlib.suppress(ValueError):
        return json.loads(read.stdout)
    return None


def vivaldi_default_browser() -> State:
    if not app_installed(VIVALDI):
        return State(Verdict.MATCHED, 'Vivaldi is not installed, so there is no browser to make the default')
    handlers = web_handlers()
    if handlers is None:
        return State(Verdict.UNKNOWN, 'LaunchServices did not answer through osascript', repair=Repair.NONE)
    others = {scheme: handler for scheme, handler in handlers.items() if (handler or '').casefold() != VIVALDI.casefold()}
    if not others:
        return State(Verdict.MATCHED)
    return State(Verdict.STALE, ', '.join(f'{scheme} opens in {handler or "nothing"}' for scheme, handler in others.items()))


def make_vivaldi_default_browser() -> Result:
    """Asks rather than sets: macOS answers a change of web browser with a dialog,
    and the handler moves only once a person picks Vivaldi in it."""
    script = (
        f'ObjC.import("CoreServices"); {json.dumps(list(WEB_SCHEMES))}'
        f'.map(s => $.LSSetDefaultHandlerForURLScheme($(s), $("{VIVALDI}"))).join(" ")'
    )
    asked = jxa(script)
    if not asked.ok or set(asked.stdout.split()) != {'0'}:
        return Result(False, f'LaunchServices refused the change: {asked.transcript.strip()}', kind=Kind.COMMAND_FAILED)
    return Result(
        True, 'macOS asked whether to make Vivaldi the default browser; choose Use "Vivaldi" in its dialog', kind=Kind.PARTIALLY_APPLIED
    )


SYMBOLIC_HOTKEYS = 'com.apple.symbolichotkeys'
ACTIVATE_SETTINGS = '/System/Library/PrivateFrameworks/SystemAdministration.framework/Resources/activateSettings'

TERMINAL_KEY_SHORTCUTS: dict[str, tuple[str, list[int]]] = {
    '32': ('Mission Control on ctrl+up', [65535, 126, 8650752]),
    '34': ('Mission Control on ctrl+shift+up', [65535, 126, 8781824]),
    '33': ('Application windows on ctrl+down', [65535, 125, 8650752]),
    '35': ('Application windows on ctrl+shift+down', [65535, 125, 8781824]),
    '79': ('Move left a space on ctrl+left', [65535, 123, 8650752]),
    '80': ('Move left a space on ctrl+shift+left', [65535, 123, 8781824]),
    '81': ('Move right a space on ctrl+right', [65535, 124, 8650752]),
    '82': ('Move right a space on ctrl+shift+right', [65535, 124, 8781824]),
    '60': ('Select the previous input source on ctrl+space', [32, 49, 262144]),
    '61': ('Select the next input source on ctrl+option+space', [32, 49, 786432]),
}
"""Each shortcut macOS ships on a chord tmux binds, by its id in AppleSymbolicHotKeys.

macOS takes these before any terminal sees them, so with them on, tmux's prefix,
pane moves and pane resizes do nothing and nothing says why. The parameters are
macOS's own, written only where the entry is absent: an absent entry is enabled.
"""


def symbolic_hotkeys() -> dict[str, object] | None:
    exported = run(['defaults', 'export', SYMBOLIC_HOTKEYS, '-'], output=Output.QUIET)
    if not exported.ok:
        return {}
    with contextlib.suppress(plistlib.InvalidFileException, ValueError):
        return plistlib.loads(exported.stdout.encode())
    return None


Shortcuts = dict[str, tuple[str, list[int]]]


def shortcuts_on(shortcuts: Shortcuts, domain: dict[str, object]) -> list[str]:
    entries = domain.get('AppleSymbolicHotKeys')
    entries = entries if isinstance(entries, dict) else {}
    return [
        label for key, (label, _) in shortcuts.items() if not isinstance(entries.get(key), dict) or entries[key].get('enabled') is not False
    ]


def terminal_keys_free() -> State:
    domain = symbolic_hotkeys()
    if domain is None:
        return State(Verdict.UNKNOWN, f'defaults export {SYMBOLIC_HOTKEYS} printed no plist', repair=Repair.NONE)
    taken = shortcuts_on(TERMINAL_KEY_SHORTCUTS, domain)
    if not taken:
        return State(Verdict.MATCHED)
    return State(Verdict.STALE, f'macOS still takes {", ".join(taken)}')


def free_terminal_keys() -> Result:
    return turn_off_shortcuts(TERMINAL_KEY_SHORTCUTS, 'the Mission Control and input source shortcuts on tmux keys are off')


def turn_off_shortcuts(shortcuts: Shortcuts, done: str) -> Result:
    """Rewrite the whole domain from its own export, then have the running session
    reread it, which is what System Settings does after a toggle.

    `defaults write -dict-add` would need each entry as old-style plist text on the
    command line. An import of the exported plist keeps every other shortcut as it was.
    """
    domain = symbolic_hotkeys()
    if domain is None:
        return Result(False, f'defaults export {SYMBOLIC_HOTKEYS} printed no plist, so nothing was written', kind=Kind.COMMAND_FAILED)
    entries = domain.get('AppleSymbolicHotKeys')
    entries = dict(entries) if isinstance(entries, dict) else {}
    for key, (_, parameters) in shortcuts.items():
        held = entries.get(key)
        held = dict(held) if isinstance(held, dict) else {}
        held.setdefault('value', {'parameters': parameters, 'type': 'standard'})
        held['enabled'] = False
        entries[key] = held
    domain['AppleSymbolicHotKeys'] = entries
    with tempfile.NamedTemporaryFile(suffix='.plist') as staged:
        staged.write(plistlib.dumps(domain))
        staged.flush()
        imported = run(['defaults', 'import', SYMBOLIC_HOTKEYS, staged.name], output=Output.QUIET)
    if not imported.ok:
        return Result(False, f'defaults import {SYMBOLIC_HOTKEYS} failed: {imported.transcript.strip()}', kind=Kind.WRITE_FAILED)
    # Absent on a macOS that moved it, where the shortcuts take at the next login instead.
    run([ACTIVATE_SETTINGS, '-u'], output=Output.QUIET)
    return Result(True, done, kind=Kind.APPLIED)


ALERTS_PROFILE = 'com.datapointchris.dotfiles.background-item-alerts-off'
BACKGROUND_ITEM_AGENTS = ('com.apple.btmnotificationagent', 'com.apple.backgroundtaskmanagement.agent')
"""The app that posts *Background Items Added*, by both ids it goes by.

Guides for Ventura through Sequoia name the first. The agent bundle on macOS 27
carries the second, and Notification Center there exports no app list to settle
which posts. A setting for an id that never posts changes nothing.
"""


def configuration_profile(identifier: str, display_name: str, description: str, scope: str, payload: dict[str, object]) -> bytes:
    """A configuration profile holding one payload, with UUIDs derived from its identifiers so a rewrite matches."""
    return plistlib.dumps(
        {
            'PayloadType': 'Configuration',
            'PayloadVersion': 1,
            'PayloadIdentifier': identifier,
            'PayloadUUID': str(uuid.uuid5(uuid.NAMESPACE_DNS, identifier)).upper(),
            'PayloadDisplayName': display_name,
            'PayloadDescription': description,
            'PayloadScope': scope,
            'PayloadContent': [payload],
        }
    )


def installed_profiles() -> set[str] | None:
    """Every installed profile's identifier, device and user scope alike, as no root `profiles list` cannot show."""
    listed = run(['system_profiler', 'SPConfigurationProfileDataType', '-json'], output=Output.QUIET)
    if not listed.ok:
        return None
    try:
        report = json.loads(listed.stdout)
    except ValueError:
        return None

    def identifiers(node: object) -> Iterator[str]:
        if isinstance(node, dict):
            if isinstance(found := node.get('spconfigprofile_profile_identifier'), str):
                yield found
            yield from (each for value in node.values() for each in identifiers(value))
        elif isinstance(node, list):
            yield from (each for value in node for each in identifiers(value))

    return set(identifiers(report))


def offer_profile(target: Path, profile: bytes, waiting: str) -> Result:
    """Hand a profile to System Settings, which is as far as anything but a person goes.

    macOS removed the command line install in Big Sur. Opening the file registers
    it as downloaded, and the pane opened after it holds the Install button.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(profile)
    offered = run(['open', str(target)], output=Output.QUIET)
    if not offered.ok:
        return Result(False, f'open {target} failed: {offered.transcript.strip()}', kind=Kind.COMMAND_FAILED)
    run(['open', 'x-apple.systempreferences:com.apple.Profiles-Settings.extension'], output=Output.QUIET)
    return Result(True, waiting, kind=Kind.PARTIALLY_APPLIED)


def alerts_profile() -> bytes:
    """A Notifications payload that turns the agent's alerts off.

    The Managed Login Items payload would mark each agent as expected instead,
    and Apple allows it only through MDM. A Notifications payload installs by
    hand, so it is the one a Mac outside MDM can hold. It hides the alert for
    every app's new login item, not only this repo's, and System Settings →
    General → Login Items still lists each one.
    """
    payload = {
        'PayloadType': 'com.apple.notificationsettings',
        'PayloadVersion': 1,
        'PayloadIdentifier': f'{ALERTS_PROFILE}.notifications',
        'PayloadUUID': str(uuid.uuid5(uuid.NAMESPACE_DNS, f'{ALERTS_PROFILE}.notifications')).upper(),
        'NotificationSettings': [
            {
                'BundleIdentifier': agent,
                'NotificationsEnabled': False,
                'AlertType': 0,
                'BadgesEnabled': False,
                'CriticalAlertEnabled': False,
                'ShowInLockScreen': False,
                'ShowInNotificationCenter': False,
                'SoundsEnabled': False,
            }
            for agent in BACKGROUND_ITEM_AGENTS
        ],
    }
    return configuration_profile(
        ALERTS_PROFILE,
        'Background item alerts off',
        'Turns off the Background Items Added alert that macOS raises each time a LaunchAgent is installed or its program changes.',
        'User',
        payload,
    )


def background_item_alerts_off() -> State:
    profiles = installed_profiles()
    if profiles is None:
        return State(Verdict.UNKNOWN, 'system_profiler printed no list of configuration profiles', repair=Repair.NONE)
    if ALERTS_PROFILE in profiles:
        return State(Verdict.MATCHED)
    return State(
        Verdict.MISSING, f'no {ALERTS_PROFILE} profile is installed, so each new LaunchAgent raises a Background Items Added alert'
    )


def offer_alerts_profile() -> Result:
    return offer_profile(
        paths.state_home() / 'background-item-alerts-off.mobileconfig',
        alerts_profile(),
        'the profile is waiting in System Settings → General → Device Management; double-click it there and choose Install',
    )


VIVALDI_PROFILE = 'com.datapointchris.dotfiles.vivaldi-extensions'
VIVALDI_POLICY_ROW = 'vivaldi-extensions'
VIVALDI_MANAGED_POLICY = Path('/Library/Managed Preferences') / f'{VIVALDI}.plist'
"""Where macOS composites a device-scope profile's preferences for Vivaldi, and deletes any file it did not write."""


def vivaldi_policy(declared: Catalog) -> dict[str, object] | None:
    """The JSON Linux's Vivaldi reads from `/etc/vivaldi/policies/managed/`, so the forcelist has one declaration."""
    try:
        row = declared.find('managed_files', VIVALDI_POLICY_ROW)
    except CatalogError:
        return None
    if not isinstance(row, ManagedFile):
        return None
    with contextlib.suppress(ValueError):
        policy = json.loads(row.content)
        if isinstance(policy, dict):
            return policy
    return None


def vivaldi_extensions_profile(declared: Catalog) -> State:
    policy = vivaldi_policy(declared)
    if policy is None:
        return State(
            Verdict.UNKNOWN,
            f'no managed_files row {VIVALDI_POLICY_ROW} holds Vivaldi policy as JSON, so there is nothing to deliver',
            repair=Repair.NONE,
        )
    if not app_installed(VIVALDI):
        return State(Verdict.MATCHED, 'Vivaldi is not installed, so no browser reads the policy')
    profiles = installed_profiles()
    if profiles is None:
        return State(Verdict.UNKNOWN, 'system_profiler printed no list of configuration profiles', repair=Repair.NONE)
    if VIVALDI_PROFILE not in profiles:
        return State(
            Verdict.MISSING,
            f'no {VIVALDI_PROFILE} profile is installed, so macOS deletes a policy file at the next login and Vivaldi drops its extensions',
        )
    held: object = None
    with contextlib.suppress(OSError, plistlib.InvalidFileException):
        held = plistlib.loads(VIVALDI_MANAGED_POLICY.read_bytes())
    if not isinstance(held, dict) or {key: held.get(key) for key in policy} != policy:
        return State(Verdict.STALE, f'the {VIVALDI_PROFILE} profile holds other policy than the {VIVALDI_POLICY_ROW} row declares')
    return State(Verdict.MATCHED)


def offer_vivaldi_extensions_profile(declared: Catalog) -> Result:
    policy = vivaldi_policy(declared)
    if policy is None:
        return Result(
            False, f'no managed_files row {VIVALDI_POLICY_ROW} holds Vivaldi policy as JSON', kind=Kind.PREREQUISITE_MISSING, refused=True
        )
    # Custom Settings is the payload macOS installs by hand and marks Forced, which is what Chromium reads as mandatory.
    payload = {
        'PayloadType': 'com.apple.ManagedClient.preferences',
        'PayloadVersion': 1,
        'PayloadIdentifier': f'{VIVALDI_PROFILE}.preferences',
        'PayloadUUID': str(uuid.uuid5(uuid.NAMESPACE_DNS, f'{VIVALDI_PROFILE}.preferences')).upper(),
        'PayloadContent': {VIVALDI: {'Forced': [{'mcx_preference_settings': policy}]}},
    }
    return offer_profile(
        paths.state_home() / 'vivaldi-extensions.mobileconfig',
        configuration_profile(
            VIVALDI_PROFILE,
            'Vivaldi extensions',
            'The extensions Vivaldi force-installs, as device-wide browser policy.',
            'System',
            payload,
        ),
        'the profile is waiting in System Settings → General → Device Management; double-click it, choose Install, then restart Vivaldi',
    )


ALFRED = 'com.runningwithcrayons.Alfred'


def alfred_support() -> Path:
    return Path.home() / 'Library' / 'Application Support' / 'Alfred'


def icloud_alfred_preferences() -> Path:
    """Where Alfred's *Set preferences folder* puts the bundle on iCloud Drive."""
    return Path.home() / 'Library' / 'Mobile Documents' / 'com~apple~CloudDocs' / 'Alfred.alfredpreferences'


def read_alfred_prefs() -> dict[str, object] | None:
    with contextlib.suppress(OSError, ValueError):
        held = json.loads((alfred_support() / 'prefs.json').read_text())
        return held if isinstance(held, dict) else None
    return None


def alfred_major_version() -> str | None:
    """The key Alfred files its sync folder under in `prefs.json`'s `syncfolders`."""
    lookup = f'$.NSWorkspace.sharedWorkspace.URLForApplicationWithBundleIdentifier("{ALFRED}")'
    found = jxa(f'ObjC.import("AppKit"); const app = {lookup}; app.isNil() ? "" : app.path.js')
    if not found.ok or not found.stdout.strip():
        return None
    with contextlib.suppress(OSError, ValueError, plistlib.InvalidFileException):
        info = plistlib.loads((Path(found.stdout.strip()) / 'Contents' / 'Info.plist').read_bytes())
        return str(info['CFBundleShortVersionString']).split('.')[0]
    return None


def alfred_sync_folder(synced: Path) -> str:
    """The folder holding the bundle, `~`-rooted, as Alfred's own *Set preferences folder* writes it."""
    return '~/' + synced.parent.relative_to(Path.home()).as_posix()


def alfred_pointed_at(prefs: dict[str, object], synced: Path, version: str) -> bool:
    folders = prefs.get('syncfolders')
    filed = folders.get(version) if isinstance(folders, dict) else None
    return Path(str(prefs.get('current', ''))) == synced and filed == alfred_sync_folder(synced)


def alfred_synced() -> State:
    """Whether Alfred reads the preferences synced through iCloud Drive.

    Alfred starts every new Mac on an empty local folder, so a fresh install shows
    none of the workflows, snippets or hotkeys from the other Macs. At launch it
    sets `current` from `syncfolders[<major version>]`, and to its local folder
    where that key is absent, so the step checks both.
    """
    if not app_installed(ALFRED):
        return State(Verdict.MATCHED, 'Alfred is not installed')
    synced = icloud_alfred_preferences()
    if not synced.is_dir():
        return State(Verdict.MATCHED, f'iCloud Drive holds no {synced.name}, so there is no synced folder to point Alfred at')
    prefs = read_alfred_prefs()
    if prefs is None or not prefs.get('localhash'):
        return State(
            Verdict.MISSING, 'Alfred has not been opened on this Mac, so it has written no prefs.json', Repair.BY_HAND, f'open -b {ALFRED}'
        )
    version = alfred_major_version()
    if version is None:
        return State(Verdict.UNKNOWN, "Alfred's Info.plist gave no version, so its syncfolders key is unknown", repair=Repair.NONE)
    if alfred_pointed_at(prefs, synced, version):
        return State(Verdict.MATCHED)
    return State(Verdict.STALE, f'Alfred {version} reads {prefs.get("current")}, not {paths.under_home(synced)}')


def alfred_running() -> bool:
    count = jxa(f'ObjC.import("AppKit"); $.NSRunningApplication.runningApplicationsWithBundleIdentifier("{ALFRED}").count')
    return count.ok and count.stdout.strip() not in ('', '0')


ALFRED_QUIT_SECONDS = 15


def quit_alfred() -> bool:
    """Ask Alfred to quit as Cmd-Q would, and wait until it has.

    Through NSRunningApplication rather than an Apple Event, which macOS gates
    behind an Automation prompt. Alfred writes `prefs.json` on its way out, so the
    wait is what keeps that write from landing after this repair's.
    """
    jxa(
        f'ObjC.import("AppKit"); const running = $.NSRunningApplication.runningApplicationsWithBundleIdentifier("{ALFRED}");'
        ' for (let i = 0; i < running.count; i++) running.objectAtIndex(i).terminate; ""'
    )
    deadline = time.monotonic() + ALFRED_QUIT_SECONDS
    while alfred_running():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.25)
    return True


def newest_file(directory: Path) -> float:
    return max((path.stat().st_mtime for path in directory.rglob('*') if path.is_file()), default=0.0)


def point_alfred_at_icloud() -> Result:
    """Quit Alfred, write the folder into `prefs.json`, and start it again.

    Alfred rewrites `prefs.json` as it quits, so a write while it runs is lost.
    Each Mac's hotkey, appearance and features sit in `preferences/local/<localhash>`
    inside the synced folder. A Mac Alfred has never seen has none, so the most
    recently changed Mac's are copied for it, and every Mac starts alike.
    """
    prefs = read_alfred_prefs()
    if prefs is None or not prefs.get('localhash'):
        return Result(False, 'Alfred has not written prefs.json yet', kind=Kind.PREREQUISITE_MISSING, refused=True)
    version = alfred_major_version()
    if version is None:
        return Result(False, "Alfred's Info.plist gave no version", kind=Kind.PREREQUISITE_MISSING, refused=True)
    synced = icloud_alfred_preferences()
    running = alfred_running()
    if running and not quit_alfred():
        return Result(False, f'Alfred was still running {ALFRED_QUIT_SECONDS}s after being asked to quit', kind=Kind.COMMAND_FAILED)

    local = synced / 'preferences' / 'local'
    mine = local / str(prefs['localhash'])
    others = sorted((path for path in local.glob('*') if path.is_dir() and path != mine), key=newest_file)
    copied = ''
    if not mine.exists() and others:
        shutil.copytree(others[-1], mine)
        copied = f', with the hotkey and appearance of {others[-1].name[:8]}'

    folders = prefs.get('syncfolders')
    pointed = {
        **prefs,
        'current': str(synced),
        'syncfolders': {**(folders if isinstance(folders, dict) else {}), version: alfred_sync_folder(synced)},
    }
    (alfred_support() / 'prefs.json').write_text(json.dumps(pointed, indent=2) + '\n')
    if running and not kept_after_launch(synced, version):
        return Result(
            False,
            'Alfred set its folder back to the local one at launch. Syncing needs the Powerpack:'
            ' activate it in Alfred Preferences → Powerpack, then apply again',
            kind=Kind.PREREQUISITE_MISSING,
        )
    return Result(True, f'Alfred reads {paths.under_home(synced)}{copied}', kind=Kind.APPLIED)


ALFRED_SETTLE_SECONDS = 10


def kept_after_launch(synced: Path, version: str) -> bool:
    """Start Alfred again and watch whether it keeps the folder.

    Syncing is a Powerpack feature, per Alfred's sync help, so an Alfred without
    one is expected to set `current` back to its local folder.
    """
    run(['open', '-b', ALFRED], output=Output.QUIET)
    deadline = time.monotonic() + ALFRED_SETTLE_SECONDS
    while time.monotonic() < deadline:
        if not alfred_pointed_at(read_alfred_prefs() or {}, synced, version):
            return False
        time.sleep(0.5)
    return True


SPOTLIGHT_SHORTCUTS: Shortcuts = {
    '64': ('Show Spotlight search', [32, 49, 1048576]),
    '65': ('Show Finder search window', [32, 49, 1572864]),
}
"""macOS's two search shortcuts, cmd+space and cmd+option+space, by their ids in AppleSymbolicHotKeys."""

MODIFIER_KEYS = 0x1E0000
"""Shift, control, option and command, the bits that Alfred's hotkey and AppleSymbolicHotKeys share."""

ALFRED_DEFAULT_HOTKEY = (49, 524288)
"""option+space, which Alfred answers until its hotkey preferences name another."""


def alfred_hotkey() -> tuple[int, int]:
    """The key code and modifiers of Alfred's hotkey, read from the folder that `prefs.json` points Alfred at."""
    prefs = read_alfred_prefs() or {}
    local = Path(str(prefs.get('current', ''))) / 'preferences' / 'local' / str(prefs.get('localhash', ''))
    with contextlib.suppress(OSError, ValueError, KeyError, TypeError, AttributeError, plistlib.InvalidFileException):
        held = plistlib.loads((local / 'hotkey' / 'prefs.plist').read_bytes())['default']
        return int(held['key']), int(held['mod']) & MODIFIER_KEYS
    return ALFRED_DEFAULT_HOTKEY


def shortcuts_on_alfred_hotkey(domain: dict[str, object]) -> Shortcuts:
    """Each search shortcut on Alfred's chord, read from its entry where macOS holds one."""
    key, modifiers = alfred_hotkey()
    entries = domain.get('AppleSymbolicHotKeys')
    entries = entries if isinstance(entries, dict) else {}
    colliding: Shortcuts = {}
    for shortcut, (label, parameters) in SPOTLIGHT_SHORTCUTS.items():
        held = entries.get(shortcut)
        value = held.get('value') if isinstance(held, dict) else None
        chord = value.get('parameters') if isinstance(value, dict) else None
        chord = chord if isinstance(chord, list) and len(chord) == 3 else parameters
        if (chord[1], chord[2] & MODIFIER_KEYS) == (key, modifiers):
            colliding[shortcut] = (label, parameters)
    return colliding


def alfred_hotkey_free() -> State:
    """Whether macOS leaves Alfred's hotkey to Alfred.

    The synced preferences give Alfred cmd+space, which Spotlight also answers
    by default, so one press opens both.
    """
    if not app_installed(ALFRED):
        return State(Verdict.MATCHED, 'Alfred is not installed')
    domain = symbolic_hotkeys()
    if domain is None:
        return State(Verdict.UNKNOWN, f'defaults export {SYMBOLIC_HOTKEYS} printed no plist', repair=Repair.NONE)
    taken = shortcuts_on(shortcuts_on_alfred_hotkey(domain), domain)
    if not taken:
        return State(Verdict.MATCHED)
    return State(Verdict.STALE, f"{', '.join(taken)} also answers Alfred's hotkey, so one press opens both")


def free_alfred_hotkey() -> Result:
    domain = symbolic_hotkeys()
    if domain is None:
        return Result(False, f'defaults export {SYMBOLIC_HOTKEYS} printed no plist, so nothing was written', kind=Kind.COMMAND_FAILED)
    colliding = shortcuts_on_alfred_hotkey(domain)
    if not colliding:
        return Result(True, "no macOS search shortcut shares Alfred's hotkey", kind=Kind.UNCHANGED)
    labels = ', '.join(label for label, _ in colliding.values())
    return turn_off_shortcuts(colliding, f"{labels} is off, which leaves Alfred's hotkey to Alfred")


# ─────────────────────────────────────────────────────────────────────────────
# theme and font: something on screen, changing on its schedule, its history synced
# ─────────────────────────────────────────────────────────────────────────────

APPLIED_FIELD = {'theme': 'id', 'font': 'family'}
"""The field each CLI's `current show --json` leaves null until something is applied."""


def cli_json(cli: str, *verb: str) -> dict[str, object] | None:
    read = run([cli, *verb, '--json'], output=Output.QUIET)
    if not read.ok:
        return None
    with contextlib.suppress(ValueError):
        held = json.loads(read.stdout)
        return held if isinstance(held, dict) else None
    return None


def needs_update(cli: str, verb: str) -> State:
    return State(
        Verdict.UNKNOWN, f'{cli} {verb} --json printed no JSON; `{cli} update` installs the release that prints it', repair=Repair.NONE
    )


CURATED_INSTALL = {'font': (('install', '--check'), ('install',))}
"""Where a CLI installs what it applies apart from itself: the read whose `--json` counts
the missing ones, and the verb that installs them. A font applied before its files
exist leaves each terminal on its fallback face."""


def curated_missing(cli: str) -> int | None:
    """How many curated items are not installed, or None where the CLI printed no count."""
    if cli not in CURATED_INSTALL:
        return 0
    check, _ = CURATED_INSTALL[cli]
    missing = (cli_json(cli, *check) or {}).get('missing')
    return missing if isinstance(missing, int) else None


def on_schedule(cli: str) -> Callable[[], State]:
    """A fresh install applies nothing, and the schedule changes it only at its next
    turn, hours away. Until then every program it themes shows its stock look."""

    def observe() -> State:
        if not shutil.which(cli):
            return State(Verdict.MATCHED, f'{cli} is not installed')
        current = cli_json(cli, 'current', 'show')
        if current is None:
            return needs_update(cli, 'current show')
        schedule = cli_json(cli, 'schedule', 'status')
        if schedule is None:
            return needs_update(cli, 'schedule status')
        missing = curated_missing(cli)
        if missing is None:
            return needs_update(cli, ' '.join(CURATED_INSTALL[cli][0]))
        wrong = []
        if missing:
            wrong.append(f'{missing} curated {cli}s are not installed')
        if current.get(APPLIED_FIELD[cli]) is None:
            wrong.append(f'no {cli} is applied')
        if schedule.get('supervisor') is not None and schedule.get('on') is not True:
            wrong.append(f'the {cli} schedule is off')
        if not wrong:
            return State(Verdict.MATCHED)
        return State(Verdict.MISSING, ', and '.join(wrong))

    return observe


def put_on_schedule(cli: str) -> Callable[[], Result]:
    def repair() -> Result:
        if not shutil.which(cli):
            return Result(
                False, f'{cli} is not installed, and the stage that installs it has not run', kind=Kind.PREREQUISITE_MISSING, refused=True
            )
        done = []
        missing = curated_missing(cli)
        if missing:
            _, install = CURATED_INSTALL[cli]
            installed = run([cli, *install], output=Output.QUIET)
            if not installed.ok:
                verb = ' '.join([cli, *install])
                return Result(False, f'{verb} exited {installed.returncode}: {installed.transcript.strip()}', kind=Kind.COMMAND_FAILED)
            done.append(f'installed {missing} curated {cli}s')
        if (cli_json(cli, 'current', 'show') or {}).get(APPLIED_FIELD[cli]) is None:
            applied = run([cli, 'random'], output=Output.QUIET)
            if not applied.ok:
                return Result(False, f'{cli} random exited {applied.returncode}: {applied.transcript.strip()}', kind=Kind.COMMAND_FAILED)
            done.append(f'applied a {cli} at random')
        schedule = cli_json(cli, 'schedule', 'status') or {}
        if schedule.get('supervisor') is not None and schedule.get('on') is not True:
            started = run([cli, 'schedule', 'on'], output=Output.QUIET)
            if not started.ok:
                return Result(
                    False, f'{cli} schedule on exited {started.returncode}: {started.transcript.strip()}', kind=Kind.COMMAND_FAILED
                )
            done.append(f'turned the {cli} schedule on')
        return Result(True, ', and '.join(done) or 'nothing to change', kind=Kind.APPLIED if done else Kind.UNCHANGED)

    return repair


def history_synced(cli: str) -> Callable[[], State]:
    """Sync is what lets `random` and `rank` weigh what every machine has shown."""

    def observe() -> State:
        if not shutil.which(cli):
            return State(Verdict.MATCHED, f'{cli} is not installed')
        status = cli_json(cli, 'sync', 'status')
        if status is None:
            return needs_update(cli, 'sync status')
        if status.get('enabled') is True:
            return State(Verdict.MATCHED)
        if status.get('development') is True:
            return State(Verdict.MATCHED, f'{cli} runs from a development checkout, which never syncs')
        if status.get('initialized') is True:
            return State(Verdict.STALE, f'{cli} sync is set up and turned off, so this machine shares no history')
        return State(Verdict.MISSING, f'{cli} sync is not set up, so this machine shares no history')

    return observe


def sync_history(cli: str) -> Callable[[], Result]:
    """`sync init` looks up the shared gist by its description in the account `gh`
    is logged in to. It creates one only where that account holds none."""

    def repair() -> Result:
        if not shutil.which(cli):
            return Result(
                False, f'{cli} is not installed, and the stage that installs it has not run', kind=Kind.PREREQUISITE_MISSING, refused=True
            )
        if not run(['gh', 'auth', 'status'], output=Output.QUIET).ok:
            return Result(False, 'gh is not logged in, so no gist can be found or made', kind=Kind.PREREQUISITE_MISSING, refused=True)
        verb = 'on' if (cli_json(cli, 'sync', 'status') or {}).get('initialized') is True else 'init'
        synced = run([cli, 'sync', verb], output=Output.QUIET)
        if not synced.ok:
            return Result(False, f'{cli} sync {verb} exited {synced.returncode}: {synced.transcript.strip()}', kind=Kind.COMMAND_FAILED)
        return Result(True, f'{cli} history syncs through its gist', kind=Kind.APPLIED)

    return repair


# ─────────────────────────────────────────────────────────────────────────────
# The table
# ─────────────────────────────────────────────────────────────────────────────

Observer = Callable[['MachineContext'], State]
Applier = Callable[[Escalates, 'MachineContext'], Result]
"""One signature for every row, so the resource never has to ask which kind a row
is. The adapters below hand each row only what it reads."""


def anywhere(observe_row: Callable[[], State]) -> Observer:
    """A row whose state reads the same whichever run asks."""

    def observe_it(_session: MachineContext) -> State:
        return observe_row()

    return observe_it


def unprivileged(repair_row: Callable[[], Result]) -> Applier:
    """A row that needs neither root nor the run to converge."""

    def run_it(_privilege: Escalates, _session: MachineContext) -> Result:
        return repair_row()

    return run_it


def escalating(repair_row: Callable[[Escalates], Result]) -> Applier:
    """A row that needs root and not the run."""

    def run_it(privilege: Escalates, _session: MachineContext) -> Result:
        return repair_row(privilege)

    return run_it


STEPS: dict[str, tuple[Observer, Applier]] = {
    'check-schedule': (
        lambda session: schedule.observe(session.machine),
        lambda _privilege, session: schedule.apply(session.machine),
    ),
    'library-visible': (anywhere(library_visible), unprivileged(show_library)),
    'screenshot-directory': (anywhere(screenshots_exist), unprivileged(make_screenshots)),
    'xcode-license': (anywhere(xcode_license), escalating(accept_xcode_license)),
    'xcode-developer-directory': (anywhere(xcode_ready), escalating(select_xcode)),
    'xcode-ios-platform': (anywhere(ios_platform), escalating(download_ios_platform)),
    'orbstack-docker-plugins': (anywhere(orbstack_plugins), unprivileged(add_orbstack_plugins)),
    'windows-fonts': (anywhere(windows_fonts), unprivileged(write_fontconfig)),
    'windows-terminal-resize-keys': (anywhere(windows_terminal_resize_keys), unprivileged(unbind_windows_terminal_resize_keys)),
    'git-template-hooks': (anywhere(git_template_hooks), unprivileged(write_git_template_hooks)),
    'usr-local-go-removed': (anywhere(usr_local_go_removed), escalating(remove_usr_local_go)),
    'docker-prune-units-removed': (anywhere(docker_prune_units_removed), escalating(remove_docker_prune_units)),
    'psql-linked': (anywhere(psql_linked), unprivileged(link_psql)),
    'port-selections': (anywhere(port_selections), escalating(select_ports)),
    'etc-hosts-sudo-grant': (anywhere(hosts_write_granted), escalating(grant_hosts_write)),
    'startup-chime-muted': (anywhere(startup_chime_muted), escalating(mute_startup_chime)),
    'vivaldi-default-browser': (anywhere(vivaldi_default_browser), unprivileged(make_vivaldi_default_browser)),
    'macos-shortcuts-off-terminal-keys': (anywhere(terminal_keys_free), unprivileged(free_terminal_keys)),
    'background-item-alerts-off': (anywhere(background_item_alerts_off), unprivileged(offer_alerts_profile)),
    'vivaldi-extensions-profile': (
        lambda session: vivaldi_extensions_profile(session.catalog),
        lambda _privilege, session: offer_vivaldi_extensions_profile(session.catalog),
    ),
    'alfred-preferences-synced': (anywhere(alfred_synced), unprivileged(point_alfred_at_icloud)),
    'macos-shortcuts-off-alfred-hotkey': (anywhere(alfred_hotkey_free), unprivileged(free_alfred_hotkey)),
    'theme-on-schedule': (anywhere(on_schedule('theme')), unprivileged(put_on_schedule('theme'))),
    'font-on-schedule': (anywhere(on_schedule('font')), unprivileged(put_on_schedule('font'))),
    'theme-history-synced': (anywhere(history_synced('theme')), unprivileged(sync_history('theme'))),
    'font-history-synced': (anywhere(history_synced('font')), unprivileged(sync_history('font'))),
}
"""Every `steps` row, and the pair of functions that answers for it."""


def observe(entry_name: str, session: MachineContext) -> State:
    if entry_name not in STEPS:
        return State(Verdict.UNKNOWN, f'no function in providers/steps.py for {entry_name}', repair=Repair.NONE)
    return STEPS[entry_name][0](session)


def apply(entry_name: str, privilege: Escalates, session: MachineContext) -> Result:
    if entry_name not in STEPS:
        return Result(False, f'no function in providers/steps.py for {entry_name}', kind=Kind.DECLARATION_INVALID)
    return STEPS[entry_name][1](privilege, session)
