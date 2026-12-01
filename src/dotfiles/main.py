"""The `dotfiles` command: reconcile a machine with what it declares.

Three reconcile verbs do the work — `plan` reports what `apply` would change,
`apply` makes it so, and `check` reports what is *wrong*, which a machine merely
behind on versions is not. Every resource under them takes the same three,
applied to one part of the machine.

`--profile` and `--offline` bind on the leaf commands rather than on the root
callback, and that is not a style choice: Click parses group options before the
subcommand name, so declaring `--profile` on the group turns
`dotfiles apply --profile X` into `No such option`.
"""

from __future__ import annotations

import functools
from pathlib import Path

import typer

import dotfiles
from dotfiles import banner
from dotfiles import bundle_requests
from dotfiles import commands
from dotfiles import engine
from dotfiles import installed_engine
from dotfiles import logging
from dotfiles import reconcile
from dotfiles import runs
from dotfiles import sinks
from dotfiles import status
from dotfiles.commands import config
from dotfiles.commands import logs
from dotfiles.commands import manage
from dotfiles.commands import network
from dotfiles.commands import profile as profile_commands
from dotfiles.commands import remote
from dotfiles.commands import report
from dotfiles.commands import resources
from dotfiles.commands import staging
from dotfiles.commands import status as status_commands
from dotfiles.commands import timers
from dotfiles.commands import tool_sets
from dotfiles.commands import updates
from dotfiles.output import console
from dotfiles.output import emit_json
from dotfiles.output import render_result
from dotfiles.results import Lens
from dotfiles.session import Session
from dotfiles.vocabulary import ExitCode

answered = functools.partial(render_result, stream=console)
"""A read verb's section, bound to the stream its heading belongs on.

`survey` takes a one-argument callback and the stream is not the walk's to know —
which console a heading goes to is a fact about the verb asking, and `apply` gives
the same renderer the other one. Bound once here so both read verbs hand over the
same thing.
"""

app = typer.Typer(
    name='dotfiles',
    cls=banner.Masthead,
    no_args_is_help=True,
    rich_markup_mode='rich',
    # The root screen carries the order a session runs in and the one pair of
    # verbs that gets confused, because a correct list of commands still leaves the
    # reader to deduce both. Kept to this screen: the leaves say what they do, not
    # the sequence. Every quoted command is parsed by tests/cli/test_help_examples.py.
    help=(
        'Reconcile this machine with the dotfiles repo.\n\n'
        'Start with `dotfiles plan` to see what would change, then `dotfiles apply` to make it so. '
        'Each resource below takes the same verbs for one part of the machine.\n\n'
        'Reach for `dotfiles check` rather than `plan` to ask whether anything is wrong: '
        '`plan` lists every difference, a package one version behind included, and `check` keeps only the faults.'
    ),
    epilog=(
        'Examples:\n\n'
        'dotfiles plan — what apply would change on this machine\n\n'
        'dotfiles apply — make this machine match what it declares\n\n'
        'dotfiles check — what is wrong, not merely behind\n\n'
        'dotfiles packages plan — the same question for one resource'
    ),
)

app.add_typer(resources.packages_app, name='packages', rich_help_panel='Resources')
app.add_typer(resources.toolchains_app, name='toolchains', rich_help_panel='Resources')
app.add_typer(resources.plugins_app, name='plugins', rich_help_panel='Resources')
app.add_typer(resources.symlinks_app, name='symlinks', rich_help_panel='Resources')
app.add_typer(resources.env_app, name='env', rich_help_panel='Resources')
app.add_typer(resources.system_app, name='system', rich_help_panel='Resources')
app.add_typer(resources.identity_app, name='identity', rich_help_panel='Resources')
app.add_typer(resources.auth_app, name='auth', rich_help_panel='Resources')
app.add_typer(resources.credentials_app, name='credentials', rich_help_panel='Resources')

