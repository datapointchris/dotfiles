"""A box's profile, the tool sets it composes, and the flags its trees declare, read once into one object.

**What the machine subscribes to.** One `Subscription` per section says which
of its entries the machine takes: `true` means all, an empty list means none,
and a list means membership. It says the fourth state out loud: a section the
profile never mentions is *undeclared*, which is not the same as
declared-empty. No profile names `macos_casks` or `mas_apps`, and collapsing
the two states stops macOS installing casks at all.

**What the machine is.** The profile names the box and its platform, and every
flag's value is derived from them. Nothing is detected, because guessing is how
a wsl declaration once deployed the linux shell layer for a whole install.

**What the machine composes.** A profile names tool sets from base's
`install/tool-sets/` and from each overlay's, and a tool set may name more.
Puppet's roles and profiles is the pattern: the profile is the role, and says
what the box *is* (`profile.MACHINE_ONLY`), while each tool set carries tools
that several boxes share. Every tool set reached is merged into the profile
before a subscription is built, and `Machine.declarers` keeps which file
declared each name, so a plan row or a finding can say which file to edit. A
name may be declared once per box. Two files naming it is the copy tool sets
exist to remove, so the load refuses it rather than taking the union.

**What an opt-in row needs.** A `system.yml` row marked `opt_in: true` applies
only where the profile or a tool set names it under its section's key, as
`user_timers: [indy-index]`. `Machine.opted_in` answers that.
"""

from __future__ import annotations

import dataclasses as dc
import enum
import typing
from collections.abc import Mapping
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from dotfiles import catalog
from dotfiles import coordinates as axes
from dotfiles import paths
from dotfiles import profile as profiles
from dotfiles import settings
from dotfiles.catalog import DeclarationIssue
from dotfiles.refusal import Refusal

TOOL_SETS = Path('install') / 'tool-sets'
"""Where base and each overlay keep their tool sets."""

FLAGS = Path('install') / 'flags.yml'
"""Where base and each overlay declare their flags and required values."""


class MachineError(Refusal):
    """A profile or a tool set declares something no reader can consume, or omits something one needs."""

    def __init__(self, issues: tuple[DeclarationIssue, ...]) -> None:
        self.issues = issues
        super().__init__('\n'.join(str(issue) for issue in issues))


class Coverage(enum.Enum):
    ALL = enum.auto()
    NAMED = enum.auto()
    NONE = enum.auto()


class Spelling(enum.Enum):
    """How a profile expresses its interest in one catalog section."""

    NAMES = enum.auto()
    """A list of names; `true` for all of them, absent or empty for none."""

    GATE = enum.auto()
    """A boolean over the whole section — there is nothing to name individually."""

    WHOLESALE = enum.auto()
    """Not in the profile at all: the catalog is the declaration, and the
    coordinates decide whether this machine can have any of it."""

    DERIVED = enum.auto()
    """Not subscribed to at all: something else's presence decides. A machine gets
    the Go toolchain because it declared `go_tools`, which is why no profile
    boolean gates it."""


SUBSCRIPTIONS: dict[str, Spelling] = {
    'system_packages': Spelling.GATE,
    'github_releases': Spelling.NAMES,
    'custom_installers': Spelling.NAMES,
    'cargo_packages': Spelling.NAMES,
    'winget_packages': Spelling.NAMES,
    'go_tools': Spelling.NAMES,
    'npm_globals': Spelling.NAMES,
    'uv_tools': Spelling.NAMES,
    'git_uv_tools': Spelling.NAMES,
    'shell_plugins': Spelling.GATE,
    'tmux_plugins': Spelling.GATE,
    'yazi_plugins': Spelling.GATE,
    'flatpak_apps': Spelling.GATE,
    'macos_casks': Spelling.WHOLESALE,
    'mas_apps': Spelling.WHOLESALE,
    'runtimes': Spelling.DERIVED,
}
"""Every catalog section, and how a profile speaks for it under the section's own key.

A section missing from this table is a section no machine can ever subscribe to,
so the load asserts coverage rather than defaulting."""

