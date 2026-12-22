"""The resources, each with the same verbs applied to one part of the machine.

`check` never writes and `apply` is `check` plus acting on what it found. That is
structural rather than a promise: nothing here takes a `--dry-run`, because there
is no code path a flag could switch off.

Every noun's verbs are driven by the Resource protocol in `resources/`. Only
browsing — `list`, `show`, `search` — goes through `bridge.py`.
"""

from __future__ import annotations

import datetime as dt
import shutil
from collections.abc import Sequence
from itertools import chain
from pathlib import Path

import typer

from dotfiles import bridge
from dotfiles import bundle_requests
from dotfiles import catalog
from dotfiles import deploy
from dotfiles import engine
from dotfiles import envfile
from dotfiles import gitconfig
from dotfiles import install_versions
from dotfiles import offline_bundle
from dotfiles import paths
from dotfiles import reconcile
from dotfiles import registry
from dotfiles import status
from dotfiles.commands import EACH_PLUGIN_REMOTE
from dotfiles.commands import RELEASES_AND_MANAGERS
from dotfiles.commands import THE_MANAGERS
from dotfiles.commands import ProfileOption
from dotfiles.commands import QuietOption
from dotfiles.commands import VerboseOption
from dotfiles.commands import currency
from dotfiles.commands import refresh_flag
from dotfiles.commands import verbosity
from dotfiles.output import CHANGE_COLORS
from dotfiles.output import SUBJECT_COLUMN
from dotfiles.output import VERDICT_COLUMN
from dotfiles.output import console
from dotfiles.output import emit_json
from dotfiles.output import emit_text
from dotfiles.output import error
from dotfiles.output import hint
from dotfiles.output import render_result
from dotfiles.output import warn
from dotfiles.resources import auth
from dotfiles.resources import credentials
from dotfiles.resources import symlinks
from dotfiles.results import Lens
from dotfiles.results import ResourceResult
from dotfiles.session import Session
from dotfiles.symlinks import core
from dotfiles.vocabulary import ExitCode
from dotfiles.vocabulary import address as addressed


def report_and_exit(
    results: Sequence[ResourceResult],
    as_json: bool,
    *,
    machine: str,
    when: dt.datetime,
    lens: Lens,
) -> None:
    """Print every resource the walk covered, and exit with the code all of them earn.

    Every one, because a selection can hold more than the noun it was typed under:
    `needed_by` puts a runtime in it whenever the section wanting that runtime
    resolves, so `packages plan --source cargo_packages` measures the Rust
    toolchain too. Reporting the first row alone exited 0 on a machine whose
    rehearsed write would have had a whole toolchain to install.

    **The same document the composite verbs emit, for one row and for nine.** This
    door answered a bare object for a single result and an array for several, so
    the very case above — the one that had already been fixed on the exit code —
    changed the shape of stdout underneath a reader who had asked for a package
    section. Which of the two arrived was decided by a `needed_by` edge in the
    declaration, which is not a fact any caller of this door holds. `status.document`
    says the rest.
    """
    if as_json:
        emit_json(status.document(results, machine, when, verb=str(lens)))
    else:
        for result in results:
            render_result(result, console)
    raise typer.Exit(reconcile.exit_code(list(results)))


def survey(
    address: str,
    profile: Path | None,
    lens: Lens,
    as_json: bool,
    refresh: bool,
    *,
    source: str | None = None,
    owner: str | None = None,
    entries: frozenset[str] = frozenset(),
    offline: bool = False,
) -> None:
    """One noun's selection, through the same engine and the same fold the composite uses.

    **`refresh` has no default, so every door states its own answer.** Both answers
    are live, and failing fast beats defaulting: a parameter defaulted to what its
    first callers wanted has every site written afterwards silently answering for
    them. That is not hypothetical here —
    `system` and `plugins` each spent a release answering `False` while the
    composite verbs measured, and a person found both. The parser is the one check
    that reaches a door nobody has written yet.

    One noun, not always one resource: `--source` selects by address, and an
    address carries its own resource, so a section whose runtime is declared
    `needed_by` puts that runtime in the walk. `report_and_exit` prints all of it.

    Narrowed by address rather than by a per-resource function, so a resource
    cannot answer one way here and another way under `dotfiles plan` — which is
    what seven parallel `check_*` functions made possible and eventually true.

    The selectors are the same ones `apply` takes, resolved the same way, because a
    read that cannot express the write's scope is not a rehearsal of it. Narrowing
    to a section with no read-only preview was the one case where a preview is
    worth most.

    `offline` reports the staged bundle before measuring, as the composite does, and
    stages nothing — a read verb that unpacked a tarball would be writing. Sharing
    `reconcile.report_bundle` rather than wording it here is what stops this door and
    the composite one describing the same bundle two ways.

    The document is stamped from `dt.datetime.now` rather than from a `runs.begin`,
    because this door deliberately files no run: a read verb is what a timer calls
    and what a person types between applies, and a record per invocation is what
    filled the state directory with thousands of empty files once already. The machine is the
    resolved name for the reason the composite `check` takes it that way — under the
    timer nothing is passed and nothing is exported, and the document once said the
    machine was `""` while the walk had correctly read `~/.env`.
    """
    began = dt.datetime.now(dt.UTC)
    session = Session.resolve(profile, owner, entries=entries, offline=offline, refresh=refresh)
    if offline:
        reconcile.report_bundle(offline_bundle.describe(), session.machine_name)
    selection = reconcile.narrowed(engine.Selection.of(*selected(address, source, entries)), session)
    walked = reconcile.fold(engine.assess(session, selection), lens)
    report_and_exit(walked, as_json, machine=session.machine_name, when=began, lens=lens)


def selected(resource: str, source: str | None, entries: frozenset[str] = frozenset()) -> tuple[str, ...]:
    """The addresses this noun's narrowings name, plus whatever they cannot install without.

    A section names a provider and an address is `resource/provider`, so `--source`
    is a set of addresses rather than the intersection of a section against a
    hand-written phase-to-provider column.

    Every provider `serving` names, not only the one that owns the section:
    `needed_by` says a runtime is wanted *because* this section resolved, so
    narrowing to the section and dropping the runtime asks for something that
    cannot install. The addresses carry their own resources, which is what lets a
    `packages` selection reach `toolchains` without naming it here.

    **A named entry reaches the same runtime through the same relation**, one row
    below `--source`. Which *entries* are wanted is the resolver's — an address is
    as fine as a selection gets, so a single entry has none of its own and is
    filtered out of the plan instead — but what those entries *need* is a
    selection question, and leaving it here made the two flags disagree about one
    machine: `packages plan --source cargo_packages` walked the Rust toolchain and
    `packages plan --package ripgrep` did not, so the second rehearsed a run that
    would have failed with `cargo: No such file or directory`.

    `reconcile.narrowed` reduces the selection afterwards to whatever providers
    the narrowed plan left, so a prerequisite offered here and not wanted costs a
    row nobody sees.
    """
    needed = prerequisites(entries)
    if not source:
        return (resource, *needed)
    provider = registry.for_section(source)
    if provider is None:
        error(f'nothing installs {source}: {registry.UNPROVIDED.get(source, "no provider claims that section")}')
        raise typer.Exit(ExitCode.USAGE)
    if provider.resource != resource:
        error(f'{source} belongs to {provider.resource}, not {resource}')
        raise typer.Exit(ExitCode.USAGE)
    return (*(addressed(one.resource, one.name) for one in registry.serving(source)), *needed)


