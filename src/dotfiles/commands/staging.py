"""Offline bundles: this repo's installers, staged for a machine with no network.

It exists for a box behind a firewall that cannot reach GitHub. The bundle
is built where the network is, for a machine that is not the one building it,
which is why neither `--profile` nor `--arch` has a default.

One group, for every machine. A Windows box is addressed by its own manifest and
built for like any other target, so its executables are a category inside the
bundle rather than a bundle of their own — `create_bundle.add_winget_binaries`
stages them beside the wheels and the release assets.
"""

from __future__ import annotations

import dataclasses as dc
import datetime as dt
import getpass
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path

import typer

from dotfiles import bundle_requests
from dotfiles import bundle_service
from dotfiles import coordinates as axes
from dotfiles import create_bundle
from dotfiles import offline_bundle
from dotfiles import paths
from dotfiles import profile as profiles
from dotfiles import providers
from dotfiles import publishing
from dotfiles import reconcile
from dotfiles.commands import ProfileOption
from dotfiles.commands import QuietOption
from dotfiles.commands import VerboseOption
from dotfiles.commands import resources
from dotfiles.commands import verbosity
from dotfiles.output import VERDICT_COLORS
from dotfiles.output import console
from dotfiles.output import emit_json
from dotfiles.output import err_console
from dotfiles.output import error
from dotfiles.output import hint
from dotfiles.output import render_row
from dotfiles.output import success
from dotfiles.questions import asking
from dotfiles.questions import confirmed
from dotfiles.refusal import Refusal
from dotfiles.session import Session
from dotfiles.vocabulary import ExitCode

bundle_app = typer.Typer(
    no_args_is_help=True,
    help='Offline bundles for a machine with no network',
    epilog=(
        'Examples:\n\n'
        'dotfiles bundle request — on the blocked box: ask, wait, then stage\n\n'
        'dotfiles bundle secret set — on the blocked box: place its signing secret\n\n'
        'dotfiles bundle create --profile box.yml --arch x86_64 — build one by hand\n\n'
        'dotfiles bundle check — what the staged bundle can and cannot install'
    ),
)

secret_app = typer.Typer(
    no_args_is_help=True,
    help="This machine's secret, which signs every call to the bundle service",
    epilog='Examples:\n\ndotfiles bundle secret set — paste it at a prompt that does not echo',
)
bundle_app.add_typer(secret_app, name='secret')


JsonOption = typer.Option(False, '--json', help='Emit machine-readable output on stdout')

KeepOption = typer.Option(
    None,
    '--keep',
    help=f'How many to retain per machine (default: {offline_bundle.DEFAULT_KEEP})',
)
"""Interpolated rather than typed, so changing the default cannot leave the help wrong.

Never write a sentence a later release will make false — a copied constant is a
sentence with nothing checking it."""

AgainstOption = typer.Option(None, '--against', dir_okay=False, help='Build sparsely against this status document')
BearerTokenFileOption = typer.Option(None, '--bearer-token-file', dir_okay=False, help='The file holding the token that reads the request')

ArchOption = typer.Option(None, '--arch', help='CPU of the machine that will install this bundle')
"""Module scope because the annotation is an enum.

B008 exempts a call in a default only where the annotation is an immutable
builtin, which `str` and `bool` are and `axes.Arch` cannot be shown to be. The
singleton is what its message asks for and what every other option here already
is."""


BundleEntryOption = typer.Option(
    None,
    '--entry',
    help='Carry only this declared entry, plus uv and the wheelhouse (repeatable)',
    autocompletion=resources.declared_names,
)

RequestEntryOption = typer.Option(
    None,
    '--entry',
    help='Ask for only this declared entry (repeatable; default: everything behind)',
    autocompletion=resources.declared_names,
)


