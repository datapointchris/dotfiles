"""`packages.yml`, parsed once into typed rows.

One dataclass per section, rather than one generic row plus a table of
`required` / `forbidden` / `id_field` rules. A field on a dataclass is either
read by its provider or visibly unused, and a key that is not a field is an error
at load time rather than decoration — so a section's schema and its reader cannot
be two documents that disagree.

A rules table cannot hold that line. Nothing consumes its entries, so it
describes only the fields someone remembered to describe and the descriptions rot
unread: `install_script` naming scripts that `github_releases` entries do not
have, `binary_pattern` naming assets that do not exist.

Everything is collected before anything is raised. A caller fixing `packages.yml`
wants every problem in it, not the first one — which is also what lets
`dotfiles tool-sets check` render this as a report instead of a stack trace.
"""

from __future__ import annotations

import dataclasses as dc
import enum
import re
import typing
from collections.abc import Iterator
from collections.abc import Mapping
from collections.abc import Sequence
from itertools import chain
from pathlib import Path
from typing import Any
from typing import ClassVar
from typing import Self

import yaml

from dotfiles import coordinates as axes
from dotfiles import paths
from dotfiles import versions
from dotfiles.refusal import Refusal


@dc.dataclass(frozen=True, slots=True)
class DeclarationIssue:
    """One thing wrong with the declaration, named where it is."""

    section: str
    message: str

    def __str__(self) -> str:
        return f'{self.section}: {self.message}'


class CatalogError(Refusal):
    """`packages.yml` declares something no reader can consume.

    `versions` names the engine's version and each overlay's commit, which the
    caller that read the overlays fills in. It is printed after the issues as
    one more line, under `versions:`.
    """

    def __init__(self, issues: tuple[DeclarationIssue, ...], *, versions: str = '') -> None:
        self.issues = issues
        self.versions = versions
        super().__init__('\n'.join([*(str(issue) for issue in issues), *([f'versions: {versions}'] if versions else [])]))


class EntryError(ValueError):
    """One row cannot be built. Caught by `load`, which reports it as a DeclarationIssue."""


class Structure(enum.Enum):
    """How a section is spelled in the YAML.

    `GROUPED` sections nest their rows under editorial category keys
    (`npm_globals.language_servers`); the categories organize the file and are
    read by nothing, so they are flattened away here rather than carried as a
    field no provider consumes. `KEYED` sections are a mapping whose key is the
    row's name.
    """

    LIST = enum.auto()
    GROUPED = enum.auto()
    KEYED = enum.auto()


UNREAD_KEYS: dict[str, str] = {
    'binary_pattern': 'the asset URL is built in code for this section, so a pattern here goes unread and drifts',
    'install_dir': 'only tmux_plugins declares one; a release binary uses binary_link',
    'install_script': 'the installer is found by name at install/common/<dir>/<name>.sh',
    'build_method': 'nothing branches on how upstream builds its release',
    'source_type': 'how a custom installer distributes itself is its function in providers/custom.py, not a word here',
    'tracks_branch': 'a repo publishing no release installs from its default branch anyway, with a warning that its update will refuse',
}
"""Keys that were carried for long enough to look like configuration, each with what to write instead.

An unknown key is an error either way; these get the reason attached, because
"unknown key" tells a reader what happened and not what to do instead.
"""

RESOLVED_BY_LOAD = 'resolved_by_load'
"""Field metadata marking a value `load` derives from another declaration, holding what a row writes instead.

`from_mapping` refuses a row that writes such a field rather than trusting it.
Resolving once at load is what lets every reader take the value off the entry
without being handed the catalog.
"""

UV_INDEXES = 'uv_indexes'
"""The `packages.yml` key mapping an index name to its URL. A declaration beside the sections, not one of them."""

RETIRED = 'retired'
"""The `packages.yml` key listing copies that no entry installs, which `apply` removes from every box.

A replacement's `supersedes` row removes the copy it takes over from. A tool
retired with nothing in its place has no entry to carry that row, so the row
stands here alone, in the same `<installer>:<name>` spelling. So does an app
that macOS installs on a new Mac and no box wants.
"""

CONSTRAINTS = ('version', 'min_version', 'max_version')

CHECKSUM_REQUIRED = 'required'
CHECKSUM_UNPUBLISHED = 'unpublished'
CHECKSUM_UNLISTED = 'unlisted'

CHECKSUM_STATES = frozenset({CHECKSUM_REQUIRED, CHECKSUM_UNPUBLISHED, CHECKSUM_UNLISTED})
"""What a release can be verified against, declared rather than discovered.

`required` is the default because the alternative default is silence: the shell
library it replaces let each installer set `CHECKSUM_REQUIRED=false` for itself,
and four of the eight that cannot verify never called the shared helper at all,
so they skipped verification without ever saying so. Naming the exception in the
declaration is what makes it countable, reviewable, and testable against what
upstream actually publishes — which `tests/install/test_release_urls.py` does,
failing in *both* directions so a project that starts publishing checksums stops
being an exception.

The two exceptions are separate values because they are separate upstream facts;
`github_release.Verification` carries the same distinction and says why.

**The subject is the file that was downloaded, never the file that was staged.**
`create_bundle.verify_against_upstream` runs before `extract_go_binary` pulls a
binary out of an archive, before `repackage_zip_as_tarball` writes a tarball in a
zip's place, and before `extract_windows_exe` opens a Windows zip. So an extracted
or repacked entry answers the same question as one staged whole, and a digest
taken after any of those steps would be a digest of the bundler's own output.

Four sections carry the field, and `asset_fields` is what separates them: the three
naming their asset in `packages.yml`, plus `github_releases`, whose asset names
live in `providers/releases.py`. Each section's own docstring says only what
differs there — which file is downloaded, and what reads the declaration.
"""


def checksum_problems(entry: Entry, declared: str) -> tuple[str, ...]:
    """Every fault in one row's checksum declaration.

    A helper rather than a shared base class. The four sections carrying the
    field differ in everything else a base would have to hold — where the release
    coordinate lives, whether an asset name is data or code, what consumes the
    result — so the class would be a lid over one string.

    `declared` is passed rather than read off `entry`, because the field is not
    on the base and a union of the four classes here is a fifth place a fifth
    section would have to be added.

    An unrecognized word returns before the exception rule, so a typo is reported
    once as a typo. Reporting it twice called it an exception as well, and told a
    reader to remove a word whose remedy is to spell it.

    The exception rule reaches only a section that names its assets in
    `packages.yml`. `github_releases` names its in `providers/releases.py`, so the
    declaration cannot say whether a row has an asset and this has nothing to
    measure there.
    """
    if declared not in CHECKSUM_STATES:
        return (f"declares 'checksum' as {declared!r}, which is not one of {', '.join(sorted(CHECKSUM_STATES))}",)
    if not entry.asset_fields or entry.names_its_asset or declared == CHECKSUM_REQUIRED:
        return ()
    return (
        f"declares 'checksum' as {declared!r} while naming no release asset a bundle can download. "
        f'Remove it, or name the asset so the exception has a subject.',
    )


VERSION_FROM_RELEASES = 'releases'
VERSION_FROM_TAGS = 'tags'

VERSION_SOURCES = frozenset({VERSION_FROM_RELEASES, VERSION_FROM_TAGS})
"""Which of a repo's two answers names its newest version.

Same shape as `CHECKSUM_STATES` and for the same reason: an upstream fact the
declaration states, so the exception is countable rather than discovered by a
lookup quietly returning nothing. One entry declares `tags` — `aws/aws-cli`,
which tags every build and publishes no release.
"""

SUPERSEDABLE_INSTALLERS = ('apt', 'brew', 'cargo', 'go', 'npm', 'pacman', 'release', 'uv')
"""The installers a `supersedes` row names with a prefix: `cargo:abtop`, `brew:gh`.

A prefixed row names one installer's copy, which `apply` removes once the entry
is installed and which never holds the install back. A bare row names a system
package that conflicts with the entry, the same word under every OS manager: it
blocks the install until `--force` removes it.

Most are the installers `diagnose.removal_of` attributes a copy to by package,
which is what a row is matched against. An AUR build is pacman's to remove.
`go` and `release` keep no receipt, so their row names a file instead: the
binary of that name in the directory the installer writes to, which is
`superseded.PLACED`. `go:actionlint` is `~/.local/share/go/bin/actionlint`. A `uv:` row names
a tool by its package, as uv's receipt does, whatever executables it installs.
"""


RETIRABLE_INSTALLERS = ('cask', 'go', 'mas', 'release', 'uv')
"""The installers a `retired` row names: those whose copy is found by its name alone.

`go:` and `release:` name a file in `superseded.PLACED`, and `uv:` names a tool
by its receipt. `cask:` names a Homebrew cask by its Caskroom directory, and
`mas:` names an App Store app by its id, as `mas list` reports it. A copy under
any other installer is found as a second copy on PATH beside the entry
replacing it, and a retired row has no such entry.
"""


def superseded_row(row: str) -> tuple[str, str]:
    """One `supersedes` row as `(installer, package)`, the installer empty for a system package."""
    installer, prefixed, package = row.partition(':')
    return (installer, package) if prefixed else ('', row)