def prerequisites(entries: frozenset[str]) -> tuple[str, ...]:
    """The addresses the named entries cannot install without.

    Resolved from the declaration rather than from the plan, because this decides
    the walk and the walk is chosen before a machine is resolved on the `apply`
    path. It is the same relation the resolver reads — an entry's section, and
    what `registry.required_by` says that section needs — so the plan and the run
    cannot come to different conclusions about one entry.

    A name the declaration does not carry contributes nothing and is not refused
    here. `reconcile.confirm_reachable` is where a name is measured against the
    run, against the *selection* rather than the whole plan, and it is what keeps
    `packages apply --package uv` a usage error naming the toolchain that carries
    it: a runtime is gated by no section, so naming one widens nothing.
    """
    if not entries:
        return ()

    declared = catalog.load()
    sections = {entry.section for entry in declared.all_entries() if entry.name in entries}
    required = chain.from_iterable(registry.required_by(section) for section in sections)
    wanted = (addressed(one.resource, one.name) for one in required)
    return tuple(dict.fromkeys(wanted))


def within(resource: str) -> tuple[str, ...]:
    """`--section` flags naming every declaration section this noun covers.

    Read off the registry rather than typed at each command, which is where the
    two nouns below had come apart from the resource they name: `plugins list` was
    fixed to `shell_plugins` while the resource plans three sections, and
    `toolchains show` was narrowed to nothing at all and answered for any package
    in the file.
    """
    return tuple(chain.from_iterable(('--section', section) for section in registry.sections_for(resource)))


def available_sources() -> list[str]:
    """The `--source` values, read from `packages.yml` rather than listed here.

    A hand-listed enum is missing sections the day it is written, and misses every
    section added afterwards — which is the whole argument against writing one.
    A bare section holds no packages, so it is no source.
    """
    declared = catalog.parse_yaml(paths.packages_file().read_text())
    return sorted(set(declared) - catalog.BARE_SECTIONS)


def declared_entries() -> tuple[catalog.Entry, ...]:
    """Every row the parsed declaration carries, for the completion callbacks below.

    Through the catalog rather than the YAML that `available_sources` reads,
    because two of the sections nest their rows under editorial category keys and
    a third is keyed by name — the flattening is `catalog.load`'s and repeating it
    here would be a second parser to keep in step.

    A broken declaration completes to nothing rather than raising. This runs in
    the shell's completion process, where a traceback is printed over whatever the
    user was typing, and `apply` refuses on an invalid declaration anyway.
    """
    try:
        return tuple(catalog.load().all_entries())
    except catalog.CatalogError:
        return ()


def declared_names() -> list[str]:
    """What `--entry` completes to: every declared row, and every runtime.

    The runtimes come from the registry, because uv and node have no declared row
    and are still the names `toolchains apply --entry` takes.
    """
    runtimes = {provider.runtime for provider in registry.PROVIDERS if isinstance(provider, registry.ToolchainProvider)}
    return sorted({entry.name for entry in declared_entries()} | runtimes)


def declared_packages() -> list[str]:
    """What `--package` completes to: the rows in sections the `packages` resource installs.

    A step or a systemd unit is refused under `packages` anyway, so offering one
    there completes to a usage error.
    """
    sections = set(registry.sections_for('packages'))
    return sorted({entry.name for entry in declared_entries() if entry.section in sections})


def validate_source(value: str | None) -> str | None:
    if value is None or value in available_sources():
        return value
    # BadParameter, not Exit(1): a caller has to be able to tell "you typed it
    # wrong" from "it ran and failed", and only the first is worth retrying.
    raise typer.BadParameter(f'unknown source {value!r}. Valid: {", ".join(available_sources())}')


# The help names the sections from the catalog rather than `available_sources`.
# A help string is built once at import, before a command knows which
# packages.yml it reads, and `catalog.load` refuses a key outside these. So this
# is every name the file can hold, and a refusal names the ones it does hold.
SourceOption = typer.Option(
    None,
    '--source',
    help=f'Narrow to one packages.yml section: {", ".join(sorted(catalog.SECTIONS))}',
    autocompletion=available_sources,
    callback=validate_source,
)
JsonOption = typer.Option(False, '--json', help='Emit machine-readable output on stdout')
OfflineOption = typer.Option(
    False,
    '--offline',
    help='Install what the config blocks from the staged bundle and contact no remote; with nothing blocked, reach no network',
)
OfflineMeasureOption = typer.Option(
    False,
    '--offline',
    help='Measure what the config blocks against the staged bundle and contact no remote; with nothing blocked, reach no network',
)
"""`--offline` on a verb that reads, which stages and installs nothing. `main` shares it, so the wording is declared once."""
OwnerOption = typer.Option(None, '--owner', help='Only entries traceable to this GitHub owner')
EntryOption = typer.Option(
    None,
    '--entry',
    help='Only this declared entry, and whatever it needs to install (repeatable)',
    autocompletion=declared_names,
)
PackageOption = typer.Option(
    None,
    '--package',
    help='Only this declared package, and whatever it needs to install (repeatable)',
    autocompletion=declared_packages,
)
"""`--entry` as the `packages` noun spells it, because every row that noun reaches is a package.

The same narrowing underneath. The other nouns reach steps, units and runtimes,
which is why they take `--entry`."""
ReinstallOption = typer.Option(False, '--reinstall', help='Install again whatever measuring concludes, for everything this run covers')
DiscardDriftOption = typer.Option(
    False, '--discard-drift', help='Replace a generation edited through its links, keeping each edit in that generation until it is pruned'
)
GenerationOption = typer.Option(None, '--generation', min=1, help='Switch ~ to this kept generation rather than writing one')


