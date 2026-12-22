"""The console pair every command renders through.

Two consoles, not one, and the split is the machine contract rather than taste:
stdout carries data a caller parses — `--json`, a printed path, an id — and
nothing else; stderr carries logs, progress, warnings and errors. One stray
diagnostic on stdout turns a `--json` parse into a syntax error rather than the
warning it actually was.

Importing this module is deliberately free of side effects beyond constructing
the two consoles, because `main.py` imports it before deciding whether the run
is a `--json` one.
"""

from __future__ import annotations

import json
import re
from enum import StrEnum
from itertools import chain
from typing import TYPE_CHECKING
from typing import Any

from rich.cells import cell_len
from rich.console import Console
from rich.control import Control
from rich.segment import ControlType
from rich.text import Text

from dotfiles import vocabulary
from dotfiles.refusal import Refusal
from dotfiles.vocabulary import ExitCode

if TYPE_CHECKING:
    from dotfiles.resources import Change
    from dotfiles.resources import Examined
    from dotfiles.results import ResourceResult

console = Console(highlight=False)
err_console = Console(stderr=True, highlight=False)

VERDICT_COLORS = {'converged': 'green', 'drift': 'yellow', 'issue': 'red'}

CHANGE_COLORS = {'matched': 'green', 'missing': 'yellow', 'stale': 'yellow', 'undeclared': 'blue', 'unknown': 'magenta'}

MATCHED = 'matched'
"""The label an `Examined` row carries.

A literal rather than `str(Verdict.MATCHED)`, so this module keeps its runtime
distance from `resources`: nothing about presentation should be a reason to import
the logic. `tests/cli/test_output.py` asserts the two agree."""