FEATURES = ('nvim_plugins', 'deploy_by_copy')
"""Profile booleans that gate a mechanism with no row behind it — lazy.nvim
bootstrapping itself, and deploying the trees as copies on a box whose admin
policy refuses to create a symlink. A switch that gated rows is gone: the profile
names the rows instead, under `OPT_IN_SECTIONS`."""

OPT_IN_SECTIONS = tuple(catalog.SYSTEM_SECTIONS)
"""The `system.yml` sections whose `opt_in: true` rows a profile or tool set names under the section's key."""

COMPOSED_APART = ('overlays', 'tool_sets')
"""The list-typed profile keys that composition walks or stacks, rather than joins."""

LISTED_KEYS = tuple(
    name
    for name, hint in typing.get_type_hints(profiles.Profile).items()
    if typing.get_origin(hint) is tuple and name not in COMPOSED_APART
)
"""Keys whose value is a list of names, which composition joins across files: every tuple-typed `Profile` field but `COMPOSED_APART`."""


@dc.dataclass(frozen=True, slots=True)
class Subscription:
    """What one profile says about one catalog section."""

    section: str
    coverage: Coverage
    declared: bool
    names: frozenset[str] = frozenset()

    constraints: Mapping[str, Mapping[str, str]] = dc.field(default_factory=dict)
    """Version constraints this machine declares for entries it names, by entry name.

    A profile entry written as a mapping rather than a bare name carries them:

        github_releases:
          - fzf
          - name: lazygit
            max_version: "0.63.0"

    They replace the catalog row's constraints whole and never merge with them. A
    global floor beside a per-machine ceiling is a window neither file states, and
    a reader has to assemble it from two places at the moment it matters.
    """

    def wants(self, entry: catalog.Entry) -> bool:
        if self.coverage is Coverage.NONE:
            return False
        if self.coverage is Coverage.NAMED:
            return entry.name in self.names
        return True

    def resolved[E: catalog.Entry](self, entry: E) -> E:
        """The entry as this machine installs it: the catalog row, with this
        machine's constraints in place of all three of the row's where it declares
        any. A key the profile leaves out is empty, never the catalog's value."""
        declared = self.constraints.get(entry.name)
        if declared is None:
            return entry
        return dc.replace(
            entry,
            version=declared.get('version', ''),
            min_version=declared.get('min_version', ''),
            max_version=declared.get('max_version', ''),
        )


@dc.dataclass(frozen=True, slots=True)
class Flag:
    """One declared on/off switch, and where it is read."""

    name: str
    description: str
    default: bool
    consumers: tuple[str, ...]