def supersedes_problems(rows: tuple[str, ...]) -> tuple[str, ...]:
    """A prefixed row naming an installer nothing here can remove from."""
    unknown = sorted({installer for installer, _ in map(superseded_row, rows) if installer and installer not in SUPERSEDABLE_INSTALLERS})
    return tuple(
        f'supersedes a package under {installer!r}, which is not an installer a superseded copy is removed from. '
        f'Known: {", ".join(SUPERSEDABLE_INSTALLERS)}, or a bare name for a system package.'
        for installer in unknown
    )


def os_family_problems(excluded: str) -> tuple[str, ...]:
    """An `excludes_os_family` naming no OS family, which would exclude nothing."""
    if not excluded or excluded in set(axes.AXIS_TYPES['os_family']):
        return ()
    return (f'excludes os_family {excluded!r}, which is not an OS family. Known: {", ".join(axes.AXIS_TYPES["os_family"])}',)


def repo_segments(value: str) -> list[str]:
    """A `repo`, `github_repo` or `package` field reduced to its path segments.

    The shapes disagree: `owner/name`, a clone URL, and a Go import path all
    appear, which is why this is a parse rather than a split.
    """
    path = value.split('://', 1)[-1].removesuffix('.git').strip('/')
    segments = [segment for segment in path.split('/') if segment]
    # A leading host (github.com) appears only in the URL and Go-import forms.
    if segments and '.' in segments[0]:
        segments = segments[1:]
    return segments


def owner_of(value: str) -> str | None:
    """The GitHub owner carried by a `repo`, `github_repo` or `package` field.

    Derived from the data rather than carried on a tag — it is what `--owner`
    filters on, and it caught an entry
    the four hand-written tags had missed.
    """
    segments = repo_segments(value)
    return segments[0] if segments else None


def repo_slug_of(value: str) -> str:
    """`owner/name`, which is what a GitHub API path and the release cache key on.

    Empty when the value names no repository. A caller cannot ask GitHub about a
    Go import path that carries only a host and an owner, and an empty answer is
    already how `has_currency` reads "not a question this entry can be asked".
    """
    segments = repo_segments(value)
    return '/'.join(segments[:2]) if len(segments) >= 2 else ''


