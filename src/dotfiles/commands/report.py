"""Reading the run records.

Nothing here shells out — `sinks.keep` wrote the records on the way past, so this
reads them off disk and does not change when the resources move underneath it.

`path` exists to be substituted into another command, as in `jq . "$(dotfiles
report path)"`, which is why it prints a bare path to stdout and nothing else.
The records stay on the box that wrote them, and a log shipper reads them there.
It is not the only place a path appears, though,
because a verb that makes you go and ask for one is a verb nobody knows about:
`latest` and `show` render it too, and a failed `apply` prints it unasked.
"""

from __future__ import annotations

import dataclasses as dc
import json
import statistics
from collections import Counter
from collections import defaultdict
from collections.abc import Iterable
from collections.abc import Iterator
from collections.abc import Mapping
from collections.abc import Sequence
from pathlib import Path

import typer
from rich.table import Table

from dotfiles import runs
from dotfiles.output import VERDICT_COLORS
from dotfiles.output import Phrase
from dotfiles.output import console
from dotfiles.output import emit_json
from dotfiles.output import error
from dotfiles.output import warn
from dotfiles.resources import APPLY_FAILED
from dotfiles.resources import OutcomeStatus
from dotfiles.vocabulary import ExitCode

app = typer.Typer(
    no_args_is_help=True,
    help='What past runs did, and what they cost',
    epilog=(
        'Examples:\n\n'
        'dotfiles report latest — what the last run did\n\n'
        'dotfiles report list — recent runs, and which ones went wrong\n\n'
        'dotfiles report stats — what is slow, what fails and why, and what never converges'
    ),
)

JsonOption = typer.Option(False, '--json', help='Emit machine-readable output on stdout')

LimitOption = typer.Option(20, '--limit', '-n', min=0, help='Most recent N only')
"""How many runs `list` shows.

**Zero asks for nothing**, here and on every other `--limit` in this CLI. The
caller that computes a bound, `--limit "$(remaining)"`, is the one that reaches
zero, and it means none of them. `test_a_limit_of_zero_lists_nothing` keeps the
direction.

**The default is 20 rather than absent, which is the one way this option differs
from the shared one** in `commands/__init__.py`. That one passes `None`, so an
omitted flag returns every row. A report over run history is the set that grows
without bound, so it bounds by default and `--limit` widens it.
"""


UNCONVERGED_KIND = 'unconverged'
"""What a machine door calls a write that was attempted and did not take."""

ATTENTION_KIND = 'attention'
"""What a machine door calls an item only a person can repair.

The key rather than `Phrase.NEED_ATTENTION`, which is the sentence a screen says. A
document key is a name and a rendering is a phrase, and one concept gets one
word rather than two spellings.
"""

NAMES_SHOWN = 3
"""How many addresses a table cell carries before the count is left to say the rest.

A cell holding a hundred and eighty addresses wraps the listing into a paragraph,
and the whole list is on the row it sits in — `report list --json` carries both
buckets entire. No remainder trailer: the count leads the clause and the `run`
column beside it is the handle that shows the rest.
"""


def outstanding(record: runs.RunRecord) -> dict[str, list[str]]:
    """The addresses this run found that no further `apply` will clear, by kind.

    Data, not a sentence. A consumer asking which items on a box need a person has
    to be able to read them off the row, and rebuilding them means reimplementing
    this fold, the dedupe below and the `UNREPAIRABLE` split — the fan-out
    `listed` exists to stop.

    **Drift is absent on purpose.** An item `apply` would repair is not a fault,
    so carrying it here would make every machine between two applies read as
    needing attention and train a reader to ignore the column.

    **Both kinds, because they take different repairs.** Re-run the apply, or go
    and set something. `runs.WRITE_FAILED` and `Intention.DECLINED` are the two
    clauses of `runs.UNREPAIRABLE`, read from there rather than assembled again:
    a member added to that set would otherwise grade the run `issue` while this
    named nothing, and a row would read `"verdict": "issue"` beside
    `"outcome": "ok"`.
    """
    failed = {outcome.address for outcome in record.outcomes if outcome.action in runs.WRITE_FAILED}
    declined = {outcome.address for outcome in record.outcomes if outcome.action == runs.Intention.DECLINED}
    return {
        UNCONVERGED_KIND: sorted(failed | unnamed_issues(record, failed)),
        ATTENTION_KIND: sorted(declined),
    }


