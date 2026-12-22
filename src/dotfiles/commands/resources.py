"""The resources, each with the same verbs applied to one part of the machine.

`check` never writes and `apply` is `check` plus acting on what it found. That is
structural rather than a promise: nothing here takes a `--dry-run`, because there
is no code path a flag could switch off.

Every noun's `plan`, `check` and `apply` are driven by the Resource protocol in
`resources/`. `register` builds each one from the noun's row in
`registered_resources.py`, which decides its options, and its entry in `LEAVES`, which
holds its help. The verbs that browse the declaration ask `declaration.py` for data, and
`render_declared_packages.py` words it.
"""

from __future__ import annotations

import dataclasses as dc
import datetime as dt
import inspect
import shutil
from collections.abc import Sequence
from itertools import chain
from pathlib import Path
from typing import Any

import typer

from dotfiles import bundle_requests
from dotfiles import catalog
from dotfiles import declaration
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
from dotfiles.commands import ProfileOption
from dotfiles.commands import QuietOption
from dotfiles.commands import VerboseOption
from dotfiles.commands import currency
from dotfiles.commands import refresh_flag
from dotfiles.commands import verbosity
from dotfiles.commands.render_declared_packages import render_counted
from dotfiles.commands.render_declared_packages import render_listed
from dotfiles.commands.render_declared_packages import render_matching
from dotfiles.commands.render_declared_packages import render_shown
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
from dotfiles.registered_resources import REGISTERED
from dotfiles.registered_resources import RegisteredResource
from dotfiles.resources import auth
from dotfiles.resources import credentials
from dotfiles.resources import symlinks
from dotfiles.results import Lens
from dotfiles.results import ResourceResult
from dotfiles.session import Session
from dotfiles.symlinks import core
from dotfiles.vocabulary import RECONCILE_VERBS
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

    **`refresh` has no default, because both answers are live.** A default would answer
    silently for a caller that never asked. `converge_or_survey` takes it from the row: a
    resource whose `currency` names nobody to ask passes False.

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


def refuse_force_where_copying(profile: Path | None) -> None:
    """Refuse `symlinks apply --force` on a machine that deploys by copy, where it decides nothing.

    Above the run record and not inside the resource: this is a fact about how the
    command was typed, and the run it would authorize is the run that happens anyway —
    so a record filed under it would answer for nothing.
    """
    session = Session.resolve(profile)
    if session.machine.wants(symlinks.DEPLOY_BY_COPY):
        raise core.ForceUnavailable(
            f'--force decides nothing on {session.machine_name}, which deploys by copy rather than by symlink',
            advice=core.FORCE_ADVICE,
        )


def apply_resource(
    resource: str,
    *,
    profile: Path | None,
    offline: bool = False,
    source: str | None = None,
    owner: str | None = None,
    entries: frozenset[str] = frozenset(),
    as_json: bool = False,
    **flags: Any,
) -> None:
    """Converge this resource, or just what `--source` names and what that needs.

    `flags` holds the command's own `Leaf.flags`. The run gets them and its record keeps
    them from this one mapping, so neither can miss a flag that the command takes.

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
    if resource == 'symlinks' and flags.get('force'):
        refuse_force_where_copying(profile)
    addresses = selected(resource, source, entries)

    raise typer.Exit(
        reconcile.apply_machine(
            engine.Selection.of(*addresses),
            profile=profile,
            offline=offline,
            owner=owner,
            entries=entries,
            as_json=as_json,
            request_bundle=bundle_requests.requester(offline=offline, forced=False),
            # A row is read back against what the run covered and why it was
            # actionable, as the composite's is. `selection` is this door's `skip`,
            # spelled as the addresses the noun and its `--source` resolved to.
            # `force` decides that something was *removed*, so without it a forced
            # run's row is byte-identical to an ordinary install. A flag left at None
            # was not given, and its missing key says so.
            flags={
                'selection': ', '.join(addresses),
                'entry': sorted(entries),
                'offline': offline,
                **{name: value for name, value in flags.items() if value is not None},
            },
            **flags,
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


identity_app = typer.Typer(
    no_args_is_help=True,
    help="This machine's git identity",
    epilog=(
        'Examples:\n\ndotfiles identity check — does git have a name and email here\n\ndotfiles identity show — which file set each value'
    ),
)


auth_app = typer.Typer(
    no_args_is_help=True,
    help='The tools a profile names under `logged_in_clis:`, and whether each can log in',
    epilog=(
        'Examples:\n\n'
        'dotfiles auth check — tools that cannot show a credential\n\n'
        'dotfiles auth show — every declared tool, logged in or not'
    ),
)


credentials_app = typer.Typer(
    no_args_is_help=True,
    help='The git credential helpers this machine is configured with',
    epilog=(
        'Examples:\n\n'
        'dotfiles credentials check — helpers that will not run\n\n'
        'dotfiles credentials show --probe — ask each helper for a real credential'
    ),
)


def option(name: str, annotation: Any, declared: Any) -> inspect.Parameter:
    """One option of a built command: the argument it fills, its type, and how Typer declares it."""
    return inspect.Parameter(name, inspect.Parameter.KEYWORD_ONLY, default=declared, annotation=annotation)


SELECTORS = {
    'source': option('source', str, SourceOption),
    'owner': option('owner', str, OwnerOption),
    'entry': option('entries', list[str], EntryOption),
    'package': option('entries', list[str], PackageOption),
}
"""What each name in a row's `selectors` adds. `--entry` and `--package` fill one argument, because they are one narrowing."""


