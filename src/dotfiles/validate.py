"""Is the declaration itself sound, before any machine is measured against it.

Everything here reads the loaded objects. Re-parsing the files as raw dictionaries
would put a second parser beside the typed loaders, with its own idea of how a
section is spelled and its own copy of which profile keys are retired — two
descriptions of one file, which is the drift the typed loaders exist to end.

`declaration.py` does parse raw, and that is the one place it is right: browsing
has to list a `packages.yml` that will not load, which is exactly when a reader
wants to look at it. It carries no second description either way — its section
spellings are derived from `catalog.SECTIONS`. A rule the dataclasses can enforce is
not restated: required fields, unknown keys, duplicate names, declared types and
the version constraints are `catalog.py`'s, and a profile key that does not
exist is `profile.py`'s. What is left is the
questions no single file can answer about itself, because each is a relationship
— between two files, or between two fields of one entry that the schema sees only
one at a time.

The output is findings rather than printed lines, which is what lets one function
serve `dotfiles tool-sets check`, the declaration row of `dotfiles check`, and
`apply`'s refusal to run against a declaration that will not hold still.
"""

from __future__ import annotations

import dataclasses as dc
import enum
import tomllib
from collections.abc import Callable
from collections.abc import Sequence
from itertools import combinations
from pathlib import Path
from typing import Any

import yaml

from dotfiles import bundle_service
from dotfiles import catalog as catalogs
from dotfiles import coordinates as axes
from dotfiles import machine as machines
from dotfiles import paths
from dotfiles import profile as profiles
from dotfiles import routing
from dotfiles.providers import custom
from dotfiles.providers import releases
from dotfiles.resources import auth
from dotfiles.symlinks import core
from dotfiles.symlinks import template


class Severity(enum.StrEnum):
    ERROR = 'error'
    """The declaration cannot be acted on. `apply` refuses; `check` reports an Issue."""

    WARNING = 'warning'
    """Worth knowing and not worth stopping for — an entry nothing subscribes to
    is a tool that was declared and then never rolled out, which is a fact about
    the fleet rather than a fault in the file."""


@dc.dataclass(frozen=True, slots=True)
class Finding:
    """One thing wrong with the declaration, and where."""

    section: str
    severity: Severity
    message: str

    def as_dict(self) -> dict[str, str]:
        return {'section': self.section, 'severity': str(self.severity), 'message': self.message}


def declaration(
    repo: Path | None = None, *, catalog: Callable[[], catalogs.Catalog] | None = None, machine: machines.Machine | None = None
) -> tuple[Finding, ...]:
    """Every finding, in the order a reader should act on them.

    A catalog that will not load short-circuits the rest, and that is the same
    rule the walk applies to a machine: everything downstream is measured
    *against* the catalog, so findings derived from a file that could not be
    parsed would describe a declaration nobody has.

    `catalog` hands over a catalog the caller already loads, such as a Session's,
    so one run parses `packages.yml` once. It may raise `CatalogError` as loading
    from disk does.

    **With no `machine` this is the commit gate**, which needs no profile: every
    tool set that base declares is resolved alone, and every platform bundle's
    templates are checked against what `flags.yml` requires there. With a
    `machine`, that box's own declaration joins them, overlays included.
    """
    root = repo or paths.repo_root()
    try:
        declared = catalog() if catalog else catalogs.load(root / 'install' / 'packages.yml')
    except catalogs.CatalogError as refused:
        found = tuple(Finding(issue.section, Severity.ERROR, issue.message) for issue in refused.issues)
        return (*found, Finding('versions', Severity.WARNING, refused.versions)) if refused.versions else found

    findings: list[Finding] = []
    flag_data = machines.flags_declared(root)
    issues: list[machines.DeclarationIssue] = []
    files = machines.tool_set_files(root, (), issues)
    subjects: dict[str, machines.Machine] = {}
    for name, path in sorted(files.items()):
        try:
            subjects[f'tool set {name}'] = tool_set_alone(name, path, root, flag_data)
        except machines.MachineError as refused:
            issues.extend(refused.issues)
    findings.extend(Finding('tool-set', Severity.ERROR, str(issue)) for issue in dict.fromkeys(issues))
    points = platform_points(flag_data)
    if machine is not None:
        subjects['the profile'] = machine
        points = [(machine.name, machine.coordinates, frozenset(entry.name for entry in machine.required_values), machine.overlays)]

    findings.extend(unresolved_names(declared, subjects))
    findings.extend(unresolved_opt_ins(declared, subjects))
    findings.extend(copied_names(subjects))
    findings.extend(shared_config_paths(declared))
    findings.extend(uninstallable(declared))
    findings.extend(unprobeable(subjects))
    findings.extend(unbuildable_assets(declared))
    findings.extend(git_variants(root))
    findings.extend(colliding_variants(root))
    findings.extend(templates(root, points))
    for tree in (root, *(machine.overlays if machine else ())):
        findings.extend(registry_paths(tree))
        findings.extend(bundle_service_tables(tree))
        findings.extend(schedule_declared(tree))
        findings.extend(network_declared(tree))
    return tuple(findings)