class Phrase(StrEnum):
    """Every wording `plan`, `check`, `apply` and `network check` render, and the set of them.

    **Not "the wordings that follow a count", which five members are not.**
    `NOTHING_WRONG`, `NOTHING_TO_CHANGE` and `NOTHING_FOR_APPLY_TO_CHANGE` replace
    the counted clause rather than following one, `NOT_MEASURABLE` names a
    section, and `SEE_PROFILE_CHECK` follows a count and says where to read the
    warnings rather than what is true of them. The boundary is the report a
    wording appears in, so the test for whether a new phrase belongs is whether
    one of those four verbs prints it.

    One owner per phrase, so rewording one is this table rather than a sweep of
    the sites that print it. A phrase typed where it renders is the same thing a
    typed count is: true when it is written, and out of step with its siblings the
    moment one of them is reworded, with nothing that runs to say so.

    **An enum rather than a wall of constants, because the membership is then the
    set.** `list(Phrase)` is what `tests/cli/test_conformance.py` walks, so a
    member added here is inside every guard without a second declaration. A
    tuple gathering those constants for the guard to walk is a second copy of the
    set, and a phrase left out of it narrows the guard in silence.

    **Most of these wordings are killed by no test, and that is the intended
    state.** `task test:mutation:diff` classifies a member's value as `logic`, so
    each one is planted and most survive. Asserting on rendered output is exactly
    what a test must not do, and the survivor list is what a table of unassertable
    prose looks like from inside the harness.
    The exceptions are deliberate and there are two, both pinning a spelling that
    nothing else can catch: `tests/cli/test_reconcile.py` writes out
    `need attention` and `tests/cli/test_apply.py` writes out `needs attention`.
    A third assertion added to raise the score is the fault this note exists to
    stop.

    **What refuses a wording typed at a call site is the annotation, not a test.**
    `counted_phrase`, `tally` and `reconcile._clause` each take a `Phrase`, so a
    literal is an argument-type error under `uv run mypy .` — a whole-repo
    pre-commit hook and a CI step. That reaches further than a walk of the call
    sites could: it refuses a wording arriving through a variable or a return
    value, which no check over a string constant can see.

    Here rather than beside the counted quantities on `ResourceResult`, which
    would sit the prose next to the fields it describes and cost this module its
    runtime distance from `results` — the distance `MATCHED` is a literal to keep.

    **A member carries a second wording only where the subject's number changes
    the verb**, and `heading` is that form. It defaults to the counted one, so no
    member declares an agreement it does not have. Which spelling renders is the
    renderer's to decide rather than the caller's: a count renders the member and
    a section name renders `heading`, and there is no second member to reach for.
    """

    heading: str

    def __new__(cls, wording: str, heading: str = '') -> Phrase:
        member = str.__new__(cls, wording)
        member._value_ = wording
        member.heading = heading or wording
        return member

    DIFFER = 'differ'
    """What `check` calls the items `plan` would act on, counted in its tally."""

    UNMEASURED = 'unmeasured'
    """The tally label for items nothing could weigh either way."""

    NEED_ATTENTION = ('need attention', 'needs attention')
    """How drift that `apply` declines to act on is worded, everywhere it is counted.

    `attention` rather than a repairer is what the bucket can honestly claim:
    `Change.declined` is the complement of "apply will act", so it carries
    `Repair.NONE` items with no by-hand route to point at."""

    NEED_A_PASSWORD = 'need a password'
    """Items whose repair acquires root, warned about before the write asks."""

    NEED_A_BUNDLE = 'need a bundle no staged one carries'
    """Blocked items missing or behind, named before an `apply` asks a builder for them."""

    NEEDING_ROOT = 'needing root'
    """The same items, worded to hang off a drift sentence rather than a tally.

    Distinct from `NEED_A_PASSWORD` because the grammar is: the tally states a
    fact about a count and this qualifies the count in the sentence beside it.
    One `plan` row carries both — `2 item(s) differ from what this machine
    declares, 1 needing root  ·  1 need a password`."""

    UNPROBED = 'unprobed'
    """The `network check` tally label for a source the run never reached."""

    TO_CHANGE = 'to change'
    """What `plan` says about the items it would act on."""

    TO_CONVERGE = 'to converge'
    """What an `apply` says about a group of work before it runs it."""

    CHANGED = 'changed'
    """What an `apply` says about the items it repaired."""

    DID_NOT_CONVERGE = 'did not converge'
    """What an `apply` says about the items whose repair failed."""

    DIFFER_FROM_DECLARED = 'differ from what this machine declares'
    """Drift, worded in full where the line has room to name the declaration.

    Distinct from `DIFFER`, which is the same set inside a tally that has room for
    one word. Two spellings of one set, and folding them would put a sentence in a
    column sized for a label."""

    COULD_NOT_BE_MEASURED = 'could not be measured'
    """A resource that produced no evidence at all, or an item nothing could weigh.

    Distinct from `NOT_MEASURABLE`, which names a *section* rather than counting
    items into a clause, and from `UNMEASURED`, which is the tally's one word for
    the same set."""

    NOT_MEASURABLE = 'not measurable'
    """The section an `apply` prints over what it walked past with no evidence."""

    NOT_REPAIRED_BY_APPLY = 'differ, and apply is not what repairs them'
    """Why the deferred section exists, said once under its own heading.

    Distinct from `DIFFER_FROM_DECLARED` despite the shared first word: that one
    is drift a `plan` would act on, and this one is drift it deliberately will
    not."""

    NO_EVIDENCE_EITHER_WAY = 'have no evidence either way, so nothing was decided'
    """Why the unmeasurable section exists, said once under its own heading."""

    IN_THE_DECLARATION = 'in the declaration'
    """Where a validation problem is, counted the same way by both doors onto it."""

    SEE_PROFILE_CHECK = '— see profile check'
    """Where a warning the sound-declaration row does not print can be read."""

    NOTHING_WRONG = 'nothing wrong'
    """`check`'s own answer when it found none, kept beside a drift clause."""

    NOTHING_TO_CHANGE = 'nothing to change'
    """What `plan` and `apply` answer when there is nothing else to say."""

    MATCHED = 'matched'
    """What an `apply` narrowed to named entries says about the ones it measured.

    The same word as the module-level `MATCHED` above, and for the same subject —
    both label an `Examined` row. They are separate because the two render in
    different places under different rules: that one is a row's own label, and
    this one follows a count inside a sentence. `tests/cli/test_output.py` asserts
    the pair agrees, as it already does for `Verdict.MATCHED`.

    It exists because `nothing to change` alone is a verdict with its operand
    missing — the same line whether the entry was measured and found current or
    the provider never ran."""

    NOTHING_FOR_APPLY_TO_CHANGE = 'nothing for apply to change'
    """`plan`'s answer where something else on the line is not apply's to act on."""

    IS_CONVERGED = 'is converged'
    """A machine already at its declared state, so the run found nothing to move.

    The state adjective rather than the verb: a machine nothing changed did not
    converge during this run, it already was."""

    CONVERGED = 'converged'
    """A machine an `apply` moved to its declared state, the verb in its past tense."""

    NOT_FULLY_CONVERGED = 'is not fully converged'
    """A machine with drift left over that this run could not act on or could not measure."""

    HAS_DRIFTED = 'has drifted'
    """A machine whose state differs from its declaration in ways `apply` repairs."""

    CANNOT_CONVERGE = 'cannot converge'
    """A machine whose declaration will not validate, so no apply was attempted."""

    CAN_INSTALL = 'can install from this network'
    """`network check`'s answer when every source it probed answered."""

    CANNOT_INSTALL = 'cannot install from this network'
    """`network check`'s answer when a source it installs from is blocked."""


