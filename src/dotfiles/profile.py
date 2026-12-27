"""A box's profile: the one file that says what the box is and what it installs.

`~/.config/dotfiles/profile.yml` holds it on the box and never in a repository, so
no box's profile is public. It carries a manifest's keys, renamed where a name did
not say what it holds, and adds `overlays`. `profile_from_manifest` writes one from
a manifest.

**The dataclass is the schema.** `schema()` derives `schemas/profile.schema.json`
from `Profile`'s type hints and attribute docstrings, and `from_mapping` reads a
file through the same hints. What the published schema accepts is therefore what
the loader accepts, with no second rule to drift from it, which is decision
`a-section-s-schema-is-its-dataclass` applied to a whole file.

The reader checks the file's shape. Resolving a tool set or a row against the
catalog is the engine's work.
"""

from __future__ import annotations

import ast
import dataclasses as dc
import enum
import inspect
import json
import os
import re
import shlex
import tempfile
import textwrap
import types
import typing
from collections.abc import Iterable
from collections.abc import Mapping
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated
from typing import Any
from typing import Literal

import yaml

from dotfiles import catalog
from dotfiles import coordinates as axes
from dotfiles import paths
from dotfiles.refusal import Refusal
from dotfiles.vocabulary import ExitCode

SCHEMA_VERSION: Literal[1] = 1

SCHEMA_ID = 'https://github.com/datapointchris/dotfiles/schemas/profile.schema.json'
"""The schema's `$id`, in the data catalog's repo-and-path spelling. It names the schema and resolves nowhere."""

SCHEMA_PAGE = 'https://github.com/datapointchris/dotfiles/blob/main/schemas/profile.schema.json'

SCHEMA_RAW = 'https://raw.githubusercontent.com/datapointchris/dotfiles/main/schemas/profile.schema.json'
"""The file itself, which an editor's YAML language server fetches to check the profile while it is typed."""


def default_path() -> Path:
    """Where this box's profile lives, re-read on every call so `$XDG_CONFIG_HOME` redirects it."""
    return paths.xdg_home('XDG_CONFIG_HOME', '.config') / 'dotfiles' / 'profile.yml'


class ProfileError(Refusal):
    """A profile that cannot be read or written, with every reason, each naming the file."""

    def __init__(self, source: str, problems: Iterable[str], *, advice: str = '') -> None:
        self.source = source
        self.problems = tuple(problems)
        super().__init__('\n'.join(f'{source}: {problem}' for problem in self.problems), advice=advice)


class NoProfile(ProfileError):
    """No file at the profile's path. A person fixes it by writing one."""

    code = ExitCode.USAGE


class ProfileExists(ProfileError):
    """`init` found a profile already there, and replacing it needs `--force`."""

    code = ExitCode.USAGE


@dc.dataclass(frozen=True, slots=True)
class OneOf:
    """A string limited to these values."""

    values: tuple[str, ...]

    def keywords(self) -> dict[str, Any]:
        return {'enum': list(self.values)}

    def problem(self, value: str) -> str:
        return '' if value in self.values else f'is {value!r}. Known: {", ".join(self.values)}'


@dc.dataclass(frozen=True, slots=True)
class Matches:
    """A string matching `pattern`, written in the regex subset that Python and JSON Schema share."""

    pattern: str
    meaning: str

    def keywords(self) -> dict[str, Any]:
        return {'pattern': self.pattern}

    def problem(self, value: str) -> str:
        return '' if re.search(self.pattern, value) else f'is {value!r}, which is not {self.meaning}'


MACHINE_NAME = Matches(r'^[A-Za-z0-9][A-Za-z0-9._-]*$', 'one filename of letters, digits, dots, dashes and underscores')
"""What a `machine:` may be: one filename, so it can name a file."""