TOOL_SET_PLATFORM = 'linux'
"""The bundle a tool set is resolved on when it stands alone. A tool set names no axes, so any bundle reads its names the same."""


def tool_set_alone(name: str, path: Path, root: Path, flag_data: Any) -> machines.Machine:
    """One tool set resolved as the only thing a box takes, so every name it reaches is checked."""
    alone = profiles.from_mapping(
        {'schema_version': profiles.SCHEMA_VERSION, 'machine': name, 'platform': TOOL_SET_PLATFORM, 'tool_sets': [name]}, f'tool set {name}'
    )
    return machines.load(alone, root, source=path, home=Path('/nonexistent'), flag_data=flag_data)


def platform_points(flag_data: Any) -> list[tuple[str, axes.Coordinates, frozenset[str], tuple[Path, ...]]]:
    """Each platform bundle, with the values `flags.yml` requires of a box there."""
    return [
        (
            bundle,
            coordinates,
            frozenset(entry.name for entry in machines.requirements(flag_data, '', coordinates) if not entry.is_file),
            (),
        )
        for bundle, coordinates in sorted(axes.PLATFORM_BUNDLES.items())
    ]


def errors(findings: tuple[Finding, ...]) -> tuple[Finding, ...]:
    return tuple(finding for finding in findings if finding.severity is Severity.ERROR)


def named_sections() -> tuple[str, ...]:
    """The sections a profile or tool set subscribes to by naming entries.

    Derived from `SUBSCRIPTIONS` rather than listed, because a hand-written copy
    is a list that stops matching — this one already existed twice and the two
    were kept in step by nothing.
    """
    return tuple(section for section, spelling in machines.SUBSCRIPTIONS.items() if spelling is machines.Spelling.NAMES)


def unresolved_names(declared: catalogs.Catalog, subjects: dict[str, machines.Machine]) -> list[Finding]:
    """A profile or tool set naming an entry that does not exist.

    The check the resolver cannot make: subscription is a membership test over
    the catalog's entries, so a name matching nothing is silently dropped rather
    than refused. A tool set's typo is reported once, however many sets compose it.
    """
    found: dict[tuple[str, str], None] = {}
    for section in named_sections():
        available = {entry.name for entry in declared.section(section)}
        for subject in subjects.values():
            for absent in sorted(subject.subscription(section).names - available):
                found[section, f'{subject.declarer(section, absent)} names {absent!r}, which no {section} entry declares'] = None
    return [Finding(section, Severity.ERROR, message) for section, message in found]


def unresolved_opt_ins(declared: catalogs.Catalog, subjects: dict[str, machines.Machine]) -> list[Finding]:
    """A profile or tool set naming a `system.yml` row that no `opt_in: true` row of that section declares.

    A name here switches a row on, so a typo leaves the row off with nothing said.
    A box's catalog carries its overlays' rows, so an overlay's tool set is checked
    against them.
    """
    found: dict[tuple[str, str], None] = {}
    for section in machines.OPT_IN_SECTIONS:
        rows = {entry.name: entry for entry in declared.section(section)}
        for subject in subjects.values():
            for name in sorted(subject.opted_in(section)):
                row = rows.get(name)
                if row is None:
                    found[section, f'{subject.declarer(section, name)} names {name!r}, which no {section} row declares'] = None
                elif not (isinstance(row, catalogs.SystemConfig) and row.opt_in):
                    found[section, f'{subject.declarer(section, name)} names {name!r}, a {section} row that applies without opting in'] = (
                        None
                    )
    return [Finding(section, Severity.ERROR, message) for section, message in found]