VERDICT_MARKS = {'converged': '✓', 'drift': '~', 'issue': '✗'}
"""What stands in front of a section's name, since the name itself is the heading.

A mark and not color alone: `NO_COLOR` is a preference this fleet honors, and a
verdict carried only in an escape code answers nothing on a machine that asked for
none."""

PROGRESS_MARK = '⋯'
"""What stands in front of a line stated in the present tense.

Deliberately not one of `VERDICT_MARKS` — a section printed before its work has
happened would otherwise put a tick in front of an install that has not run."""

NOTICE_MARK = '!'
"""What stands in front of a set the run walked past rather than judged.

Neither what `apply` declined to act on nor what it could not measure is a verdict
about the machine, so neither takes a verdict mark."""

EVIDENCE_INDENT = '    '
VERDICT_COLUMN = 11
SUBJECT_COLUMN = 28
"""The two columns every evidence row shares — a change's, a finding's, and the
advice line that hangs under both.

`SUBJECT_COLUMN` is a floor rather than the width: a section sets its own from the
longest item in it, so one long address cannot shove that row's detail past its
neighbors'."""

SUBJECT_CEILING = 44
"""Where a section stops widening for one long item.

Past this the column costs every other row more than the long one gains, so the
over-long item takes the hit alone."""

ADDRESS_COLUMN = max(len(resource) for resource in vocabulary.RESOURCES)
"""How wide the name column is on a section heading, in every report that has one.

Derived rather than typed, because the number *is* the widest resource name and a
literal is a second copy nothing would notice going stale. A longer name —
`packages/ghrelease`, a stage called `system_upgrade` — pushes its own detail right
rather than being cut."""


def quoted(value: str) -> str:
    """A measured value, delimited for reading, with its backslashes left alone.

    Not plain `repr`: it doubles every backslash, and a git credential helper is a
    shell command line where `/mnt/c/Program\\ Files/...` then reads as a config
    that escaped the space twice. `repr` is still right for a control character,
    which would otherwise break the row across two lines.
    """
    return repr(value) if any(character in value for character in '\n\r\t') else f"'{value}'"


def showing_evidence() -> bool:
    """Whether the per-item rows below a verdict are worth printing.

    Read off the console threshold rather than held as a second switch, so `-q`
    and `DOTFILES_LOG_LEVEL` cannot disagree. The rows go through Rich rather than logging,
    so nothing else connects them to `-q`. The verdict is never suppressed.
    """
    # 310ms → 200ms on `packages --help`, 2026-10-10
    import logging as stdlib

    from dotfiles import logging

    level, _ = logging.resolved_console()
    return stdlib.getLevelNamesMapping().get(level, stdlib.INFO) <= stdlib.INFO


def emit_json(data: Any) -> None:
    """Write machine-readable output to stdout, bypassing Rich entirely.

    `print`, not `console.print`: Rich wraps at the terminal width and reads square
    brackets as markup, either of which corrupts the document being parsed.
    """
    print(json.dumps(data, indent=2, default=str))


def emit_text(text: str) -> None:
    """Write a file's contents to stdout, byte for byte.

    `print`, not `console.print`, for the reason `emit_json` gives.
    """
    print(text, end='')