MachineName = Annotated[str, MACHINE_NAME]
BundleName = Annotated[str, OneOf(tuple(axes.PLATFORM_BUNDLES))]
OverlayPath = Annotated[str, Matches(r'^(~[/\\]|/|[A-Za-z]:[/\\])', 'an absolute or ~-rooted path')]


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class PlatformAxes:
    """A platform written out as its four axes, for a box that no bundle names."""

    package_manager: axes.PackageManager
    """The package manager that installs this box's system packages."""

    os_family: axes.OSFamily
    """The kernel family, which picks the binary that each release download fetches."""

    display_stack: axes.DisplayStack
    """The graphical session that the box runs, or none for a terminal-only box."""

    virtualization: axes.Virtualization
    """Whether the OS runs inside another: none on bare hardware, or wsl inside Windows."""


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class PinnedRow:
    """A catalog row named with versions of this box's own, which replace the row's three constraints whole."""

    name: str
    """The row's name in its section."""

    version: str = ''
    """The one version to install."""

    min_version: str = ''
    """The lowest version that this box accepts."""

    max_version: str = ''
    """The highest version that this box accepts."""


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class Profile:
    """One box's declaration: what it is, the overlays and tool sets that it takes, and the rows that it names beyond them.

    A key left out names nothing from its section. The tool sets and the overlays
    add their own names to the profile's.
    """

    schema_version: Literal[1]
    """The version of the profile format that the file is written in."""

    machine: MachineName
    """The box's name, which keys its bundle requests and its run records."""

    platform: BundleName | PlatformAxes
    """Where the box sits: a platform bundle's name, or its four axes written out."""

    deploy_by_copy: bool | None = None
    """Deploy configs, apps and shell code as copies, for a box whose policy refuses to create a symlink."""

    nvim_plugins: bool | None = None
    """Let lazy.nvim install its plugins on Neovim's first start."""

    overlays: tuple[OverlayPath, ...] = ()
    """Trees laid over the installer's own base, in order, each with base's layout. A later overlay's file replaces an earlier one's."""

    tool_sets: tuple[str, ...] = ()
    """Named sets of tools that several boxes share, from base's tool-set directory and each overlay's."""

    system_packages: bool | None = None
    """Install every system_packages row that this box's package manager carries."""

    github_releases: tuple[str | PinnedRow, ...] = ()
    """The github_releases rows that this box installs, beyond those that its tool sets name."""

    custom_installers: tuple[str | PinnedRow, ...] = ()
    """The custom_installers rows that this box installs, beyond those that its tool sets name."""

    cargo_packages: tuple[str | PinnedRow, ...] = ()
    """The cargo_packages rows that this box installs, beyond those that its tool sets name."""

    winget_packages: tuple[str | PinnedRow, ...] = ()
    """The winget_packages rows that this box installs, beyond those that its tool sets name."""

    go_tools: tuple[str | PinnedRow, ...] = ()
    """The go_tools rows that this box installs, beyond those that its tool sets name."""

    npm_globals: tuple[str | PinnedRow, ...] = ()
    """The npm_globals rows that this box installs, beyond those that its tool sets name."""

    uv_tools: tuple[str | PinnedRow, ...] = ()
    """The uv_tools rows that this box installs, beyond those that its tool sets name."""

    git_uv_tools: tuple[str | PinnedRow, ...] = ()
    """The git_uv_tools rows that this box installs, beyond those that its tool sets name."""

    runtimes: tuple[str | PinnedRow, ...] = ()
    """The runtimes rows that this box installs whether or not a tool it names needs one, beyond those that its tool sets name."""

    shell_plugins: bool | None = None
    """Install every shell_plugins row."""

    tmux_plugins: bool | None = None
    """Install every tmux_plugins row."""

    yazi_plugins: bool | None = None
    """Install every yazi_plugins row."""

    flatpak_apps: bool | None = None
    """Install every flatpak_apps row, and the flatpak runtime they need."""

    mas_apps: tuple[str, ...] = ()
    """The opt-in mas_apps rows that this box installs, beside every row that needs no opting in."""

    logged_in_clis: tuple[str, ...] = ()
    """The CLIs whose login `dotfiles check` expects on this box."""

    group_memberships: tuple[str, ...] = ()
    """The opt-in group_memberships rows that this box takes."""

    systemd_units: tuple[str, ...] = ()
    """The opt-in systemd_units rows that this box runs."""

    managed_files: tuple[str, ...] = ()
    """The opt-in managed_files rows that this box writes."""

    login_shell: tuple[str, ...] = ()
    """The opt-in login_shell row that sets this account's shell."""

    macos_defaults: tuple[str, ...] = ()
    """The opt-in macos_defaults rows that this box writes."""

    steps: tuple[str, ...] = ()
    """The opt-in steps rows that this box runs."""

    user_timers: tuple[str, ...] = ()
    """The opt-in user_timers rows that this box runs."""

    user_services: tuple[str, ...] = ()
    """The opt-in user_services rows that this box runs."""

    flags: Mapping[str, bool] = dc.field(default_factory=dict)
    """Values for install/flags.yml's switches where this box differs from a switch's default, written to ~/.env."""

    check_schedule: bool | None = None
    """Install the periodic `dotfiles check`, or remove one installed before. Left out, `[schedule] enabled` in config.toml decides."""

    def as_dict(self) -> dict[str, Any]:
        """The profile in its schema's shape, each key at its default left out, as the file is written."""
        return plain(self)

    @property
    def coordinates(self) -> axes.Coordinates:
        """The point that selects each tree's directories, the same for a bundle and for its four axes written out."""
        if isinstance(self.platform, str):
            return axes.PLATFORM_BUNDLES[self.platform]
        return written_out(self.platform)