def apply_resource(
    resource: str,
    profile: Path | None,
    offline: bool,
    source: str | None,
    owner: str | None = None,
    *,
    entries: frozenset[str] = frozenset(),
    force: bool = False,
    reinstall: bool = False,
    discard_drift: bool = False,
    generation: int | None = None,
    as_json: bool = False,
) -> None:
    """Converge this resource, or just what `--source` names and what that needs.

    The same call `dotfiles apply` makes, narrowed by addresses rather than by a
    resource sub-app of its own — and by the same `selected` the read verbs use,
    so a preview and the write it rehearses cannot disagree about what a section
    covers.

    `--owner` and the named entries narrow the plan rather than the selection,
    because which entries are wanted is a fact about the entries. What a named
    entry *needs* is not, which is why `selected` takes the names too. `--owner`
    arrived to serve `update.sh --mine` against `install/phases.sh`'s
    hand-maintained `owner_aware` column; the column and the script are gone and
    the flag is the survivor.
    """
    addresses = selected(resource, source, entries)

    raise typer.Exit(
        reconcile.apply_machine(
            engine.Selection.of(*addresses),
            profile=profile,
            offline=offline,
            owner=owner,
            entries=entries,
            force=force,
            reinstall=reinstall,
            discard_drift=discard_drift,
            generation=generation,
            as_json=as_json,
            request_bundle=bundle_requests.requester(offline=offline, forced=False),
            # The same three the composite records, for the same reason: a row is
            # read back against what the run covered and why it was actionable.
            # `selection` is this door's `skip`, spelled as the addresses the noun
            # and its `--source` resolved to. `force` joins them because it is the
            # one flag here that decides something was *removed* — without it a
            # forced run's row is byte-identical to an ordinary install.
            flags={
                'selection': ', '.join(addresses),
                'entry': sorted(entries),
                'force': force,
                'reinstall': reinstall,
                'discard_drift': discard_drift,
                **({'generation': generation} if generation is not None else {}),
            },
        )
    )


packages_app = typer.Typer(
    no_args_is_help=True,
    help='Everything installed from a package manager or a release',
    epilog=(
        'Examples:\n\n'
        'dotfiles packages plan — what apply would install or upgrade\n\n'
        'dotfiles packages apply --package neovim — install or repair one tool\n\n'
        'dotfiles packages check — declared packages that are missing\n\n'
        'dotfiles packages show neovim — where one package comes from'
    ),
)


@packages_app.command(
    'plan',
    epilog=(
        # Line budget as on `apply` — see the note on that command's epilog.
        'Examples:\n\n'
        'dotfiles packages plan — what apply would install or upgrade\n\n'
        'dotfiles packages plan --package neovim — rehearse one entry\n\n'
        'dotfiles packages plan --source github_releases — one section\n\n'
        'dotfiles packages plan --cached — do not ask upstream'
    ),
)
def packages_plan(
    profile: Path | None = ProfileOption,
    source: str = SourceOption,
    owner: str = OwnerOption,
    package: list[str] = PackageOption,
    offline: bool = OfflineMeasureOption,
    as_json: bool = JsonOption,
    refresh: bool | None = refresh_flag(RELEASES_AND_MANAGERS),
    verbose: int = VerboseOption,
    quiet: bool = QuietOption,
) -> None:
    """Show which declared packages `apply` would install or upgrade.

    `--source`, `--owner` and `--package` are `apply`'s, and mean the same here:
    this is the rehearsal of the write those three narrow, which is the one case
    where a preview is worth most. They narrow the refresh with it, so a plan for
    one entry asks upstream about one entry.

    Measures upstream by default, for the composite `plan`'s reason and answering
    the same question. `--cached` declines it.
    """
    verbosity(verbose, quiet)
    survey(
        'packages',
        profile,
        Lens.PLAN,
        as_json,
        source=source,
        owner=owner,
        entries=frozenset(package or ()),
        offline=offline,
        refresh=currency(refresh, offline=offline),
    )


@packages_app.command(
    'check',
    epilog=(
        'Examples:\n\n'
        'dotfiles packages check — declared packages this machine lacks\n\n'
        'dotfiles packages check --cached — answer without asking upstream\n\n'
        'dotfiles packages check --offline — what the staged bundle can speak for'
    ),
)
def packages_check(
    profile: Path | None = ProfileOption,
    offline: bool = OfflineMeasureOption,
    as_json: bool = JsonOption,
    refresh: bool | None = refresh_flag(RELEASES_AND_MANAGERS),
    verbose: int = VerboseOption,
    quiet: bool = QuietOption,
) -> None:
    """Report packages this machine declares but has not installed.

    `--offline` measures against the staged bundle, as the composite `check` does.
    The selectors were deliberately withheld from this verb on a symmetry argument;
    this is not one of them, because it changes the answer rather than narrowing it.
    A machine whose bundle carries nothing for the tools it has installed is a
    machine nothing can speak for, which is exactly what `check` exists to say.

    Measures upstream by default, as the composite `check` does and for its
    reason: "is anything on this machine behind" is answered wrong by a figure up
    to `releases.TTL` old. `--cached` declines, and `--refresh` restates the
    default for a caller who wants it on the line.
    """
    verbosity(verbose, quiet)
    survey(
        'packages',
        profile,
        Lens.CHECK,
        as_json,
        offline=offline,
        refresh=currency(refresh, offline=offline),
    )


@packages_app.command(
    'apply',
    epilog=(
        # One example per line, each inside the panel width. Typer 0.24 renders
        # \n\n as a line break rather than a blank line, so a line that overruns
        # wraps into the next example and stops being copyable.
        'Examples:\n\n'
        'dotfiles packages apply — converge every declared package\n\n'
        'dotfiles packages apply --package ripgrep — one entry and its prerequisites\n\n'
        'dotfiles packages apply --package ripgrep --package eza — repeatable\n\n'
        'dotfiles packages apply --source cargo_packages — one packages.yml section\n\n'
        'dotfiles packages apply --owner datapointchris — one GitHub owner\n\n'
        'dotfiles packages apply --package neovim --reinstall — repair one tool\n\n'
        'dotfiles packages apply --offline — install from the staged bundle'
    ),
)
def packages_apply(
    profile: Path | None = ProfileOption,
    # The three scopes are adjacent because typer renders options in
    # declaration order, and a reader scanning for "how do I narrow this" has
    # only that order to go on. --offline sat between them and broke the run.
    source: str = SourceOption,
    owner: str = OwnerOption,
    package: list[str] = PackageOption,
    reinstall: bool = ReinstallOption,
    force: bool = typer.Option(False, '--force', help='Remove a superseded system package that blocks a release from installing'),
    offline: bool = OfflineOption,
    as_json: bool = JsonOption,
    verbose: int = VerboseOption,
    quiet: bool = QuietOption,
) -> None:
    """Install every declared package that is missing, and remove a copy a declared entry's `supersedes` names.

    Three flags narrow what a run covers, and they compose: `--source` to one
    `packages.yml` section (`--source uv_tools`), `--owner` to the entries
    traceable to one GitHub owner, `--package` to one declared entry, repeatably.

    `--force` is the deliberate answer to one refusal, and the same word `symlinks
    apply` uses for the same thing: authorization to replace what this repo did not
    create. Here what it replaces is a package — a release declaring `supersedes` is
    refused for as long as another manager holds the name, because installing beside
    it would leave two copies of one daemon over one config directory. With the flag,
    the removal and the install are one act. `--package NAME` narrows it to the one
    entry, and NAME is the name `check` prints for it.

    `--reinstall` additionally installs the ones that are already there, from
    whichever source this run has — the proxy and the release API online, the
    staged bundle under `--offline`. It is the answer to a tool whose installed
    state is wrong in a way measuring cannot see: bytes that are corrupt, a
    version string nothing can parse, or a section nobody asks upstream about.

    It covers whatever the run covers, so `--package NAME` is how one tool is
    repaired without re-downloading every release: the two are scope and force,
    and they compose rather than one carrying the other.

    A version that is merely *wrong* needs none of this. `apply` measures currency
    against a live figure and repairs what differs in either direction, so a tool
    stranded above its own newest release is already this command's to fix.
    """
    verbosity(verbose, quiet)
    apply_resource(
        'packages',
        profile,
        offline,
        source,
        owner,
        entries=frozenset(package or ()),
        force=force,
        reinstall=reinstall,
        as_json=as_json,
    )