def constraint_problems(cls: type[Entry], declared: Mapping[str, str]) -> tuple[str, ...]:
    """What is wrong with a set of version constraints declared for one section.

    A function of the section and the values rather than a method, because two
    declarations carry constraints: a `packages.yml` row, and a machine manifest
    overriding that row for one machine. Both are held to the same rules — bare
    versions, `version` alone or a window, and only keys the section's provider
    honors — so the manifest cannot declare what the catalog would refuse.
    """
    found = []
    named = {key: value for key, value in declared.items() if value}

    for key, value in named.items():
        if key not in cls.honored_constraints:
            found.append(
                f"declares '{key}', which nothing honors for {cls.section}. Remove it, or make it real and "
                f'widen honored_constraints on the same class in the same change.'
            )
        if value.startswith('v') or '/' in value:
            found.append(
                f"declares '{key}' as {value!r}, which is a tag. Constraints are bare versions — "
                f"resolving one to this tool's tag spelling is the resolver's job."
            )

    floor, ceiling = named.get('min_version', ''), named.get('max_version', '')
    if named.get('version') and (floor or ceiling):
        found.append("declares 'version', which pins exactly, beside a floor or ceiling describing a window nobody can predict")

    if floor and ceiling and versions.exceeds(floor, ceiling):
        found.append(f"declares 'min_version' {floor} above 'max_version' {ceiling}, so no release satisfies both")

    return tuple(found)


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class Entry:
    """One row of `packages.yml`. The subclass is the section's schema.

    The three version constraints sit here rather than on the sections that pin
    today, because any section could grow one and only its *provider* decides
    whether it means anything. `honored_constraints` is that decision, declared
    beside the class whose installer reads it — so declaring a constraint where
    nothing honors it is an error rather than a silent no-op. Four such fields
    sat unread in `packages.yml` until a URL audit found them, one eight versions
    stale. `docs/architecture/package-management.md` carries the vocabulary.
    """

    name: str
    description: str = ''
    tags: tuple[str, ...] = ()
    command: str = ''
    version: str = ''
    min_version: str = ''
    max_version: str = ''

    excludes_os_family: str = ''
    """An OS family this entry can never apply on, because the tool comes from
    somewhere else there or cannot run at all.

    On the base because a profile names a tool for every machine that takes it,
    so any section can hold one that a family cannot have, and `plan.available`
    reads it off every entry. Negative because the positive form names one
    family, and a row true of two out of three cannot say so without a narrowing
    language this file does not have. awscli is a Homebrew formula on macOS and
    AWS's installer elsewhere. `check-schedule` is a systemd timer or a
    LaunchAgent, and Windows is neither.
    """

    requires_github_auth: bool = False
    """Whether reaching this entry's upstream needs a GitHub login.

    On the base rather than on the two sections that use it today, for the reason
    `reports_version` is: it is a property of the artifact, and any section can
    name a private repo. Named for `Precondition.GITHUB_AUTH`, which is how
    `precondition_of` finds it, and declared here so that a rename raises there
    instead of answering `Precondition.NONE`, the absence of the gate.
    """

    config: tuple[str, ...] = ()
    """The paths below home that this row's program reads its config from.

    A file that any tree holds under one of these paths deploys only where the
    profile installs this row, as dpkg's conffiles belong to their package. A path
    that no row names deploys wherever its tree applies. `dotfiles tool-sets check`
    refuses two rows naming one path.
    """

    requires_amd_gpu: bool = False
    """Whether this entry is a ROCm build, useless without an AMD device.

    Checked live and never filtered out of the plan: `available()` reads
    coordinates, and coordinates are what a *manifest* says a machine is, so
    resolution stays the same answer from every machine.
    `plan.Precondition.AMD_GPU` carries the argument for why this is not a
    seventh coordinate axis.

    One entry uses it — `ollama`, whose pacman name is `ollama-rocm` and whose
    dependency closure is 12 GiB. On the base like its neighbor above, which
    means any section may declare it while only the resources that evaluate
    preconditions honor it. The same trade `reports_version` accepts.
    """

    reports_version: bool = True
    """Whether asking this binary for its version is a read.

    Almost always. A CLI answers `--version` or `version` and exits, which is what
    makes currency measurable at all. A GUI does not: `webviewrs` takes a URL as
    its first positional argument, so the probe opened a window titled `version`
    and blocked on the event loop until someone closed it — on a scheduled
    `dotfiles check`, forever.

    On the base class rather than on `CargoPackage`, because it is a property of
    the artifact and any section can declare a GUI. An entry that sets it false is
    simply not currency-checked: there is nothing to measure, and an `UNKNOWN` row
    on every plan is noise rather than a finding.
    """

    release_tag_prefix: str = ''
    """Which tags in `repo` are this entry's, for a repo that releases more than one thing.

    On the base for the same reason as the two above: it describes the *repo the
    entry is measured against*, and both `github_releases` and `custom_installers`
    name one. `mount-s3` is the case that moved it — its releases are tagged
    `mountpoint-s3-1.23.0` in a repo that tags other things too, and that prefix
    lived as a constant in `providers/custom.py` beside a second copy of the repo
    name the declaration already carried.
    """

    version_source: str = VERSION_FROM_RELEASES
    """Which of a repo's two answers says what the newest version is.

    Almost always its releases. `aws/aws-cli` is the exception and the reason this
    field exists: it tags every build and publishes no release at all, so
    `releases/latest` answers 404 and the entry would have to declare no `repo`,
    leaving `check` unable to say whether awscli is behind.

    Declared rather than discovered. Falling back to tags when the release lookup
    fails would read a *network* failure as "this project tags instead", so a
    rate-limited minute would silently change which question is being asked.
    """

    section: ClassVar[str]
    structure: ClassVar[Structure] = Structure.LIST
    honored_constraints: ClassVar[tuple[str, ...]] = ()
    declared_in: ClassVar[str] = 'packages.yml'
    """Which declaration file holds this section, so an error names the file a
    reader has to open rather than the one most sections happen to live in."""

    asset_fields: ClassVar[tuple[str, ...]] = ()
    """The fields naming this section's release asset in `packages.yml`.

    Empty almost everywhere, because a package manager fetches its own bytes and
    there is no asset to name. `github_releases` downloads one and is still empty
    here: its names live in `providers/releases.py`, because those entries defeat
    any placeholder vocabulary between them.

    The field names rather than a boolean, so one declaration answers three
    questions — whether the section names its asset, whether a given row named
    all of it, and which field a half-named row is missing. A fourth such section
    sets this and gets `names_its_asset`, the pair fault below and the bundled
    corpus in `tests/install/test_release_urls.py` without writing any of them.
    """

    @property
    def names_its_asset(self) -> bool:
        """Whether this row names the release asset a bundle would download for it.

        False wherever `asset_fields` is empty. `getattr` carries no default, so a
        name in `asset_fields` that is not a field raises rather than answering False.
        """
        return bool(self.asset_fields) and all(getattr(self, name) for name in self.asset_fields)

    @property
    def executable(self) -> str:
        """The binary this entry puts on PATH.

        `command` is the override for a package whose binary is named differently
        — ripgrep ships rg, `@taplo/cli` ships taplo.
        """
        return self.command or self.name

    @property
    def owner(self) -> str | None:
        """The GitHub owner, or None for an entry sourced from a registry.

        npm, PyPI, apt/brew/pacman entries have no owner and correctly match
        nothing under `--owner`.
        """
        return None

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> Self:
        resolved = {field.name: field.metadata[RESOLVED_BY_LOAD] for field in dc.fields(cls) if RESOLVED_BY_LOAD in field.metadata}
        fields = {field.name: field for field in dc.fields(cls) if field.name not in resolved}

        if written := sorted(set(raw) & set(resolved)):
            named = ', '.join(f'{key} ({resolved[key]})' for key in written)
            raise EntryError(f'declares {named}, which load fills in and a row cannot set')

        if unknown := sorted(set(raw) - set(fields)):
            named = ', '.join(f'{key} ({UNREAD_KEYS[key]})' if key in UNREAD_KEYS else key for key in unknown)
            raise EntryError(f'declares {named}, which no reader consumes')

        if missing := sorted(name for name, field in fields.items() if is_required(field) and name not in raw):
            raise EntryError(f'is missing required field(s) {", ".join(missing)}')

        hints = resolved_hints(cls)
        return cls(**{key: typed(key, hints[key], value) for key, value in raw.items()})

    def problems(self) -> tuple[str, ...]:
        """Cross-field rules a single field cannot express."""
        found = list(constraint_problems(type(self), {key: getattr(self, key) for key in CONSTRAINTS}))

        if self.version_source not in VERSION_SOURCES:
            found.append(f"declares 'version_source' as {self.version_source!r}, which is not one of {', '.join(sorted(VERSION_SOURCES))}")

        found.extend(os_family_problems(self.excludes_os_family))
        found.extend(
            f'names config path {path!r}, which is not a relative path below home'
            for path in self.config
            if not path or path.startswith(('/', '~', '..')) or '\\' in path
        )
        return tuple(found)


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class SystemPackage(Entry):
    """Installed by the OS package manager.

    A profile's `system_packages: true` installs each row that names a package
    under the box's manager.
    """

    section: ClassVar[str] = 'system_packages'

    MANAGERS: ClassVar[tuple[str, ...]] = ('pacman', 'apt', 'port', 'brew', 'aur')
    """The five manager columns below, in the order a package is preferred from.

    The one list of them: `syspkg.PREFERENCE`, `declaration.PLATFORM_FIELDS` and
    every reader that asks each column in turn read this. The AUR is last because a
    package in both the official repos and the AUR should come from the repos, where
    it is built and signed rather than compiled on the machine. MacPorts comes before
    brew because a Mac takes MacPorts for the Intel binaries brew does not build.
    """

    apt: str = ''
    pacman: str = ''
    port: str = ''
    brew: str = ''
    aur: str = ''

    excludes_virtualization: str = ''
    """One virtualization whose package manager cannot resolve this entry, however it is named.

    The negative form, and the only negative narrowing in the file, because the
    fact being recorded is negative: the docker family lives in Docker's own apt
    repository, which `docker-repo.sh` adds by hand as a documented escape hatch
    and no installer configures. Ubuntu-on-metal would be the same, and Arch is
    unaffected because pacman carries docker in the official repos — so this is a
    fact about WSL rather than about apt.

    `install/wsl/system-packages.sh` said it as a `grep -v -E` over five package
    names piped between the parser and apt, which excluded them from the install
    and from nothing else. `check` went on planning all five and reporting them
    missing on a machine that was deliberately never going to have them.
    """

    supersedes: tuple[str, ...] = ()
    """Package names this entry took over from, which may still be installed.

    Declared rather than discovered, and the alternative was weighed. A package
    manager can be asked what a candidate conflicts with — `yay -Si` answers it
    for the AUR — but asking costs a subprocess per missing package and, for the
    AUR, a call to a remote RPC. `check` runs at a prompt, in a pre-commit hook,
    on a timer and under `--offline`, and its verdicts come from unprivileged
    local reads for exactly that reason. Putting a network round-trip behind it
    to learn a fact that changed once, in a commit, is the wrong trade.

    The moment the fact is known is the moment the entry is renamed, which is the
    moment someone is editing this file. That is what makes it cheap to declare
    and expensive to detect.
    """

    def package_for(self, manager: str) -> str:
        """This package's name under one manager, or '' where it has none."""
        return getattr(self, manager, '')

    def problems(self) -> tuple[str, ...]:
        # `Entry.problems(self)` rather than `super()`: dataclass(slots=True)
        # rebuilds the class, leaving the zero-argument form's __class__ cell
        # pointing at the original and raising TypeError on every call.
        managers = self.MANAGERS
        found = []
        if not any(self.package_for(manager) for manager in managers):
            found.append(f'names no package under any of {", ".join(managers)}, so no machine can install it')
        if self.excludes_virtualization and self.excludes_virtualization not in set(axes.Virtualization):
            found.append(
                f'excludes virtualization {self.excludes_virtualization!r}. Known: {", ".join(axes.Virtualization)}',
            )
        installs_as = {name for manager in managers if (name := self.package_for(manager))}
        if own := sorted(installs_as & set(self.supersedes)):
            found.append(
                f'supersedes {", ".join(own)}, which is a name it installs under. An entry that supersedes itself '
                f'reports itself blocked by its own installation, and never converges.'
            )
        return (*found, *supersedes_problems(self.supersedes), *Entry.problems(self))


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class GithubRelease(Entry):
    """A prebuilt binary from a GitHub release.

    The asset name is deliberately *not* here. It stays in code, because several
    entries defeat any placeholder vocabulary — shellcheck needs aarch64-on-darwin
    and a `.tar.xz`, trivy needs `ARM64`/`64bit`, and zk spells its architecture
    per OS. Rejected as data twice; see
    `docs/architecture/github-releases.md` § "Why asset naming is code".
    """

    section: ClassVar[str] = 'github_releases'
    honored_constraints: ClassVar[tuple[str, ...]] = CONSTRAINTS

    repo: str
    binary_link: str = ''
    requires_virtualization: str = ''
    """The one virtualization this release installs under, such as `wsl` for a bridge to the Windows side."""

    checksum: str = CHECKSUM_REQUIRED

    supersedes: tuple[str, ...] = ()
    """Package names this release took over from, which a machine may still have.

    The same field and the same declared-rather-than-discovered reasoning as
    `SystemPackage.supersedes`, and one thing is different: the name is held by a
    manager this entry has nothing to do with. syncthing is `syncthing` under both
    pacman and Homebrew, and this entry declares the release the one install path
    for it.

    What makes it a blocker rather than a duplicate is the service. Two syncthings
    on one machine is two daemons over one config directory and one port, so an
    install that placed the release binary beside a running Homebrew service would
    make the machine worse — which is why this refuses instead of shadowing, and why
    `--force` removing the package is part of the same act as installing.

    Once the release is installed, a copy still on PATH that a row names is the
    move left half done, and `apply` removes it without `--force`: the row is the
    authorization, reviewed in the commit that wrote it. A row prefixed with its
    installer (`cargo:abtop`, `brew:gh`) is only ever that second case. It names a
    copy that conflicts with nothing, so it never blocks the install.
    """

    @property
    def executable(self) -> str:
        """neovim declares the full symlink it creates, so the name comes off its end."""
        if self.command:
            return self.command
        return Path(self.binary_link).name if self.binary_link else self.name

    @property
    def owner(self) -> str | None:
        return owner_of(self.repo)

    def problems(self) -> tuple[str, ...]:
        unknown = (
            (f'requires virtualization {self.requires_virtualization!r}. Known: {", ".join(axes.Virtualization)}',)
            if self.requires_virtualization and self.requires_virtualization not in set(axes.Virtualization)
            else ()
        )
        return (*unknown, *checksum_problems(self, self.checksum), *supersedes_problems(self.supersedes), *Entry.problems(self))


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class CustomInstaller(Entry):
    """A tool with its own distribution mechanism, installed by its own function.

    Everything here is declarative — a host, a repo, a path. *How* the bytes are
    fetched, verified and placed is `providers/custom.py`, because vendors with
    nothing in common do not survive being flattened into fields.
    """

    section: ClassVar[str] = 'custom_installers'

    description: str
    repo: str = ''
    support_repo: str = ''
    assert_repo: str = ''
    url: str = ''
    install_url: str = ''
    installed_path: str = ''
    bundle_install_script: bool = False

    @property
    def owner(self) -> str | None:
        return owner_of(self.repo) if self.repo else None


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class CargoPackage(Entry):
    """A Rust CLI, installed by `cargo binstall` from its own release binaries.

    `linux_target` and `darwin_target` override the Rust target triple for tools
    whose assets are not named after it — fnm ships `fnm-linux.zip`. A target may
    carry `{arch}`, as `{arch}-unknown-linux-musl` does. `linux_arm64_target`
    overrides `linux_target` on an arm64 Linux box, where `{arch}` cannot spell
    the name: fnm's arm64 Linux build is `fnm-arm64.zip`.
    """

    section: ClassVar[str] = 'cargo_packages'
    honored_constraints: ClassVar[tuple[str, ...]] = ('version',)
    asset_fields: ClassVar[tuple[str, ...]] = ('github_repo', 'binary_pattern')

    github_repo: str = ''
    binary_pattern: str = ''
    linux_target: str = ''
    linux_arm64_target: str = ''
    darwin_target: str = ''

    checksum: str = CHECKSUM_REQUIRED
    """`CHECKSUM_STATES`, asked of the archive a bundle downloads for this crate.

    `cargo binstall` fetches its own bytes online and verifies nothing this can
    describe, so the declaration describes the offline channel alone.
    """

    @property
    def owner(self) -> str | None:
        return owner_of(self.github_repo) if self.github_repo else None

    def problems(self) -> tuple[str, ...]:
        return (*checksum_problems(self, self.checksum), *Entry.problems(self))


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class WingetPackage(Entry):
    """A Windows CLI, installed by the Microsoft Store client.

    Its own section rather than a `winget:` column on `SystemPackage`, and the
    reason is mechanism rather than destination. Most of these are `cargo_packages`
    or `github_releases` rows elsewhere; what none of them can be on Windows is the
    thing they are elsewhere, because binstall, the Rust target triple and this
    repo's release-asset code all end at the Unix side. A fifth manager column
    would instead have to be threaded through every table keyed on manager name —
    preference, escalation, the installed-query, the bootstrap — to say that one
    machine installs a tool a different way.

    `repo` and `asset` name where the same binary is published on GitHub, which is
    the offline channel rather than a note about one: the machine that needs these
    most cannot use winget at all, because its network blocks winget outright.
    `create_bundle.add_winget_binaries` stages from that coordinate and
    `providers.winget` installs what it staged — in the general bundler beside
    every other category, because Windows is one more machine to build a bundle
    for rather than a side reached across a boundary.

    `asset` is a field where `GithubRelease` keeps its asset names in code, and the
    split is not an inconsistency. That convention exists because the release
    entries defeat any placeholder vocabulary between them; these need exactly the
    two `{version}` and `{version_num}` spellings, and the alternative — a function
    per tool in a second module — would be code for a fact one string states.

    Deliberately outside the currency check: winget is a registry that owns its own
    upgrades, so asking each package whether it is behind asks a question
    `winget upgrade` already answers for all of them at once. That is the same
    verdict `npm_globals` gets, for the same reason.
    """

    section: ClassVar[str] = 'winget_packages'
    asset_fields: ClassVar[tuple[str, ...]] = ('repo', 'asset')

    winget: str
    """The Microsoft Store id, which is not derivable from `repo`: ripgrep is
    `BurntSushi.ripgrep` and fd is `sharkdp.fd`, but jq is `jqlang.jq` against a
    repo of `jqlang/jq` and eza is `eza-community.eza` — close enough to look like
    a rule and wrong often enough that both are written out."""

    repo: str
    asset: str
    """Where the same binary is published outside the Store, as `owner/name` and
    the Windows asset inside that release's tag.

    The tag is not known until the release is looked up, so the asset carries
    `{version}` or `{version_num}` where the publisher stamps one in — the tag as
    written and the tag from its first digit on."""

    checksum: str = CHECKSUM_REQUIRED
    """`CHECKSUM_STATES`, asked of the Windows asset a bundle downloads.

    The Store installs and verifies its own way, so this describes the offline
    channel — and the machine that channel exists for is the one whose network
    blocks the Store outright, leaving no second route to compare against.
    """

    @property
    def filename(self) -> str:
        """`rg.exe` — what winget leaves behind, what a bundle carries, and what
        has to land in `~/.local/bin`.

        The suffix stays out of `command`, because `Entry.executable` is the name PATH
        is asked for, and Windows appends the suffix to that itself.
        """
        return f'{self.executable}.exe'

    @property
    def owner(self) -> str | None:
        return owner_of(self.repo)

    def problems(self) -> tuple[str, ...]:
        return (*checksum_problems(self, self.checksum), *Entry.problems(self))


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class GoTool(Entry):
    section: ClassVar[str] = 'go_tools'
    honored_constraints: ClassVar[tuple[str, ...]] = ('version',)
    asset_fields: ClassVar[tuple[str, ...]] = ('github_repo', 'binary_pattern')

    package: str
    github_repo: str = ''
    binary_pattern: str = ''

    checksum: str = CHECKSUM_REQUIRED
    """`CHECKSUM_STATES`, asked of the archive a bundle downloads for this tool.

    `go install` reaches the module proxy and verifies through Go's own checksum
    database, a different mechanism on a different artifact, so the declaration
    describes the release asset alone.
    """

    supersedes: tuple[str, ...] = ()
    """What this tool took over from, as `GithubRelease.supersedes` reads it. A
    tool that replaced one under another name, as jactionlint replaced
    actionlint, names the old binary with `go:`."""

    @property
    def owner(self) -> str | None:
        return owner_of(self.github_repo) if self.github_repo else owner_of(self.package)

    def problems(self) -> tuple[str, ...]:
        return (*checksum_problems(self, self.checksum), *supersedes_problems(self.supersedes), *Entry.problems(self))


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class NpmGlobal(Entry):
    """A package from the npm registry, installed globally unless it names a `lockfile`.

    `npm install -g <name>@<version>` pins the top package and resolves every
    dependency fresh on each machine. A row naming a lockfile installs the tree
    that lock records instead, with `npm ci` into a directory of its own, so its
    versions live in the lock rather than in `version`.
    """

    section: ClassVar[str] = 'npm_globals'
    structure: ClassVar[Structure] = Structure.GROUPED
    honored_constraints: ClassVar[tuple[str, ...]] = ('version',)

    lockfile: str = ''
    """A directory holding a `package.json` and the `package-lock.json` npm wrote for it, relative to `packages.yml`."""

    lockfile_dir: Path | None = dc.field(
        default=None, metadata={RESOLVED_BY_LOAD: 'name the directory with lockfile, relative to packages.yml'}
    )
    """The directory `lockfile` names. `load` resolves it and refuses one missing either file."""

    def problems(self) -> tuple[str, ...]:
        found = list(Entry.problems(self))
        if self.lockfile and self.version:
            found.append(f'names both a version and the lockfile {self.lockfile!r}, and the lock is what holds the version')
        return tuple(found)


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class UvTool(Entry):
    """A Python tool installed with `uv tool install`, from PyPI or from a declared index.

    `library_only` marks one pulled in for another tool's benefit — numpy for the
    Jupyter stack — which installs a directory and no console script, so nothing
    should look for it on PATH.
    """

    section: ClassVar[str] = 'uv_tools'
    structure: ClassVar[Structure] = Structure.GROUPED
    honored_constraints: ClassVar[tuple[str, ...]] = ('version',)

    library_only: bool = False

    index: str = ''
    """The `uv_indexes` entry this tool installs from, or empty for PyPI.

    A name rather than a URL, so the URL is declared once, and the name is what uv
    records beside it in the tool's receipt. That receipt is what `uv tool upgrade`
    and a tool's own `update` read the index back from, so nothing machine-wide
    names it.

    A name such an index holds is often a different project's on PyPI, and uv
    falls through to PyPI on a name the first index lacks. `uvtool.install`
    refuses a name the index does not list for that reason.
    """

    index_url: str = dc.field(
        default='', metadata={RESOLVED_BY_LOAD: f'name the index with index, and declare its URL once under {UV_INDEXES}'}
    )
    """The URL `index` names. `load` fills it in, and a declaration cannot set it."""

    repo: str = ''
    """The GitHub `owner/name` whose tag for each version on `index` holds the lock it was tested with.

    A wheel carries no `uv.lock`, and `uv tool install` reads none, so the tag is
    where the install finds the versions its CI ran. Required beside `index`,
    because an index row without one installs every dependency at its newest.
    """

    @property
    def owner(self) -> str | None:
        return owner_of(self.repo) if self.repo else None

    def problems(self) -> tuple[str, ...]:
        found = list(Entry.problems(self))
        if self.index and not self.repo:
            found.append(
                f'installs from the {self.index} index and names no repo, so nothing holds it to the uv.lock its release was tested with'
            )
        if self.repo and not self.index:
            found.append(f'names the repo {self.repo!r} and no index, and only an index install reads a repo')
        if self.repo and repo_slug_of(self.repo) != self.repo:
            found.append(f"declares 'repo' as {self.repo!r}, which is not a GitHub owner/name")
        return tuple(found)


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class GitUvTool(Entry):
    """A Python tool installed with `uv tool install` from a git repo.

    It pins to the newest release tag, because an unpinned git install is the
    degraded state rather than the flexible one.
    """

    section: ClassVar[str] = 'git_uv_tools'

    repo: str

    subdirectory: str = ''
    """The uv workspace member the tool is, as a path from the repo root, or empty where the root is the project.

    uv records it in the receipt beside the tag, so the tool's own `update`
    rebuilds the same member. The lock sits at the workspace root, and only the
    member's closure is read from it.
    """

    supersedes: tuple[str, ...] = ()
    """What this tool took over from, as `GithubRelease.supersedes` reads it. A
    tool renamed in place names its former self with `uv:`."""

    @property
    def owner(self) -> str | None:
        return owner_of(self.repo)

    def problems(self) -> tuple[str, ...]:
        return (*supersedes_problems(self.supersedes), *Entry.problems(self))


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class ShellPlugin(Entry):
    section: ClassVar[str] = 'shell_plugins'

    repo: str

    @property
    def owner(self) -> str | None:
        return owner_of(self.repo)


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class TmuxPlugin(Entry):
    section: ClassVar[str] = 'tmux_plugins'
    structure: ClassVar[Structure] = Structure.KEYED

    repo: str
    install_dir: str

    @property
    def owner(self) -> str | None:
        return owner_of(self.repo)


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class YaziPlugin(Entry):
    """A yazi plugin, cloned to `~/.config/yazi/plugins/<name>.yazi`.

    Declared here rather than left to `ya pkg add`, which is yazi's own package
    manager and writes its state to `~/.config/yazi/package.toml` — a path this
    repo also deployed a file to. Two writers on one path, and the symptom was
    every fresh install failing the symlink stage.

    `name` is what the config asks for and what the directory is called: yazi
    appends the `.yazi` suffix itself, `init.lua` says `require('git')`, and
    `keymap.toml` says `plugin what-size`.
    """

    section: ClassVar[str] = 'yazi_plugins'

    repo: str
    subdirectory: str = ''
    """Where the plugin sits inside its repo, for the one that is a monorepo.
    `yazi-rs/plugins` carries two dozen plugins at its root, so cloning it whole
    would put all of them at the path yazi expects to be one."""

    @property
    def owner(self) -> str | None:
        return owner_of(self.repo)


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class Runtime(Entry):
    """A language runtime, installed by its own version manager.

    `version` is the one release a runtime installs, and `resources/toolchains.py`
    reports any other as drift. Only Go takes one, because `install_go` fetches a
    named tarball. rustup installs what is current, and uv follows the release its
    pre-commit hook pins.

    `min_version` is a floor. Each installer brings the newest release its manager
    offers, which meets any floor upstream has reached, so an apply repairs it.
    `max_version` is refused, because no installer here takes a ceiling.
    """

    section: ClassVar[str] = 'runtimes'
    structure: ClassVar[Structure] = Structure.KEYED
    honored_constraints: ClassVar[tuple[str, ...]] = ('version', 'min_version')

    install_method: str
    repo: str = ''
    url: str = ''

    def problems(self) -> tuple[str, ...]:
        found = list(Entry.problems(self))
        if self.version and self.name not in RUNTIMES_TAKING_A_RELEASE:
            found.append(f"declares 'version' {self.version}, and only {', '.join(RUNTIMES_TAKING_A_RELEASE)} installs a named release")
        return tuple(found)