app.add_typer(profile_commands.app, name='profile', rich_help_panel='Declaration')
app.add_typer(tool_sets.app, name='tool-sets', rich_help_panel='Declaration')
app.add_typer(config.app, name='config', rich_help_panel='Declaration')
app.add_typer(report.app, name='report', rich_help_panel='History')
app.add_typer(logs.app, name='logs', rich_help_panel='History')
app.add_typer(network.app, name='network', rich_help_panel='Staging')
app.add_typer(remote.app, name='remote', rich_help_panel='Staging')
app.add_typer(staging.bundle_app, name='bundle', rich_help_panel='Staging')
app.add_typer(status_commands.app, name='status', rich_help_panel='Staging')
app.add_typer(manage.repo_app, name='repo', rich_help_panel='Manage')
app.add_typer(timers.app, name='timers', rich_help_panel='Manage')
app.add_typer(updates.app, name='updates', rich_help_panel='Manage')


def version(value: bool) -> None:
    if not value:
        return
    # Read here rather than at module scope: the package resolves it through
    # importlib.metadata, which every other invocation would pay for and none of
    # them needs.
    built_from = installed_engine.commit()
    print(f'dotfiles {dotfiles.__version__}' + (f' @ {built_from[:8]}' if built_from else ''))
    raise typer.Exit(ExitCode.CONVERGED)


@app.callback()
def root(
    version: bool = typer.Option(False, '--version', '-V', callback=version, is_eager=True, help='Show the version'),
) -> None:
    """Nothing but `--version` belongs here — see the module docstring."""
    # Except this, which is not a knob: unconfigured structlog logs through a
    # PrintLogger onto *stdout*, which would put diagnostics in the channel
    # `--json` owns. A recording verb calls `sinks.open_log` afterwards to add the
    # file sink; every other command gets the console one and stops there.
    logging.configure()


SkipOption = typer.Option(None, '--skip', help='Address to leave alone; repeatable (e.g. --skip system --skip plugins/tpm)')
OfflineOption = typer.Option(
    False,
    '--offline',
    help=(
        'Install what the config blocks from the staged bundle and contact no remote unless --request-bundle is given; '
        'with nothing blocked, reach no network'
    ),
)
RequestBundleOption = typer.Option(
    False,
    '--request-bundle',
    help='Ask a builder, through the remote, for the blocked items no staged bundle carries, and install them this run',
)
OfflineMeasureOption = resources.OfflineMeasureOption
JsonOption = typer.Option(False, '--json', help='Emit machine-readable output on stdout')
OwnerOption = typer.Option(None, '--owner', help='Only entries traceable to this GitHub owner')
EntryOption = resources.EntryOption
"""Shared with the resource leaves rather than declared twice.

The help text has to read identically wherever it appears — `commands/__init__.py`
says so for the verbosity pair — and this one carries a completion callback as
well, so a second declaration is a second thing to keep in step. `--owner` above
is the older duplicate and is left alone; copying it would be copying the defect."""

VerboseOption = commands.VerboseOption
QuietOption = commands.QuietOption
ProfileOption = commands.ProfileOption


def skipped_addresses(addresses: list[str] | None) -> frozenset[str]:
    """Every address to leave alone, validated against the grammar.

    `--skip plugins/tpm` now leaves exactly TPM alone rather than all of
    `plugins`. It over-skipped for as long as the engine's unit was the resource,
    and skipping more than asked was the deliberate lesser evil — narrowing
    silently to nothing is worse, because the caller believes they excluded
    something and nothing says otherwise.

    A misspelt address stays a usage error for the same reason: a run that
    accepted one would install the sudo-gated stage the caller was trying to avoid
    and report success.

    **Called before the Session is resolved**, and every caller has to keep it
    there. Ordering this after `Session.resolve` reports a typo as "MACHINE is
    unset" and exits 1 on any machine that has not been named — which is a
    developer's box never and every CI runner always, so it went unnoticed for two
    commits until the runner said so.
    """
    try:
        return frozenset(engine.validate(addresses or ()))
    except engine.UnknownAddress as wrong:
        raise typer.BadParameter(str(wrong)) from wrong