@packages_app.command(
    'resolve',
    epilog=(
        'Examples:\n\n'
        'dotfiles packages resolve — the version each install here would take now\n\n'
        'dotfiles packages resolve --profile image.yml --json — the same for an image, before it installs anything'
    ),
)
def packages_resolve(
    profile: Path | None = ProfileOption,
    owner: str = OwnerOption,
    package: list[str] = PackageOption,
    as_json: bool = JsonOption,
) -> None:
    """Name the version an install of each declared package would take now.

    Each is asked of the source its installer reads, and nothing on this machine is
    measured, so a box with none of them installed gets every answer. `plan` asks
    upstream only about what is present. Exits 3 where a version cannot be named.
    """
    session = Session.resolve(profile, owner, frozenset(package or ()))
    items = session.plan.for_resource('packages')
    if package and not items:
        error(f'{session.machine_name} declares no package named {", ".join(package)}')
        raise typer.Exit(ExitCode.USAGE)
    found = install_versions.resolve(items)
    if as_json:
        emit_json({'machine': session.machine_name, 'packages': [one.as_dict() for one in found]})
    else:
        width = max((len(one.name) for one in found), default=0)
        emit_text(''.join(f'{one.name:<{width}}  {one.version or "unresolved: " + one.why}\n' for one in found))
    raise typer.Exit(ExitCode.ISSUE if any(not one.version for one in found) else ExitCode.CONVERGED)


@packages_app.command(
    'list',
    epilog=(
        'Examples:\n\n'
        'dotfiles packages list — every declared package\n\n'
        'dotfiles packages list --source github_releases — one section\n\n'
        'dotfiles packages list --json — the same, for a script'
    ),
)
def packages_list(source: str = SourceOption, as_json: bool = JsonOption) -> None:
    """List declared packages."""
    arguments = ['list', *(('--section', source) if source else ()), *(('--json',) if as_json else ())]
    bridge.declaration(*arguments)
    raise typer.Exit(ExitCode.CONVERGED)


@packages_app.command(
    'show',
    epilog=(
        'Examples:\n\n'
        'dotfiles packages show neovim — how one package is declared\n\n'
        'dotfiles packages show neovim --json — the same, for a script'
    ),
)
def packages_show(name: str = typer.Argument(..., help='Package name'), as_json: bool = JsonOption) -> None:
    """Show one package's declaration.

    A read verb, so it speaks `--json`, as every read does. The declaration
    renders the document; this leaf only carries
    the flag to it.
    """
    bridge.declaration('show', name, *(('--json',) if as_json else ()))
    raise typer.Exit(ExitCode.CONVERGED)


@packages_app.command(
    'search',
    epilog=(
        'Examples:\n\n'
        'dotfiles packages search lsp — is a language server declared already\n\n'
        'dotfiles packages search git — every entry naming git, by any field'
    ),
)
def packages_search(query: str = typer.Argument(..., help='Substring to match')) -> None:
    """Search declared packages by name, description or tag."""
    bridge.declaration('search', query)
    raise typer.Exit(ExitCode.CONVERGED)


@packages_app.command(
    'stats',
    epilog=(
        'Examples:\n\n'
        'dotfiles packages stats — the count per section and per tag, and the total\n\n'
        'dotfiles packages stats --json — the same, for a script'
    ),
)
def packages_stats(as_json: bool = JsonOption) -> None:
    """Count the declared packages per section and per tag, with the total."""
    bridge.declaration('stats', *(('--json',) if as_json else ()))
    raise typer.Exit(ExitCode.CONVERGED)


toolchains_app = typer.Typer(
    no_args_is_help=True,
    help='Language runtimes and their version managers',
    epilog=(
        'Examples:\n\n'
        'dotfiles toolchains plan — what apply would install or raise\n\n'
        'dotfiles toolchains apply --entry uv — converge one runtime\n\n'
        'dotfiles toolchains list — every declared runtime'
    ),
)


@toolchains_app.command(
    'plan',
    epilog=(
        'Examples:\n\n'
        'dotfiles toolchains plan — what apply would install or raise\n\n'
        'dotfiles toolchains plan --entry uv — rehearse one runtime'
    ),
)
def toolchains_plan(
    profile: Path | None = ProfileOption,
    entry: list[str] = EntryOption,
    offline: bool = OfflineMeasureOption,
    as_json: bool = JsonOption,
    verbose: int = VerboseOption,
    quiet: bool = QuietOption,
) -> None:
    """Show which language runtimes `apply` would install or raise.

    `--entry` is `apply`'s, and means the same here.
    """
    verbosity(verbose, quiet)
    survey('toolchains', profile, Lens.PLAN, as_json, entries=frozenset(entry or ()), refresh=False, offline=offline)


@toolchains_app.command(
    'check',
    epilog=(
        'Examples:\n\n'
        'dotfiles toolchains check — runtimes missing or out of step\n\n'
        'dotfiles toolchains check --json — the same, for a script'
    ),
)
def toolchains_check(
    profile: Path | None = ProfileOption,
    offline: bool = OfflineMeasureOption,
    as_json: bool = JsonOption,
    verbose: int = VerboseOption,
    quiet: bool = QuietOption,
) -> None:
    """Report toolchain drift."""
    verbosity(verbose, quiet)
    survey('toolchains', profile, Lens.CHECK, as_json, refresh=False, offline=offline)