def pointed_at(
    value: str | None, flag: str, options: Sequence[str], question: str, *, no_input: bool, interactive: bool | None = None
) -> str:
    """The value a flag carries, or the one a person points at in a list.

    Click's own `prompt=` does this in one argument and is not used, for a reason
    that showed up the moment it was tried: a prompt reaching EOF raises `Abort`,
    which click exits 1 on, and 1 is `DRIFT` here — the machine differs from its
    declaration. A pipeline that forgot a flag would report pending changes. A
    missing required value is `USAGE`, and `BadParameter` is what says so.

    Listed by number rather than asking for the name, because a manifest name is
    long, hyphenated and easy to typo, and the whole point of asking is that the
    caller did not have one to hand.

    A value that was passed is returned unexamined. Whether it names something
    real is the caller's question and is answered where that question already
    has one sentence — `profile.load` for a profile, the `axes.Arch`
    annotation for a CPU. Checking here as well is how one tool comes to answer
    "no such machine" two different ways.
    """
    if value is not None:
        return value
    if no_input or not asking(interactive):
        raise typer.BadParameter(f'{flag} is required without a terminal to ask. Valid: {", ".join(options)}')

    for index, option in enumerate(options, start=1):
        err_console.print(f'  [bold]{index}[/]  {option}')
    picked = typer.prompt(question, err=True, type=int)
    if not 1 <= picked <= len(options):
        raise typer.BadParameter(f'{flag}: pick 1 to {len(options)}, or pass the flag')
    return options[picked - 1]


BundleProfileOption = typer.Option(
    None, '--profile', dir_okay=False, help='The profile of the box this bundle is for, as that box wrote it'
)


@bundle_app.command(
    'create',
    epilog=(
        'Examples:\n\n'
        'dotfiles bundle create --profile box.yml — pick the CPU from a list\n\n'
        'dotfiles bundle create --profile box.yml --arch x86_64 — everything it installs\n\n'
        'dotfiles bundle create --profile box.yml --arch x86_64 --against status.json — sparse\n\n'
        'dotfiles bundle create --profile box.yml --arch arm64 --entry uv — one entry'
    ),
)
def create(
    profile: Path = BundleProfileOption,
    # Typed as the enum rather than narrowed by a `click.Choice`, which is what it
    # was: typer renders `<x86_64|arm64>` in the help and rejects anything else
    # with exit 2 from the enum alone, and importing click to say the same thing
    # is a direct dependency on a package typer 0.26 stopped having.
    arch: axes.Arch = ArchOption,
    against: Path | None = AgainstOption,
    entry: list[str] = BundleEntryOption,
    print_path: bool = typer.Option(False, '--print-path', help='Print the archive path on stdout, for a pipeline'),
    no_cache: bool = typer.Option(False, '--no-cache', help='Re-download every asset, ignoring the download cache'),
    no_input: bool = typer.Option(False, '--no-input', help='Never prompt; fail naming the flag that would have answered'),
    verbose: int = VerboseOption,
    quiet: bool = QuietOption,
) -> None:
    """Download every installer this repo needs into one archive.

    Neither value has a default, and it is the same reason for both: this runs
    where the network is, for a machine that is not this one. A default silently
    builds for whichever box was convenient when the default was written, and the
    only signal is a bundle that installs the wrong tools, days later, somewhere
    else.

    The OS is not asked for because the profile declares it. The CPU is asked for
    because a profile deliberately never says one — `coordinates.Arch` is
    measured, never declared, since no profile states what processor a box has.

    The CPU is offered as a numbered list on a terminal. Nothing blocks without
    one: without a TTY, or under `--no-input`, the usage error names the flag.
    The profile is read as another machine's input, so its overlays are dropped
    and only what base declares resolves.

    `--no-cache` re-downloads every asset. Assets are kept for 90 days, so the
    one thing no other flag can reach is a cached file that is wrong — truncated,
    or a release republished under a tag it already used.

    **`--against` makes the build sparse**, and it parameterizes the build rather
    than adding an effect to it: what changes is which installers are staged, not
    whether an archive is written. A tool the named status reports at the version
    upstream currently publishes is left out and recorded in `bundle.json` as
    measured, so the machine reading the bundle can tell that omission from a
    failure to carry it.

    `--entry` carries only the named entries, plus uv and the wheelhouse, which the
    bootstrap needs whatever was asked for. The rest of the plan is recorded in
    `bundle.json` as `left_out`, and the archive is named and described as sparse.
    """
    verbosity(verbose, quiet)
    if profile is None:
        raise typer.BadParameter('name the profile of the box this bundle is for', param_hint='--profile')
    declared = profiles.load(profile)
    offered = [str(value) for value in axes.Arch]
    chosen_arch = pointed_at(str(arch) if arch else None, '--arch', offered, "That machine's CPU", no_input=no_input)

    built = create_bundle.build(declared, chosen_arch, use_cache=not no_cache, against=status_for(against), entries=tuple(entry or ()))

    if print_path:
        print(built)
    raise typer.Exit(ExitCode.CONVERGED)