@dc.dataclass(frozen=True, slots=True)
class Requirement:
    """A machine-local value or file the repo declares and never contains.

    An internal hostname and an account name are not the repo's to know, so it
    declares that a machine needs one and `check` reports it missing. `path` is
    empty for a value and set for a file, which is the only difference between
    the two and not worth a second class.
    """

    name: str
    description: str
    path: str
    consumers: tuple[str, ...]
    narrowing: Mapping[str, str]
    restore: str = ''
    """How to get this one back, where safekeep is not the answer.

    Every entry here is restored from a snapshot except the one that says where
    the snapshots are: `~/.config/safekeep/` on a machine with no
    backup yet cannot be restored from the backup it configures. The default
    covers the rest, and an entry overrides it only when it is genuinely wrong.
    """

    tags: tuple[str, ...] = ()
    """Restore scenarios, for the safekeep block `profile requirements` emits.

    Additive rather than the whole set: everything here is tagged `dotfiles` by
    the emitter, because `safekeep restore --tag dotfiles` wanting exactly this
    register is the point. A declared tag says which *other* scenario an entry
    also belongs to, and only earns its place where that is not obvious.
    """

    backed_up: bool = True
    """Whether the safekeep block `profile requirements` emits carries this file.

    False where the machine holds a copy of a secret another store is the source of,
    so a backup would be a second place to rotate it.
    """

    file_must_exist: bool = False
    """This value names a file, and the file has to be there.

    The value half of `requires_values`, and the same rule: a declaration records
    what has to be true, never only that something was answered. A machine can
    name `$HOMELAB_HOSTS_JSON` and have no inventory at that path, and today the
    register reports it satisfied — the answer arrived, so nothing looks further.

    Worth checking here even though every consumer refuses loudly, because the
    entry's own declaration says why: the consumers are outside this repo and fail
    at deploy time, and a `dotfiles check` that fails now is earlier than that.
    """

    requires_values: tuple[str, ...] = ()
    """Values that must be set before this file can do its job.

    Presence is not readiness. A file entry records that a machine needs a file,
    and a check that only asks whether it is there reports converged on a machine
    where the file exists and the variable its contents read was never set — so
    the one mechanism built to make a missing value loud goes quiet at the moment
    the value is present and useless. A declared requirement states what has to be
    true, not only that the thing exists.

    On the declaration and never in the file, because such a file is machine-local
    by construction — it is declared precisely because the repo must not hold it,
    so it cannot state its own preconditions anywhere the repo can read them.

    Resolved against *this machine's* register, so a name it does not declare is a
    precondition that does not apply rather than one that failed. `local.sh` is
    required on both halves of one laptop and only the WSL half declares
    `WINDOWS_USER`; the Windows half is native, reaches no `/mnt/c`, and needs
    nothing.
    """

    @property
    def is_file(self) -> bool:
        return bool(self.path)

    @property
    def declared_names(self) -> tuple[str, ...]:
        """Every name that has to resolve before this entry can be measured.

        A value is its own name; a file is named by whatever variables its path
        references, which is usually one and may be none. What this is for is
        letting a caller collect the whole register's names and answer them in one
        reading, rather than each entry reaching for the rungs as it is reached.
        """
        return settings.variables(self.path) if self.is_file else (self.name,)

    def resolved_path(self, resolved: settings.Resolved) -> str:
        """`path` with $VARIABLES and ~ resolved, for touching the filesystem here.

        A declared entry may name its own location through a variable this repo also
        declares, for a file whose path differs per machine and which the repo must
        never carry. Read as a literal, `check` reports a missing file named `$NAME`,
        which is the failure this exists to avoid.

        Answered from a snapshot rather than resolved here, and that is what makes it
        a method: the rungs include a config file, so an entry that resolved itself
        would be a read at every point of use and two entries in one report could
        disagree about what the machine says.

        Only for *this* machine, and only where the filesystem is actually touched.
        Everything that shows the path shows the declaration instead: a listing and the
        ~/.env comment block are more useful naming the variable, and the safekeep block
        is generated for a named machine and pasted on it — expanding there would write
        the generating machine's answer into another machine's config.
        """
        return resolved.expand(self.path)

    def is_present(self, resolved: settings.Resolved) -> bool:
        """Whether the declared file is actually on this machine.

        A declaration nothing answers keeps its `$NAME` literal, and no file is named
        that — so an unanswered entry reports absent rather than resolving to
        something plausible. A set-but-empty variable takes the same road, because
        `settings.resolve` skips a falsy rung instead of substituting it.
        """
        return Path(self.resolved_path(resolved)).exists()


