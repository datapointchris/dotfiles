"""Removing a copy that a declared entry's `supersedes` names, or that `packages.yml`'s `retired` list names.

The removal this repo performs on a plain `apply`. The declared copy is already
installed, and the row naming the other one is the decision to replace it, so
nothing is left for a run to judge. A `retired` row is the decision to remove a
copy with nothing in its place. Every other second copy on PATH is reported and
left alone.
"""

from __future__ import annotations

import json
import shlex
import shutil
from collections.abc import Callable
from pathlib import Path

from dotfiles import paths
from dotfiles import processes
from dotfiles.diagnose import Removal
from dotfiles.evidence import uv_tool_entrypoints
from dotfiles.privilege import Escalates
from dotfiles.processes import Output
from dotfiles.providers import Kind
from dotfiles.providers import Result
from dotfiles.providers import bin_dir
from dotfiles.providers import bootstrap
from dotfiles.providers import gotool
from dotfiles.providers import npm
from dotfiles.providers import syspkg

UNINSTALL: dict[str, tuple[str, ...]] = {
    'cargo': ('cargo', 'uninstall'),
    'npm': ('npm', 'uninstall', '-g'),
    'uv': ('uv', 'tool', 'uninstall'),
}
"""How each user-space installer removes one package. A system manager's is
`syspkg.UNINSTALL`."""

PLACED: dict[str, Callable[[], Path]] = {'go': gotool.gobin, 'release': bin_dir}
"""Where each installer that keeps no receipt writes a binary. Its copy is a file
there, and removing it is deleting that file."""

LISTED = ('cask', 'mas')
"""The installers whose retired copy is found where the installer records it:
a cask by its Caskroom directory, an App Store app by its id in `mas list`."""

CASKROOMS = tuple(prefix.parent / 'Caskroom' for prefix in bootstrap.BREW_PREFIXES)
"""Where Homebrew keeps each installed cask's directory, which its uninstall deletes."""

UV_ENVIRONMENT = 'uv-environment'
"""The mechanism of a uv tool whose executable's path the entry's own install has
taken. Deleting its environment removes the tool, because uv's uninstall deletes
whatever stands at each path its receipt lists, the entry's file included."""


def placed(installer: str, binary: str) -> Removal | None:
    """The copy a `go:` or `release:` row names, where one is on disk.

    A plain file only. `~/.local/bin` also holds uv's links and the links this
    repo deploys from `apps/`, and neither is a binary a release wrote.
    """
    path = PLACED[installer]() / binary
    if path.is_symlink() or not path.is_file():
        return None
    return Removal(installer, f'rm {paths.under_home(path, Path.home())}', binary, path=str(path))


def under_former_name(installer: str, name: str, keep: str = '') -> Removal | None:
    """The copy a row names, where one is here and removing it leaves `keep`, the entry's own executable.

    A `go:` or `release:` row names a file, so a row naming `keep` names the file
    the entry just installed. A `uv:` row names a tool by its package, as uv's
    receipt does, and uv's uninstall deletes every executable that receipt lists.
    So a receipt listing `keep` names the tool's environment instead, once no path
    it lists is still uv's link into it. While one is, the entry's install has not
    taken that path, and the row names nothing. Asking the receipt also leaves
    alone any other program of the same name, such as one a system package
    installs. A `retired` row has no entry, so it keeps nothing.
    """
    if installer in PLACED:
        return None if name == keep else placed(installer, name)
    if installer != 'uv' or not (links := uv_tool_entrypoints(name)):
        return None
    if all(link.name != keep for link in links):
        return Removal('uv', f'uv tool uninstall {name}', name, path=str(links[0]))
    environment = paths.uv_tool_dir() / name
    if any(link.is_symlink() and link.resolve().is_relative_to(environment.resolve()) for link in links):
        return None
    return Removal(UV_ENVIRONMENT, f'rm -r {paths.under_home(environment, Path.home())}', name, path=str(environment))


def listed(installer: str, name: str) -> Removal | None:
    """The copy a `cask:` or `mas:` retired row names, where this Mac holds one."""
    if installer == 'cask':
        room = next((root / name for root in CASKROOMS if (root / name).is_dir()), None)
        return Removal(installer, f'{syspkg.REMOVE[installer]} {name}', name, path=str(room)) if room else None
    app = app_store_path(name)
    return Removal(installer, f'{syspkg.REMOVE[installer]} {name}', name, path=app) if app else None


