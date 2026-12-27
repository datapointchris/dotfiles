"""The Dock's apps, written from `macos_dock` and read back as state.

The Dock keeps its tiles in memory and writes them back to `com.apple.dock` at
its next change of its own. A write with no restart therefore shows nothing
until the next login, and the Dock may undo it before then. So the repair
restarts the Dock. A restart redraws the bar in about a second and loses no
work. `macos_defaults` restarts nothing, because the apps it would restart hold
a user's work.

A listed app missing from this Mac is left out of its Dock, so one list serves
every Mac. Paths are compared resolved, because the Dock stores Safari under its
Preboot cryptex path rather than the `/Applications` symlink.
"""

from __future__ import annotations

import plistlib
import tempfile
import urllib.parse
from pathlib import Path
from typing import Any

from dotfiles import catalog
from dotfiles.processes import Output
from dotfiles.processes import run
from dotfiles.providers import Kind
from dotfiles.providers import Result
from dotfiles.providers.macdefaults import Domain
from dotfiles.providers.sysconfig import State
from dotfiles.resources import Repair
from dotfiles.resources import Verdict

DOCK = Domain('com.apple.dock')
APPS = 'persistent-apps'
FOLDERS = 'persistent-others'

FILE_URL = 15
"""`_CFURLStringType` for a `file://` URL string, which is what the Dock writes for every app tile."""


def wanted(entry: catalog.MacosDock) -> list[Path]:
    """Each listed app installed on this Mac, resolved as the Dock stores it."""
    return [Path(app).resolve() for app in entry.apps if Path(app).is_dir()]


def tile_path(tile: object) -> Path | None:
    """Where a Dock tile's file URL points, or None for a spacer or any tile without one."""
    data = tile.get('tile-data') if isinstance(tile, dict) else None
    file_data = data.get('file-data') if isinstance(data, dict) else None
    url = file_data.get('_CFURLString') if isinstance(file_data, dict) else None
    if not isinstance(url, str):
        return None
    parts = urllib.parse.urlsplit(url)
    return Path(urllib.parse.unquote(parts.path)).resolve() if parts.scheme == 'file' else None


def tile(app: Path) -> dict[str, Any]:
    """One app's tile, holding only its URL. The Dock fills in the label, bookmark and id when it starts."""
    return {'tile-data': {'file-data': {'_CFURLString': f'{app.as_uri()}/', '_CFURLStringType': FILE_URL}}, 'tile-type': 'file-tile'}


def observe(entry: catalog.MacosDock) -> State:
    store = DOCK.export()
    if store is None:
        return State(Verdict.UNKNOWN, f'{DOCK.name} could not be read', repair=Repair.NONE)

    present = [tile_path(found) for found in store.get(APPS, [])]
    folders = store.get(FOLDERS, [])
    want = wanted(entry)
    if present == want and not folders:
        return State(Verdict.MATCHED)

    extra = [path.stem if path else 'a spacer' for path in present if path not in want]
    missing = [path.stem for path in want if path not in present]
    said = [
        *([f'holds {", ".join(extra)}'] if extra else []),
        *([f'lacks {", ".join(missing)}'] if missing else []),
        *([f'holds {len(folders)} folder stack(s)'] if folders else []),
    ]
    return State(Verdict.STALE, f'the Dock {"; ".join(said) or "holds its apps in another order"}')


def apply(entry: catalog.MacosDock) -> Result:
    """Import the Dock's domain with its apps replaced and its folder stacks emptied, then restart it.

    `defaults import` replaces the whole domain, so every other key is exported
    and written back beside the new arrays. That keeps the tile size, auto-hide
    and the rest that `macos_defaults` wrote.
    """
    store = DOCK.export()
    if store is None:
        return Result(False, f'{DOCK.name} could not be read, so its other keys could not be kept', kind=Kind.COMMAND_FAILED)
    apps = wanted(entry)
    store[APPS] = [tile(app) for app in apps]
    store[FOLDERS] = []

    with tempfile.NamedTemporaryFile(suffix='.plist') as written:
        written.write(plistlib.dumps(store))
        written.flush()
        imported = run(['defaults', 'import', DOCK.name, written.name], output=Output.QUIET)
    if not imported.ok:
        return Result(False, f'defaults import {DOCK.name}: {imported.transcript.strip()}', kind=Kind.COMMAND_FAILED)

    # Exits 1 where no Dock is running, as in a session with no GUI. That Dock reads the domain when it starts.
    run(['killall', 'Dock'], output=Output.QUIET)
    return Result(True, f'the Dock holds {", ".join(app.stem for app in apps)}', kind=Kind.APPLIED)