def tallies(result: ResourceResult) -> str:
    """The counts behind a verdict, worded for the verb asking.

    **Each verb shows only the count that is not its own answer**, because its own
    is already in the detail sentence beside this. So a converged `plan` row can
    carry a non-zero attention count without contradicting itself: the verdict
    answers for apply, and the tally is what `check` would report.
    """
    if str(result.lens) == 'check':
        return tally((result.pending, Phrase.DIFFER), (result.unmeasured, Phrase.UNMEASURED))
    return tally(
        (result.attention, Phrase.NEED_ATTENTION),
        (result.unmeasured, Phrase.UNMEASURED),
        (result.privileged, Phrase.NEED_A_PASSWORD),
    )


def tally(*counts: tuple[int, Phrase]) -> str:
    """The non-zero counts a section carries, in the punctuation every section uses.

    Separate from `tallies` so a heading that is not a `ResourceResult` — an
    `apply` group, `network check` — gets the same trailer from one owner. Zeroes
    are dropped rather than printed down every line of a healthy machine.

    A label rather than a clause, so no noun: this trailer rides on a heading that
    has already named its subject, and `counted_phrase` is the shape for a line that has
    not.
    """
    shown = [f'{count} {label}' for count, label in counts if count]
    return f'  ·  {", ".join(shown)}' if shown else ''


def counted_phrase(count: int, phrase: Phrase, noun: str = 'item') -> str:
    """How many of a thing, and what is true of them.

    The one shape every counted report line in `reconcile` is built from — a
    resource's own detail, both read verbs' closing clauses, an `apply`'s closing
    line, and the headings over what it walked past. The noun, the plural marker
    and the spacing are decided here, so no site decides them again.

    Never joined to the subjects here: only `reconcile._clause` knows the naming
    limit, and a line that names its subjects is a longer sentence rather than a
    different one.
    """
    return f'{count} {noun}(s) {phrase}'


def section_line(mark: str, name: str, detail: str, color: str = '', trailer: str = '') -> str:
    """One section's opening line as markup: a mark, the name of the thing, what it found.

    Returned rather than printed, because the reports sharing this geometry do not
    share a stream — a read verb's heading is stdout, an `apply`'s is stderr, and
    `profile show`'s is data. Color is optional: a listing has no verdict, and an
    empty style tag renders as one.
    """
    marked = f'[{color}]{mark}[/]' if color else mark
    # A summary may hold a newline where the resource measures more than one kind
    # of thing. Continuations align under the first, so they read as the same
    # sentence rather than as items, and the trailer rides on the last of them.
    first, *rest = detail.split('\n')
    continued = ''.join(f'\n  {"":<{ADDRESS_COLUMN}} {line}' for line in rest)
    return f'{marked} [bold]{name:<{ADDRESS_COLUMN}}[/] {first}{continued}{trailer}'


def render_section(address: str, detail: str, seconds: float = 0.0, mark: str = '✓', color: str = 'green') -> None:
    """One part of an `apply`: what it holds, or what is about to happen to it.

    No verdict on the measure pass. An apply is about to act on what it found, so
    a row saying "drift" directly above its own repair expires as it is read.

    On stderr, since an `apply`'s stdout carries the run record and nothing else.
    """
    if not showing_evidence():
        return
    err_console.print(section_line(mark, address, detail, color, elapsed(seconds)))


def render_result(result: ResourceResult, stream: Console) -> None:
    """One resource's section: its name, what it found, and the rows behind that.

    **The heading goes to `stream`; the rows are always evidence on stderr.** A
    read verb passes stdout, because its heading is the answer being asked for. An
    `apply` passes stderr, because its stdout is the run record.

    **`stream` has no default**, since neither answer is safe for the other caller:
    stdout on a write verb corrupts the document, stderr on a read verb sends the
    answer where a redirect will not find it.

    Keyed on the verdict's string value rather than the enum, so this module does
    not import `results` at runtime.
    """
    color = VERDICT_COLORS[str(result.verdict)]
    mark = VERDICT_MARKS[str(result.verdict)]
    stream.print(section_line(mark, result.address, result.detail, color, f'{tallies(result)}{elapsed(result.seconds)}'))

    deferred, listed = section_listing(result)
    width = subject_width([change.item for change in result.findings] + [change.item for change in deferred] + [row.item for row in listed])
    for section, message in result.invalid:
        render_finding(section, message)
    for change in [*result.findings, *deferred]:
        render_change(change, width)
    for row in listed:
        render_examined(row, width)
    # After the section rather than before it, so the closing line sits below a gap
    # too and nothing has to remember whether it is first.
    stream.print()