def status_for(named: Path | None) -> Path | None:
    """The status document a sparse build is planned against, or None for a full one.

    A path and nothing else, so the builder takes a file it can be tested with. The
    document a box sends is the `status` of its request, which `bundle request
    --dry-run` prints there.
    """
    if named is not None and not named.is_file():
        raise typer.BadParameter(f'{named} is not a file. A box prints its status as the status of: dotfiles bundle request --dry-run')
    return named


@bundle_app.command(
    'stage',
    epilog=(
        'Examples:\n\n'
        'dotfiles bundle stage — unpack the newest archive found for this machine\n\n'
        'dotfiles bundle stage bundle.tar.gz — unpack one archive by path'
    ),
)
def stage(
    archive: str = typer.Argument(None, help='Path to a bundle archive (default: the newest one found)'),
    verbose: int = VerboseOption,
    quiet: bool = QuietOption,
) -> None:
    """Unpack a bundle so an install can read it, without installing anything.

    Named only where the default is wrong. A bundle's name carries a stamp nobody
    types, and the three directories searched are the ones a tarball is ever found
    in — the download cache, beside the checkout, and `$HOME`. That is the same
    discovery the bootstrap does, for the same reason.
    """
    verbosity(verbose, quiet)
    # Filtered to this machine, because a peer's archive downloaded to look at
    # would otherwise sort newest, be picked here, and be refused a line later.
    found = Path(archive) if archive else offline_bundle.newest(machine=offline_bundle.target())
    if found is None:
        error(f'no bundle archive in {paths.archive_dir()}, {Path.cwd()} or {Path.home()}, and none named')
        hint('ask for one with: dotfiles bundle request')
        raise typer.Exit(ExitCode.ISSUE)

    # A named path that is not there is the caller's mistake, which is USAGE. It
    # reached `stage` and came back as ISSUE, so a typo read to a caller as a
    # machine fault.
    if archive and not found.is_file():
        raise typer.BadParameter(f'{found} is not a file', param_hint='ARCHIVE')

    # Resolved here because this verb takes no `--machine`: the box running it is
    # the target, which is the one case where reading the session is the answer
    # rather than a hole. `apply --offline` threads both from the session it has.
    staged = offline_bundle.stage(found, offline_bundle.target(), offline_bundle.this_box())

    success(f'staged {found.name} at {staged}')


@bundle_app.command(
    'request',
    epilog=(
        'Examples:\n\n'
        'dotfiles bundle request — a bundle for everything this box is behind on\n\n'
        'dotfiles bundle request --entry uv — only the entry that is blocked\n\n'
        'dotfiles bundle request --dry-run — the request document, sending nothing'
    ),
)
def request(
    profile: Path | None = ProfileOption,
    entry: list[str] = RequestEntryOption,
    dry_run: bool = typer.Option(False, '--dry-run', help='Print the request document this would send, and send nothing'),
    verbose: int = VerboseOption,
    quiet: bool = QuietOption,
) -> None:
    """Ask the bundle service for a bundle, wait for it, then download, verify and stage it.

    Sends this box's status and profile in one signed request to the service its
    `[bundle_service]` names, and rides the request's states to ready. Each ending
    without a bundle says why, then says to ask again, and exits 1.

    `--dry-run` prints the document on stdout, its status screened by the
    publishing gate, and sends nothing. A row the gate withholds is named on stderr.
    A name the gate refuses exits 3, because the document would not be sent.
    """
    verbosity(verbose, quiet)
    entries = tuple(sorted(set(entry or ())))
    bundle_requests.refuse_unbundled(profile, entries)
    if dry_run:
        found = bundle_requests.composed(profile, entries)
        emit_json(found.document)
        for name in found.screen.withheld:
            render_row('withheld', name, 'it carries a name that identifies this machine, so the row stays here')
        for problem in found.screen.problems:
            render_row('issue', 'unpublishable', problem, VERDICT_COLORS['issue'])
        raise typer.Exit(ExitCode.ISSUE if found.screen.problems else ExitCode.CONVERGED)
    staged = bundle_requests.obtain_bundle(profile, entries)
    if staged is None:
        # 1, as the bundle service protocol gives every request that ended without a bundle.
        raise typer.Exit(ExitCode.DRIFT)
    success(f'staged {staged.name}; apply installs from it whatever this network blocks')
    raise typer.Exit(ExitCode.CONVERGED)


