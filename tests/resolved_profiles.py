"""A Machine resolved from a platform bundle and the keys a case names, read against a base tree.

Base holds no box's profile, so a test asking what a kind of box gets states the
box here: its platform, and the tool sets and lists its profile would name.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from dotfiles import machine as machines
from dotfiles import paths
from dotfiles import profile as profiles


def resolved(
    platform: str | Mapping[str, str], *, machine: str = 'box', base: Path | None = None, home: Path | None = None, **declared: Any
) -> machines.Machine:
    """One profile, written out in the call, composed with the base's tool sets and flags."""
    root = base or paths.repo_root()
    source = f'{machine}.yml'
    loaded = profiles.from_mapping(
        {'schema_version': profiles.SCHEMA_VERSION, 'machine': machine, 'platform': platform, **declared}, source
    )
    return machines.load(loaded, root, source=Path(source), home=home or root)


def desk(platform: str, **declared: Any) -> machines.Machine:
    """A workstation as its profile declares one: every system package, and the development tool set."""
    return resolved(platform, machine=f'{platform}-desk', system_packages=True, tool_sets=['software-development'], **declared)