def shared_config_paths(declared: catalogs.Catalog) -> list[Finding]:
    """Two catalog rows naming one `config:` path, so neither program alone decides whether the path deploys."""
    owners: dict[str, list[str]] = {}
    for rows in declared.entries.values():
        for entry in rows:
            for path in entry.config:
                owners.setdefault(path, []).append(f'{entry.section}/{entry.name}')
    return [
        Finding('config', Severity.ERROR, f'~/{path} is the config of both {" and ".join(sorted(named))}; give it to one row')
        for path, named in sorted(owners.items())
        if len(named) > 1
    ]


def uninstallable(declared: catalogs.Catalog) -> list[Finding]:
    """An entry in a code-installed section that nothing knows how to install.

    One direction only. The other half — a function naming a tool nothing declares
    — cannot be asked here, because a synthetic tree can replace the declaration
    while the functions are code and are always the real ones. `tests/install/`
    asserts that half against the real catalog.
    """
    findings = []
    for section, known, module in (
        ('github_releases', set(releases.ASSETS), 'providers/releases.py'),
        ('custom_installers', set(custom.INSTALLERS), 'providers/custom.py'),
    ):
        for name in sorted({entry.name for entry in declared.section(section)} - known):
            findings.append(Finding(section, Severity.ERROR, f'{name!r} has no installer function in {module}'))
    return findings


def unprobeable(subjects: dict[str, machines.Machine]) -> list[Finding]:
    """A profile or tool set naming a login nothing knows how to ask about.

    An error rather than a warning, because the failure is silent in the direction
    that reassures. `observe` reports an unknown name as unmeasurable, which lands
    outside the exit code — so a typo in a `logged_in_clis:` list reads as a
    machine with nothing wrong with it while the login it meant to ask about goes
    unasked.
    """
    messages = {
        f'{subject.declarer("logged_in_clis", tool)} names {tool!r}, which has no probe in resources/auth.py': None
        for _, subject in sorted(subjects.items())
        for tool in sorted(set(subject.logged_in_clis) - set(auth.PROBES))
    }
    return [Finding('auth', Severity.ERROR, message) for message in messages]


def copied_names(subjects: dict[str, machines.Machine]) -> list[Finding]:
    """A name two files declare, which no single box composes together.

    The load refuses a name declared twice inside one box. This is the other
    half: two tool sets, or a profile and a tool set it does not take, each listing
    the same tool. That is a copy, and the fix is a tool set both take.

    An error though a box could install from it, because the commit hook stops
    only on an error, and the hook is what keeps a copy from landing.
    """
    declarers: dict[tuple[str, str], set[str]] = {}
    for subject in subjects.values():
        for key in machines.LISTED_KEYS:
            for name in subject.declarers.get(key, {}):
                declarers.setdefault((key, name), set()).add(subject.declarer(key, name))
    return [
        Finding(
            key,
            Severity.ERROR,
            f'{key} entry {name!r} is declared by {" and ".join(sorted(files))}; name it once, in a tool set each box takes',
        )
        for (key, name), files in sorted(declarers.items())
        if len(files) > 1
    ]