@bundle_app.command(
    'serve',
    epilog=(
        'Examples:\n\n'
        'dotfiles bundle serve --request-url URL --bearer-token-file TOKEN --listen :8080 --collect-within 30m'
        ' — build one request and serve it until the box collects it'
    ),
)
def serve(
    request_url: str = typer.Option(None, '--request-url', help='Where the request document is read, under the bearer token'),
    bearer_token_file: Path | None = BearerTokenFileOption,
    listen: str = typer.Option(None, '--listen', help='The address the record and archive are served on, such as :8080'),
    collect_within: str = typer.Option('30m', '--collect-within', help='How long the box has to collect the bundle, such as 30m'),
    verbose: int = VerboseOption,
    quiet: bool = QuietOption,
) -> None:
    """Build the bundle one request asks for, and serve it until the box confirms it arrived.

    Reads `{id, machine, document}` from `--request-url`, checks the whole request
    document, and builds against the status it carries. Then it answers `GET
    /record` with the bundle's record, `GET /archive` with the archive, resumable
    with `Range`, and exits 0 on `POST /received`. A failed build answers `/record`
    with 409, its error and its log tail, and exits 1 once that has been read.

    At `--collect-within` it exits 0 where one transfer sent the archive's last
    byte, and 1 where none did. Each build writes a run record that `dotfiles report
    list` shows.
    """
    verbosity(verbose, quiet)
    if request_url is None or bearer_token_file is None or listen is None:
        missing = [
            flag
            for value, flag in ((request_url, '--request-url'), (bearer_token_file, '--bearer-token-file'), (listen, '--listen'))
            if value is None
        ]
        raise typer.BadParameter(f'{", ".join(missing)} required: the run that starts this passes each')
    try:
        window = bundle_requests.duration_seconds(collect_within)
        address = bundle_requests.listen_address(listen)
    except ValueError as unreadable:
        raise typer.BadParameter(str(unreadable)) from unreadable
    try:
        token = bearer_token_file.read_text().strip()
    except OSError as unreadable:
        raise Refusal(f'the bearer token at {bearer_token_file} cannot be read: {unreadable}', code=ExitCode.USAGE) from unreadable
    collected = bundle_requests.serve(request_url, token, address, window)
    # 1, as the bundle service protocol gives a build that no box collected.
    raise typer.Exit(ExitCode.CONVERGED if collected else ExitCode.DRIFT)


@secret_app.command(
    'set',
    epilog=(
        'Examples:\n\n'
        'dotfiles bundle secret set — paste it at a prompt that does not echo\n\n'
        'printenv SECRET | dotfiles bundle secret set — piped, unprompted'
    ),
)
def set_secret(verbose: int = VerboseOption, quiet: bool = QuietOption) -> None:
    """Store this machine's signing secret from piped input, or from a prompt that does not echo.

    It takes no value as an argument, which would put the secret in the shell's
    history and the process list. The file is written at 0600 by rename, so no
    reader meets a wider or partial one. Every call to the bundle service is signed
    with it, keyed as the profile's `machine:`.
    """
    verbosity(verbose, quiet)
    value = (getpass.getpass('bundle service secret: ') if sys.stdin.isatty() else sys.stdin.read()).strip()
    if not value:
        raise Refusal('no secret arrived, so nothing was written', code=ExitCode.USAGE)
    if len(value.encode()) < bundle_service.MINIMUM_SECRET_BYTES:
        raise Refusal(
            f'the secret is {len(value.encode())} bytes, and the bundle service refuses one under {bundle_service.MINIMUM_SECRET_BYTES}',
            code=ExitCode.USAGE,
        )
    success(f'stored at {paths.under_home(bundle_service.store_secret(value))}, readable only by you')
    raise typer.Exit(ExitCode.CONVERGED)