@dc.dataclass(frozen=True, slots=True)
class Machine:
    """One box's whole declaration: its profile with every tool set it reaches merged in."""

    name: str
    coordinates: axes.Coordinates
    subscriptions: Mapping[str, Subscription]
    features: frozenset[str]
    flags: Mapping[str, str]
    requirements: tuple[Requirement, ...]
    source: Path

    logged_in_clis: tuple[str, ...] = ()
    """The CLIs whose login `dotfiles check` expects on this box.

    Its own field rather than a `SUBSCRIPTIONS` entry, because there is no catalog
    section behind it — the same shape as `FEATURES`. Part of the roster installs
    outside this repo entirely (`aws` through a custom installer, `bbkt` by hand on
    one machine), so a field on a `packages.yml` row could never reach them.

    Which tools, and nothing about how each is asked: `resources/auth.py` holds the
    probes, and `profile check` names a CLI that no probe asks about.
    """

    tool_sets: tuple[str, ...] = ()
    """Every tool set this box composes, each once, in the order the load read them."""

    declarers: Mapping[str, Mapping[str, str]] = dc.field(default_factory=dict)
    """Key, then name, to the tool set that declared it, or '' for the profile. A
    scalar key's name is '', and a flag is a name under `flags`."""

    check_schedule: bool | None = None
    """Whether this machine installs the periodic `dotfiles check`. None leaves it to
    `[schedule] enabled` in the deployed config, and `schedule.answer` says why a
    profile can override that.

    `false` still plans the `check-schedule` row, so `apply` removes a timer
    installed before the machine declined, and `check` reports one left behind.
    """

    opt_ins: Mapping[str, frozenset[str]] = dc.field(default_factory=dict)
    """The opt-in `system.yml` rows this box names, by section."""

    overlays: tuple[Path, ...] = ()
    """Each overlay the profile names, resolved, in the profile's order. Base is not among them."""

    @property
    def platform_label(self) -> str:
        """Which platform label this machine carries, derived from its coordinates.

        Derived rather than stored, because a profile writing its four axes out
        names no platform at all, and a `platform: windows` narrowing has to match
        the only machine it could mean.
        """
        return axes.platform_label(self.coordinates)

    def wants(self, feature: str) -> bool:
        return feature in self.features

    def opted_in(self, section: str) -> frozenset[str]:
        return self.opt_ins.get(section, frozenset())

    def subscription(self, section: str) -> Subscription:
        return self.subscriptions[section]

    def tool_set_declaring(self, key: str, name: str = '') -> str:
        """The tool set that declared `name` under `key`, or '' where the profile did."""
        return self.declarers.get(key, {}).get(name, '')

    def declarer(self, key: str, name: str = '') -> str:
        """Which file declared `name` under `key`, as a finding should say it."""
        tool_set = self.tool_set_declaring(key, name)
        return f'tool set {tool_set!r}' if tool_set else f'the profile at {paths.under_home(self.source)}'

    @property
    def required_values(self) -> tuple[Requirement, ...]:
        return tuple(entry for entry in self.requirements if not entry.is_file)

    @property
    def required_files(self) -> tuple[Requirement, ...]:
        return tuple(entry for entry in self.requirements if entry.is_file)

    def as_dict(self) -> dict[str, Any]:
        return {
            'machine': self.name,
            'platform': self.platform_label,
            'coordinates': self.coordinates.as_dict(),
            'features': sorted(self.features),
            'tool_sets': list(self.tool_sets),
            'overlays': [str(overlay) for overlay in self.overlays],
            'opt_ins': {section: sorted(names) for section, names in self.opt_ins.items() if names},
            'flags': dict(self.flags),
            'logged_in_clis': list(self.logged_in_clis),
            'check_schedule': self.check_schedule,
        }


def overlay_paths(declared: profiles.Profile, home: Path) -> tuple[Path, ...]:
    """Each overlay the profile names, as a path on this box."""
    return tuple(profiles.overlay_path(given, home) for given in declared.overlays)


def tool_set_directories(base: Path, overlays: Sequence[Path]) -> tuple[Path, ...]:
    """Base's tool-set directory, then each overlay's, in the profile's order."""
    return (base / TOOL_SETS, *(overlay / TOOL_SETS for overlay in overlays))


def tool_set_files(base: Path, overlays: Sequence[Path] = (), issues: list[DeclarationIssue] | None = None) -> dict[str, Path]:
    """Every tool set that base and the overlays declare, by name, read from disk and listed nowhere.

    A name that two trees declare is refused into `issues`, because an overlay's
    set joins base's rather than replacing it.
    """
    found: dict[str, Path] = {}
    for directory in tool_set_directories(base, overlays):
        for path in sorted(directory.glob('*.yml')) if directory.is_dir() else ():
            if path.stem in found:
                if issues is not None:
                    issues.append(
                        DeclarationIssue(
                            path.stem, f'is a tool set in both {paths.under_home(found[path.stem])} and {paths.under_home(path)}'
                        )
                    )
                continue
            found[path.stem] = path
    return found