@toolchains_app.command(
    'apply',
    epilog=(
        'Examples:\n\n'
        'dotfiles toolchains apply — converge every runtime this machine needs\n\n'
        'dotfiles toolchains apply --entry uv — one runtime, leaving the others as they are\n\n'
        'dotfiles toolchains apply --offline — install from the staged bundle'
    ),
)
def toolchains_apply(
    profile: Path | None = ProfileOption,
    entry: list[str] = EntryOption,
    offline: bool = OfflineOption,
    as_json: bool = JsonOption,
    verbose: int = VerboseOption,
    quiet: bool = QuietOption,
) -> None:
    """Install or update the language toolchains.

    `--entry` takes a runtime's name, so `--entry uv` converges uv without
    installing a missing node beside it.
    """
    verbosity(verbose, quiet)
    apply_resource('toolchains', profile, offline, None, entries=frozenset(entry or ()), as_json=as_json)


@toolchains_app.command(
    'list',
    epilog=('Examples:\n\ndotfiles toolchains list — every declared runtime\n\ndotfiles toolchains list --json — the same, for a script'),
)
def toolchains_list(as_json: bool = JsonOption) -> None:
    """List the runtimes declared under `runtimes` in packages.yml.

    uv and node converge with no row there, so `toolchains plan` names them and
    this does not.
    """
    arguments = ['list', *within('toolchains'), *(('--json',) if as_json else ())]
    bridge.declaration(*arguments)
    raise typer.Exit(ExitCode.CONVERGED)


@toolchains_app.command(
    'show',
    epilog='Examples:\n\ndotfiles toolchains show go — how one runtime is declared',
)
def toolchains_show(name: str = typer.Argument(..., help='Toolchain name')) -> None:
    """Show one runtime's row under `runtimes` in packages.yml.

    Scoped to the rows `list` beside it prints, so it answers for a runtime and
    never for a package. `packages show` is the door onto the whole declaration.
    """
    bridge.declaration('show', name, *within('toolchains'))
    raise typer.Exit(ExitCode.CONVERGED)


plugins_app = typer.Typer(
    no_args_is_help=True,
    help='Shell, tmux and Neovim plugins',
    epilog=(
        'Examples:\n\n'
        'dotfiles plugins plan — which plugins apply would clone or update\n\n'
        'dotfiles plugins apply — clone the missing, fast-forward the behind\n\n'
        'dotfiles plugins list — every declared plugin'
    ),
)


@plugins_app.command(
    'plan',
    epilog=(
        'Examples:\n\n'
        'dotfiles plugins plan — clones apply would make or fast-forward\n\n'
        'dotfiles plugins plan --cached — missing clones only, no fetch'
    ),
)
def plugins_plan(
    profile: Path | None = ProfileOption,
    offline: bool = OfflineMeasureOption,
    as_json: bool = JsonOption,
    refresh: bool | None = refresh_flag(EACH_PLUGIN_REMOTE),
    verbose: int = VerboseOption,
    quiet: bool = QuietOption,
) -> None:
    """Show which declared plugins `apply` would clone or fast-forward.

    Whether a clone is behind its remote is a `git fetch`, so this door measures by
    default like every other read verb and `--cached` declines to the presence
    question alone. `resources/plugins.py` fetches the whole set at once, which is
    what makes measuring here cost about as much as measuring one.
    """
    verbosity(verbose, quiet)
    survey('plugins', profile, Lens.PLAN, as_json, offline=offline, refresh=currency(refresh, offline=offline))


@plugins_app.command(
    'check',
    epilog=(
        'Examples:\n\n'
        'dotfiles plugins check — missing clones and clones behind\n\n'
        'dotfiles plugins check --cached — missing clones only, no fetch'
    ),
)
def plugins_check(
    profile: Path | None = ProfileOption,
    offline: bool = OfflineMeasureOption,
    as_json: bool = JsonOption,
    refresh: bool | None = refresh_flag(EACH_PLUGIN_REMOTE),
    verbose: int = VerboseOption,
    quiet: bool = QuietOption,
) -> None:
    """Report plugin drift, including clones behind their remote."""
    verbosity(verbose, quiet)
    survey('plugins', profile, Lens.CHECK, as_json, offline=offline, refresh=currency(refresh, offline=offline))


@plugins_app.command(
    'apply',
    epilog=(
        'Examples:\n\n'
        'dotfiles plugins apply — clone and fast-forward every plugin\n\n'
        'dotfiles plugins apply --offline — install from the staged bundle'
    ),
)
def plugins_apply(
    profile: Path | None = ProfileOption,
    offline: bool = OfflineOption,
    as_json: bool = JsonOption,
    verbose: int = VerboseOption,
    quiet: bool = QuietOption,
) -> None:
    """Install or update the declared plugins."""
    verbosity(verbose, quiet)
    apply_resource('plugins', profile, offline, None, as_json=as_json)


@plugins_app.command(
    'list',
    epilog=(
        'Examples:\n\ndotfiles plugins list — every declared plugin, by section\n\ndotfiles plugins list --json — the same, for a script'
    ),
)
def plugins_list(as_json: bool = JsonOption) -> None:
    """List every declared plugin, in all of the sections this resource owns."""
    arguments = ['list', *within('plugins'), *(('--json',) if as_json else ())]
    bridge.declaration(*arguments)
    raise typer.Exit(ExitCode.CONVERGED)


symlinks_app = typer.Typer(
    no_args_is_help=True,
    help='Deployed dotfiles: the repo linked into $HOME',
    epilog=(
        'Examples:\n\n'
        'dotfiles symlinks apply — deploy after adding or moving a config\n\n'
        'dotfiles symlinks check — broken, missing or leftover links\n\n'
        'dotfiles symlinks show — every declared link and where it stands'
    ),
)


@symlinks_app.command(
    'plan',
    epilog=(
        'Examples:\n\ndotfiles symlinks plan — links apply would make or prune\n\ndotfiles symlinks plan --json — the same, for a script'
    ),
)
def symlinks_plan(
    profile: Path | None = ProfileOption, as_json: bool = JsonOption, verbose: int = VerboseOption, quiet: bool = QuietOption
) -> None:
    """Show which declared links and rendered files `apply` would deploy, and what it would prune."""
    verbosity(verbose, quiet)
    survey('symlinks', profile, Lens.PLAN, as_json, refresh=False)


@symlinks_app.command(
    'check',
    epilog=(
        'Examples:\n\n'
        'dotfiles symlinks check — why a config is not being picked up\n\n'
        'dotfiles symlinks check --json — the same, for a script'
    ),
)
def symlinks_check(
    profile: Path | None = ProfileOption, as_json: bool = JsonOption, verbose: int = VerboseOption, quiet: bool = QuietOption
) -> None:
    """Report broken, missing or leftover symlinks and rendered files without touching any."""
    verbosity(verbose, quiet)
    survey('symlinks', profile, Lens.CHECK, as_json, refresh=False)