def app_store_path(app_id: str) -> str:
    """Where the App Store app with this id is installed, or '' where mas lists no such app."""
    if not shutil.which('mas'):
        return ''
    found = processes.run(['mas', 'list', '--json', app_id], output=Output.QUIET)
    if not found.ok:
        return ''
    for line in found.stdout.splitlines():
        try:
            app = json.loads(line)
        except ValueError:
            continue
        if isinstance(app, dict) and str(app.get('adamID')) == app_id and app.get('path'):
            return str(app['path'])
    return ''


def removable(removal: Removal) -> bool:
    """Whether a copy came from an installer this module can remove it with."""
    return bool(removal.package) and (
        removal.mechanism in UNINSTALL
        or removal.mechanism in syspkg.UNINSTALL
        or removal.mechanism in PLACED
        or removal.mechanism == UV_ENVIRONMENT
    )


def argv(removal: Removal) -> list[str]:
    """The command `uninstall` runs for a copy."""
    if removal.mechanism in PLACED:
        return ['rm', removal.path]
    if removal.mechanism == UV_ENVIRONMENT:
        return ['rm', '-r', removal.path]
    table = syspkg.UNINSTALL if removal.mechanism in syspkg.UNINSTALL else UNINSTALL
    return [*table[removal.mechanism], removal.package]


def environment(removal: Removal) -> dict[str, str] | None:
    """What the command's environment adds, which can change what it removes."""
    if removal.mechanism == 'npm':
        # The prefix `npm.install` wrote to, which no npmrc may be there yet to name.
        return {'NPM_CONFIG_PREFIX': str(npm.prefix())}
    return None


def command_line(removal: Removal) -> str:
    """The removal as a person would type it, for a row or a failure to show."""
    assignments = [f'{name}={value}' for name, value in (environment(removal) or {}).items()]
    typed = shlex.join([*assignments, *argv(removal)])
    return f'sudo {typed}' if removal.mechanism in syspkg.REMOVES_AS_ROOT else typed


def remove(removal: Removal, privilege: Escalates) -> Result:
    """Take one superseded copy off the machine with the installer that put it there.

    Done once the copy is gone, whatever the installer exited with: brew exits 0
    from an uninstall it refused. A copy already gone is done without running it.
    A stale entry plans its reinstall and this removal side by side, and the
    reinstall removes the copy first.

    A Homebrew service is stopped first, because `brew uninstall` leaves its daemon
    running. The unit the entry declares is not: the entry is installed, so that unit
    supervises the replacement.
    """
    if removal.path and not Path(removal.path).exists(follow_symlinks=False):
        return Result(True, f'{removal.mechanism}: {removal.path} already gone', kind=Kind.UNCHANGED)
    syspkg.stop_service(removal.mechanism, removal.package, unit='')
    removed = uninstall(removal, privilege)
    if removed.ok and Path(removal.path).exists(follow_symlinks=False):
        return Result(False, f'{command_line(removal)} exited 0 and left {removal.path} in place', kind=Kind.COMMAND_FAILED)
    return removed


def uninstall(removal: Removal, privilege: Escalates) -> Result:
    if removal.mechanism in PLACED:
        try:
            Path(removal.path).unlink()
        except OSError as error:
            return Result(False, f'{command_line(removal)} failed: {error}', kind=Kind.COMMAND_FAILED)
        return Result(True, f'{removal.mechanism}: removed {removal.path}', kind=Kind.APPLIED)
    if removal.mechanism == UV_ENVIRONMENT:
        try:
            shutil.rmtree(removal.path)
        except OSError as error:
            return Result(False, f'{command_line(removal)} failed: {error}', kind=Kind.COMMAND_FAILED)
        return Result(True, f'uv: removed {removal.package} and left its executable path to the entry', kind=Kind.APPLIED)
    if removal.mechanism in syspkg.UNINSTALL:
        return syspkg.uninstall(removal.mechanism, [removal.package], privilege)
    completed = processes.run(argv(removal), env=environment(removal), output=Output.QUIET)
    if completed.ok:
        return Result(True, f'{removal.mechanism}: removed {removal.package}', kind=Kind.APPLIED)
    return Result(False, f'{command_line(removal)} exited {completed.returncode}: {completed.transcript.strip()}', kind=Kind.COMMAND_FAILED)