def unnamed_issues(record: runs.RunRecord, failed: set[str]) -> set[str]:
    """The resources whose Issue no item row already names.

    Two writers land an Issue at a resource. A failed outcome writes one so the
    record and the exit code agree about a run that could not install something,
    and it writes the item row beside it — so the resource row has nothing left to
    add and `packages` and `packages/zk` are one fault. A `Refusal` writes one for
    a resource that could not be examined at all, and there is no item row: the
    raising item's name survives only inside the message, which no cell renders.

    **Both halves of the test, because neither alone separates them.** The kind is
    `str(outcome.status)` on one path and `'refused'` on the other, and
    `OutcomeStatus.REFUSED` spells that too — so kind alone drops a refused
    resource that also failed an install. Address alone drops the refusal whenever
    anything under that resource failed.

    Matched on `address + '/'` rather than through `parse_address`, which recovers
    the resource only while every `vocabulary.RESOURCES` member is one segment. A
    prefix test says what it means with no such coupling.
    """
    named = {(outcome.address, outcome.action) for outcome in record.outcomes if outcome.action in runs.WRITE_FAILED}
    return {
        issue.address
        for issue in record.issues
        if not any(address.startswith(f'{issue.address}/') and action == issue.kind for address, action in named)
    } - failed


def outstanding_line(found: Mapping[str, Sequence[str]]) -> str:
    """One table cell for both kinds, or nothing where the run found neither.

    Joined rather than ranked. The two take different repairs, so a cell showing
    whichever kind sorted first sends a reader away having fixed one of them.
    """
    clauses = (clause(found[UNCONVERGED_KIND], UNCONVERGED_KIND), clause(found[ATTENTION_KIND], Phrase.NEED_ATTENTION))
    return '; '.join(one for one in clauses if one)


def clause(named: Sequence[str], word: str) -> str:
    """`n word: a, b, c` for a table cell, or nothing where the set is empty."""
    if not named:
        return ''
    return f'{len(named)} {word}: {", ".join(named[:NAMES_SHOWN])}'


def readable(found: Iterable[Path]) -> Iterator[tuple[Path, runs.RunRecord]]:
    """Every record in a set that parses, saying on stderr which ones did not.

    The split `runs.Unreadable` exists for. A verb answering about the whole
    directory has an answer left when one file will not open — the runs that are
    fine — so it skips that file and names it. A verb answering about one record
    has nothing left, so it lets the refusal reach the boundary and exits ISSUE:
    the broken file is the question it was asked.

    Stderr rather than a row, because `--json` on this stream is a contract and a
    skipped record is not part of the answer.
    """
    for path in found:
        try:
            yield path, runs.read(path)
        except runs.Unreadable as unreadable:
            warn(str(unreadable))


def listed(path: Path) -> dict[str, object]:
    """One listing row: what the filename says, plus what the record concluded.

    A record that will not parse still gets its row. The alternative drops a run
    out of a listing over a truncated file, which is the answer least useful to
    whoever is looking for the run that went wrong.

    `machine` is the profile's `machine:`, and `host` is the box. Two boxes can
    declare one `machine:`, so a row handed elsewhere names its box by `host`.
    `RunRecord.box` fills `host` for a record written before schema 3, which
    carries no host and falls back to the machine name.
    """
    empty: dict[str, object] = {UNCONVERGED_KIND: [], ATTENTION_KIND: []}
    try:
        record = runs.read(path)
    except runs.Unreadable:
        return {'run': path.stem, 'machine': '', 'host': '', 'verb': '', 'verdict': '', **empty, 'outcome': 'unreadable'}
    found = outstanding(record)
    return {
        'run': path.stem,
        'machine': record.machine,
        'host': record.box,
        'verb': record.verb,
        # The word `report show` leads with, and the same word `status-<box>.json`
        # carries for the walk that wrote both. `show --json` is the record and
        # nothing else, so this row is the only door that word is reachable through
        # — and a fact on screen that no door answers for is one a caller has to
        # scrape a rendering to get.
        'verdict': str(record.verdict),
        # Both buckets entire, and the cell built from them rather than the other
        # way round. `outcome` is a rendering and names three addresses; a caller
        # asking which items on this box need a person reads them from here instead
        # of reimplementing the fold that produced the sentence.
        **found,
        'outcome': outstanding_line(found) or 'ok',
    }