def unbuildable_assets(declared: catalogs.Catalog) -> list[Finding]:
    """Half a release coordinate: one of the pair named without the other.

    The fields are one fact wearing two names, so with only one of them there is
    no URL to build and a bundle stages nothing for the row. The loader cannot
    catch it — `catalog.py` refuses a key the *section* never reads, which is one
    entry's schema, and this is a relation between two fields of an entry that
    are individually legal.

    A warning rather than an error, and the distinction is the point: the tool
    still installs, by whatever its manager does without a prebuilt asset. What
    is lost is the fast path, silently, which is exactly the failure that goes
    years unnoticed.

    Membership and the field names are both `Entry.asset_fields`, so a section is
    covered by declaring its pair rather than by anyone coming back here. That
    reaches two things a `github_repo`/`binary_pattern` protocol could not: the
    other direction, where the repo is named and the pattern is not, and
    `winget_packages`, whose pair is spelled `repo`/`asset`.
    """
    findings = []
    for section in catalogs.SECTIONS:
        for entry in declared.section(section):
            named = [field for field in entry.asset_fields if getattr(entry, field)]
            missing = [field for field in entry.asset_fields if not getattr(entry, field)]
            if not named or not missing:
                continue
            findings.append(
                Finding(
                    section,
                    Severity.WARNING,
                    f'{entry.name!r} declares {", ".join(named)} but no {", ".join(missing)}, so no asset URL can be built',
                )
            )
    return findings


def coselectable(first: str, second: str) -> bool:
    """Whether one machine can select both of these directories.

    `common` is on every machine, so it collides with anything. Two values of the
    *same* axis never co-occur — a machine sits at exactly one point per axis, so
    `pkg/apt` and `pkg/pacman` cannot both be selected and declaring one path in
    both is the normal way to write a per-manager config. Two different axes can,
    which is the case that is a mistake.
    """
    if 'common' in (first, second):
        return True
    return first.split('/')[0] != second.split('/')[0]


def colliding_variants(root: Path) -> list[Finding]:
    """Two directories declaring one destination, which no machine can resolve.

    Deployment is ordered and appends without deduplicating, so a collision does
    not fail — `apply` writes both links at one target, the later one wins, and the
    next `plan` reports the loser as ordinary drift and repairs it, unseating the
    winner. The file alternates between the two on every run, for ever, while
    `check` reports a healthy machine: a link pointing at the wrong source *is*
    drift, and drift is what `apply` is for rather than something wrong.

    An ERROR because the gate before the walk is what makes it safe. A collision
    that stopped one target and let the rest proceed would leave the machine half
    converged against a declaration nobody can satisfy, which is the state this
    check exists to prevent rather than to describe.

    Pairwise on directories rather than by enumerating every expressible machine.
    The question is only whether two directories can co-occur, which is a fact
    about the axes and needs no coordinates resolved.

    One directory can collide with itself, which only a template makes possible:
    `app.toml.tmpl` and `app.toml` beside it both deploy as `app.toml`. The
    pairing below never compares a directory with itself, so that case is checked
    first.
    """
    findings: list[Finding] = []
    for tree in FLATTENING_TREES:
        declaring: dict[str, dict[str, list[str]]] = {}
        base = root / tree
        for directory in sorted(base.glob('*/')) + sorted(base.glob('*/*/')):
            relative = str(directory.relative_to(base))
            if relative != 'common' and relative not in axes.directory_names():
                continue
            for item in sorted(directory.rglob('*')):
                if item.is_file() and not core.should_exclude(item.relative_to(directory)):
                    deployed = str(template.deployed_as(item.relative_to(directory)))
                    declaring.setdefault(deployed, {}).setdefault(relative, []).append(str(item.relative_to(root)))

        for deployed, files_by_directory in sorted(declaring.items()):
            findings.extend(
                Finding(
                    'symlinks',
                    Severity.ERROR,
                    f'{" and ".join(files)} both deploy {tree}/{deployed} from {directory} — keep one of them',
                )
                for directory, files in sorted(files_by_directory.items())
                if len(files) > 1
            )
            sources = sorted(files_by_directory)
            clash = sorted({(a, b) for a, b in combinations(sources, 2) if coselectable(a, b)})
            for first, second in clash:
                findings.append(
                    Finding(
                        'symlinks',
                        Severity.ERROR,
                        f'{tree}/{deployed} is declared in both {first} and {second}, which one machine selects together — '
                        f'move it out of whichever should not carry it',
                    )
                )
    return findings