@dc.dataclass(frozen=True, slots=True)
class Leaf:
    """What a resource's row cannot say about one of its commands."""

    help: str

    examples: tuple[str, ...]
    """One command and what it does in each, short enough for one line of the panel.

    Typer renders the blank line between two as a line break. So one that overruns wraps
    into the next example and stops being copyable.
    """

    flags: tuple[inspect.Parameter, ...] = ()
    """The options `apply` alone takes here. Each is named for the `reconcile.apply_machine` argument it fills."""


LEAVES: dict[tuple[str, str], Leaf] = {
    ('packages', 'plan'): Leaf(
        help="""Show which declared packages `apply` would install or upgrade.

        `--source`, `--owner` and `--package` are `apply`'s, and mean the same here:
        this is the rehearsal of the write those three narrow, which is the one case
        where a preview is worth most. They narrow the refresh with it, so a plan for
        one entry asks upstream about one entry.

        Measures upstream by default, for the composite `plan`'s reason and answering
        the same question. `--cached` declines it.
        """,
        examples=(
            'dotfiles packages plan — what apply would install or upgrade',
            'dotfiles packages plan --package neovim — rehearse one entry',
            'dotfiles packages plan --source github_releases — one section',
            'dotfiles packages plan --cached — do not ask upstream',
        ),
    ),
    ('packages', 'check'): Leaf(
        help="""Report packages this machine declares but has not installed.

        `--offline` measures against the staged bundle, as the composite `check` does.
        The selectors were deliberately withheld from this verb on a symmetry argument;
        this is not one of them, because it changes the answer rather than narrowing it.
        A machine whose bundle carries nothing for the tools it has installed is a
        machine nothing can speak for, which is exactly what `check` exists to say.

        Measures upstream by default, as the composite `check` does and for its
        reason: "is anything on this machine behind" is answered wrong by a figure up
        to `releases.TTL` old. `--cached` declines, and `--refresh` restates the
        default for a caller who wants it on the line.
        """,
        examples=(
            'dotfiles packages check — declared packages this machine lacks',
            'dotfiles packages check --cached — answer without asking upstream',
            'dotfiles packages check --offline — what the staged bundle can speak for',
        ),
    ),
    ('packages', 'apply'): Leaf(
        help="""Install every declared package that is missing, and remove a copy a declared entry's `supersedes` names.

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
        """,
        examples=(
            'dotfiles packages apply — converge every declared package',
            'dotfiles packages apply --package ripgrep — one entry and its prerequisites',
            'dotfiles packages apply --package ripgrep --package eza — repeatable',
            'dotfiles packages apply --source cargo_packages — one packages.yml section',
            'dotfiles packages apply --owner datapointchris — one GitHub owner',
            'dotfiles packages apply --package neovim --reinstall — repair one tool',
            'dotfiles packages apply --offline — install from the staged bundle',
        ),
        flags=(
            option('reinstall', bool, ReinstallOption),
            option(
                'force',
                bool,
                typer.Option(False, '--force', help='Remove a superseded system package that blocks a release from installing'),
            ),
        ),
    ),
    ('toolchains', 'plan'): Leaf(
        help="""Show which language runtimes `apply` would install or raise.

        `--entry` is `apply`'s, and means the same here.
        """,
        examples=(
            'dotfiles toolchains plan — what apply would install or raise',
            'dotfiles toolchains plan --entry uv — rehearse one runtime',
        ),
    ),
    ('toolchains', 'check'): Leaf(
        help='Report toolchain drift.',
        examples=(
            'dotfiles toolchains check — runtimes missing or out of step',
            'dotfiles toolchains check --json — the same, for a script',
        ),
    ),
    ('toolchains', 'apply'): Leaf(
        help="""Install or update the language toolchains.

        `--entry` takes a runtime's name, so `--entry uv` converges uv without
        installing a missing node beside it.
        """,
        examples=(
            'dotfiles toolchains apply — converge every runtime this machine needs',
            'dotfiles toolchains apply --entry uv — one runtime, leaving the others as they are',
            'dotfiles toolchains apply --offline — install from the staged bundle',
        ),
    ),
    ('plugins', 'plan'): Leaf(
        help="""Show which declared plugins `apply` would clone or fast-forward.

        Whether a clone is behind its remote is a `git fetch`, so this door measures by
        default like every other read verb and `--cached` declines to the presence
        question alone. `resources/plugins.py` fetches the whole set at once, which is
        what makes measuring here cost about as much as measuring one.
        """,
        examples=(
            'dotfiles plugins plan — clones apply would make or fast-forward',
            'dotfiles plugins plan --cached — missing clones only, no fetch',
        ),
    ),
    ('plugins', 'check'): Leaf(
        help='Report plugin drift, including clones behind their remote.',
        examples=(
            'dotfiles plugins check — missing clones and clones behind',
            'dotfiles plugins check --cached — missing clones only, no fetch',
        ),
    ),
    ('plugins', 'apply'): Leaf(
        help='Install or update the declared plugins.',
        examples=(
            'dotfiles plugins apply — clone and fast-forward every plugin',
            'dotfiles plugins apply --offline — install from the staged bundle',
        ),
    ),
    ('symlinks', 'plan'): Leaf(
        help='Show which declared links and rendered files `apply` would deploy, and what it would prune.',
        examples=(
            'dotfiles symlinks plan — links apply would make or prune',
            'dotfiles symlinks plan --json — the same, for a script',
        ),
    ),
    ('symlinks', 'check'): Leaf(
        help='Report broken, missing or leftover symlinks and rendered files without touching any.',
        examples=(
            'dotfiles symlinks check — why a config is not being picked up',
            'dotfiles symlinks check --json — the same, for a script',
        ),
    ),
    ('symlinks', 'apply'): Leaf(
        help="""Write a generation of base and each overlay, and switch `~` to it.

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
        """,
        examples=(
            'dotfiles symlinks apply — deploy after adding, moving or removing a file',
            'dotfiles symlinks apply --force — adopt a machine with dotfiles of its own',
            'dotfiles symlinks apply --generation 41 — switch ~ back to a kept generation',
        ),
        flags=(
            option('force', bool, typer.Option(False, '--force', help='Replace targets this manager did not create')),
            option('discard_drift', bool, DiscardDriftOption),
            option('generation', int | None, GenerationOption),
        ),
    ),
    ('env', 'plan'): Leaf(
        help='Show what `apply` would write to ~/.env.',
        examples=(
            'dotfiles env plan — what apply would change in ~/.env',
            'dotfiles env plan --json — the same, for a script',
        ),
    ),
    ('env', 'check'): Leaf(
        help='Report drift between the declared flags and this machine.',
        examples=(
            'dotfiles env check — flags in ~/.env that differ from the profile',
            'dotfiles env check --json — the same, for a script',
        ),
    ),
    ('env', 'apply'): Leaf(
        help='Write ~/.env from the profile, preserving hand-edited overrides.',
        examples=('dotfiles env apply — rewrite ~/.env after the profile or a flag changed',),
    ),
    ('system', 'plan'): Leaf(
        help="""Show which system packages and configuration rows `apply` would change.

        `--source` and `--entry` are `apply`'s, and the narrow write they name — the
        package payload without the configuration rows, or one row out of it — is the
        one most worth rehearsing here.

        This resource owns the one row per package manager saying what that manager has
        installed and behind, and `syspkg.NETWORKED` names the ones that cost a round
        trip to answer. Measuring by default is what stops those rows reading `nothing
        asked flatpak what is behind` on the door whose whole subject is the system.
        """,
        examples=(
            'dotfiles system plan — what apply would install or configure',
            'dotfiles system plan --source system_packages — the package payload only',
            'dotfiles system plan --cached — do not ask the package managers',
        ),
    ),
    ('system', 'check'): Leaf(
        help='Report system configuration drift, and which managers are behind.',
        examples=(
            'dotfiles system check — configuration drift, and managers behind',
            'dotfiles system check --cached — do not ask the package managers',
        ),
    ),
    ('system', 'apply'): Leaf(
        help="""Install the declared system packages and apply the system configuration.

        `--source` is worth having here now that this resource installs four package
        sections beside its configuration rows. `--source system_packages` is the
        payload without the configuration — which is what a container image wants
        baked in, and what a machine wants after adding one package to the list.
        `--entry` is the same act one row further down, and the row can be a step or
        a unit as readily as a package.
        """,
        examples=(
            'dotfiles system apply — install system packages and configure the OS',
            'dotfiles system apply --source system_packages — after adding one package',
            'dotfiles system apply --offline — install from the staged bundle',
        ),
    ),
    ('identity', 'plan'): Leaf(
        help="Show whether `apply` would set this machine's git identity.",
        examples=('dotfiles identity plan — whether apply would set a git identity',),
    ),
    ('identity', 'check'): Leaf(
        help="""Report whether this machine has a git identity.

        Check only, and deliberately: an identity is per-machine and personal, so
        there is nothing in the repo for `apply` to write. It lives in `~/.gitconfig`
        rather than `~/.env`, which is why it is its own address and not part of env.
        """,
        examples=(
            'dotfiles identity check — before the first commit on a new machine',
            'dotfiles identity check --json — the same, for a script',
        ),
    ),
    ('auth', 'plan'): Leaf(
        help="""Show what `apply` would do about a missing credential, which is nothing.

        Here because `plan` is the rehearsal of `apply` everywhere else and a resource
        that answered one verb and not the other would be the asymmetry
        `test_conformance.py` exists to catch. It reports converged whatever it finds:
        every finding is `BY_HAND`, so there is nothing for the write half to keep.
        """,
        examples=('dotfiles auth plan — confirms apply leaves logins to a person',),
    ),
    ('auth', 'check'): Leaf(
        help="""Report the tools named under `logged_in_clis:` that cannot show a credential.

        Check only, and deliberately: a login is interactive and personal — a browser
        flow, a password, a device code — so there is nothing in the repo for `apply`
        to write, the same call `identity` makes. Every probe is local, because this
        runs unattended on a timer.
        """,
        examples=(
            'dotfiles auth check — which tools still need a login',
            'dotfiles auth check --json — the same, for a script',
        ),
    ),
    ('credentials', 'plan'): Leaf(
        help="""Show what `apply` would do about a broken credential helper, which is nothing.

        Here for the same reason `auth plan` is: `plan` rehearses `apply` everywhere
        else, and a resource answering one verb and not the other is the asymmetry
        `test_conformance.py` exists to catch.
        """,
        examples=('dotfiles credentials plan — confirms apply leaves helpers to a person',),
    ),
    ('credentials', 'check'): Leaf(
        help="""Report the configured credential helpers that will not run.

        Never asks for a credential. This runs unattended on a timer, and a real
        `get` is what makes a helper open a browser — `credentials show --probe` is
        where that lives.
        """,
        examples=(
            'dotfiles credentials check — why a git push asks for a password',
            'dotfiles credentials check --json — the same, for a script',
        ),
    ),
}
"""The help of every built command, keyed by the resource's address and the verb."""