RULE_COLOR = 'blue'
"""Explicit, because Rich draws a rule faint by default and faint is unreadable on
half the terminal themes this fleet uses."""


def render_rule(title: str, stream: Console) -> None:
    stream.rule(f'[bold]{title}[/]', style=RULE_COLOR, align='left')


def render_summary_row(verdict: str, name: str, detail: str, stream: Console) -> None:
    """A summary row is its own section heading again, so it goes through the same
    builder — a recap worded afresh makes the reader compare phrasings."""
    stream.print(section_line(VERDICT_MARKS[verdict], name, detail, VERDICT_COLORS[verdict]))


def render_verdict(word: str, subject: str, standing: str, sentence: str, stream: Console) -> None:
    """The run's answer, as a sentence about the machine: `✓ archlinux is converged — nothing to change`.

    `word` picks the mark and color and is never printed: alone in front of the
    sentence it reads as a verb (`converged nothing to change`). The machine is
    the subject, and `standing` is a predicate whose tense says whether this run
    moved it.

    Takes the predicate and the sentence rather than the results behind them: only
    the fold knows what each verb keeps, and `apply` has no lens at all.

    Ungated whatever `-q` says, because a run reporting by exit code alone is a
    worse command rather than a quieter one.
    """
    color = VERDICT_COLORS[word]
    stream.print(f'[{color}]{VERDICT_MARKS[word]} {subject} {standing}[/] — {sentence}')


def section_listing(result: ResourceResult) -> tuple[tuple[Change, ...], tuple[Examined, ...]]:
    """What this section lists beyond its own findings, after the size threshold.

    The threshold is per group, not per resource: `system` measures a hundred
    declared packages and nine `system.yml` rows, and one threshold over both could
    only answer by suppressing both.
    """
    if not showing_evidence():
        return (), ()

    grouped: dict[str, list[Examined]] = {}
    for row in result.examined:
        grouped.setdefault(row.group, []).append(row)

    kept = list(chain.from_iterable(rows for rows in grouped.values() if fits(len(rows))))
    # The other verb's findings are changes, so they carry no group and are weighed
    # as one — which is right, since a resource never splits *what differs* into
    # kinds the way it splits what it merely holds.
    return (result.others if fits(len(result.others)) else ()), tuple(kept)


def fits(count: int) -> bool:
    return listing_everything() or count <= LISTED_MAX


def subject_width(items: list[str]) -> int:
    """How wide this section's subject column is, from the longest thing in it."""
    return min(max([SUBJECT_COLUMN, *(len(item) for item in items)]), SUBJECT_CEILING)


LISTED_MAX = 24
"""How many items a group may have before its default row is a count.

A reading threshold, not a performance one: where a section stops being one block
and starts being a page. `-v` expands anything above it.
"""


def listing_everything() -> bool:
    """Whether `-v` (or `DOTFILES_LOG_LEVEL=debug`) asked for every item on screen.

    The same threshold `showing_evidence` reads, from the other end.
    """
    # 310ms → 200ms on `packages --help`, 2026-10-10
    import logging as stdlib

    from dotfiles import logging

    level, _ = logging.resolved_console()
    return stdlib.getLevelNamesMapping().get(level, stdlib.INFO) <= stdlib.DEBUG


SLOW_RESOURCE_SECONDS = 2.0
"""Above this, a resource's own measurement is colored rather than merely stated.

A reading threshold, not a performance one: long enough to have been waited on is
what makes a row the one somebody came back to the screen to find.
"""


def elapsed(seconds: float) -> str:
    """What one measurement cost, in the units a person compares.

    Minutes past sixty, nothing at all under a tenth of a second, and a slow one
    colored against a plain one rather than against faint — faint is unreadable
    on half the terminal themes this fleet uses.
    """
    if seconds < 0.1:
        return ''
    rendered = f'{seconds:.1f}s' if seconds < 60 else f'{int(seconds // 60)}m{seconds % 60:04.1f}s'
    return f'  [yellow]{rendered}[/]' if seconds >= SLOW_RESOURCE_SECONDS else f'  {rendered}'