def tool_set_names(base: Path, overlays: Sequence[Path] = ()) -> list[str]:
    return sorted(tool_set_files(base, overlays))


@dc.dataclass(frozen=True, slots=True)
class Composition:
    """A profile with every tool set it reaches merged in."""

    declared: Mapping[str, Any]
    tool_sets: tuple[str, ...]
    declarers: Mapping[str, Mapping[str, str]]
    """`Machine.declarers`, as the walk recorded it."""


def entry_name(item: Any) -> str | None:
    """The name a listed item declares: the item, or a mapping's `name`."""
    if isinstance(item, str):
        return item
    if isinstance(item, Mapping) and isinstance(item.get('name'), str):
        return item['name']
    return None


def compose(name: str, declared: Mapping[str, Any], available: Mapping[str, Path], issues: list[DeclarationIssue]) -> Composition:
    """Merge every tool set the profile reaches, refusing anything declared twice.

    A list key joins its names, and each name comes from one file. A scalar key
    such as a plugin gate, and each flag, is set by one file. A tool set reached by
    two paths is read once, because the same file twice is not a copy.
    """
    composer = Composer(name, available, issues, {key: value for key, value in declared.items() if key != 'tool_sets'})
    composer.merge(declared, '')
    for tool_set in declared.get('tool_sets') or ():
        composer.visit(tool_set, ())
    return Composition(declared=composer.merged, tool_sets=tuple(composer.reached), declarers=composer.declarers)


@dc.dataclass
class Composer:
    """The state of one composition. Every `by` is a tool set, or '' for the profile."""

    machine: str
    available: Mapping[str, Path]
    issues: list[DeclarationIssue]
    merged: dict[str, Any]
    reached: list[str] = dc.field(default_factory=list)
    declarers: dict[str, dict[str, str]] = dc.field(default_factory=dict)

    def refuse(self, message: str) -> None:
        self.issues.append(DeclarationIssue(self.machine, message))

    def visit(self, tool_set: str, chain: tuple[str, ...]) -> None:
        if tool_set in chain:
            self.refuse(f'tool set {tool_set} includes itself through {" → ".join((*chain, tool_set))}')
            return
        if tool_set in self.reached:
            return
        source = self.available.get(tool_set)
        if source is None:
            named_by = f'tool set {" → ".join(chain)} names' if chain else 'names'
            self.refuse(f'{named_by} tool set {tool_set}, which no tree declares. Available: {", ".join(sorted(self.available)) or "none"}')
            return
        self.reached.append(tool_set)
        try:
            body = profiles.read_tool_set(source)
        except profiles.ProfileError as unreadable:
            self.issues.extend(DeclarationIssue(f'tool set {tool_set}', problem) for problem in unreadable.problems)
            return
        self.merge(body, tool_set)
        for child in body.get('tool_sets') or ():
            self.visit(child, (*chain, tool_set))

    def merge(self, body: Mapping[str, Any], by: str) -> None:
        for key, value in body.items():
            if key == 'tool_sets':
                continue
            if key in LISTED_KEYS:
                self.listed(key, value, by)
            elif key == 'flags':
                self.flagged(value, by)
            elif '' in (setter := self.declarers.setdefault(key, {})):
                self.refuse(f'{key} is set by both {where(setter[""])} and {where(by)}')
            else:
                setter[''] = by
                self.merged[key] = value

    def listed(self, key: str, value: Any, by: str) -> None:
        if by:
            current = self.merged.get(key)
            self.merged[key] = [*(current if isinstance(current, list) else ()), *(value or ())]
        seen = self.declarers.setdefault(key, {})
        for item in value if isinstance(value, list) else ():
            entry = entry_name(item)
            if entry is None:
                continue
            if entry in seen:
                twice = 'twice in ' + where(by) if seen[entry] == by else f'in both {where(seen[entry])} and {where(by)}'
                self.refuse(f'{key} names {entry} {twice}; each name is declared in one file')
                continue
            seen[entry] = by

    def flagged(self, value: Any, by: str) -> None:
        if not isinstance(value, Mapping):
            return
        flags = self.merged['flags'] = dict(self.merged.get('flags') or {}) if by else dict(value)
        setters = self.declarers.setdefault('flags', {})
        for flag, setting in value.items():
            if by and flag in setters:
                self.refuse(f'flag {flag} is set by both {where(setters[flag])} and {where(by)}')
                continue
            setters[flag] = by
            flags[flag] = setting