@app.command(
    'plan',
    rich_help_panel='Reconcile',
    epilog=(
        'Examples:\n\n'
        'dotfiles plan — what apply would change on this machine\n\n'
        'dotfiles plan --entry uv — rehearse one entry, asking upstream about it alone\n\n'
        'dotfiles plan --skip system — everything but the sudo-gated part\n\n'
        'dotfiles plan --cached — answer from cache, for a rate-limited box'
    ),
)
def plan(
    skip: list[str] = SkipOption,
    profile: Path | None = ProfileOption,
    owner: str = OwnerOption,
    entry: list[str] = EntryOption,
    offline: bool = OfflineMeasureOption,
    as_json: bool = JsonOption,
    refresh: bool | None = commands.refresh_flag(),
    verbose: int = VerboseOption,
    quiet: bool = QuietOption,
) -> None:
    """Show what `apply` would change. Never writes.

    **Measures upstream rather than reading a cached figure**, which `apply` does
    for the same reason: the question is what this machine would become, and a
    release published since the last write reads as converged on a machine an
    apply would change. That is the one direction the staleness runs, and it is
    the verdict a rehearsal exists to stop anyone trusting.

    `--cached` declines the network and answers from `$XDG_CACHE_HOME` instead,
    for a rate-limited box or one with no route to GitHub. It also declines the
    package managers that cost a round trip, which `syspkg.NETWORKED` names. And
    the narrowings do the same job more cheaply: `--entry` and `--owner` cut the
    refresh to the entries named, which is under a second for one entry.
    `--source` names a `packages.yml` section, so it narrows `packages` and
    `system` and is not offered here, where most resources have no sections.

    Never writes *the machine*. Two things it does write: the release cache, where
    deleting it costs a recompute, and each plugin checkout's git metadata, because
    asking whether a clone is behind is a `git fetch` — so `FETCH_HEAD`, the
    remote-tracking refs and any new objects land under `.git`. Nothing in the
    working tree moves and no plugin is checked out to a different commit, which is
    `apply`'s half.

    Exits 1 when there are changes pending, which is `terraform plan
    -detailed-exitcode`. Whether anything is *wrong* is `check`'s question.

    `--owner` and `--entry` are `apply`'s and mean the same, because a scope the
    write accepts and the read cannot express is not a narrower preview but no
    preview at all.

    **`--offline` is the same argument, arrived at the hard way.** It was ruled
    write-only on the grounds that it describes *how* to write, and that reading was
    wrong: under this flag the staged bundle *is* the upstream every currency verdict
    is decided against, so a plan that ignores it previews a different run. What it
    does not do is stage — unpacking a tarball is a write, so this reports the bundle
    it finds and names the absence of one as the finding it is.
    """
    commands.verbosity(verbose, quiet)
    if not as_json:
        banner.show()
    refreshing = commands.currency(refresh, offline=offline)
    skipped = skipped_addresses(skip)
    session = Session.resolve(profile, owner, entries=frozenset(entry or ()), offline=offline, refresh=refreshing)
    named = session.machine_name
    identity = runs.begin(named, 'plan')
    sinks.open_log(identity)
    lens = Lens.PLAN
    walked = reconcile.survey(lens, skipped, session, report=None if as_json else answered)
    results = walked.results
    # `refresh` beside `offline` and for its reason: both decide how a row is read
    # back, and a record omitting one cannot be read. It is the flag separating a
    # run that measured upstream from one that answered from cache — seconds apart,
    # and different answers — and `schedule.INTERVAL_SECONDS` calls these records
    # the fleet's drift series. A series mixing the two is not one.
    sinks.keep(walked.events, identity, {'skip': sorted(skipped), 'offline': offline, 'refresh': refreshing})

    if as_json:
        emit_json(status.document(results, named, identity.started, verb='plan'))
    else:
        reconcile.report_summary(results, lens, named)
    raise typer.Exit(reconcile.exit_code(results))


