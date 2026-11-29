"""A machine manifest rewritten as a profile, under the names that say what each key switches on.

A manifest's feature switches each gated rows under a name that told a reader
nothing about them, so a profile names the rows instead. Four keys and one axis
take new names, five tool sets take new names, and the trust and capacity axes
leave. The tables below are that rename, and a key outside them is refused rather
than carried across unread.

It reads one manifest file and nothing else, so it converts a manifest from any
commit, with or without a checkout. Every value it writes then goes through the
profile's own reader, so a converted profile is held to the rules that a written
one is.
"""

from __future__ import annotations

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
"""Each feature switch, and the rows it gated, by section. The row `desk-nudge`
takes the name `doit-next-task-nudge`, which says what it nudges toward."""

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

    if problems:
        raise profile.ProfileError(source, problems)
    return profile.from_mapping(written, source)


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