RUNTIMES_TAKING_A_RELEASE = ('go', 'swift')


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class MasApp(Entry):
    section: ClassVar[str] = 'mas_apps'

    id: int

    opt_in: bool = False
    """The app installs only where the profile, or one of its tool sets, names it under `mas_apps`.

    Every other row reaches every Mac, so a box that builds Apple-platform apps
    takes Xcode and no other Mac does.
    """


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class MacosCask(Entry):
    section: ClassVar[str] = 'macos_casks'


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class FlatpakApp(Entry):
    section: ClassVar[str] = 'flatpak_apps'

    flatpak_id: str


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class SystemConfig(Entry):
    """Configuration the machine owns, rather than payload it installs.

    Its own file, because `packages --source <section>` names a payload and these
    are not payloads: nothing here is fetched, versioned or upgraded. What they
    share with a package is the shape of the question — declared, observed,
    repaired — which is why they are `Entry` rows and not a second mechanism.

    Narrowing is per entry rather than per section, because these rows do not
    divide the way a package section does. The TTY1 login belongs to a machine
    whose compositor replaced the display manager, the docker group belongs to a
    machine that installed docker, and pointing `/etc/zshenv` at the XDG config
    belongs to every machine that asked for zsh. Three unrelated questions, and
    no one coordinate answers them — so an entry names the one that decides it,
    and a new axis is a new field rather than a general narrowing language.
    """

    declared_in: ClassVar[str] = 'system.yml'

    runs_as_this_account: ClassVar[bool] = False
    """Whether every row of this section repairs as this account, never through sudo.

    `problems` refuses `needs_root` on such a section, so `system apply --source
    <section>` converges it on a schedule with nobody there to authorize sudo.
    """

    needs_root: bool = True
    """Whether repairing this row escalates.

    A field with a per-section default rather than a class constant, because it
    is mostly a property of the section and occasionally not: macOS preferences
    are user-level throughout, and accepting the Xcode license is a step that
    needs root. Treating a whole section as privileged would put a password
    prompt in front of a Mac that needs none.
    """

    os_family: str = ''
    virtualization: str = ''
    display_stack: str = ''
    package_manager: str = ''
    """Coordinate narrowings, one per axis.

    Hyprland replacing gdm is a fact about the display stack, not about Arch; the
    Windows font path is a fact about WSL, not about Ubuntu.

    `package_manager` is for a row whose scope is the distribution itself.
    `journal-size` caps the systemd journal on the pacman machines and leaves
    every other distribution on its packaged default, and no other coordinate
    says "Arch".

    A row that only some network's boxes may run, such as `faillock-deny`, lives in
    the overlay that those boxes' profiles name, so no axis says which network a
    box is on.
    """

    requires_package: str = ''
    """Only where this machine's plan installs that system package. Configuring
    docker's group on a server that never installs docker would create a group
    for nothing, and report drift forever on a machine with nothing wrong."""

    opt_in: bool = False
    """The row applies only where the profile, or one of its tool sets, names it under its section's key."""

    @property
    def narrowing(self) -> dict[str, str]:
        """The coordinates this row narrows on, keyed as `Coordinates` spells them."""
        declared = (
            ('os_family', self.os_family),
            ('virtualization', self.virtualization),
            ('display_stack', self.display_stack),
            ('package_manager', self.package_manager),
        )
        return {axis: value for axis, value in declared if value}

    def problems(self) -> tuple[str, ...]:
        wrong = [
            f'declares {axis} {value!r}, which is not an axis value. Known: {", ".join(axes.AXIS_TYPES[axis])}'
            for axis, value in self.narrowing.items()
            if value not in set(axes.AXIS_TYPES[axis])
        ]
        return (*wrong, *Entry.problems(self))


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class GroupMembership(SystemConfig):
    """The current user belongs to a group. `name` is the group."""

    section: ClassVar[str] = 'group_memberships'

    create_group: bool = False
    """Whether to create the group when the package that owns it did not."""