@app.command(
    'check',
    rich_help_panel='Reconcile',
    epilog=(
        'Examples:\n\n'
        'dotfiles check — what is wrong, not merely behind\n\n'
        'dotfiles check --json — every finding with its items, for a script\n\n'
        'dotfiles check --offline — what the staged bundle cannot speak for'
    ),
)
def check(
    skip: list[str] = SkipOption,
    profile: Path | None = ProfileOption,
    offline: bool = OfflineMeasureOption,
    as_json: bool = JsonOption,
    refresh: bool | None = commands.refresh_flag(),
    verbose: int = VerboseOption,
    quiet: bool = QuietOption,
) -> None:
    """Report what is wrong with this machine. Never writes.

    Not what *differs* — that is `plan`. A package a version behind is drift and
    entirely normal between applies; a machine-local value nobody set, a file only
    safekeep can restore, a declaration that will not validate or a checker that
    could not run are what this verb keeps. Folding the two together leaves the
    scheduled unit permanently failed on a healthy box.

    Exits 3 when it finds something, and never 1.

    **Measures upstream, as `plan` and `apply` do.** "Is anything on this machine
    behind" is the question being asked, and a figure up to `releases.TTL` old
    answers it wrong. That reaches the package managers too, not only the release
    cache: `syspkg.NETWORKED` names the currency reads that cost a round trip, and
    this verb makes them.

    `--cached` declines the lot, for a box that is rate-limited or has no route
    out.

    `--offline` measures against the staged bundle, as `plan` does. It is here and
    not withheld on the symmetry argument that kept the selectors off this verb,
    because the question it changes is this verb's own: a machine whose bundle
    carries nothing for the tools it has installed is a machine nothing can speak
    for, which is exactly what `check` exists to say.
    """
    commands.verbosity(verbose, quiet)
    if not as_json:
        banner.show()
    refreshing = commands.currency(refresh, offline=offline)
    skipped = skipped_addresses(skip)
    session = Session.resolve(profile, offline=offline, refresh=refreshing)
    checked_machine = session.machine_name
    identity = runs.begin(checked_machine, 'check')
    when = identity.started
    sinks.open_log(identity)
    lens = Lens.CHECK
    walked = reconcile.survey(lens, skipped, session, report=None if as_json else answered)
    results = walked.results
    # `refresh` for the reason `plan` records it, and more sharply: this is the verb
    # the timer runs, so these are the records the drift series is made of.
    sinks.keep(walked.events, identity, {'skip': sorted(skipped), 'offline': offline, 'refresh': refreshing})

    # Written by every check, not only the scheduled one, so an interactive run
    # refreshes it too — which is what stops a reader being handed a verdict that
    # outlives the problem it describes.
    #
    # Resolved rather than taken from the argument: under the scheduled timer
    # no `--profile` is passed, and the document would name no machine while
    # the check itself had read the default profile.
    status.record(results, checked_machine, when)

    if as_json:
        # Not what `status.record` just wrote. That file accrues unasked and holds
        # the verdicts alone; this is composed because
        # a caller asked and is kept by them, so it carries the items behind every
        # count — which is what makes an offline box's check output worth handing to
        # a machine that can build it a bundle.
        emit_json(status.document(results, checked_machine, when))
    else:
        reconcile.report_summary(results, lens, checked_machine)

    raise typer.Exit(reconcile.exit_code(results))