RETIRED_AXES = frozenset({'network_trust', 'capacity'})
"""The manifest axes that a profile does not carry.

An overlay holds what a trusted network selected, and every box with a profile
is a workstation.
"""


def written_out(platform: PlatformAxes) -> axes.Coordinates:
    """The four axes as a point."""
    return axes.Coordinates(
        package_manager=platform.package_manager,
        os_family=platform.os_family,
        display_stack=platform.display_stack,
        virtualization=platform.virtualization,
    )


UNNAMED_SECTIONS = frozenset({'macos_casks'})
"""Catalog sections in which a profile names no row, because a Mac takes every cask the catalog lists."""


def plain(value: Any) -> Any:
    """A profile value as YAML and JSON write it: lists, mappings and strings, defaults left out."""
    if dc.is_dataclass(value) and not isinstance(value, type):
        return {
            field.name: plain(getattr(value, field.name))
            for field in dc.fields(value)
            if catalog.is_required(field) or getattr(value, field.name) != default_of(field)
        }
    if isinstance(value, enum.Enum):
        return value.value
    if isinstance(value, tuple | list):
        return [plain(item) for item in value]
    if isinstance(value, Mapping):
        return {key: plain(item) for key, item in value.items()}
    return value


def default_of(field: dc.Field[Any]) -> Any:
    factory = field.default_factory
    return factory() if callable(factory) else field.default


