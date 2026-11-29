"""A machine manifest rewritten as a profile, under the names that say what each key switches on.

A manifest's feature switches each gated rows under a name that told a reader
nothing about them, so a profile names the rows instead. The tables below carry
each renamed key, axis and tool set, and any other key is refused. The trust and
capacity axes leave. What `network_trust: fleet` selected moves into an overlay, so
a manifest with that value converts only with an overlay named.

It reads one manifest file and nothing else, so it converts a manifest from any
commit, with or without a checkout. Its tables are therefore its own record of the
manifest's vocabulary, and none is read from the catalog. Every value it writes
then goes through the profile's own reader, so a converted profile is held to the
rules that a written one is.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from collections.abc import Sequence
from typing import Any

from dotfiles import profile

SWITCHED_ROWS: dict[str, dict[str, tuple[str, ...]]] = {
    'primary_workstation': {'user_timers': ('exemplar-pull', 'indy-index', 'worker-health')},
    'desk_runner': {'systemd_units': ('fleet-desk-runner.service',)},
    'desk_nudge': {'user_services': ('doit-next-task-nudge',)},
    'configure_zsh': {'login_shell': ('zsh',), 'managed_files': ('zdotdir',)},
}
"""Each feature switch, and the rows it gated, by section, under the names the profile gives those rows."""

RENAMED_KEYS = {'auth': 'logged_in_clis', 'flatpak': 'flatpak_apps', 'profiles': 'tool_sets'}

RENAMED_TOOL_SETS = {
    'shell': 'interactive-shell',
    'workstation': 'software-development',
    'workstation-clis': 'software-development-clis',
    'fleet-shell': 'fleet-member',
    'fleet-clis': 'every-published-cli',
}
"""`fleet-shell` folds into `fleet-member`, so a manifest naming both names it once."""

KEPT_KEYS = frozenset(
    {
        'platform',
        'deploy_by_copy',
        'nvim_plugins',
        'shell_plugins',
        'tmux_plugins',
        'yazi_plugins',
        'flags',
        'check_schedule',
        'github_releases',
        'custom_installers',
        'cargo_packages',
        'winget_packages',
        'go_tools',
        'npm_globals',
        'uv_tools',
        'git_uv_tools',
    }
)
"""Manifest keys that a profile carries under the same name and the same value."""

VIRTUALIZATION_OF_HOST = {'native': 'none', 'wsl': 'wsl'}

RETIRED_AXES = frozenset({'network_trust', 'capacity'})
"""Every box with a profile is a workstation, and an overlay carries what trust selected."""

FLEET_TRUSTED_BUNDLES = frozenset({'macos', 'archlinux', 'linux'})
"""The platform bundles that set `network_trust: fleet`."""

TOP_LEVEL_KEY = re.compile(r'^([A-Za-z_][A-Za-z0-9_-]*)\s*:')


def converted(
    manifest: Any,
    *,
    source: str,
    machine: str = '',
    fallback_machine: str = '',
    overlays: Sequence[str] = (),
) -> profile.Profile:
    """The profile that a manifest becomes, or a refusal naming `source` and every key it cannot carry.

    `machine` is a name the caller gave, which has to agree with the manifest's own.
    `fallback_machine` is the file's stem, which names a manifest that omits `machine:`.
    """
    if not isinstance(manifest, Mapping):
        raise profile.ProfileError(source, [f'is {profile.described(manifest)}, where a manifest mapping is expected'])

    problems: list[str] = []
    written: dict[str, Any] = {'schema_version': profile.SCHEMA_VERSION}

    named = manifest.get('machine')
    if machine and named and machine != named:
        problems.append(f'names machine {named}, and --machine names {machine}')
    if not (written_machine := named or machine or fallback_machine):
        problems.append('names no machine; --machine names one')
    written['machine'] = written_machine

    if 'platform' in manifest and 'coordinates' in manifest:
        problems.append('declares both a platform and coordinates, so no one platform can be written')

    for key, value in manifest.items():
        if key == 'machine' or value is None:
            continue
        if key == 'coordinates':
            written['platform'] = platform_axes(value)
        elif key == 'profiles':
            written['tool_sets'] = renamed_tool_sets(value)
        elif key == 'system_packages':
            converted_system_packages(value, written, problems)
        elif key in SWITCHED_ROWS:
            switched_on(key, value, written, problems)
        elif key in RENAMED_KEYS:
            written[RENAMED_KEYS[key]] = value
        elif key in KEPT_KEYS:
            written[key] = value
        else:
            problems.append(f'declares {key}, which no profile key carries')

    if overlays:
        written['overlays'] = list(overlays)
    elif trusted_by_fleet(manifest):
        problems.append(
            'declares network_trust: fleet, and a profile carries what that value selected only through an overlay; '
            '--overlay names the overlay that holds it'
        )

    if problems:
        raise profile.ProfileError(source, problems)
    return profile.from_mapping(written, source)


def trusted_by_fleet(manifest: Mapping[str, Any]) -> bool:
    """Whether the manifest's platform bundle, or its coordinates written out, set `network_trust: fleet`."""
    coordinates = manifest.get('coordinates')
    if isinstance(coordinates, Mapping):
        return coordinates.get('network_trust') == 'fleet'
    platform = manifest.get('platform')
    return isinstance(platform, str) and platform in FLEET_TRUSTED_BUNDLES