def announce(address: str, detail: str) -> None:
    """Say what is being measured, before it is.

    Two gates. `showing_evidence` is `-q`, which quietens the evidence and never
    the answer. The terminal test is not about volume: this is
    read *during* the wait, and a scheduled or `--json` run has nobody sitting
    through one.
    """
    if not showing_evidence() or not err_console.is_terminal:
        return
    # Cropped rather than wrapped, which is also what makes `retract` correct: it
    # moves the cursor up exactly one row, and a line that wrapped would leave the
    # half above it on screen.
    err_console.print(section_line(PROGRESS_MARK, address, detail, 'blue'), no_wrap=True, overflow='ellipsis')


def retract() -> None:
    """Take back the progress line, now that the answer is ready to replace it.

    Gated as `announce` is, because a run where nothing was written must not eat
    the line above it.

    **Gated again on `-v`, and that is the trap.** This erases *the line above*
    rather than the announcement by identity, so it is only correct while nothing
    printed in between. At DEBUG that is false: `engine._measure` and every
    `processes.run` log to this console.
    """
    if not showing_evidence() or listing_everything() or not err_console.is_terminal:
        return
    err_console.control(Control((ControlType.CURSOR_UP, 1), (ControlType.CARRIAGE_RETURN,), (ControlType.ERASE_IN_LINE, 2)))


def render_change(change: Change, width: int = SUBJECT_COLUMN) -> None:
    """One item's verdict, on stderr — and, where there is one, the next step.

    `advice` takes its own line under `detail` rather than being appended, so a
    reader scanning for the instruction finds it in one column. `source` rides
    inside `observed`'s parenthesis, being meaningless without it and set on a
    handful of rows.
    """
    if not showing_evidence():
        return
    attribution = f' from {change.source}' if change.source else ''
    observed = f' (is {quoted(change.observed)}{attribution})' if change.observed else ''
    render_row(str(change.verdict), change.item, f'{change.detail}{observed}', CHANGE_COLORS[str(change.verdict)], width)
    # One row per line, because advice is now assembled from what a diagnosis
    # measured — the owning package, then the command that removes it — and a
    # reader scanning for the command wants it on a line of its own rather than
    # inside a sentence.
    for line in change.advice.splitlines():
        render_advice(line, width)


def render_examined(row: Examined, width: int = SUBJECT_COLUMN) -> None:
    """One item a resource looked at and was happy with, in the changes' columns.

    Sharing their columns is what makes a section one list of every item, with the
    interesting ones colored rather than segregated.
    """
    render_row(MATCHED, row.item, row.detail, CHANGE_COLORS[MATCHED], width)


def render_row(label: str, subject: str, detail: str, color: str = '', width: int = SUBJECT_COLUMN) -> None:
    """One evidence row: a label, the thing it is about, and what there is to say.

    The column contract in one place, since a section reads as one list only while
    every row agrees on the widths. Public because the bundle verbs render rows for
    things that are not `Change`es, and synthesizing one to reach a renderer would
    put a unit of work into the record vocabulary for a file listing.
    """
    if not showing_evidence():
        return
    marked = f'[{color}]{label:<{VERDICT_COLUMN}}[/]' if color else f'{label:<{VERDICT_COLUMN}}'
    # Padded only where a third field follows it. A row with nothing to say would
    # otherwise end in a column of blanks, and the trailing space is what a copied
    # filename carries into the next command.
    if not detail:
        err_console.print(f'{EVIDENCE_INDENT}{marked} {subject}')
        return
    hang(Text.from_markup(f'{EVIDENCE_INDENT}{marked} {subject:<{width}} '), Text.from_markup(detail))


def render_advice(line: str, width: int = SUBJECT_COLUMN) -> None:
    """The next step, hung under the row it belongs to rather than beside it.

    One continuation shared by both renderers that produce these, so a run's
    findings and its failures put the same kind of instruction in one column.
    """
    if not showing_evidence():
        return
    hang(Text.from_markup(f'{EVIDENCE_INDENT}{"":<{VERDICT_COLUMN}} {"":<{width}} [blue]→[/] '), Text.from_markup(line))


DETAIL_FLOOR = 20
"""The fewest columns a detail wraps into, where a long subject leaves less."""

WIDE_WORD_COLUMN = len(EVIDENCE_INDENT) + VERDICT_COLUMN + 1
"""Where a word too wide for the detail column hangs: under the subject, still inside the row."""