class Misread(Exception):
    """Values that do not fit their declared types, each named by where it sits."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__('; '.join(problems))
        self.problems = problems


UNIONS = (typing.Union, types.UnionType)
MAPPINGS = (Mapping, dict)
SCALAR_KINDS: dict[type, str] = {str: 'string', bool: 'boolean', int: 'integer'}


def kind(hint: Any) -> str:
    """The JSON type that a hint reads, which picks the union arm for a value."""
    origin, args = typing.get_origin(hint), typing.get_args(hint)
    if origin is Annotated:
        return kind(args[0])
    if origin is tuple:
        return 'array'
    if origin in MAPPINGS or dc.is_dataclass(hint):
        return 'object'
    if origin is Literal:
        return kind(type(args[0]))
    if isinstance(hint, type) and issubclass(hint, enum.Enum):
        return 'string'
    if hint in SCALAR_KINDS:
        return SCALAR_KINDS[hint]
    raise TypeError(f'{hint!r} has no JSON type here; add its case to profile.kind')


def kind_of(value: Any) -> str:
    if isinstance(value, bool):
        return 'boolean'
    if isinstance(value, int):
        return 'integer'
    if isinstance(value, float):
        return 'number'
    if isinstance(value, str):
        return 'string'
    if isinstance(value, list):
        return 'array'
    if isinstance(value, Mapping):
        return 'object'
    return 'null' if value is None else type(value).__name__


ARTICLES = {'array': 'a list', 'object': 'a mapping', 'string': 'a string', 'boolean': 'true or false', 'integer': 'a whole number'}


def described(value: Any) -> str:
    found = kind_of(value)
    return (
        f'{ARTICLES.get(found, found)} ({value!r})' if found in {'string', 'integer', 'number', 'boolean'} else ARTICLES.get(found, found)
    )


def read(where: str, hint: Any, value: Any) -> Any:
    """One value checked against its hint and built into it. Nothing is coerced."""
    origin, args = typing.get_origin(hint), typing.get_args(hint)
    if origin is Annotated:
        base, *marks = args
        built = read(where, base, value)
        if problems := [f'{where} {problem}' for mark in marks if (problem := mark.problem(built))]:
            raise Misread(problems)
        return built
    if origin in UNIONS:
        arms = [arm for arm in args if arm is not types.NoneType]
        for arm in arms:
            if kind(arm) == kind_of(value):
                return read(where, arm, value)
        expected = ' or '.join(ARTICLES[kind(arm)] for arm in arms)
        raise Misread([f'{where} is {described(value)}, where {expected} is expected'])
    if origin is tuple:
        if not isinstance(value, list):
            raise Misread([f'{where} is {described(value)}, where a list is expected'])
        items, problems = [], []
        for index, item in enumerate(value):
            try:
                built = read(f'{where}[{index}]', args[0], item)
            except Misread as misread:
                problems.extend(misread.problems)
                continue
            if built in items:
                problems.append(f'{where} lists {item!r} twice')
            items.append(built)
        if problems:
            raise Misread(problems)
        return tuple(items)
    if origin in MAPPINGS:
        if not isinstance(value, Mapping) or not all(isinstance(key, str) for key in value):
            raise Misread([f'{where} is {described(value)}, where a mapping of names is expected'])
        return {key: read(f'{where}.{key}', args[1], item) for key, item in value.items()}
    if origin is Literal:
        if any(value == allowed and type(value) is type(allowed) for allowed in args):
            return value
        raise Misread([f'{where} is {value!r}. This dotfiles reads {", ".join(repr(allowed) for allowed in args)}'])
    if isinstance(hint, type) and issubclass(hint, enum.Enum):
        known = [member.value for member in hint]
        if isinstance(value, str) and value in known:
            return hint(value)
        raise Misread([f'{where} is {value!r}. Known: {", ".join(known)}'])
    if dc.is_dataclass(hint) and isinstance(hint, type):
        return build(hint, value, where)
    if hint in SCALAR_KINDS:
        if kind_of(value) == SCALAR_KINDS[hint]:
            return value
        quote = '; quote it to make it a string' if hint is str and value is not None else ''
        raise Misread([f'{where} is {described(value)}, where {ARTICLES[SCALAR_KINDS[hint]]} is expected{quote}'])
    raise TypeError(f'{hint!r} has no reader here; add its case to profile.read')


def build(cls: type[Any], value: Any, where: str) -> Any:
    """A dataclass from a mapping, refusing an undeclared key and a missing required key."""
    subject = where or 'the file'
    if not isinstance(value, Mapping):
        raise Misread([f'{subject} is {described(value)}, where a mapping is expected'])
    hints = typing.get_type_hints(cls, include_extras=True)
    fields = {field.name: field for field in dc.fields(cls)}
    prefix = f'{where}.' if where else ''
    problems = [f'declares {prefix}{key}, which no reader consumes. Known: {", ".join(fields)}' for key in value if key not in fields]
    built: dict[str, Any] = {}
    for name, field in fields.items():
        if name not in value:
            if catalog.is_required(field):
                problems.append(f'{prefix}{name} is required and missing')
            continue
        if value[name] is None:
            problems.append(f'{prefix}{name} has no value; give it one, or leave the key out')
            continue
        try:
            built[name] = read(f'{prefix}{name}', hints[name], value[name])
        except Misread as misread:
            problems.extend(misread.problems)
    if problems:
        raise Misread(problems)
    return cls(**built)


def from_mapping(data: Any, source: str) -> Profile:
    """A profile from parsed YAML or JSON, or a refusal naming `source` and every problem."""
    try:
        read_profile: Profile = build(Profile, data, '')
    except Misread as misread:
        raise ProfileError(source, misread.problems) from None
    if isinstance(read_profile.platform, PlatformAxes) and (impossible := axes.incoherent(written_out(read_profile.platform))):
        raise ProfileError(source, [f'platform names axes no box can be: {problem}' for problem in impossible])
    return read_profile


def load(path: Path | None = None) -> Profile:
    """The profile at `path`, or at `default_path()` where no path is named."""
    source = path or default_path()
    shown = paths.under_home(source)
    # A path other than the default that is not there is most often a mistyped
    # one, so the reply says the file is missing before it offers to write a
    # profile there. The default path is the one a box that never ran `init`
    # leaves empty. Compared by value, because a session passes the default in.
    if source != default_path() and not source.exists():
        raise NoProfile(
            shown,
            ['no such file'],
            advice='check the path, or run '
            f'`dotfiles profile init --profile {shlex.quote(str(source))} --machine <name> --platform <platform>` '
            'to write one there',
        )
    if not source.is_file():
        raise NoProfile(
            shown,
            ['holds no profile'],
            advice='`dotfiles profile init --from-manifest <manifest>` writes one from a manifest, '
            'and `dotfiles profile init --machine <name> --platform <platform>` writes one from nothing',
        )
    try:
        data = catalog.parse_yaml(source.read_text())
    except yaml.YAMLError as unparseable:
        raise ProfileError(shown, [f'will not parse as YAML — {unparseable}']) from unparseable
    except (OSError, UnicodeDecodeError) as unreadable:
        raise ProfileError(shown, [f'cannot be read — {unreadable}']) from unreadable
    return from_mapping(data, shown)


def overlay_path(given: str, home: Path) -> Path:
    """One overlay the profile names, as a path on this box: `~/` and `~\\` mean `home`."""
    return home / given[2:] if given.startswith(('~/', '~\\')) else Path(given)


MACHINE_ONLY = frozenset(
    {'schema_version', 'machine', 'platform', 'overlays', 'deploy_by_copy', 'system_packages', 'flatpak_apps', 'check_schedule'}
)
"""Profile keys that say what one box is: its name, its axes, its overlays, how it deploys, and what its system takes.