def age_of(name: str) -> str:
    """How long ago a bundle was built, as the sentence a nudge carries.

    The stamp is read by `publishing.age_of`, so the name is parsed in one place.
    """
    since = publishing.age_of(name)
    return f'built {elapsed(since)} ago' if since is not None else 'built at an unrecorded time'


def elapsed(since: dt.timedelta) -> str:
    """A duration in the largest unit that keeps it a small number.

    Rounded, and deliberately: the question is whether a bundle is fresh, and
    `3 days` answers it where `3 days, 4:07:19.284` makes a reader do arithmetic
    to reach the same conclusion.

    Clamped at zero first. `timedelta` normalizes a negative by borrowing, so five
    minutes in the future is `days=-1, seconds=86100` and reads as 23 hours ago.
    The builder stamps the name and the offline box renders this, so a few minutes
    of skew between two machines is ordinary — and freshness is the whole content
    of a prune's rows, misreported in the direction that argues for removing one.
    """
    since = max(since, dt.timedelta(0))
    if since.days >= 1:
        return f'{since.days} day(s)'
    hours = since.seconds // 3600
    return f'{hours} hour(s)' if hours else f'{max(since.seconds // 60, 0)} minute(s)'


@bundle_app.command(
    'check',
    epilog=(
        'Examples:\n\n'
        'dotfiles bundle check — tools the staged bundle cannot install\n\n'
        'dotfiles bundle check --json — covered and uncovered, for a script'
    ),
)
def check(
    profile: Path | None = ProfileOption,
    as_json: bool = JsonOption,
    verbose: int = VerboseOption,
    quiet: bool = QuietOption,
) -> None:
    """Report which declared tools a staged bundle can and cannot install.

    The question `apply --offline` could not answer and had no business answering
    mid-run: an offline apply measures every installed tool against the bundle, so a
    bundle carrying nothing for a tool makes that tool unmeasurable — and eleven of
    those in a row read as a machine with nothing to say for itself. Asked here, the
    same fact is one line.

    Resolved against this machine's plan rather than against the whole declaration,
    so a tool this machine never subscribes to is not reported as a gap. That is the
    same narrowing `network check` makes, for the same reason: a miss has to name
    something this machine would really have failed to install.
    """
    verbosity(verbose, quiet)
    session = Session.resolve(profile, offline=True)

    staged = offline_bundle.describe()
    if not staged.readable:
        error(f'no readable bundle at {paths.under_home(staged.directory)}')
        hint('stage one with: dotfiles bundle stage PATH')
        raise typer.Exit(ExitCode.ISSUE)

    found = offline_bundle.coverage(staged, session.plan)
    if as_json:
        emit_json(
            {
                'bundle': str(staged.directory),
                'bundles': [path.name for path in staged.bundles],
                'base': staged.base.name if staged.base else None,
                'built': staged.built,
                'sparse': staged.sparse,
                'covered': list(found.covered),
                'uncovered': list(found.uncovered),
                'measured': list(found.measured),
                'outside': found.outside,
            }
        )
        raise typer.Exit(ExitCode.DRIFT if found.uncovered else ExitCode.CONVERGED)

    reconcile.report_bundle(staged, '')
    # Here rather than in `report_bundle`, which the apply gate and the `--offline`
    # rehearsals of `plan` and `check` all share — a per-bundle listing in four
    # places is browse density inside a nudge. Rendered without color, matching
    # the `measured` rows below: a pin is a fact rather than a warning.
    for path, described in zip(staged.bundles, staged.descriptions, strict=True):
        pin = ', pinned — the sparse bundles above it read through it' if path == staged.base else ''
        render_row('staged', path.name, f'{"sparse" if described.sparse else "full"}{pin}')
    for name in found.uncovered:
        render_row('uncovered', name, 'no staged bundle carries a file for it, so an offline run cannot measure or install it', 'yellow')
    for name in found.measured:
        # Not a gap and not covered. The bundle cannot install this one and does
        # not need to — and where the premise has since expired, because the tool
        # was reinstalled or downgraded, `plan --offline` reports it as drift
        # against this very version. That comparison is the report; a second one
        # here would be the same fact measured twice.
        render_row('measured', name, f'left out because this machine already had {staged.measured(name)}')
    bundlable = len(found.covered) + len(found.uncovered) + len(found.measured)
    console.print(f'{len(found.covered)} of {bundlable} bundlable item(s) staged  ·  {found.outside} installed by other means')
    if found.uncovered:
        # Both values real, so the line pastes. This runs on the machine that will
        # install, so its own CPU is the answer — a literal `ARCH` here would exit
        # USAGE on the very flag the hint is teaching.
        hint(
            'build a newer bundle where the network reaches: '
            f'dotfiles bundle create --profile <a copy of {paths.under_home(profiles.default_path())}> --arch {axes.detect_arch()}'
        )
    raise typer.Exit(ExitCode.DRIFT if found.uncovered else ExitCode.CONVERGED)