def app_of(resource: RegisteredResource) -> typer.Typer:
    """The group a resource's commands hang off, which this module names `<address>_app`."""
    return globals()[f'{resource.address}_app']


def verbs_of(resource: RegisteredResource) -> tuple[str, ...]:
    """The reconcile verbs a resource answers, in the order its group lists them."""
    return tuple(verb for verb in RECONCILE_VERBS if verb != 'apply' or resource.applies)


def options_of(resource: RegisteredResource, verb: str, leaf: Leaf) -> tuple[inspect.Parameter, ...]:
    """The options one command takes, in the order its help prints them.

    The selectors sit together, because a reader scanning for "how do I narrow this" has
    only that order to go on. `RegisteredResource` says why each verb takes what it does.
    """
    writes = verb == 'apply'
    options = [option('profile', Path | None, ProfileOption)]
    if verb != 'check':
        options += [SELECTORS[name] for name in resource.selectors]
    options += leaf.flags
    if resource.offline:
        options.append(option('offline', bool, OfflineOption if writes else OfflineMeasureOption))
    options.append(option('as_json', bool, JsonOption))
    if resource.currency and not writes:
        options.append(option('refresh', bool | None, refresh_flag(resource.currency)))
    return (*options, option('verbose', int, VerboseOption), option('quiet', bool, QuietOption))