SCOPES = ('system', 'user')
"""Which systemd manager owns a unit. There is no third."""


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class SystemdUnit(SystemConfig):
    """A unit's enablement, and optionally that it is running. `name` is the unit."""

    section: ClassVar[str] = 'systemd_units'

    enabled: bool = True
    active: bool = False
    """An *additional* requirement to start it, and only meaningful beside
    `enabled: true` — disabling a unit has never stopped one, and asserting that
    it also stopped would report drift on the machine that just disabled it."""

    scope: str = 'system'
    """Which manager reads and writes this unit.

    `user` puts `--user` in every invocation, which is the only way a unit under
    `~/.config/systemd/user/` can be reached at all. Not a narrowing key: it does
    not decide whether a row applies to a machine, only how that machine is asked.
    """

    def problems(self) -> tuple[str, ...]:
        # `SystemConfig.problems(self)` rather than `super()`, for the reason
        # ManagedFile.problems spells out.
        wrong = []
        if self.scope not in SCOPES:
            wrong.append(f'declares scope {self.scope!r}; a unit is owned by the {" or ".join(SCOPES)} manager')
        if self.scope == 'user' and self.needs_root:
            wrong.append("declares scope user with needs_root; `sudo systemctl --user` reaches root's manager, not this account's")
        return (*wrong, *SystemConfig.problems(self))


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class ManagedFile(SystemConfig):
    """A root-owned configuration file this repo owns some or all of.

    `content` means the whole file is ours and is compared exactly; `append_line`
    means the file is the OS's and only the presence of one line is ours. Exactly
    one of them, because a file that is both wholly ours and only partly ours is
    not a state anything can converge on.

    Never `/Library/Managed Preferences`: macOS deletes a file there at the next
    login or profile install unless a configuration profile wrote it.
    """

    section: ClassVar[str] = 'managed_files'

    path: str
    content: str = ''
    append_line: str = ''
    mode: str = '0644'

    alternate_path: str = ''
    """Where the file lives instead, when that path's parent directory exists.

    One entry rather than two, and one field rather than a coordinate, because
    the fact is neither a distribution nor a package manager: Debian builds zsh
    with `--enable-etcdir=/etc/zsh`, so its system zshenv is `/etc/zsh/zshenv`
    and everyone else's is `/etc/zshenv`. Writing ours to the wrong one is silent
    — zsh reads the other, and `~/.config/zsh/.zshrc` never loads at all.
    """

    def problems(self) -> tuple[str, ...]:
        if bool(self.content) == bool(self.append_line):
            declared = 'both content and append_line' if self.content else 'neither content nor append_line'
            return (f'declares {declared}; a managed file is either wholly ours or one line of ours', *SystemConfig.problems(self))
        return SystemConfig.problems(self)


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class LoginShell(SystemConfig):
    """The current user's login shell. `name` is the shell's binary."""

    section: ClassVar[str] = 'login_shell'