def identified(path: Path) -> str:
    """The id a record carries, or '' for a file that will not parse, named on stderr as `readable` names it."""
    try:
        return str(runs.payload(path).get('id', ''))
    except runs.Unreadable as unreadable:
        warn(str(unreadable))
        return ''


def find(identifier: str | None) -> Path:
    """Resolve a run id to its record, or the newest run when none is given."""
    if identifier is None:
        if found := runs.latest():
            return found
        error('no runs recorded yet')
        raise typer.Exit(ExitCode.ISSUE)

    matches = [path for path in runs.list_runs() if path.stem.startswith(identifier)]
    if not matches:
        # The id every rendering leads with is the record's, and it appears nowhere
        # in the filename the stem match reads — so the one identifier a reader has
        # in front of them was the only one that did not resolve. Second, because
        # this reads every record and the stem match reads none. Matched on the
        # parsed payload, because building every record's outcomes to compare one
        # field is about a third of the cost, and only the match is rendered.
        matches = [path for path in runs.list_runs() if identified(path).startswith(identifier)]
    if not matches:
        raise typer.BadParameter(f'no run matching {identifier!r}')
    if len(matches) > 1:
        raise typer.BadParameter(f'{identifier!r} matches {len(matches)} runs; give more of the id')
    return matches[0]


SLOW_COMMANDS_SHOWN = 10
"""How many of a run's slowest commands `show` names.

A cap rather than a threshold, because the question this answers is "where did
the time go" and the answer is always the top of a sorted list. A threshold would
print nothing at all on the run that was merely slower than usual, which is the
one worth comparing against the run that was not.
"""


def slow_commands(record_path: Path) -> list[tuple[float, str]]:
    """The commands a run spent longest in, from the event log beside its record.

    Read here rather than accumulated into the record, because it already exists:
    `processes.run` writes one `ran` line per command with its duration, and has for
    as long as there has been a debug stream. What was missing was any reader —
    the file answered "which command took the five minutes" perfectly and only
    for somebody who already suspected a command was the answer.

    Silent about a missing or malformed log. The stream is written best-effort on
    a machine whose `$XDG_STATE_HOME` may be read-only, and a run record that
    refused to render because its optional companion was absent would be trading
    the answer for the footnote.
    """
    log = record_path.with_suffix('.jsonl')
    found: list[tuple[float, str]] = []
    try:
        for line in log.read_text().splitlines():
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if entry.get('event') == 'ran' and (argv := entry.get('argv')):
                found.append((float(entry.get('seconds', 0.0)), ' '.join(str(word) for word in argv)))
    except OSError:
        return []
    return sorted(found, reverse=True)[:SLOW_COMMANDS_SHOWN]


def render(path: Path, record: runs.RunRecord) -> None:
    # `[{verdict}]` reads as a Rich style tag, so the word this line exists to say
    # was parsed as markup and dropped — every header printed a trailing blank.
    verdict = str(record.verdict)
    color = VERDICT_COLORS[verdict]
    # `found`, because the word sits beside the verb and a bare one reads as what
    # the verb returned. A `plan` closes `converged` over a box with three unset
    # values and exits 0, and the walk it recorded still found them.
    console.print(f'[bold]{record.id}[/]  {record.box}  {record.verb}  found [{color}]{verdict}[/]')
    console.print(f'{record.started_at} · {record.duration_seconds:.1f}s')
    # What the reader wants the record *for* is usually to send it somewhere, and
    # the rendering that answers every other question about a run was the one place
    # its own location did not appear. Unwrapped and unparsed: this is meant to be
    # copied whole, and a path is not markup however many brackets it contains.
    console.print(str(path), soft_wrap=True, markup=False)

    if record.outcomes:
        table = Table(box=None, pad_edge=False)
        table.add_column('address')
        table.add_column('verdict')
        table.add_column('action')
        table.add_column('seconds', justify='right')
        for outcome in record.outcomes:
            table.add_row(outcome.address, outcome.verdict, outcome.action, f'{outcome.timing.duration_seconds:.2f}')
        console.print(table)

    if slow := slow_commands(path):
        console.print()
        console.print('[bold]slowest commands[/]')
        commands = Table(box=None, pad_edge=False)
        commands.add_column('seconds', justify='right')
        commands.add_column('command')
        for seconds, command in slow:
            commands.add_row(f'{seconds:.2f}', command)
        console.print(commands)

    # The one place the two artifacts meet, so the one place worth naming the
    # other command: the table above is read *out of* the stream, and a reader
    # who wants the rest of it would otherwise have to know that a separate noun
    # exists. `logs show` resolves a run id, which is what this rendering leads with.
    if path.with_suffix('.jsonl').is_file():
        console.print()
        console.print(f'[blue]dotfiles logs show {record.id}[/] for everything this run logged')

    # Only where it went wrong: a provider hands back a detail line for a success
    # too, and 112 of "installed zk" buries the four that say why nothing was.
    for outcome in record.outcomes:
        if outcome.message and outcome.action in runs.WRITE_FAILED:
            console.print(f'[red]{outcome.action}[/] {outcome.address}: {outcome.message}')

    for issue in record.issues:
        console.print(f'[red]{issue.kind}[/] {issue.address}: {issue.message}')