def where(by: str) -> str:
    return f'tool set {by}' if by else 'the profile'


def flags_declared(base: Path, overlays: Sequence[Path] = ()) -> dict[str, list[Any]]:
    """`flags.yml` from base and each overlay, its lists joined by key."""
    joined: dict[str, list[Any]] = {}
    for tree in (base, *overlays):
        flags_file = tree / FLAGS
        declared = (catalog.parse_yaml(flags_file.read_text()) or {}) if flags_file.is_file() else {}
        for key, entries in declared.items():
            joined.setdefault(key, []).extend(entries or ())
    return joined


def load(declared: profiles.Profile, base: Path, *, source: Path, home: Path, flag_data: Any = None) -> Machine:
    """Compose one profile with its tool sets and both trees' flags, or raise with everything wrong in it.

    `flag_data` is the joined flags already parsed, for a caller loading many
    profiles, so the files are parsed once rather than once per profile.
    """
    overlays = overlay_paths(declared, home)
    issues: list[DeclarationIssue] = [
        DeclarationIssue(declared.machine, f'the profile names the overlay {given}, which holds nothing; clone or restore it there')
        for given, path in zip(declared.overlays, overlays, strict=True)
        if not path.is_dir()
    ]
    available = tool_set_files(base, overlays, issues)
    if flag_data is None:
        flag_data = flags_declared(base, overlays)

    composition = compose(declared.machine, declared.as_dict(), available, issues)
    composed = composition.declared
    coordinates = declared.coordinates
    flags = resolved_flags(declared.machine, composed, flag_data, issues)
    subscriptions = {section: subscribe(section, composed, declared.machine, issues) for section in catalog.SECTIONS}

    if issues:
        raise MachineError(tuple(issues))

    return Machine(
        name=declared.machine,
        coordinates=coordinates,
        subscriptions=subscriptions,
        features=frozenset(feature for feature in FEATURES if composed.get(feature) is True),
        flags=flags,
        requirements=requirements(flag_data, declared.machine, coordinates),
        source=source,
        logged_in_clis=tuple(composed.get('logged_in_clis') or ()),
        tool_sets=composition.tool_sets,
        declarers=composition.declarers,
        check_schedule=declared.check_schedule,
        opt_ins={section: frozenset(composed.get(section) or ()) for section in OPT_IN_SECTIONS},
        overlays=overlays,
    )


def applies_to(narrowing: Mapping[str, str], machine_name: str, coordinates: axes.Coordinates) -> bool:
    """Whether a `flags.yml` declaration narrows to this machine.

    Every coordinate is a narrowing key, not just `platform:`. That is what lets
    `WINDOWS_USER` be declared `virtualization: wsl` and reach an Arch-on-WSL box
    as well as Ubuntu's.

    The label is derived here rather than passed in, so a profile writing its four
    axes out still matches a `platform:` narrowing.
    """
    if narrowing.get('machine', machine_name) != machine_name:
        return False
    for axis in axes.AXES:
        wanted = narrowing.get(axis)
        if wanted is not None and wanted != str(getattr(coordinates, axis)):
            return False
    # `platform:` stays legal and means the whole bundle.
    label = axes.platform_label(coordinates)
    return narrowing.get('platform', label) == label