@symlinks_app.command(
    'apply',
    epilog=(
        'Examples:\n\n'
        'dotfiles symlinks apply — deploy after adding, moving or removing a file\n\n'
        'dotfiles symlinks apply --force — adopt a machine with dotfiles of its own\n\n'
        'dotfiles symlinks apply --generation 41 — switch ~ back to a kept generation'
    ),
)
def symlinks_apply(
    profile: Path | None = ProfileOption,
    force: bool = typer.Option(False, '--force', help='Replace targets this manager did not create'),
    discard_drift: bool = DiscardDriftOption,
    generation: int | None = GenerationOption,
    as_json: bool = JsonOption,
    verbose: int = VerboseOption,
    quiet: bool = QuietOption,
) -> None:
    """Write a generation of base and each overlay, and switch `~` to it.

    Only what differs is written. `--force` is the deliberate answer to a
    refusal, for adopting a machine that already had dotfiles of its own, and a
    machine that deploys by copy refuses it — there is no refusal to answer
    where every target is overwritten anyway. `--discard-drift` answers an edit
    made through a link, and keeps the edit in the generation it replaced.
    `--generation` switches to a kept generation instead of writing one.

    The stray-branch warning and `deploy.epilogue` are `apply_machine`'s, and
    were this command's own until it and the composite verb became one call. The
    checkout warning has to come first — this is the command that writes the
    checked-out branch into `$HOME` — and it does, because the walk reports it
    before measuring anything.
    """
    verbosity(verbose, quiet)
    # Above the run record and not inside the resource: this is a fact about how
    # the command was typed, and the run it would authorize is the run that
    # happens anyway — so a record filed under it would answer for nothing.
    if force:
        session = Session.resolve(profile)
        if session.machine.wants(symlinks.DEPLOY_BY_COPY):
            raise core.ForceUnavailable(
                f'--force decides nothing on {session.machine_name}, which deploys by copy rather than by symlink',
                advice=core.FORCE_ADVICE,
            )
    apply_resource('symlinks', profile, False, None, force=force, discard_drift=discard_drift, generation=generation, as_json=as_json)


@symlinks_app.command(
    'show',
    epilog=(
        'Examples:\n\ndotfiles symlinks show — every declared link and where it stands'
        '\n\ndotfiles symlinks show --json — each link, its target and its verdict, for a script'
    ),
)
def symlinks_show(profile: Path | None = ProfileOption, as_json: bool = JsonOption) -> None:
    """List every symlink this repo declares, and where each one stands."""
    deploy.show(Session.resolve(profile), as_json=as_json)


@symlinks_app.command(
    'unlink',
    epilog='Examples:\n\ndotfiles symlinks unlink --force — take everything this repo deployed off the machine',
)
def symlinks_unlink(
    profile: Path | None = ProfileOption,
    force: bool = typer.Option(False, '--force', help='Required: this removes everything this repo deployed'),
) -> None:
    """Remove everything this repo deployed: symlinks, copies and rendered files.

    A machine that deploys by copy is unlinked by the declaration rather than by a
    sweep: a copy carries no provenance, so the only targets that can be spoken
    for are the ones the repo names, and only while their bytes are still the
    repo's. What differs is left behind and reported.
    """
    if not force:
        error('unlink removes everything this repo deployed, leaving the machine unconfigured')
        hint('re-run with --force if that is what you want')
        raise typer.Exit(ExitCode.USAGE)

    raise typer.Exit(ExitCode.CONVERGED if deploy.unlink(Session.resolve(profile)) else ExitCode.ISSUE)


env_app = typer.Typer(
    no_args_is_help=True,
    help='~/.env: the machine identity and its feature flags',
    epilog=(
        'Examples:\n\n'
        'dotfiles env show — the section apply would write\n\n'
        'dotfiles env apply — write it, keeping hand-edited overrides\n\n'
        'dotfiles env check — flags this machine has that differ'
    ),
)


@env_app.command(
    'plan',
    epilog=('Examples:\n\ndotfiles env plan — what apply would change in ~/.env\n\ndotfiles env plan --json — the same, for a script'),
)
def env_plan(
    profile: Path | None = ProfileOption, as_json: bool = JsonOption, verbose: int = VerboseOption, quiet: bool = QuietOption
) -> None:
    """Show what `apply` would write to ~/.env."""
    verbosity(verbose, quiet)
    survey('env', profile, Lens.PLAN, as_json, refresh=False)


@env_app.command(
    'check',
    epilog=(
        'Examples:\n\n'
        'dotfiles env check — flags in ~/.env that differ from the profile\n\n'
        'dotfiles env check --json — the same, for a script'
    ),
)
def env_check(
    profile: Path | None = ProfileOption, as_json: bool = JsonOption, verbose: int = VerboseOption, quiet: bool = QuietOption
) -> None:
    """Report drift between the declared flags and this machine."""
    verbosity(verbose, quiet)
    survey('env', profile, Lens.CHECK, as_json, refresh=False)


@env_app.command(
    'apply',
    epilog='Examples:\n\ndotfiles env apply — rewrite ~/.env after the profile or a flag changed',
)
def env_apply(
    profile: Path | None = ProfileOption, as_json: bool = JsonOption, verbose: int = VerboseOption, quiet: bool = QuietOption
) -> None:
    """Write ~/.env from the profile, preserving hand-edited overrides."""
    verbosity(verbose, quiet)
    apply_resource('env', profile, False, None, as_json=as_json)


@env_app.command(
    'show',
    epilog='Examples:\n\ndotfiles env show — the generated section, written nowhere',
)
def env_show(profile: Path | None = ProfileOption) -> None:
    """Print the generated section without writing anything."""
    emit_text(envfile.render(Session.resolve(profile).machine))


system_app = typer.Typer(
    no_args_is_help=True,
    help='The parts of the OS this repo owns',
    epilog=(
        'Examples:\n\n'
        'dotfiles system plan — packages and configuration rows apply would change\n\n'
        'dotfiles system apply --source system_packages — packages, no configuration\n\n'
        'dotfiles system check — configuration drift, and managers behind'
    ),
)