def converge_or_survey(
    resource: RegisteredResource,
    verb: str,
    *,
    verbose: int,
    quiet: bool,
    entries: Sequence[str] | None = None,
    offline: bool = False,
    refresh: bool | None = None,
    **given: Any,
) -> None:
    """What every built command does: `apply` converges its resource, and `plan` and `check` survey it."""
    verbosity(verbose, quiet)
    named = frozenset(entries or ())
    if verb == 'apply':
        apply_resource(resource.address, entries=named, offline=offline, **given)
    else:
        upstream = currency(refresh, offline=offline) if resource.currency else False
        survey(resource.address, lens=Lens(verb), refresh=upstream, entries=named, offline=offline, **given)


def register(resource: RegisteredResource, verb: str, leaf: Leaf) -> None:
    """Add one command to its resource's group.

    Typer reads a command's options off its signature, so this gives the command one made
    of the options its row and its leaf name. mypy cannot follow a leaf's flag through
    that signature, so a name that the run does not take raises here, at import.
    """
    reached = reconcile.apply_machine if verb == 'apply' else survey
    unknown = sorted({flag.name for flag in leaf.flags} - inspect.signature(reached).parameters.keys())
    if unknown:
        raise TypeError(f'`{resource.address} {verb}` has flags that `{reached.__name__}` does not take: {", ".join(unknown)}')

    def command(**given: Any) -> None:
        converge_or_survey(resource, verb, **given)

    vars(command)['__signature__'] = inspect.Signature(options_of(resource, verb, leaf))
    epilog = '\n\n'.join(('Examples:', *leaf.examples))
    app_of(resource).command(verb, help=leaf.help, epilog=epilog)(command)