A tool set carries none of them.
"""


def tool_set_fields() -> list[tuple[str, Any, Any]]:
    hints = typing.get_type_hints(Profile, include_extras=True)
    return [
        (
            field.name,
            hints[field.name],
            dc.field(default_factory=field.default_factory) if field.default_factory is not dc.MISSING else dc.field(default=field.default),
        )
        for field in dc.fields(Profile)
        if field.name not in MACHINE_ONLY
    ]


ToolSet = dc.make_dataclass('ToolSet', tool_set_fields(), frozen=True, slots=True, kw_only=True)
"""A named set of tools that several boxes share: a profile's keys, less those in `MACHINE_ONLY`, read by the profile's own reader."""


def read_tool_set(path: Path) -> dict[str, Any]:
    """One tool-set file, checked against the profile's hints, as a mapping of the keys it sets."""
    shown = paths.under_home(path)
    try:
        data = catalog.parse_yaml(path.read_text()) or {}
    except yaml.YAMLError as unparseable:
        raise ProfileError(shown, [f'will not parse as YAML — {unparseable}']) from unparseable
    try:
        read_set = build(ToolSet, data, '')
    except Misread as misread:
        problems = [
            f'declares {key_of(problem)}, which only a profile may declare'
            if problem.startswith('declares ') and key_of(problem) in MACHINE_ONLY
            else problem
            for problem in misread.problems
        ]
        raise ProfileError(shown, problems) from None
    return plain(read_set)


def key_of(problem: str) -> str:
    return problem.removeprefix('declares ').split(',', 1)[0]


class ProfileDumper(yaml.SafeDumper):
    """Mappings in block style, so a key a person appends still parses. Lists in flow style, so each stays on one line."""


def flow_list(dumper: ProfileDumper, items: list[Any]) -> yaml.SequenceNode:
    return dumper.represent_sequence('tag:yaml.org,2002:seq', items, flow_style=True)


ProfileDumper.add_representer(list, flow_list)


def dump(profile: Profile, *, written_from: str = '', comments: Mapping[str, Sequence[str]] | None = None) -> str:
    """The profile as its file holds it, under a header naming what wrote it.

    `comments` holds the comment lines to write above each top-level key. A key
    that carries some is set off by a blank line.
    """
    header = [
        f'# yaml-language-server: $schema={SCHEMA_RAW}',
        "# This box's dotfiles profile. `dotfiles profile show` reads it back.",
    ]
    if written_from:
        header.append(f'# Written by `dotfiles profile init` from {written_from}.')
    header.append(f'# {SCHEMA_PAGE} describes every key.')
    lines = [*header, '']
    for key, value in profile.as_dict().items():
        if above := list((comments or {}).get(key, ())):
            lines.extend(['', *above] if lines[-1] else above)
        entry = yaml.dump({key: value}, Dumper=ProfileDumper, sort_keys=False, default_flow_style=False, width=100, allow_unicode=True)
        lines.append(entry.rstrip('\n'))
    return '\n'.join(lines) + '\n'