def templates(root: Path, points: Sequence[tuple[str, axes.Coordinates, frozenset[str], tuple[Path, ...]]]) -> list[Finding]:
    """A template no box can render, or one a box renders with a value it is never asked for.

    On the box, the second is named by the template's own row alone. The env
    check and the generated block in `~/.env` list only the box's `required:`
    entries, so neither asks for the value.

    Each point is walked the way the deployment walks it, base and then each
    overlay, so a template is held to the points that select it and no others.
    """
    findings: list[Finding] = []
    malformed: set[Path] = set()
    for label, coordinates, required, overlays in points:
        for tree in (root, *overlays):
            for source_dir, _, origin in core.sources(tree, coordinates, Path('/')):
                if not source_dir.is_dir():
                    continue
                for item in sorted(source_dir.rglob(f'*{template.SUFFIX}')):
                    if not item.is_file() or core.should_exclude(item.relative_to(source_dir)):
                        continue
                    shown = paths.under_home(item) if tree != root else item.relative_to(root)
                    if (problem := template.malformed(item)) and item not in malformed:
                        malformed.add(item)
                        findings.append(Finding('symlinks', Severity.ERROR, f'{shown} cannot be rendered: {problem}'))
                    findings.extend(
                        Finding(
                            'symlinks',
                            Severity.ERROR,
                            f'{shown} fills ${{{placeholder}}}, which install/flags.yml does not require of {label} — '
                            f'declare it under required: for every box that selects {origin}',
                        )
                        for placeholder in template.placeholders(item)
                        if placeholder not in required
                    )
    return findings


GIT_VARIANT_GLOB = 'configs/*/*/.config/git/*.gitconfig'
COMMON_GITCONFIG = 'configs/common/.config/git/common.gitconfig'
GIT_INCLUDE_PREFIX = 'path = ~/.config/git/'
FIXED_GIT_INCLUDES = frozenset({'overlay.gitconfig', 'local.gitconfig'})


FLATTENING_TREES = tuple(name for name, _destination, nested in core.TREES if not nested)
"""The trees where a coordinate directory drops its `<axis>/<value>` at the
destination, so two of them can land on one path.

`shell/` keeps the axis in its deployed path and is therefore incapable of a
collision — nothing but `.zshrc` reads there and it globs the directories by name.
Derived from `TREES` rather than listed, so a fourth tree is covered by whichever
half it declares itself to be."""


def git_variants(root: Path) -> list[Finding]:
    """The two rules holding the git include scheme together, neither of which git
    can enforce.

    A variant gitconfig is named for the coordinate *value* that ships it, so
    `ls ~/.config/git/` answers what the machine is rather than which axes were
    resolved — `wsl.gitconfig`, not `virtualization.gitconfig`. And every one of them
    has to be named by an include in `common.gitconfig`, because git expands
    nothing but `~` in an `include.path` and cannot be pointed at a directory the
    way `.zshrc` globs the deployed shell tree.

    Both failures are silent, and silent in the *same* way, which is what makes
    them worth a check rather than a convention. git ignores an include whose
    target is absent — deliberately, since that is the mechanism letting one
    shared file name every value — so a file nothing includes is
    indistinguishable from a value this machine simply is not. The variant
    deploys, git never reads it, and `identity show` draws a tree it does not
    appear in.

    Errors rather than warnings, because both produce a machine configured
    differently from what the repo says it is.
    """
    variants = sorted(root.glob(GIT_VARIANT_GLOB))
    common = root / COMMON_GITCONFIG
    if not common.exists():
        # Only a fault when something is waiting to be included. A tree with no
        # git variants at all has nothing to say about the scheme either way.
        if not variants:
            return []
        return [Finding('gitconfig', Severity.ERROR, f'{COMMON_GITCONFIG} is missing, so no variant gitconfig is reachable')]

    lines = [line.strip() for line in common.read_text().splitlines()]
    included = {line.removeprefix(GIT_INCLUDE_PREFIX) for line in lines if line.startswith(GIT_INCLUDE_PREFIX)}

    findings, shipped = [], set()
    for variant in variants:
        axis, value = variant.relative_to(root / 'configs').parts[:2]
        shipped.add(variant.name)
        relative = variant.relative_to(root)
        if variant.stem != value:
            findings.append(
                Finding(
                    'gitconfig',
                    Severity.ERROR,
                    f'{relative} is named for neither its value nor anything else: '
                    f'the {axis} value here is {value!r}, so it must be {value}.gitconfig',
                )
            )
        elif variant.name not in included:
            findings.append(
                Finding(
                    'gitconfig',
                    Severity.ERROR,
                    f'{relative} is deployed but no include names it, so git never reads it; '
                    f'add `{GIT_INCLUDE_PREFIX}{variant.name}` to {COMMON_GITCONFIG}',
                )
            )

    # The stale half, and only a warning: git ignores the line, so nothing is
    # misconfigured. What it costs is a reader trusting the file, who sees a value
    # named here and goes looking for the variant that no longer ships it. A file
    # common ships beside common.gitconfig, such as one an includeIf reads, is
    # shipped everywhere and named for what it holds rather than for a value.
    # An overlay's file and the machine's own are included by fixed names that
    # base never ships.
    shipped |= {path.name for path in common.parent.glob('*.gitconfig')} | FIXED_GIT_INCLUDES
    for name in sorted(included - shipped):
        findings.append(Finding('gitconfig', Severity.WARNING, f'{COMMON_GITCONFIG} includes {name!r}, which no variant ships'))
    return findings