@system_app.command(
    'plan',
    epilog=(
        'Examples:\n\n'
        'dotfiles system plan — what apply would install or configure\n\n'
        'dotfiles system plan --source system_packages — the package payload only\n\n'
        'dotfiles system plan --cached — do not ask the package managers'
    ),
)
def system_plan(
    profile: Path | None = ProfileOption,
    source: str = SourceOption,
    entry: list[str] = EntryOption,
    offline: bool = OfflineMeasureOption,
    as_json: bool = JsonOption,
    refresh: bool | None = refresh_flag(THE_MANAGERS),
    verbose: int = VerboseOption,
    quiet: bool = QuietOption,
) -> None:
    """Show which system packages and configuration rows `apply` would change.

    `--source` and `--entry` are `apply`'s, and the narrow write they name — the
    package payload without the configuration rows, or one row out of it — is the
    one most worth rehearsing here.

    This resource owns the one row per package manager saying what that manager has
    installed and behind, and `syspkg.NETWORKED` names the ones that cost a round
    trip to answer. Measuring by default is what stops those rows reading `nothing
    asked flatpak what is behind` on the door whose whole subject is the system.
    """
    verbosity(verbose, quiet)
    survey(
        'system',
        profile,
        Lens.PLAN,
        as_json,
        source=source,
        entries=frozenset(entry or ()),
        offline=offline,
        refresh=currency(refresh, offline=offline),
    )


@system_app.command(
    'check',
    epilog=(
        'Examples:\n\n'
        'dotfiles system check — configuration drift, and managers behind\n\n'
        'dotfiles system check --cached — do not ask the package managers'
    ),
)
def system_check(
    profile: Path | None = ProfileOption,
    offline: bool = OfflineMeasureOption,
    as_json: bool = JsonOption,
    refresh: bool | None = refresh_flag(THE_MANAGERS),
    verbose: int = VerboseOption,
    quiet: bool = QuietOption,
) -> None:
    """Report system configuration drift, and which managers are behind."""
    verbosity(verbose, quiet)
    survey('system', profile, Lens.CHECK, as_json, offline=offline, refresh=currency(refresh, offline=offline))


@system_app.command(
    'apply',
    epilog=(
        'Examples:\n\n'
        'dotfiles system apply — install system packages and configure the OS\n\n'
        'dotfiles system apply --source system_packages — after adding one package\n\n'
        'dotfiles system apply --offline — install from the staged bundle'
    ),
)
def system_apply(
    profile: Path | None = ProfileOption,
    offline: bool = OfflineOption,
    source: str = SourceOption,
    entry: list[str] = EntryOption,
    as_json: bool = JsonOption,
    verbose: int = VerboseOption,
    quiet: bool = QuietOption,
) -> None:
    """Install the declared system packages and apply the system configuration.

    `--source` is worth having here now that this resource installs four package
    sections beside its configuration rows. `--source system_packages` is the
    payload without the configuration — which is what a container image wants
    baked in, and what a machine wants after adding one package to the list.
    `--entry` is the same act one row further down, and the row can be a step or
    a unit as readily as a package.
    """
    verbosity(verbose, quiet)
    apply_resource('system', profile, offline, source, entries=frozenset(entry or ()), as_json=as_json)


identity_app = typer.Typer(
    no_args_is_help=True,
    help="This machine's git identity",
    epilog=(
        'Examples:\n\ndotfiles identity check — does git have a name and email here\n\ndotfiles identity show — which file set each value'
    ),
)


@identity_app.command(
    'plan',
    epilog='Examples:\n\ndotfiles identity plan — whether apply would set a git identity',
)
def identity_plan(
    profile: Path | None = ProfileOption, as_json: bool = JsonOption, verbose: int = VerboseOption, quiet: bool = QuietOption
) -> None:
    """Show whether `apply` would set this machine's git identity."""
    verbosity(verbose, quiet)
    survey('identity', profile, Lens.PLAN, as_json, refresh=False)


@identity_app.command(
    'check',
    epilog=(
        'Examples:\n\n'
        'dotfiles identity check — before the first commit on a new machine\n\n'
        'dotfiles identity check --json — the same, for a script'
    ),
)
def identity_check(
    profile: Path | None = ProfileOption, as_json: bool = JsonOption, verbose: int = VerboseOption, quiet: bool = QuietOption
) -> None:
    """Report whether this machine has a git identity.

    Check only, and deliberately: an identity is per-machine and personal, so
    there is nothing in the repo for `apply` to write. It lives in `~/.gitconfig`
    rather than `~/.env`, which is why it is its own address and not part of env.
    """
    verbosity(verbose, quiet)
    survey('identity', profile, Lens.CHECK, as_json, refresh=False)


@identity_app.command(
    'show',
    epilog=(
        'Examples:\n\n'
        'dotfiles identity show — which include set a value, and what it overrode\n\n'
        'dotfiles identity show --json — the include chain, for a script'
    ),
)
def identity_show(as_json: bool = JsonOption) -> None:
    """Show the include chain git assembles this machine's configuration from.

    `git config --list --show-origin` is the flat version of this and is what
    made the arrangement hard to follow: it prints every setting beside the file
    it came from, with nothing saying that the file was reached through three
    others, so one file overriding another is indistinguishable from a repetition.
    """
    layering = gitconfig.read()
    if not layering.read:
        # Both global files absent is the state `symlinks apply` repairs, by writing
        # the entry point. Any other refusal is git's to explain, so its words pass
        # through. A missing git is one of those, which `shutil.which` tells apart.
        entry, home_file = gitconfig.entry_point(), gitconfig.home_config()
        if shutil.which('git') and not entry.exists() and not home_file.exists():
            error(f'no global git config on this machine: neither {paths.under_home(entry)} nor {paths.under_home(home_file)} exists')
            hint('write the entry point with: dotfiles symlinks apply')
        else:
            error(f'git would not report its global configuration: {layering.reason}')
        raise typer.Exit(ExitCode.ISSUE)

    masking = gitconfig.masking()

    if as_json:
        emit_json(gitconfig.document(layering, masking))
    else:
        if masking:
            warn(f'{masking} outranks all of this — git prefers it over the XDG entry point')
        gitconfig.render(layering, console)
    raise typer.Exit(ExitCode.ISSUE if layering.conflicts else ExitCode.CONVERGED)


auth_app = typer.Typer(
    no_args_is_help=True,
    help='The tools a profile names under `logged_in_clis:`, and whether each can log in',
    epilog=(
        'Examples:\n\n'
        'dotfiles auth check — tools that cannot show a credential\n\n'
        'dotfiles auth show — every declared tool, logged in or not'
    ),
)


@auth_app.command(
    'plan',
    epilog='Examples:\n\ndotfiles auth plan — confirms apply leaves logins to a person',
)
def auth_plan(
    profile: Path | None = ProfileOption, as_json: bool = JsonOption, verbose: int = VerboseOption, quiet: bool = QuietOption
) -> None:
    """Show what `apply` would do about a missing credential, which is nothing.

    Here because `plan` is the rehearsal of `apply` everywhere else and a resource
    that answered one verb and not the other would be the asymmetry
    `test_conformance.py` exists to catch. It reports converged whatever it finds:
    every finding is `BY_HAND`, so there is nothing for the write half to keep.
    """
    verbosity(verbose, quiet)
    survey('auth', profile, Lens.PLAN, as_json, refresh=False)