def emit(path: Path, record: runs.RunRecord, as_json: bool) -> None:
    """The record itself for a machine, and a reading of it for a person.

    **`--json` is the record and nothing else**, which is why the slowest
    commands appear only in the rendering. `reconcile.apply_machine` emits its
    `--json` by reading back the file it just wrote, precisely so that a piped
    apply and a later `report show --json` are the same bytes for one run.
    Synthesizing a field into one of them ends that, and the field would be
    derived rather than recorded — a second document assembled from two sources,
    which is the arrangement that property exists to refuse.

    The asymmetry is between a derived view and its source rather than between a
    person and a machine. What `slow_commands` reads is the run's own `.jsonl`,
    which is machine-readable, sits beside this file, and holds one line per
    command with its duration. `dotfiles logs` is the noun that owns it:

        dotfiles logs show --json | jq -r 'select(.event == "ran")
          | "\\(.seconds)\\t\\(.argv | join(" "))"' | sort -rn | head
    """
    if as_json:
        emit_json(dc.asdict(record))
    else:
        render(path, record)


@app.command(
    'latest',
    epilog=(
        'Examples:\n\n'
        'dotfiles report latest — what the last run did, and where its record is\n\n'
        'dotfiles report latest --json — the record itself'
    ),
)
def latest(as_json: bool = JsonOption) -> None:
    """Show the most recent run."""
    found = find(None)
    emit(found, runs.read(found), as_json)


@app.command(
    'list',
    epilog=(
        'Examples:\n\n'
        'dotfiles report list — the newest runs, and which went wrong\n\n'
        'dotfiles report list --verb apply -n 5 — the last five applies\n\n'
        'dotfiles report list --json — each run with what it left outstanding'
    ),
)
def list_runs(
    verb: str = typer.Option(None, '--verb', help='Only runs of this verb'),
    limit: int = LimitOption,
    as_json: bool = JsonOption,
) -> None:
    """List recorded runs, newest first."""
    found = runs.list_runs(verb=verb, limit=limit)
    if as_json:
        # Identifiers alone made this stream answer a narrower question than the
        # table beside it: a caller asking which run went wrong got filenames and
        # had to open each record to find out, which is the fan-out the table
        # stopped doing. `outcome` is the same string the table prints, so the two
        # cannot drift into disagreeing about what a run concluded.
        #
        # Every record gets a row, including one that will not parse — which is why
        # this reads each path itself rather than through `readable`, whose whole
        # job is to drop those. A listing is the answer to "what is here", and
        # `runs/` is where a truncated file is least surprising and
        # least acceptable to silently omit. The unreadable row carries the run and
        # says so, and the fields it cannot know are empty rather than guessed.
        emit_json([listed(path) for path in found])
        return
    if not found:
        return
    # Names alone made this a directory listing with a filter: finding which run
    # failed meant opening each record in turn, and "which one went wrong" is the
    # question the list is reached for.
    table = Table(box=None, pad_edge=False)
    table.add_column('run')
    table.add_column('outcome')
    for path, record in readable(found):
        wrong = outstanding_line(outstanding(record))
        color = 'red' if wrong else 'green'
        table.add_row(path.stem, f'[{color}]{wrong or "ok"}[/]')
    console.print(table)