@app.command(
    'apply',
    rich_help_panel='Reconcile',
    epilog=(
        'Examples:\n\n'
        'dotfiles apply — make this machine match what it declares\n\n'
        'dotfiles apply --skip system — everything but the sudo-gated part\n\n'
        'dotfiles apply --entry uv --reinstall — repair one tool\n\n'
        'dotfiles apply --offline — install what the network blocks from the bundle'
    ),
)
def apply_command(
    skip: list[str] = SkipOption,
    profile: Path | None = ProfileOption,
    owner: str = OwnerOption,
    entry: list[str] = EntryOption,
    reinstall: bool = resources.ReinstallOption,
    offline: bool = OfflineOption,
    request_bundle: bool = RequestBundleOption,
    discard_drift: bool = resources.DiscardDriftOption,
    generation: int | None = resources.GenerationOption,
    remove_clone: bool = typer.Option(
        False, '--remove-clone', help='Remove ~/dotfiles without asking once an offline apply has switched ~ to the bundle'
    ),
    through: str = typer.Option(None, '--through', help='Converge only as far as this stage (dotfiles profile show names them)'),
    as_json: bool = JsonOption,
    verbose: int = VerboseOption,
    quiet: bool = QuietOption,
) -> None:
    """Make this machine match what it declares.

    `plan` plus acting on what it found — the same walk with the last step run,
    which is why there is no `--dry-run` for this to be the opposite of.

    `--reinstall` is the one flag here that adds work rather than narrowing it:
    everything this run covers is installed again whatever measuring concludes.
    Bare it is the whole machine, which is expensive and not dangerous; `--entry`
    is how a caller spends less, and the two compose because scope and force are
    different questions.

    `--through` is a ceiling on the ordering rather than a selection of parts:
    `--skip` and the resource sub-apps say *which mechanisms*, and neither can say
    *how far*, because the stages a resource's providers sit at are spread across
    the run. Saying "the system half and no further" with `--skip` means knowing
    which providers live below the line, which is the registry's knowledge and not
    a caller's.

    `--json` is the run record: what this run *did*, for piping. Deliberately not
    the document `plan --json` emits — that one is the versioned interchange
    artifact a network-blocked machine hands to one that can reach the network, so
    a partial bundle can be built from it.
    """
    commands.verbosity(verbose, quiet)
    if not as_json:
        banner.show()
    try:
        ceiling = engine.stage_named(through) if through else None
    except engine.UnknownAddress as unknown:
        raise typer.BadParameter(str(unknown)) from unknown

    skipped = skipped_addresses(skip)
    raise typer.Exit(
        converged(
            engine.Selection.excluding(skipped).capped_at(ceiling),
            profile=profile,
            offline=offline,
            owner=owner,
            entries=frozenset(entry or ()),
            reinstall=reinstall,
            request_bundle=request_bundle,
            discard_drift=discard_drift,
            generation=generation,
            remove_clone=remove_clone,
            # `skip`, `offline`, `entry` and `reinstall` unconditionally; `through`
            # only when given. The first four each decide how a row in the record is
            # read back — what the currency verdicts were measured against, which
            # part of the machine this run covered, and why an installed item was
            # stale — so a record omitting one is a record that cannot be read.
            # Omitted, an `apply --offline` records `{"skip": []}` with nothing in
            # it saying the bundle was the upstream. The
            # ceiling is different: its absence means "all the way", which the
            # missing key already says.
            flags={
                'skip': sorted(skipped),
                'offline': offline,
                'entry': sorted(entry or ()),
                'reinstall': reinstall,
                'request_bundle': request_bundle,
                'discard_drift': discard_drift,
                **({'generation': generation} if generation is not None else {}),
                **({'through': through} if through else {}),
            },
            as_json=as_json,
        )
    )


def converged(
    selection: engine.Selection,
    *,
    profile: Path | None,
    offline: bool,
    owner: str | None,
    entries: frozenset[str],
    reinstall: bool,
    request_bundle: bool,
    discard_drift: bool = False,
    generation: int | None = None,
    remove_clone: bool = False,
    flags: dict[str, object],
    as_json: bool,
) -> ExitCode:
    """The apply, and the status it publishes afterwards where one was asked for.

    A named function rather than the publish sitting beside an inline
    `typer.Exit`, so what reaches the boundary is still something annotated
    `ExitCode` — `tests/cli/test_conformance.py` holds every leaf to that, because
    an integer from somewhere else lands on 1 and 1 means DRIFT.

    After the run and only where it converged. The whole value of the document is
    that it says what this machine has *now*, and one published from a failed
    apply describes a machine part way through being something else.
    """
    code = reconcile.apply_machine(
        selection,
        profile=profile,
        offline=offline,
        owner=owner,
        entries=entries,
        reinstall=reinstall,
        discard_drift=discard_drift,
        generation=generation,
        remove_clone=remove_clone,
        flags=flags,
        as_json=as_json,
        request_bundle=bundle_requests.requester(offline=offline, forced=request_bundle),
    )
    if offline and code is ExitCode.CONVERGED:
        status_commands.publish_after_apply(profile)
    # Not gated on the verdict, unlike the status above. A status describes what
    # this machine *is*, so one composed from a half-finished apply describes a
    # machine part way through being something else. A record describes what the
    # run *did*, and the run that failed is the one worth reading — gating it on
    # convergence would publish only the records nobody needs.
    report.publish_after_apply()
    return code


# Registered after check and apply so that Reconcile is the first panel the help
# shows. Typer renders panels in registration order, and these two are the ones
# a reader needs first.
app.command(
    'update',
    rich_help_panel='Manage',
    epilog=(
        'Examples:\n\n'
        'dotfiles update — pull the checkout and repair what the pull changed\n\n'
        'dotfiles update --check — how far behind, pulling nothing'
    ),
)(manage.update)


if __name__ == '__main__':
    app()