@auth_app.command(
    'check',
    epilog=('Examples:\n\ndotfiles auth check — which tools still need a login\n\ndotfiles auth check --json — the same, for a script'),
)
def auth_check(
    profile: Path | None = ProfileOption, as_json: bool = JsonOption, verbose: int = VerboseOption, quiet: bool = QuietOption
) -> None:
    """Report the tools named under `logged_in_clis:` that cannot show a credential.

    Check only, and deliberately: a login is interactive and personal — a browser
    flow, a password, a device code — so there is nothing in the repo for `apply`
    to write, the same call `identity` makes. Every probe is local, because this
    runs unattended on a timer.
    """
    verbosity(verbose, quiet)
    survey('auth', profile, Lens.CHECK, as_json, refresh=False)


@auth_app.command(
    'show',
    epilog=('Examples:\n\ndotfiles auth show — did that login work\n\ndotfiles auth show --json — each tool and its verdict, for a script'),
)
def auth_show(profile: Path | None = ProfileOption, as_json: bool = JsonOption) -> None:
    """List every tool this profile names under `logged_in_clis:` and what asking found.

    The whole roster rather than the findings alone, which is what `check` prints.
    A tool that *is* logged in is the answer to "did that work" straight after
    logging one in, and `check` is silent about it by design.

    Rendered in the columns and colors `render_change` uses, because a reader
    moving between this and a `check` row is reading the same verdicts — a second
    palette would make one of them mean something else.
    """
    session = Session.resolve(profile)
    found = auth.RESOURCE.observe(session, session.plan).found
    if as_json:
        emit_json({tool: {'verdict': str(credential.verdict), 'detail': credential.detail} for tool, credential in found.items()})
        return
    if not found:
        emit_text(f'{session.machine_name} declares nothing under `logged_in_clis:`')
        return
    for tool, credential in found.items():
        color = CHANGE_COLORS[str(credential.verdict)]
        console.print(f'[{color}]{credential.verdict:<{VERDICT_COLUMN}}[/] {tool:<{SUBJECT_COLUMN}} {credential.detail}')


credentials_app = typer.Typer(
    no_args_is_help=True,
    help='The git credential helpers this machine is configured with',
    epilog=(
        'Examples:\n\n'
        'dotfiles credentials check — helpers that will not run\n\n'
        'dotfiles credentials show --probe — ask each helper for a real credential'
    ),
)


@credentials_app.command(
    'plan',
    epilog='Examples:\n\ndotfiles credentials plan — confirms apply leaves helpers to a person',
)
def credentials_plan(
    profile: Path | None = ProfileOption, as_json: bool = JsonOption, verbose: int = VerboseOption, quiet: bool = QuietOption
) -> None:
    """Show what `apply` would do about a broken credential helper, which is nothing.

    Here for the same reason `auth plan` is: `plan` rehearses `apply` everywhere
    else, and a resource answering one verb and not the other is the asymmetry
    `test_conformance.py` exists to catch.
    """
    verbosity(verbose, quiet)
    survey('credentials', profile, Lens.PLAN, as_json, refresh=False)


@credentials_app.command(
    'check',
    epilog=(
        'Examples:\n\n'
        'dotfiles credentials check — why a git push asks for a password\n\n'
        'dotfiles credentials check --json — the same, for a script'
    ),
)
def credentials_check(
    profile: Path | None = ProfileOption, as_json: bool = JsonOption, verbose: int = VerboseOption, quiet: bool = QuietOption
) -> None:
    """Report the configured credential helpers that will not run.

    Never asks for a credential. This runs unattended on a timer, and a real
    `get` is what makes a helper open a browser — `credentials show --probe` is
    where that lives.
    """
    verbosity(verbose, quiet)
    survey('credentials', profile, Lens.CHECK, as_json, refresh=False)


@credentials_app.command(
    'show',
    epilog=(
        'Examples:\n\n'
        'dotfiles credentials show — every helper and the file that set it\n\n'
        'dotfiles credentials show --probe — did that fix it; may open a window'
    ),
)
def credentials_show(
    profile: Path | None = ProfileOption,
    probe: bool = typer.Option(False, '--probe', help='Also ask each helper for a real credential. Interactive; may contact a server.'),
    as_json: bool = JsonOption,
) -> None:
    """Every configured helper, the file that set it, and whether it runs.

    The whole roster rather than the faults alone, which is what `check` prints.
    A helper that *does* run is the answer to "did that fix it" straight after a
    `wsl.exe --shutdown`, and `check` is silent about it by design.

    `--probe` is the half that cannot run unattended: it sends each helper a real
    credential request and reports whether one came back. Opt-in because that is
    what reaches the network and what a GUI helper answers with a window.
    """
    session = Session.resolve(profile)
    found = credentials.RESOURCE.observe(session, session.plan).found
    # Positional, not keyed. It was `{entry.helper.label: ...}`, and a label is the
    # scope or `every remote` — so two helpers on one scope, which is the ordinary
    # accumulating case git documents, collapsed to one entry and both rows printed
    # the last helper's answer. A row and the evidence for it belong together, and
    # nothing here needs a key to say so.
    answers = [credentials.probe(entry.helper) for entry in found] if probe else [(False, '')] * len(found)

    if as_json:
        emit_json(
            [
                {
                    'scope': entry.helper.label,
                    'value': entry.helper.value,
                    'program': entry.helper.program,
                    'origin': str(entry.helper.origin),
                    'verdict': str(entry.verdict),
                    'detail': entry.detail,
                    **({'probed': answered, 'probe_detail': why} if probe else {}),
                }
                for entry, (answered, why) in zip(found, answers, strict=True)
            ]
        )
        return
    if not found:
        emit_text('git is configured with no credential helper on this machine')
        return
    for entry, (answered, why) in zip(found, answers, strict=True):
        color = CHANGE_COLORS[str(entry.verdict)]
        console.print(f'[{color}]{entry.verdict:<{VERDICT_COLUMN}}[/] {entry.helper.label:<{SUBJECT_COLUMN}} {entry.detail}')
        console.print(f'{"":<{VERDICT_COLUMN}} {"":<{SUBJECT_COLUMN}} set in {entry.helper.origin}')
        if probe:
            console.print(f'{"":<{VERDICT_COLUMN}} {"":<{SUBJECT_COLUMN}} [{"green" if answered else "yellow"}]probe:[/] {why}')