def subscribe(section: str, declared: Mapping[str, Any], name: str, issues: list[DeclarationIssue]) -> Subscription:
    spelling = SUBSCRIPTIONS[section]

    if spelling is Spelling.WHOLESALE:
        return Subscription(section, Coverage.ALL, declared=False)

    if spelling is Spelling.DERIVED or section not in declared:
        return Subscription(section, Coverage.NONE, declared=False)

    value = declared[section]

    if spelling is Spelling.GATE:
        return Subscription(section, Coverage.ALL if value is True else Coverage.NONE, declared=True)

    if not value:
        return Subscription(section, Coverage.NONE, declared=True)
    names, constraints = named_entries(section, value, name, issues)
    return Subscription(section, Coverage.NAMED, declared=True, names=names, constraints=constraints)


def named_entries(section: str, value: Any, name: str, issues: list[DeclarationIssue]) -> tuple[frozenset[str], dict[str, dict[str, str]]]:
    """The names a NAMES section lists, and the constraints its pinned entries carry.

    An entry is a bare name, or a mapping of `name` and the constraints overriding
    the catalog's for this machine. The profile's reader already checked each
    mapping's keys, so this holds them to the catalog's own rules through
    `catalog.constraint_problems`, refusing a key the section's provider does not
    honor rather than letting nothing read it.
    """
    names: list[str] = []
    constraints: dict[str, dict[str, str]] = {}
    for item in value:
        if isinstance(item, str):
            names.append(item)
            continue
        entry = item['name']
        names.append(entry)
        spelled = {key: raw for key, raw in item.items() if key in catalog.CONSTRAINTS}
        if not spelled:
            issues.append(DeclarationIssue(name, f'{section} entry {entry} is a mapping carrying no constraint; list it as a bare name'))
        issues.extend(
            DeclarationIssue(name, f'{section} entry {entry} {problem}')
            for problem in catalog.constraint_problems(catalog.SECTIONS[section], spelled)
        )
        constraints[entry] = spelled

    return frozenset(names), constraints


def resolved_flags(
    machine_name: str, declared: Mapping[str, Any], flag_data: Mapping[str, Any], issues: list[DeclarationIssue]
) -> dict[str, str]:
    """Every declared flag's value for this machine: its override, else its default.

    Rendered as the shell reads it, because `~/.env` is the only consumer and a
    Python bool spelled `True` is not a value `flag_enabled` understands.
    """
    overrides = declared.get('flags') or {}
    resolved = {}
    for flag in declared_flags(flag_data):
        resolved[flag.name] = shell_value(overrides.get(flag.name, flag.default))
    for unknown in sorted(set(overrides) - set(resolved)):
        issues.append(DeclarationIssue(machine_name, f'overrides {unknown}, which no flags.yml declares'))
    return resolved


def declared_flags(flag_data: Mapping[str, Any]) -> tuple[Flag, ...]:
    return tuple(
        Flag(
            name=entry['name'],
            description=entry.get('description', ''),
            default=bool(entry.get('default', True)),
            consumers=tuple(entry.get('consumers') or ()),
        )
        for entry in flag_data.get('flags') or ()
    )


def shell_value(value: Any) -> str:
    if isinstance(value, bool):
        return 'true' if value else 'false'
    return str(value)


def requirements(flag_data: Mapping[str, Any], machine_name: str, coordinates: axes.Coordinates) -> tuple[Requirement, ...]:
    found = []
    for key in ('required', 'required_files'):
        for entry in flag_data.get(key) or ():
            narrowing = {axis: str(entry[axis]) for axis in (*axes.AXES, 'machine', 'platform') if axis in entry}
            if not applies_to(narrowing, machine_name, coordinates):
                continue
            found.append(
                Requirement(
                    name=entry.get('name', ''),
                    description=entry.get('description', ''),
                    path=str(entry.get('path', '')),
                    consumers=tuple(entry.get('consumers') or ()),
                    narrowing=narrowing,
                    restore=str(entry.get('restore', '')),
                    tags=tuple(str(tag) for tag in entry.get('tags') or ()),
                    backed_up=bool(entry.get('backed_up', True)),
                    requires_values=tuple(str(value) for value in entry.get('requires_values') or ()),
                    file_must_exist=bool(entry.get('file_must_exist', False)),
                )
            )
    return tuple(found)