def yaml_mapping(text: str) -> dict[str, Any]:
    """A YAML config as a mapping, empty for anything that is not one.

    An empty document parses to None and a list parses to a list; neither declares
    a key, and `.get` on either is an AttributeError rather than a finding.
    """
    parsed = catalogs.parse_yaml(text)
    return parsed if isinstance(parsed, dict) else {}


REGISTRY_KEY = 'repos_registry'
PARSEABLE_CONFIGS: dict[str, Callable[[str], dict[str, Any]]] = {
    '.toml': tomllib.loads,
    '.yml': yaml_mapping,
    '.yaml': yaml_mapping,
}


def registry_paths(root: Path) -> list[Finding]:
    """Every config in one tree that names the repo registry names the same file.

    The deployed file *is* the tree's file, so each tool that reads the registry
    carries the literal, and a tree writes it out once per tool. Repeating it is the
    accepted cost. This keeps the copies from drifting: they all resolve on the same
    machine, and a tool reading the odd one out answers about a different set of
    repos. An overlay that keeps the registry elsewhere carries its own copy of each
    such file, which replaces base's whole.

    Only `.toml`, `.yml` and `.yaml` are read, which is every format a tool config
    here is written in. Parsed rather than matched, so a commented-out example is
    correctly not a declaration.
    """
    findings: list[Finding] = []
    named: dict[str, str] = {}
    for config in sorted((root / 'configs').rglob('*')):
        parse = PARSEABLE_CONFIGS.get(config.suffix)
        if parse is None or not config.is_file():
            continue
        try:
            declared = parse(config.read_text()).get(REGISTRY_KEY)
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError, yaml.YAMLError) as unreadable:
            findings.append(Finding('registry', Severity.ERROR, f'{config.relative_to(root)} cannot be read — {unreadable}'))
            continue
        if declared:
            named[str(config.relative_to(root))] = str(declared)
    if len(set(named.values())) > 1:
        disagreement = '; '.join(f'{where} says {path}' for where, path in sorted(named.items()))
        findings.append(Finding('registry', Severity.ERROR, f'{root} names more than one registry — {disagreement}'))
    return findings


SERVICE_TABLE = bundle_service.TABLE
DOTFILES_CONFIG = '.config/dotfiles/config.toml'