DEFAULTS_TYPES = ('bool', 'int', 'string')


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class MacosDefault(SystemConfig):
    """One `defaults` key, and the value this Mac should have for it.

    The best conversion candidate in the repository, and the reason is specific:
    `defaults` is the only subsystem here with a native, unprivileged, exact read
    side. Seventy-three write-only `defaults write` calls could never answer
    "does this Mac match?"; the same seventy-three rows as data can.

    `value` is a string whatever `type` says, and always quoted in the YAML. An
    unquoted `0.11` is a float that stringifies to `0.1`, which is the mistake
    the version constraints already made once — and `defaults` takes a string on
    the command line regardless.
    """

    section: ClassVar[str] = 'macos_defaults'

    domain: str
    key: str
    type: str
    value: str
    name: str = ''
    needs_root: bool = False

    dict_key: str = ''
    """The key *inside* the value, for the five entries using `-dict-add`. Their
    read is a plist lookup rather than a string compare, which is why the schema
    says so rather than the provider guessing from the shape of the output."""

    current_host: bool = False
    """`defaults -currentHost`, which is a different store and not a flag on the
    same one. One entry uses it, and reading it from the ordinary store answers
    "absent" forever."""

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> Self:
        """Derive `name` from the address rather than asking for it twice.

        A row's identity *is* its domain, key and dict key; a hand-written slug
        beside them would be a second spelling that can disagree, and 73 of them
        would be invented rather than meant. The derived form is also what
        `check` prints, which is the string to paste after `defaults read`.

        `Entry.from_mapping.__func__` rather than `super()`: `dataclass(slots=True)`
        rebuilds the class, leaving the zero-argument form's `__class__` cell
        pointing at the original and raising TypeError on every call.
        """
        if 'name' not in raw and 'domain' in raw and 'key' in raw:
            address = [str(raw['domain']), str(raw['key']), *([str(raw['dict_key'])] if raw.get('dict_key') else [])]
            raw = {**raw, 'name': '/'.join(address)}
        return Entry.from_mapping.__func__(cls, raw)  # type: ignore[attr-defined,no-any-return]

    def problems(self) -> tuple[str, ...]:
        if self.type in DEFAULTS_TYPES:
            return SystemConfig.problems(self)
        return (f'declares type {self.type!r}, which is not one of {", ".join(DEFAULTS_TYPES)}', *SystemConfig.problems(self))


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class MacosDock(SystemConfig):
    """The Dock's apps between Finder and the Trash, in order, with no folder stacks.

    Its own section rather than a `macos_defaults` row, because the Dock's apps
    are one `persistent-apps` array of tile dictionaries, which `defaults write`
    cannot spell as one typed value. Finder and the Trash are fixed ends of every
    Dock, so neither is listed.
    """

    section: ClassVar[str] = 'macos_dock'

    apps: tuple[str, ...]
    needs_root: bool = False

    def problems(self) -> tuple[str, ...]:
        found = [
            f'lists {app!r}, which is not an absolute path to an .app bundle'
            for app in self.apps
            if not (app.startswith('/') and app.endswith('.app'))
        ]
        if not self.apps:
            found.append('lists no apps')
        return (*found, *SystemConfig.problems(self))


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class Step(SystemConfig):
    """A piece of machine state with no shared mechanism behind it.

    `~/Library` being visible is a file flag, the screenshot directory existing
    is a directory existing, the Xcode license is a `sudo` write, OrbStack's
    plugin directory is a JSON merge, and the Windows font path is discovered by
    asking Windows. The rows have nothing in common, and each is a pair of
    functions in `providers/steps.py`.

    This is the `custom_installers` shape — the declaration says which, and
    `providers/steps.py` says how — because a `check:`/`apply:` argv pair in YAML
    would be a command language invented for these rows, and most of them would
    not fit it anyway.

    `needs_root` defaults to False here rather than to the section default,
    because most rows are user-level. A row that writes as root declares it.
    """

    section: ClassVar[str] = 'steps'

    STAGES: ClassVar[tuple[str, ...]] = ('system_apps_config', 'system_config')
    """The stages a row may name, spelled as `--through` takes them.

    Only these two, because every stage between them installs payload and a step
    configures the machine. `registry.STEP_STAGES` looks each up as it loads.
    """

    needs_root: bool = False

    stage: str = ''
    """The stage the row runs at, or '' for `system_config`, where every other row runs.

    `system_apps_config` is for a row that has to run before the brew upgrade and
    every clone, such as accepting the license of an Xcode `mas_apps` installed.
    """

    def problems(self) -> tuple[str, ...]:
        # `SystemConfig.problems(self)` rather than `super()`, for the reason
        # ManagedFile.problems spells out.
        if self.stage and self.stage not in self.STAGES:
            return (f'declares stage {self.stage!r}, which is not one of {", ".join(self.STAGES)}', *SystemConfig.problems(self))
        return SystemConfig.problems(self)


EVERY = re.compile(r'([1-9][0-9]*)([mhdw])')
"""A timer's interval: a whole number of minutes, hours, days or weeks."""

EVERY_SECONDS = {'m': 60, 'h': 60 * 60, 'd': 24 * 60 * 60, 'w': 7 * 24 * 60 * 60}

AT = re.compile(r'([01][0-9]|2[0-3]):[0-5][0-9]')
"""A daily timer's local time of day, on a 24-hour clock."""


def repeats_on_a_calendar(seconds: int) -> bool:
    """Whether a wall-clock calendar fires every `seconds`: an interval dividing an
    hour or a day evenly, or one week. 45 minutes would fire at :00 and :45."""
    hour, day = EVERY_SECONDS['h'], EVERY_SECONDS['d']
    return seconds == EVERY_SECONDS['w'] or (seconds < hour and hour % seconds == 0) or (seconds % hour == 0 and day % seconds == 0)


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class UserTimer(SystemConfig):
    """A command this account runs on an interval, and the report each run leaves.

    `dotfiles timers run <name>` is what the unit starts. It runs `argv` and
    appends one line naming the row to the timer-reports file. `~` in `argv` is
    expanded when the timer runs.
    """

    section: ClassVar[str] = 'user_timers'
    runs_as_this_account: ClassVar[bool] = True

    needs_root: bool = False
    argv: tuple[str, ...]
    every: str
    at: str = ''
    passing_exit_codes: tuple[int, ...] = ()
    """Exit codes besides 0 that record a pass, as systemd's SuccessExitStatus does.

    For a command whose nonzero exit says it waits rather than that it failed,
    such as a send that holds its work until the server answers. The run's line
    still records the real exit code, so a reader tells the wait from the run.
    """
    supersedes: tuple[str, ...] = ()
    """The timers this one took over from. Wherever this row installs, `apply`
    disables and deletes each one's units, so a box no session reaches still sheds
    the old timer at its next apply."""

    @property
    def seconds(self) -> int:
        found = EVERY.fullmatch(self.every)
        assert found, self.every
        return int(found.group(1)) * EVERY_SECONDS[found.group(2)]

    def problems(self) -> tuple[str, ...]:
        wrong = []
        if not self.argv:
            wrong.append('declares an empty argv; a timer runs a command')
        if not EVERY.fullmatch(self.every):
            wrong.append(f'declares every {self.every!r}; write a whole number and one of m, h, d or w, as 10m or 1d')
        elif not repeats_on_a_calendar(self.seconds):
            wrong.append(f'declares every {self.every!r}; a timer fires on the wall clock, so use one dividing an hour or a day, or 1w')
        if self.at:
            if self.every != '1d':
                wrong.append(f'declares at {self.at!r} with every {self.every!r}; a time of day needs every 1d')
            if not AT.fullmatch(self.at):
                wrong.append(f'declares at {self.at!r}; write a quoted 24-hour HH:MM, as "07:00"')
        if self.needs_root:
            wrong.append('declares needs_root; a user timer runs as this account')
        wrong.extend(
            f'declares passing exit code {code}; name one from 1 to 255, because 0 always passes'
            for code in self.passing_exit_codes
            if not 1 <= code <= 255
        )
        if self.name in self.supersedes:
            wrong.append(f'supersedes {self.name}, which is its own name; a timer that supersedes itself would remove itself')
        return (*wrong, *SystemConfig.problems(self))


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class UserService(SystemConfig):
    """A command this account keeps running, started again whenever it exits.

    The unit starts `argv` itself, so the manager's stop signal reaches the command.
    `argv[0]` names a program the first pass installs, which is what decides the
    machines a row applies to, and it is resolved on the unit's PATH when the unit is
    written. `~` in the rest is expanded then.
    """

    section: ClassVar[str] = 'user_services'
    runs_as_this_account: ClassVar[bool] = True

    needs_root: bool = False
    argv: tuple[str, ...]

    def problems(self) -> tuple[str, ...]:
        wrong = []
        if not self.argv:
            wrong.append('declares an empty argv; a service runs a command')
        elif '/' in self.argv[0] or self.argv[0].startswith('~'):
            wrong.append(f'starts {self.argv[0]!r}; name the program bare, as a packages.yml entry installs it')
        if self.needs_root:
            wrong.append('declares needs_root; a user service runs as this account')
        return (*wrong, *SystemConfig.problems(self))