@app.command(
    'show',
    epilog=(
        'Examples:\n\n'
        'dotfiles report show RUN — one run, by the id report list printed\n\n'
        'dotfiles report show RUN --json — the record itself'
    ),
)
def show(identifier: str = typer.Argument(..., help='Run id, or a unique prefix'), as_json: bool = JsonOption) -> None:
    """Show one run in full."""
    found = find(identifier)
    emit(found, runs.read(found), as_json)


@app.command(
    'path',
    epilog=(
        'Examples:\n\ndotfiles report path — the newest record, to hand to another command\n\ndotfiles report path RUN — one run by id'
    ),
)
def path(identifier: str = typer.Argument(None, help='Run id (default: the newest)')) -> None:
    """Print a run record's path, for piping into another command."""
    print(find(identifier))


@app.command(
    'stats',
    epilog=(
        'Examples:\n\n'
        'dotfiles report stats — time per address, failures by cause, and what never converges\n\n'
        'dotfiles report stats --json — the same, for a script'
    ),
)
def stats(as_json: bool = JsonOption) -> None:
    """Aggregate time per address and failures by cause across every recorded run.

    The questions this answers are what is slow, whether it is getting slower and
    what keeps failing, which no single run can say — which is why `stats` is its
    own verb rather than a flag on `show`.

    Failures by cause counts items rather than runs, so one declined sudo that
    stops five packages is five items. It leaves out an item refused before its
    own write, such as a package whose manager could not be set up. `report
    list` counts those as unconverged.
    """
    # One pass, and no record outlives it. The history is never pruned, so the
    # durations and failures are totaled here while `never_converged` keeps what it
    # needs of each apply, and the records themselves are dropped as they are read.
    durations: defaultdict[str, list[float]] = defaultdict(list)
    failed: defaultdict[str, Counter[str]] = defaultdict(Counter)

    def timed() -> Iterator[runs.RunRecord]:
        for _, record in readable(runs.list_runs()):
            for outcome in record.outcomes:
                durations[outcome.address].append(outcome.timing.duration_seconds)
                if outcome.action in APPLY_FAILED:
                    failed[outcome.kind or CAUSE_NOT_RECORDED][outcome.address] += 1
            yield record

    unconverged = never_converged(timed())

    if not durations:
        error('no runs recorded yet')
        raise typer.Exit(ExitCode.ISSUE)

    summary = {
        address: {
            'runs': len(seconds),
            'total': round(sum(seconds), 2),
            'median': round(statistics.median(seconds), 2),
            'slowest': round(max(seconds), 2),
        }
        for address, seconds in sorted(durations.items(), key=lambda item: -sum(item[1]))
    }

    causes = failures_by_cause(failed)

    if as_json:
        emit_json(
            {
                'durations': summary,
                'failures_by_cause': [dc.asdict(entry) for entry in causes],
                'unconverged': [dc.asdict(entry) for entry in unconverged],
            }
        )
        return

    table = Table(box=None, pad_edge=False)
    table.add_column('address')
    for heading in ('runs', 'total', 'median', 'slowest'):
        table.add_column(heading, justify='right')
    for address, row in summary.items():
        table.add_row(address, *(str(row[key]) for key in ('runs', 'total', 'median', 'slowest')))
    console.print(table)

    if causes:
        console.print()
        console.print('[bold yellow]failures by cause[/]')
        failures = Table(box=None, pad_edge=False)
        failures.add_column('cause')
        failures.add_column('items', justify='right')
        failures.add_column('addresses')
        for cause in causes:
            failures.add_row(cause.cause, str(cause.items), addresses_line(cause.addresses))
        console.print(failures)

    if unconverged:
        console.print()
        console.print('[bold yellow]never converged[/]  installed again on every recent apply')
        churn = Table(box=None, pad_edge=False)
        churn.add_column('address')
        churn.add_column('applies', justify='right')
        for entry in unconverged:
            churn.add_row(entry.address, str(entry.applies))
        console.print(churn)


CAUSE_NOT_RECORDED = 'not recorded'
"""The cause of a failed row with no `kind`: a write no provider decided, such as a
symlink, or a record written by an engine that stored none."""


@dc.dataclass(frozen=True, slots=True)
class FailedAddress:
    """One address, and how many times it failed for the cause it sits under."""

    address: str
    items: int