def write(
    profile: Profile,
    path: Path | None = None,
    *,
    force: bool = False,
    written_from: str = '',
    comments: Mapping[str, Sequence[str]] | None = None,
) -> Path:
    """Write the profile, refusing to replace one already there unless `force` is set.

    Through a uniquely named file beside it and one rename, so a write that dies
    part way leaves the old profile whole. The staged file is removed on any
    failure.
    """
    target = path or default_path()
    shown = paths.under_home(target)
    if target.exists() and not force:
        raise ProfileExists(shown, ['already holds a profile'], advice='`dotfiles profile show` reads it, and `--force` replaces it')
    text = dump(profile, written_from=written_from, comments=comments)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        handle, staged = tempfile.mkstemp(dir=str(target.parent), prefix=f'.{target.name}.')
    except OSError as unwritable:
        raise ProfileError(shown, [f'cannot be written — {unwritable}']) from unwritable
    try:
        with os.fdopen(handle, 'w', encoding='utf-8') as file:
            file.write(text)
        os.replace(staged, target)
    except BaseException as failed:
        Path(staged).unlink(missing_ok=True)
        if isinstance(failed, OSError):
            raise ProfileError(shown, [f'cannot be written — {failed}']) from failed
        raise
    return target


def attribute_docstrings(cls: type) -> dict[str, str]:
    """Each field's docstring, the string literal written under its annotation, on one line."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(cls)))
    body = next(node for node in tree.body if isinstance(node, ast.ClassDef)).body
    found: dict[str, str] = {}
    for statement, following in zip(body, body[1:], strict=False):
        if (
            isinstance(statement, ast.AnnAssign)
            and isinstance(statement.target, ast.Name)
            and isinstance(following, ast.Expr)
            and isinstance(following.value, ast.Constant)
            and isinstance(following.value.value, str)
        ):
            found[statement.target.id] = one_line(following.value.value)
    return found


def one_line(text: str) -> str:
    return ' '.join(inspect.cleandoc(text).split())


def schema_of(hint: Any, definitions: dict[str, Any]) -> dict[str, Any]:
    """The JSON Schema of one hint. A nested dataclass goes in `definitions`, named once."""
    origin, args = typing.get_origin(hint), typing.get_args(hint)
    if origin is Annotated:
        base, *marks = args
        keywords: dict[str, Any] = {}
        for mark in marks:
            keywords.update(mark.keywords())
        return {**schema_of(base, definitions), **keywords}
    if origin in UNIONS:
        arms = [arm for arm in args if arm is not types.NoneType]
        return schema_of(arms[0], definitions) if len(arms) == 1 else {'anyOf': [schema_of(arm, definitions) for arm in arms]}
    if origin is tuple:
        return {'type': 'array', 'items': schema_of(args[0], definitions), 'uniqueItems': True}
    if origin in MAPPINGS:
        return {'type': 'object', 'additionalProperties': schema_of(args[1], definitions)}
    if origin is Literal:
        return {'const': args[0]} if len(args) == 1 else {'enum': list(args)}
    if isinstance(hint, type) and issubclass(hint, enum.Enum):
        return {'type': 'string', 'enum': [member.value for member in hint]}
    if dc.is_dataclass(hint) and isinstance(hint, type):
        if hint.__name__ not in definitions:
            definitions[hint.__name__] = {}
            definitions[hint.__name__] = object_schema(hint, definitions)
        return {'$ref': f'#/$defs/{hint.__name__}'}
    if hint in SCALAR_KINDS:
        return {'type': SCALAR_KINDS[hint]}
    raise TypeError(f'{hint!r} has no JSON Schema here; add its case to profile.schema_of')


def object_schema(cls: type[Any], definitions: dict[str, Any]) -> dict[str, Any]:
    """A dataclass as a closed object: every field a property, described by its docstring."""
    hints = typing.get_type_hints(cls, include_extras=True)
    docstrings = attribute_docstrings(cls)
    fields = dc.fields(cls)
    if undescribed := [field.name for field in fields if field.name not in docstrings]:
        raise TypeError(f'{cls.__name__} has no docstring for {", ".join(undescribed)}, which the schema describes it by')
    return {
        'description': one_line(cls.__doc__ or ''),
        'type': 'object',
        'required': [field.name for field in fields if catalog.is_required(field)],
        'additionalProperties': False,
        'properties': {
            field.name: {'description': docstrings[field.name], **schema_of(hints[field.name], definitions)} for field in fields
        },
    }


def schema() -> dict[str, Any]:
    """The profile's JSON Schema, derived from `Profile`."""
    definitions: dict[str, Any] = {}
    root = object_schema(Profile, definitions)
    return {
        '$schema': 'https://json-schema.org/draft/2020-12/schema',
        '$id': SCHEMA_ID,
        'title': 'dotfiles profile',
        **root,
        '$defs': dict(sorted(definitions.items())),
    }


def schema_text() -> str:
    """The schema as `schemas/profile.schema.json` commits it."""
    return json.dumps(schema(), indent=2, allow_nan=False) + '\n'