# Ahead of every command below, because a group lists its commands in the order they
# were registered and the reconcile verbs come first.
for registered in REGISTERED:
    for reconciling in verbs_of(registered):
        register(registered, reconciling, LEAVES[registered.address, reconciling])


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
    found = declaration.listed((source,) if source else ())
    emit_json([one.as_dict() for one in found]) if as_json else emit_text(render_listed(found))


@packages_app.command(
    'show',
    epilog=(
        'Examples:\n\n'
        'dotfiles packages show neovim — how one package is declared\n\n'
        'dotfiles packages show neovim --json — the same, for a script'
    ),
)
def packages_show(name: str = typer.Argument(..., help='Package name'), as_json: bool = JsonOption) -> None:
    """Show one package's declaration."""
    found = declaration.shown(name)
    emit_json([one.as_dict() for one in found]) if as_json else emit_text(render_shown(found))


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
    emit_text(render_matching(query, declaration.matching(query)))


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
    counts = declaration.counted()
    emit_json(counts.as_dict()) if as_json else emit_text(render_counted(counts))


@toolchains_app.command(
    'list',
    epilog=('Examples:\n\ndotfiles toolchains list — every declared runtime\n\ndotfiles toolchains list --json — the same, for a script'),
)
def toolchains_list(as_json: bool = JsonOption) -> None:
    """List the runtimes declared under `runtimes` in packages.yml.

    uv and node converge with no row there, so `toolchains plan` names them and
    this does not.
    """
    found = declaration.listed(registry.sections_for('toolchains'))
    emit_json([one.as_dict() for one in found]) if as_json else emit_text(render_listed(found))


@toolchains_app.command(
    'show',
    epilog='Examples:\n\ndotfiles toolchains show go — how one runtime is declared',
)
def toolchains_show(name: str = typer.Argument(..., help='Toolchain name')) -> None:
    """Show one runtime's row under `runtimes` in packages.yml.

    Scoped to the rows `list` beside it prints, so it answers for a runtime and
    never for a package. `packages show` is the door onto the whole declaration.
    """
    emit_text(render_shown(declaration.shown(name, registry.sections_for('toolchains'))))


@plugins_app.command(
    'list',
    epilog=(
        'Examples:\n\ndotfiles plugins list — every declared plugin, by section\n\ndotfiles plugins list --json — the same, for a script'
    ),
)
def plugins_list(as_json: bool = JsonOption) -> None:
    """List every declared plugin, in all of the sections this resource owns."""
    found = declaration.listed(registry.sections_for('plugins'))
    emit_json([one.as_dict() for one in found]) if as_json else emit_text(render_listed(found))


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


@env_app.command(
    'show',
    epilog='Examples:\n\ndotfiles env show — the generated section, written nowhere',
)
def env_show(profile: Path | None = ProfileOption) -> None:
    """Print the generated section without writing anything."""
    emit_text(envfile.render(Session.resolve(profile).machine))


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