@bundle_app.command(
    'show',
    epilog=('Examples:\n\ndotfiles bundle show — every file staged, by category\n\ndotfiles bundle show --json — the same, for a script'),
)
def show(as_json: bool = JsonOption, verbose: int = VerboseOption, quiet: bool = QuietOption) -> None:
    """List what a staged bundle contains, by category.

    Sorted by category then name rather than in manifest order, because the manifest
    is written in the order the bundler downloaded things and a reader is looking for
    one tool.
    """
    verbosity(verbose, quiet)
    staged = offline_bundle.describe()
    if not staged.readable:
        error(f'no readable bundle at {paths.under_home(staged.directory)}')
        hint('stage one with: dotfiles bundle stage PATH')
        raise typer.Exit(ExitCode.ISSUE)

    if as_json:
        emit_json(
            {
                'bundle': str(staged.directory),
                'built': staged.built,
                'platform': staged.platform,
                'files': [dc.asdict(row) for row in staged.carried],
            }
        )
        raise typer.Exit(ExitCode.CONVERGED)

    reconcile.report_bundle(staged, '')
    for row in sorted(staged.carried, key=lambda one: (one.category, one.name)):
        render_row(row.category, row.name, f'{row.version}  {row.filename}')
    raise typer.Exit(ExitCode.CONVERGED)