SECTION_CLASSES: tuple[type[Entry], ...] = (
    SystemPackage,
    Runtime,
    GithubRelease,
    CustomInstaller,
    CargoPackage,
    WingetPackage,
    GoTool,
    NpmGlobal,
    UvTool,
    GitUvTool,
    ShellPlugin,
    TmuxPlugin,
    YaziPlugin,
    MasApp,
    MacosCask,
    FlatpakApp,
)
"""In `packages.yml` order, which is what `packages list` and the run record render."""

SECTIONS: dict[str, type[Entry]] = {cls.section: cls for cls in SECTION_CLASSES}

SYSTEM_SECTION_CLASSES: tuple[type[SystemConfig], ...] = (
    GroupMembership,
    SystemdUnit,
    ManagedFile,
    LoginShell,
    MacosDefault,
    MacosDock,
    Step,
    UserTimer,
    UserService,
)
"""`system.yml`, in its own map rather than merged into `SECTIONS`.

`SECTIONS` is what a manifest subscribes to, what `packages list --section`
offers and what `validate.py` walks. None of those are true of a group
membership, so merging the two would put system configuration behind the
`packages` noun — which the whole point of a `system` resource is to stop.
"""

SYSTEM_SECTIONS: dict[str, type[Entry]] = {cls.section: cls for cls in SYSTEM_SECTION_CLASSES}

ALL_SECTIONS: dict[str, type[Entry]] = {**SECTIONS, **SYSTEM_SECTIONS}

BARE_SECTIONS = frozenset({'macos_taps', UV_INDEXES, RETIRED})
"""Sections holding bare strings, so there is no row to carry a field or a
constraint. `macos_taps` is a list of tap names, `uv_indexes` maps an index
name to its URL, which `uv_indexes()` checks, and `retired` lists
installer-prefixed names, which `retired_rows()` checks. A dataclass for any of
them would validate nothing more."""


@dc.dataclass(frozen=True, slots=True)
class Catalog:
    """`packages.yml`, parsed once and indexed.

    Nothing downstream re-reads the file and no provider takes a path — every
    reader gets attribute access on this object instead.
    """

    entries: Mapping[str, tuple[Entry, ...]]
    macos_taps: tuple[str, ...]
    uv_indexes: Mapping[str, str]
    source: Path
    system_source: Path
    retired: tuple[str, ...] = ()
    """The `retired` rows, each `<installer>:<name>`, whose copy `apply` removes wherever one is found."""

    def section(self, name: str) -> tuple[Entry, ...]:
        return self.entries[name]

    def file_for(self, section: str) -> Path:
        return self.system_source if section in SYSTEM_SECTIONS else self.source

    def find(self, section: str, name: str) -> Entry:
        """Fail rather than default: a manifest naming a package that does not
        exist is the drift `packages verify` was written to catch, and it is
        caught here now, on every command, instead of in a separate verb."""
        for entry in self.entries[section]:
            if entry.name == name:
                return entry
        raise CatalogError((DeclarationIssue(section, f'no entry named {name!r} in {self.file_for(section)}'),))

    def runtime(self, name: str) -> Runtime:
        found = self.find('runtimes', name)
        assert isinstance(found, Runtime)
        return found

    def all_entries(self) -> Iterator[Entry]:
        for section in ALL_SECTIONS:
            yield from self.entries[section]


SAFE_LOADER = yaml.CSafeLoader if yaml.__with_libyaml__ else yaml.SafeLoader
"""libyaml's safe loader where PyYAML was built with it, as its wheels are.

Every plan, check and apply parses the whole declaration, and the pure-Python
loader made that parse a large share of an offline `check`. Both loaders resolve
the same safe tags and raise `yaml.YAMLError`; only the wording of a parse error
differs.
"""

BASE_LOADER = yaml.CBaseLoader if yaml.__with_libyaml__ else yaml.BaseLoader
"""libyaml's base loader where PyYAML was built with it, for a file whose every scalar must stay a string.

`.pre-commit-config.yaml` pins the uv release, and every plan, check and apply
reads that pin. The file is long, so the pure-Python loader made its parse the
slow part of that read. Both loaders resolve no tags at all, so a rev written
`0.10` stays `0.10` under either.
"""


def parse_yaml(text: str) -> Any:
    """One YAML document under the safe tags, as `yaml.safe_load` reads it."""
    return yaml.load(text, Loader=SAFE_LOADER)


def parsed(source: Path) -> dict[str, Any]:
    """One declaration file as a mapping, or a refusal naming where it broke.

    `validate.declaration` catches `CatalogError` alone. A bare `YAMLError` would
    reach the boundary as a traceback and exit 1, which is `DRIFT`.

    The parser's message is kept whole, because it carries the line and column.
    """
    try:
        return parse_yaml(source.read_text()) or {}
    except yaml.YAMLError as unparseable:
        raise CatalogError((DeclarationIssue(source.name, f'will not parse as YAML — {unparseable}'),)) from unparseable


def load(path: Path | None = None, *, system: Path | None = None, overlays: Sequence[Path] = ()) -> Catalog:
    """Parse and validate the whole declaration, or raise with every problem in it.

    Two files, one object. `system` defaults to `system.yml` beside the packages
    file rather than to an absolute path, so a test pointing `path` at a
    synthetic tree gets that tree's system declaration — or, where it wrote none,
    an empty one — instead of silently reading the real machine's.

    Each overlay's `install/system.yml` adds its rows to base's under the same
    section keys. A row name that two files declare in one section is refused.
    """
    source = path or paths.packages_file()
    system_source = system or (source.parent / 'system.yml')
    overlay_systems = tuple(found for overlay in overlays if (found := overlay / 'install' / 'system.yml').is_file())
    declared = {
        source: parsed(source),
        system_source: parsed(system_source) if system_source.is_file() else {},
        **{overlay_system: parsed(overlay_system) for overlay_system in overlay_systems},
    }

    issues: list[DeclarationIssue] = []
    entries: dict[str, tuple[Entry, ...]] = {}

    for section, cls in ALL_SECTIONS.items():
        rows, section_issues = build(declared[file_for(cls, source, system_source)].get(section), cls)
        if cls.declared_in == 'system.yml':
            for overlay_system in overlay_systems:
                added, added_issues = build(declared[overlay_system].get(section), cls)
                taken = {row.name for row in rows}
                issues.extend(
                    DeclarationIssue(section, f'{row.name} is declared in both base and {overlay_system}')
                    for row in added
                    if row.name in taken
                )
                rows = (*rows, *(row for row in added if row.name not in taken))
                section_issues.extend(added_issues)
        entries[section] = rows
        issues.extend(section_issues)

    indexes, index_issues = uv_indexes(declared[source].get(UV_INDEXES))
    issues.extend(index_issues)
    entries[UvTool.section], unresolved = with_index_urls(entries[UvTool.section], indexes)
    issues.extend(unresolved)
    entries[NpmGlobal.section], unlocked = with_lockfile_dirs(entries[NpmGlobal.section], source.parent)
    issues.extend(unlocked)
    retired, retired_issues = retired_rows(declared[source].get(RETIRED), entries)
    issues.extend(retired_issues)

    for file, raw in declared.items():
        is_system = file == system_source or file in overlay_systems
        known = set(SYSTEM_SECTIONS) if is_system else set(SECTIONS) | BARE_SECTIONS
        for unknown in sorted(set(raw) - known):
            where = 'system.yml' if is_system else 'packages.yml'
            issues.append(DeclarationIssue(unknown, f'is not a section any reader knows, so nothing reads it out of {where}'))

    if issues:
        raise CatalogError(tuple(issues))

    return Catalog(
        entries=entries,
        macos_taps=tuple(declared[source].get('macos_taps') or ()),
        uv_indexes=indexes,
        source=source,
        system_source=system_source,
        retired=retired,
    )


def uv_indexes(declared: Any) -> tuple[dict[str, str], list[DeclarationIssue]]:
    """Each declared index name and its URL, plus everything wrong with them."""
    if declared is None:
        return {}, []
    if not isinstance(declared, Mapping):
        return {}, [DeclarationIssue(UV_INDEXES, f'is a {type(declared).__name__} where a mapping of name to URL is expected')]
    indexes, issues = {}, []
    for name, url in declared.items():
        if not isinstance(url, str) or not url.startswith(('https://', 'http://')):
            issues.append(DeclarationIssue(UV_INDEXES, f'{name} is {url!r}, which is not an http(s) URL'))
            continue
        indexes[str(name)] = url
    return indexes, issues


