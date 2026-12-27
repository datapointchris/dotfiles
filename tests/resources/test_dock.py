"""The Dock's apps, read back from the same domain export that `apply` writes."""

from __future__ import annotations

import plistlib
from pathlib import Path
from typing import Any

import pytest

from dotfiles import catalog
from dotfiles.processes import Completed
from dotfiles.providers import dock
from dotfiles.resources import Verdict


class Store:
    """A `com.apple.dock` that `defaults import` replaces, as the real one is replaced."""

    name = 'com.apple.dock'

    def __init__(self, contents: dict[str, Any]) -> None:
        self.contents = contents

    def export(self) -> dict[str, Any]:
        return dict(self.contents)


def test_apply_writes_the_listed_apps_that_observe_then_reads_as_matched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Apple's Dock reads stale, naming what it holds and lacks. After an apply, the
    Dock keeps its other keys, holds no folder stack, and leaves out an app that this
    Mac lacks."""
    mail, ghostty = tmp_path / 'Mail.app', tmp_path / 'Ghostty.app'
    mail.mkdir()
    ghostty.mkdir()
    store = Store(
        {
            'tilesize': 90,
            dock.APPS: [dock.tile(mail), {'tile-data': {}, 'tile-type': 'spacer-tile'}],
            dock.FOLDERS: [{'tile-type': 'directory-tile'}],
        }
    )
    ran: list[list[str]] = []

    def run(argv: list[str], **_: object) -> Completed:
        ran.append(argv)
        if argv[:2] == ['defaults', 'import']:
            store.contents = plistlib.loads(Path(argv[3]).read_bytes())
        return Completed(tuple(argv), 0, '')

    monkeypatch.setattr(dock, 'DOCK', store)
    monkeypatch.setattr(dock, 'run', run)
    entry = catalog.MacosDock(name='apps', apps=(str(mail), str(ghostty), str(tmp_path / 'Missing.app')))

    before = dock.observe(entry)
    assert (before.verdict, before.detail) == (Verdict.STALE, 'the Dock holds a spacer; lacks Ghostty; holds 1 folder stack(s)')

    assert dock.apply(entry).ok
    assert [argv[0] for argv in ran] == ['defaults', 'killall']
    assert (store.contents['tilesize'], store.contents[dock.FOLDERS]) == (90, [])
    assert dock.observe(entry).verdict is Verdict.MATCHED