@bundle_app.command(
    'prune',
    epilog=(
        'Examples:\n\n'
        'dotfiles bundle prune — remove local bundles past the limit, after asking\n\n'
        'dotfiles bundle prune --keep 2 --yes — keep two per machine, unasked\n\n'
        "dotfiles bundle prune --machine laptop — only that machine's bundles"
    ),
)
def prune(
    keep: int | None = KeepOption,
    machine: str = typer.Option(None, '--machine', help='Whose bundles to sweep (default: every machine in the cache)'),
    yes: bool = typer.Option(False, '--yes', help='Skip the confirmation'),
    no_input: bool = typer.Option(False, '--no-input', help='Never prompt; fail naming the flag that would have answered'),
    as_json: bool = JsonOption,
    verbose: int = VerboseOption,
    quiet: bool = QuietOption,
) -> None:
    """Remove archives and staged bundles past the retention limit, oldest first.

    Archives and staged directories are swept together and to the same depth: a
    staged bundle whose archive is gone can still be installed from, and an
    archive whose staged directory is gone is one `bundle stage` away, so keeping
    the two in step is what makes the limit mean one thing.

    **The newest full bundle per machine is pinned, whatever the limit.** A sparse
    bundle carries only a difference and falls through to the full one beneath it
    for everything else, so sweeping that base makes every tool the sparse bundle
    deliberately omitted unrecoverable — on the box that cannot fetch another. A
    name sorts as its stamp does and the base is always the oldest, so it was
    always the first thing taken; at the default limit that lands after five
    sparse builds rather than only at `--keep 1`. A newer full build unpins the
    older, which bounds the stack at the limit plus one.

    **The limit counts per machine, not across the cache.** `bundle create` writes
    a bundle built for another box beside this one's, so a sweep that counted them
    together would let five builds for a peer age out the only bundle on a box that
    cannot fetch another.

    **The newest is never removed, whatever the limit.** A machine with nothing
    staged cannot converge offline at all, so a `--keep 0` that emptied the
    staging directory would take the machine's only way to install anything.
    """
    verbosity(verbose, quiet)
    # `is not None`, because 0 is a number somebody types meaning it. Treated as a
    # sentinel for "read the config" it becomes five, which is the one answer the
    # caller did not ask for.
    if keep is not None and keep < 1:
        raise typer.BadParameter(
            f'--keep {keep}: a machine with nothing staged cannot converge offline at all, so the floor is 1',
            param_hint='--keep',
        )
    retained = keep if keep is not None else offline_bundle.DEFAULT_KEEP
    sweep = superseded_locally(retained, machine)
    superseded = sweep.superseded

    if superseded or sweep.pinned:
        for name in superseded:
            render_row('superseded', name, age_of(name), 'yellow')
        for name in sweep.pinned:
            render_row('pinned', name, 'the newest full bundle, which the sparse bundles above it read through')
        # Asked only where something goes. A run whose only candidate was the base
        # has nothing to confirm, and the pinned row above already said why.
        if superseded and not confirmed(
            f'Remove {len(superseded)} local bundle(s)?', f'removed {len(superseded)} locally', yes=yes, no_input=no_input
        ):
            error('nothing was removed locally')
            raise typer.Exit(ExitCode.ISSUE)

    swept = prune_local(superseded)
    for name in swept:
        render_row('removed', name, 'past the retention limit', 'yellow')

    if as_json:
        emit_json(
            {
                'kept': retained,
                'removed': list(swept),
                'pinned': list(sweep.pinned),
            }
        )
        raise typer.Exit(ExitCode.CONVERGED)

    held = f', plus {len(sweep.pinned)} pinned as a full base' if sweep.pinned else ''
    console.print(f'{len(swept)} removed locally, {retained} kept per machine{held}')
    raise typer.Exit(ExitCode.CONVERGED)


def superseded_locally(keep: int, machine: str | None) -> offline_bundle.Sweep:
    """What a local sweep would remove, counted per machine and named, removing nothing.

    Separate from the removal so the confirmation has something to show. A prompt
    that could not name what it is about to delete is one people answer yes to
    without reading.
    """
    # By stem, so one bundle is one row. An archive carries `.tar.gz` and the
    # directory it unpacks into does not, so counting the two as they are names a
    # single bundle twice and offers to remove it twice.
    archives = (
        (offline_bundle.stem(path) for path in paths.archive_dir().glob(offline_bundle.ARCHIVES)) if paths.archive_dir().is_dir() else ()
    )
    staged = (path.name for path in providers.staged_bundles())
    grouped = offline_bundle.by_machine(tuple({*archives, *staged}))
    narrowed = {machine: grouped.get(machine, ())} if machine else grouped
    return offline_bundle.swept(narrowed, keep)


def prune_local(superseded: tuple[str, ...]) -> tuple[str, ...]:
    """Remove what `superseded_locally` named, by stem, and say what went.

    All three shapes are removed for every stem — the archive, its record, and the
    directory it unpacked into — because a stem names one bundle however many of
    them happen to be on disk. Each removal is idempotent, so asking first would
    cost a stat to decide nothing.
    """
    removed = []
    for stem in superseded:
        archive = paths.archive_dir() / f'{stem}.tar.gz'
        staged = paths.staging_dir() / stem
        if archive.exists() or staged.is_dir():
            archive.unlink(missing_ok=True)
            (paths.archive_dir() / f'{stem}.tar.gz{offline_bundle.SIDECAR_SUFFIX}').unlink(missing_ok=True)
            shutil.rmtree(staged, ignore_errors=True)
            removed.append(stem)
    return tuple(removed)