@dc.dataclass(frozen=True, slots=True)
class FailureCause:
    """One `providers.Kind`, and every address whose write ended on it."""

    cause: str
    items: int
    addresses: tuple[FailedAddress, ...]


def failures_by_cause(failed: Mapping[str, Counter[str]]) -> list[FailureCause]:
    """Each cause with its addresses, both the most frequent first and then by name."""
    causes = [
        FailureCause(
            cause=cause,
            items=addresses.total(),
            addresses=tuple(
                FailedAddress(address, items) for address, items in sorted(addresses.items(), key=lambda one: (-one[1], one[0]))
            ),
        )
        for cause, addresses in failed.items()
    ]
    return sorted(causes, key=lambda entry: (-entry.items, entry.cause))


def addresses_line(addresses: Sequence[FailedAddress]) -> str:
    """`a 5, b 2, c 1, +4` for a table cell, where `+4` is how many addresses are left out.

    The remainder is printed because `items` counts failures rather than addresses,
    so nothing else on the row says that the cell is cut.
    """
    shown = [f'{one.address} {one.items}' for one in addresses[:NAMES_SHOWN]]
    left_out = len(addresses) - len(shown)
    return ', '.join([*shown, f'+{left_out}'] if left_out else shown)


CHURN_THRESHOLD = 3
"""Consecutive applies acting on one item before it is called unconverged.

Three rather than two because an item legitimately installs on two runs in a row
— a release lands between them, or the first apply was the machine's first. What
three consecutive says is that installing it does not make it installed, which is
never a fact about the world.
"""


@dc.dataclass(frozen=True, slots=True)
class Unconverged:
    """One item an apply keeps acting on, and how many runs deep it goes."""

    address: str
    applies: int


def never_converged(records: Iterable[runs.RunRecord]) -> list[Unconverged]:
    """Items an apply acts on every time, which no amount of applying settles.

    The failure mode this exists to name: `brew install pkg-config` succeeds,
    `brew list` reports `pkgconf` because the formula was renamed, and the
    evidence check looks for the declared name and finds nothing. The install
    reports success, the run reports converged, and the item is reinstalled
    forever. Nothing sees the repetition until something reads runs side by side.

    A registry package does not reach here at all. `transact` re-observes what it
    installed and records `absent` rather than `done`, so the streak this counts
    never starts and the first run says it outright instead of the third. What
    reaches here is everything that cannot be re-measured that cheaply, which is
    what three consecutive applies is the fallback for.

    Counted from the newest apply backwards, stopping at the first run that left
    the item alone. A total count would rank a tool that drifted
    monthly for a year above one that has not converged since Tuesday, and only
    the second is broken.

    A converged item is *absent* from a record rather than present with no
    action — only changes get outcomes — so absence is what ends a streak. Making
    absence transparent instead kept counting through the runs that proved the
    item fine, which reported two long-fixed faults as current: the App Store
    rename and the awscli branch both showed six-deep streaks made entirely of
    history.

    Each apply is kept only as its start and the addresses it acted on, and the
    record is dropped as it is read. `report stats` streams the whole unpruned
    history through here, so holding the records would grow with every run ever
    written.
    """
    history: list[tuple[str, frozenset[str]]] = []
    for record in records:
        if record.verb != 'apply':
            continue
        # `DONE` alone, not `resources.ACTED`: `SKIPPED` means another change in
        # the same batch had already repaired it, so nothing was written and no
        # churn happened. Through the enum, because two modules spelling one
        # literal drift apart with nothing failing.
        acted = frozenset(outcome.address for outcome in record.outcomes if outcome.action == str(OutcomeStatus.DONE))
        history.append((record.started_at, acted))

    streaks: dict[str, int] = {}
    alive: frozenset[str] | None = None
    for _, acted in sorted(history, key=lambda applied: applied[0], reverse=True):
        # The newest apply seeds the set: an item it left alone converged
        # there, whatever it did before, and this names what is wrong *now*.
        alive = acted if alive is None else alive & acted
        if not alive:
            break
        for address in alive:
            streaks[address] = streaks.get(address, 0) + 1
    found = [Unconverged(address, count) for address, count in streaks.items() if count >= CHURN_THRESHOLD]
    return sorted(found, key=lambda entry: (-entry.applies, entry.address))