def bundle_service_tables(root: Path) -> list[Finding]:
    """Every copy of this tool's own config in one tree names the same bundle service, or none does.

    Copies within a tree differ by coordinate, and every one of them has to reach
    the same service. A copy that drifts does not fail: its requests go to a
    service the other copies never name.

    Omission is checked as well as disagreement, and it is the likelier fault. One
    copy edited and another forgotten leaves the declared copies trivially in
    agreement while the machine reading the forgotten one has no service at all.
    Only `url` has to agree, because whether an apply asks unprompted is a fact
    about each side.

    A `[remote]` table left in a copy is a warning naming its replacement. Nothing
    reads it, and a box carrying one asks no service until it declares one.
    """
    declared: dict[str, Any] = {}
    absent: list[str] = []
    findings: list[Finding] = []
    for config in sorted((root / 'configs').rglob(DOTFILES_CONFIG)):
        relative = str(config.relative_to(root))
        try:
            values = tomllib.loads(config.read_text())
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as unreadable:
            findings.append(Finding(SERVICE_TABLE, Severity.ERROR, f'{relative} cannot be read — {unreadable}'))
            continue
        if bundle_service.RETIRED_TABLE in values:
            findings.append(
                Finding(
                    SERVICE_TABLE,
                    Severity.WARNING,
                    f'{relative} declares a {bundle_service.RETIRED_TABLE} table: {bundle_service.RETIRED_ADVICE}',
                )
            )
        table = values.get(SERVICE_TABLE)
        if table is None:
            absent.append(relative)
        else:
            declared[relative] = table

    if not declared:
        return findings
    if absent:
        findings.append(
            Finding(
                SERVICE_TABLE,
                Severity.ERROR,
                f'{", ".join(sorted(declared))} declares a {SERVICE_TABLE} table and {", ".join(absent)} does not, '
                f'so the machines reading each ask different services',
            )
        )
    urls = {table.get(bundle_service.URL_KEY) if isinstance(table, dict) else table for table in declared.values()}
    if len(urls) > 1:
        findings.append(Finding(SERVICE_TABLE, Severity.ERROR, f'{", ".join(sorted(declared))} name different {SERVICE_TABLE} urls'))
    return findings


SCHEDULE_TABLE = 'schedule'


def schedule_declared(root: Path) -> list[Finding]:
    """Every variant of this tool's own config says whether it wants the timer.

    Unlike the bundle service's url, copies are *expected* to disagree — that is the point of
    the key. What is checked is that each one answers, because the value
    is off when nothing says otherwise and a silent copy reads identically to a
    machine that decided. The schedule is a standing background process that calls
    out on an interval, so which machines run one should be readable from the
    files rather than inferred from a default.
    """
    findings: list[Finding] = []
    for config in sorted((root / 'configs').rglob(DOTFILES_CONFIG)):
        relative = str(config.relative_to(root))
        try:
            table = tomllib.loads(config.read_text()).get(SCHEDULE_TABLE)
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
            # Already reported by `bundle_service_tables`, which reads the same file.
            continue
        if not isinstance(table, dict) or not isinstance(table.get('enabled'), bool):
            findings.append(
                Finding(
                    SCHEDULE_TABLE,
                    Severity.ERROR,
                    f'{relative} does not state {SCHEDULE_TABLE}.enabled, so whether this machine runs a periodic '
                    f'check is readable only from the compiled-in default',
                )
            )
    return findings


def network_declared(root: Path) -> list[Finding]:
    """Every variant of this tool's own config names the hosts its network blocks.

    Copies disagree by design, as `schedule_declared`'s do. Each has to state
    a list of hostnames, because an apply routes every download by it and a silent
    copy would route everything to the network on a machine that cannot reach it.
    """
    findings: list[Finding] = []
    for config in sorted((root / 'configs').rglob(DOTFILES_CONFIG)):
        relative = str(config.relative_to(root))
        try:
            table = tomllib.loads(config.read_text()).get(routing.TABLE)
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
            continue
        blocked = table.get(routing.KEY) if isinstance(table, dict) else None
        if not isinstance(blocked, list):
            findings.append(
                Finding(
                    routing.TABLE,
                    Severity.ERROR,
                    f'{relative} does not state {routing.TABLE}.{routing.KEY}, so an apply cannot tell which downloads this '
                    f'network refuses',
                )
            )
            continue
        if malformed := [host for host in blocked if not routing.hostname(host)]:
            findings.append(
                Finding(
                    routing.TABLE,
                    Severity.ERROR,
                    f'{relative}: {routing.TABLE}.{routing.KEY} holds {", ".join(map(repr, malformed))}, which is not a hostname',
                )
            )
    return findings