def profile_key_of(key: str, value: Any) -> str:
    """The profile key that a manifest key becomes, or '' where it becomes none."""
    if key in SWITCHED_ROWS:
        return next(iter(SWITCHED_ROWS[key])) if value is True else ''
    if key == 'coordinates':
        return 'platform'
    if key == 'profiles':
        return 'tool_sets'
    if key in RENAMED_KEYS:
        return RENAMED_KEYS[key]
    return key if key in KEPT_KEYS or key in {'machine', 'system_packages'} else ''


def carried_comments(text: str, manifest: Mapping[str, Any]) -> dict[str, list[str]]:
    """The comment block above each top-level manifest key, keyed by the profile key it becomes.

    A block is the column-0 comment lines just above a key, with blank lines inside
    it kept. A comment inside a value, and one above a key that becomes nothing, is
    left behind.
    """
    carried: dict[str, list[str]] = {}
    pending: list[str] = []
    for line in text.splitlines():
        if line.startswith('#') or (pending and not line.strip()):
            pending.append(line.rstrip())
            continue
        if (found := TOP_LEVEL_KEY.match(line)) and (key := profile_key_of(found[1], manifest.get(found[1]))):
            while pending and not pending[-1]:
                pending.pop()
            if pending:
                carried.setdefault(key, []).extend(pending)
        pending = []
    return carried


def platform_axes(coordinates: Any) -> Any:
    """The four axes that a profile keeps, with `host` written as `virtualization`."""
    if not isinstance(coordinates, Mapping):
        return coordinates
    axes: dict[str, Any] = {}
    for axis, value in coordinates.items():
        if axis in RETIRED_AXES:
            continue
        if axis == 'host':
            axes['virtualization'] = VIRTUALIZATION_OF_HOST.get(value, value)
        else:
            axes[axis] = value
    return axes


def renamed_tool_sets(names: Any) -> Any:
    """Each tool set under its new name, once each, in the order the manifest gave them."""
    if not isinstance(names, list):
        return names
    renamed: list[Any] = []
    for name in names:
        new = RENAMED_TOOL_SETS.get(name, name) if isinstance(name, str) else name
        if new not in renamed:
            renamed.append(new)
    return renamed


def converted_system_packages(value: Any, written: dict[str, Any], problems: list[str]) -> None:
    """`workstation` and `true` install every row, and `core` has no profile form.

    The `core` tier was the server manifest's alone, and a profile installs every
    system package row or none of them.
    """
    if value in ('workstation', True):
        written['system_packages'] = True
    elif value is False:
        written['system_packages'] = False
    elif value == 'core':
        problems.append('declares system_packages: core, a tier that no profile installs; a profile takes every system package or none')
    else:
        written['system_packages'] = value


def switched_on(switch: str, value: Any, written: dict[str, Any], problems: list[str]) -> None:
    """A switch set true names its rows. One set false names nothing."""
    if value is False:
        return
    if value is not True:
        problems.append(f'declares {switch} as {profile.described(value)}, where true or false is expected')
        return
    for section, rows in SWITCHED_ROWS[switch].items():
        listed = written.setdefault(section, [])
        listed.extend(row for row in rows if row not in listed)


def blank(*, machine: str, platform: str, overlays: Sequence[str] = (), source: str = 'the command line') -> profile.Profile:
    """A profile naming only the box, its platform bundle and its overlays, for a box with no manifest."""
    written: dict[str, Any] = {'schema_version': profile.SCHEMA_VERSION, 'machine': machine, 'platform': platform}
    if overlays:
        written['overlays'] = list(overlays)
    return profile.from_mapping(written, source)