def hang(lead: Text, detail: Text, target: Console | None = None) -> None:
    """Print `lead`, then `detail` wrapped to the terminal inside the column it starts in.

    A long path left to the terminal wraps back to column 0 and lands under the
    verdict and subject columns, so a list of rows stops reading as columns. Each
    continuation is padded to where the detail began instead.

    Words are kept whole. A word wider than the detail column, nearly always a
    path, takes a line of its own at `WIDE_WORD_COLUMN`, where the terminal has
    room for it. A path cut mid-name is a different path once copied out of the
    terminal. Only a word too wide even there is cut.

    `target` is stderr for evidence rows, and stdout for a listing that is the
    command's answer, such as `profile requirements` or `config show`. It is
    read at the call, so a console swapped in for `err_console` is the one used.
    """
    target = target or err_console
    column = lead.cell_len
    room = max(target.width - column, DETAIL_FLOOR)
    lines: list[tuple[int, Text]] = []
    for piece, wide in pieces(detail, room):
        if wide:
            indent = min(column, WIDE_WORD_COLUMN)
            lines.extend((indent, line) for line in piece.wrap(target, max(target.width - indent, DETAIL_FLOOR)))
        else:
            lines.extend((column, line) for line in piece.wrap(target, room))
    beside = bool(lines) and lines[0][0] == column
    if not beside:
        head = lead.copy()
        head.rstrip()
        target.print(head, soft_wrap=True, highlight=False)
    for index, (indent, line) in enumerate(lines):
        line.rstrip()
        target.print(Text.assemble(lead if beside and index == 0 else ' ' * indent, line), soft_wrap=True, highlight=False)


def pieces(detail: Text, room: int) -> list[tuple[Text, bool]]:
    """`detail` split around each word wider than `room`, each part marked wide or not.

    The parts between wide words have whitespace trimmed from both ends, and an
    empty one is left out, so each part starts a line of its own.
    """
    parts: list[tuple[Text, bool]] = []
    start = 0

    def between(end: int) -> None:
        text = detail.plain[start:end]
        left, right = start + len(text) - len(text.lstrip()), start + len(text.rstrip())
        if left < right:
            parts.append((detail[left:right], False))

    for word in re.finditer(r'\S+', detail.plain):
        if cell_len(word.group()) > room:
            between(word.start())
            parts.append((detail[word.start() : word.end()], True))
            start = word.end()
    between(len(detail.plain))
    return parts


def render_note(text: str) -> None:
    """A plain line in the evidence column, for a fact with no verdict to carry.

    Through here rather than a bare `err_console.print`, so `-q` removes it with
    the rest of the evidence.
    """
    if not showing_evidence():
        return
    err_console.print(f'{EVIDENCE_INDENT}{text}')


def render_finding(section: str, message: str) -> None:
    """One declaration finding, on stderr, in the same column as a change.

    Evidence for the `profile` row the way a Change is for a resource's, so the
    two read as one list.
    """
    render_row('invalid', section, message, 'red')


def error(message: str) -> None:
    err_console.print(f'[red]✗[/] {message}')


def success(message: str) -> None:
    err_console.print(f'[green]✓[/] {message}')


def warn(message: str) -> None:
    err_console.print(f'[yellow]{NOTICE_MARK}[/] {message}')


def hint(message: str) -> None:
    err_console.print(f'[blue]→[/] {message}')


CONTINUATION = '  '
"""What a refusal's second and later lines start with: the width of `error`'s marker and space."""


def report(refused: Refusal) -> ExitCode:
    """Print a refusal the way every caller prints it, and answer with its code.

    A function rather than a method on `boundary.Boundary`, because a reconcile
    closes its run through it as well as the click group does.
    """
    first, *rest = str(refused).splitlines() or ['']
    error(first)
    for line in rest:
        # Aligned under the first line's text rather than its marker, so a
        # manifest with three faults reads as one refusal with three reasons.
        # Unindented, the second reason has no marker and looks like a separate
        # unattributed line. Wrapped here so a long line keeps the indent too.
        for wrapped in Text(line).wrap(err_console, max(err_console.width - len(CONTINUATION), 1)):
            wrapped.rstrip()
            err_console.print(Text.assemble(CONTINUATION, wrapped), soft_wrap=True, highlight=False)
    if refused.advice:
        hint(refused.advice)
    return refused.code