def with_index_urls(rows: tuple[Entry, ...], indexes: Mapping[str, str]) -> tuple[tuple[Entry, ...], list[DeclarationIssue]]:
    """`uv_tools` with each named index's URL filled in, and a refusal for each name nothing declares."""
    resolved: list[Entry] = []
    issues: list[DeclarationIssue] = []
    for row in rows:
        if isinstance(row, UvTool) and row.index:
            if row.index not in indexes:
                issues.append(
                    DeclarationIssue(UvTool.section, f'{row.name} names the index {row.index!r}, which {UV_INDEXES} does not declare')
                )
            else:
                row = dc.replace(row, index_url=indexes[row.index])
        resolved.append(row)
    return tuple(resolved), issues


def retired_rows(declared: Any, entries: Mapping[str, tuple[Entry, ...]]) -> tuple[tuple[str, ...], list[DeclarationIssue]]:
    """The `retired` rows, plus everything wrong with them.

    A row that an entry also installs is refused, because `apply` would install
    the copy and remove it again on every run.
    """
    if declared is None:
        return (), []
    if not isinstance(declared, list):
        return (), [DeclarationIssue(RETIRED, f'is a {type(declared).__name__} where a list of installer-prefixed names is expected')]
    rows: list[str] = []
    issues: list[DeclarationIssue] = []
    for row in declared:
        if not isinstance(row, str):
            issues.append(DeclarationIssue(RETIRED, f'{row!r} is a {type(row).__name__}, not an installer-prefixed name'))
            continue
        installer, name = superseded_row(row)
        if installer not in RETIRABLE_INSTALLERS or not name:
            known = ', '.join(f'{prefix}:<name>' for prefix in RETIRABLE_INSTALLERS)
            issues.append(DeclarationIssue(RETIRED, f'{row} names no installer whose copy a retired row finds. Known: {known}'))
            continue
        if row in rows:
            issues.append(DeclarationIssue(RETIRED, f'{row} is listed more than once'))
            continue
        issues.extend(
            DeclarationIssue(
                RETIRED, f'{row} is also installed by {entry.section} {entry.name}, so apply would install it and then remove it'
            )
            for entry in entries_installing(installer, name, entries)
        )
        rows.append(row)
    return tuple(rows), issues


def entries_installing(installer: str, name: str, entries: Mapping[str, tuple[Entry, ...]]) -> list[Entry]:
    """The entries that install the copy a retired row names.

    A cask by its name, an App Store app by its id, a uv tool by its package, and
    a placed file by its executable.
    """
    if installer == 'cask':
        return [entry for entry in entries[MacosCask.section] if entry.name == name]
    if installer == 'mas':
        return [entry for entry in entries[MasApp.section] if isinstance(entry, MasApp) and str(entry.id) == name]
    if installer == 'uv':
        uv_entries = chain.from_iterable(entries[cls.section] for cls in (UvTool, GitUvTool))
        return [entry for entry in uv_entries if entry.name == name]
    placers = (GoTool,) if installer == 'go' else (GithubRelease, CustomInstaller)
    placed_entries = chain.from_iterable(entries[cls.section] for cls in placers)
    return [entry for entry in placed_entries if entry.executable == name]


NPM_LOCK_FILES = ('package.json', 'package-lock.json')
"""What `npm ci` reads from a locked `npm_globals` row's directory."""


def with_lockfile_dirs(rows: tuple[Entry, ...], declared_in: Path) -> tuple[tuple[Entry, ...], list[DeclarationIssue]]:
    """`npm_globals` with each `lockfile` resolved against the file declaring it, and a refusal for each directory short of a file."""
    resolved: list[Entry] = []
    issues: list[DeclarationIssue] = []
    for row in rows:
        if isinstance(row, NpmGlobal) and row.lockfile:
            directory = (declared_in / row.lockfile).resolve()
            if absent := [name for name in NPM_LOCK_FILES if not (directory / name).is_file()]:
                issues.append(
                    DeclarationIssue(
                        NpmGlobal.section, f'{row.name} names the lockfile {row.lockfile!r}, which holds no {" or ".join(absent)}'
                    )
                )
            else:
                row = dc.replace(row, lockfile_dir=directory)
        resolved.append(row)
    return tuple(resolved), issues


def raw_sections(path: Path) -> dict[str, Any]:
    """A declaration file as written, before any of it is modeled.

    A `Catalog` cannot answer for what modeling discards, such as a section that no
    dataclass claims. An empty file is `{}`, and a missing one raises, as in `load`.
    """
    return parse_yaml(path.read_text()) or {}


def file_for(cls: type[Entry], packages: Path, system: Path) -> Path:
    return system if cls.declared_in == 'system.yml' else packages


def build(declared: Any, cls: type[Entry]) -> tuple[tuple[Entry, ...], list[DeclarationIssue]]:
    """One section's rows, plus everything wrong with them."""
    issues: list[DeclarationIssue] = []
    rows: list[Entry] = []
    seen: set[str] = set()

    if declared is not None and not isinstance(declared, CONTAINER[cls.structure]):
        wanted = 'a list of entries' if cls.structure is Structure.LIST else 'a mapping'
        return (), [DeclarationIssue(cls.section, f'is a {type(declared).__name__} where every reader expects {wanted}')]

    for label, raw in raw_rows(declared, cls):
        if not isinstance(raw, Mapping):
            issues.append(DeclarationIssue(cls.section, f'{label} is {type(raw).__name__}, not a mapping'))
            continue
        try:
            entry = cls.from_mapping(raw)
        except EntryError as problem:
            # The name where there is one: a positional label is the fallback for
            # the row that is broken *because* it has no name.
            issues.append(DeclarationIssue(cls.section, f'{raw.get("name") or label} {problem}'))
            continue

        issues.extend(DeclarationIssue(cls.section, f'{entry.name} {problem}') for problem in entry.problems())
        if entry.name in seen:
            issues.append(DeclarationIssue(cls.section, f'{entry.name} is declared more than once'))
        seen.add(entry.name)
        rows.append(entry)

    return tuple(rows), issues


CONTAINER: dict[Structure, type] = {Structure.LIST: list, Structure.GROUPED: dict, Structure.KEYED: dict}


def raw_rows(declared: Any, cls: type[Entry]) -> Iterator[tuple[str, Any]]:
    """Yield `(label, mapping)` for each row, flattening whichever shape the section uses.

    The label is what a DeclarationIssue names the row by before it is known to have a
    name — an entry missing its `name` still has to be findable in the file.
    """
    if declared is None:
        return

    if cls.structure is Structure.LIST:
        for index, raw in enumerate(declared):
            yield f'entry #{index}', raw

    elif cls.structure is Structure.GROUPED:
        for group, rows in declared.items():
            for index, raw in enumerate(rows or ()):
                yield f'{group} entry #{index}', raw

    else:
        for key, raw in declared.items():
            yield key, {'name': key, **raw} if isinstance(raw, Mapping) else raw


HINTS: dict[type, dict[str, Any]] = {}


def resolved_hints(cls: type[Entry]) -> dict[str, Any]:
    """Resolved annotations, cached — `from __future__ import annotations` makes
    the raw ones strings, and every row of a section would otherwise re-resolve."""
    if cls not in HINTS:
        HINTS[cls] = typing.get_type_hints(cls)
    return HINTS[cls]


def is_required(field: dc.Field) -> bool:
    return field.default is dc.MISSING and field.default_factory is dc.MISSING


def typed(key: str, annotation: Any, value: Any) -> Any:
    """Check one value against its declared type, converting only lists to tuples.

    Nothing is coerced. An unquoted `min_version: 0.11` is a float, and silently
    stringifying it turns 0.10 into "0.1" — so it is rejected with the fix in the
    message instead.
    """
    if annotation is str and not isinstance(value, str):
        raise EntryError(f"declares '{key}' as the {type(value).__name__} {value!r}; quote it to make it a string")

    if annotation is str:
        return value
    if annotation is bool and isinstance(value, bool):
        return value
    # bool is a subclass of int, so `requires_github_auth: true` would otherwise
    # pass as an id.
    if annotation is int and isinstance(value, int) and not isinstance(value, bool):
        return value
    if annotation == tuple[int, ...]:
        if isinstance(value, list) and all(isinstance(row, int) and not isinstance(row, bool) for row in value):
            return tuple(value)
        raise EntryError(f"declares '{key}' as {value!r}, which is not the list of whole numbers this section reads")
    if annotation is not bool and annotation is not int and isinstance(value, list) and all(isinstance(row, str) for row in value):
        return tuple(value)

    raise EntryError(f"declares '{key}' as {value!r}, which is not the {spelled(annotation)} this section reads")


def spelled(annotation: Any) -> str:
    return getattr(annotation, '__name__', None) or 'list of strings'
