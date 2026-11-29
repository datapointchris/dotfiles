"""The three whole-machine verbs, over one walk.

`plan` and `check` are folds over what the walk measured; `apply` is that same
measurement with the second half run. Keeping all three here rather than in the
CLI layer is deliberate: the walk, the verdict composition and the exit-code rule
are the parts worth testing directly, and a `CliRunner` around them tests argument
parsing at the same time as logic.

The order work happens in is `plan.Stage`, and nothing here restates it. A
second list of the convergence order is a list that can disagree with the first,
and the disagreement is silent: a provider missing from it installs nothing and
the run reports success.
"""

from __future__ import annotations

import dataclasses as dc
import datetime as dt
import difflib
import functools
import shutil
from collections.abc import Callable
from collections.abc import Iterable
from collections.abc import Iterator
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import chain
from pathlib import Path

from dotfiles import checkout
from dotfiles import coordinates
from dotfiles import deploy
from dotfiles import engine
from dotfiles import generations
from dotfiles import gitconfig
from dotfiles import installed_engine
from dotfiles import offline_bundle
from dotfiles import output
from dotfiles import paths
from dotfiles import privilege as privileges
from dotfiles import providers
from dotfiles import publishing
from dotfiles import questions
from dotfiles import refusal
from dotfiles import registry
from dotfiles import remote
from dotfiles import runs
from dotfiles import sinks
from dotfiles import validate
from dotfiles import vocabulary
from dotfiles.event import Event
from dotfiles.event import Refusal
from dotfiles.event import Started
from dotfiles.event import Summary
from dotfiles.output import NOTICE_MARK
from dotfiles.output import PROGRESS_MARK
from dotfiles.output import SUBJECT_CEILING
from dotfiles.output import SUBJECT_COLUMN
from dotfiles.output import VERDICT_MARKS
from dotfiles.output import Phrase
from dotfiles.output import announce
from dotfiles.output import console
from dotfiles.output import counted_phrase
from dotfiles.output import emit_json
from dotfiles.output import err_console
from dotfiles.output import hint
from dotfiles.output import render_advice
from dotfiles.output import render_change
from dotfiles.output import render_note
from dotfiles.output import render_result
from dotfiles.output import render_row
from dotfiles.output import render_rule
from dotfiles.output import render_section
from dotfiles.output import render_summary_row
from dotfiles.output import render_verdict
from dotfiles.output import retract
from dotfiles.output import tally
from dotfiles.output import warn
from dotfiles.plan import Plan
from dotfiles.plan import Stage
from dotfiles.providers import bundle
from dotfiles.resources import Change
from dotfiles.resources import Examined
from dotfiles.resources import Outcome
from dotfiles.resources import OutcomeStatus
from dotfiles.resources import auth
from dotfiles.resources import credentials as git_credentials
from dotfiles.resources import env as env_file
from dotfiles.resources import identity as git_identity
from dotfiles.resources import packages
from dotfiles.resources import privileged
from dotfiles.results import Lens
from dotfiles.results import ResourceResult
from dotfiles.results import ResourceVerdict
from dotfiles.session import Session
from dotfiles.session import machine_or_this_machine
from dotfiles.vocabulary import ExitCode
from dotfiles.vocabulary import address as addressed

DECLARATION_ROW = 'profile'
"""The row `check` and `apply` validate the declaration under, as `dotfiles profile check` does."""


def check_declaration(session: Session) -> ResourceResult:
    """Validate `packages.yml` against the tool sets, this profile, and what can install them.

    An Issue rather than drift whatever it finds, and first in the walk: a machine
    checked against an invalid declaration produces a verdict that means nothing.
    Validated against the Session's catalog, which the walk goes on to read.
    """
    findings = validate.declaration(session.repo, catalog=lambda: session.catalog, machine=session.machine)
    return declaration_row(findings, validate.errors(findings))


def declaration_row(findings: Sequence[validate.Finding], broken: Sequence[validate.Finding]) -> ResourceResult:
    """The `profile` section: what validating found, and which of it is fatal.

    Two arguments rather than one measurement, because the two callers draw the
    fatal line in different places. `check` reports every error; an `apply`
    narrowed to one resource reports the errors that concern what it was asked to
    converge and lets the rest through, which is `gating`'s split.

    Composed here for both, so the write verb cannot word a finding differently
    from the read one. The gate that stops an `apply` *is* the `profile` verdict,
    and a warning built at that call site carries the same count while naming no
    resource — which reads as a stray sentence rather than as the row it is.
    """
    if not broken:
        warned = f' ({counted_phrase(len(findings), Phrase.SEE_PROFILE_CHECK, "warning")})' if findings else ''
        return ResourceResult(DECLARATION_ROW, ResourceVerdict.CONVERGED, f'the declaration is sound{warned}', lens=Lens.CHECK)

    return ResourceResult(
        DECLARATION_ROW,
        ResourceVerdict.ISSUE,
        broken_declaration(broken),
        lens=Lens.CHECK,
        invalid=tuple((finding.section, finding.message) for finding in broken),
        attention=len(broken),
    )


def broken_declaration(broken: Sequence[validate.Finding]) -> str:
    """How many things are wrong with the declaration, worded for both doors.

    A builder rather than the call each door was making, because the noun is half
    the clause and only the phrase had an owner. `check`'s row and the verdict
    that stops an `apply` describe one set, so reading `problem` off two sites is
    the fault the table removes with one argument still outside it.
    """
    return counted_phrase(len(broken), Phrase.IN_THE_DECLARATION, 'problem')


def sift(changes: Sequence[Change]) -> tuple[list[Change], list[Change], list[Change]]:
    """Split one resource's changes into what each verb keeps, and what neither does.

    An item nobody could measure is in neither, and moves no exit code: a cold
    release cache makes every declared release unmeasurable at once.

    **All three are read off the change, never derived by subtracting the other
    two.** `sinks.intention` classifies by asking the change, so a subtraction here
    is a second classification that can disagree with it.
    """
    unmeasured = [change for change in changes if change.unmeasured]
    pending = [change for change in changes if change.actionable]
    attention = [change for change in changes if change.declined]
    return pending, attention, unmeasured


def from_changes(
    address: str,
    changes: Sequence[Change],
    converged: str,
    lens: Lens = Lens.PLAN,
    seconds: float = 0.0,
    examined: Sequence[Examined] = (),
) -> ResourceResult:
    """Fold one resource's per-item changes into the row its verb prints.

    Pure, and it prints nothing. Rendering while folding is what separated every
    resource's evidence from its own verdict — the whole walk's item rows landed
    first and the whole walk's verdicts after them, so a row belonged to whichever
    resource the reader guessed. The rows travel on the result instead, and
    `output.render_result` puts them under the heading they are evidence for.
    """
    pending, attention, unmeasured = sift(changes)
    kept = pending if lens is Lens.PLAN else attention
    others = [change for change in changes if change not in kept and change.drifted]

    root_needed = len(privileged(pending))
    row = functools.partial(
        ResourceResult,
        address,
        lens=lens,
        findings=tuple(kept),
        others=tuple(others),
        examined=unreported(examined, changes),
        pending=len(pending),
        attention=len(attention),
        unmeasured=len(unmeasured),
        privileged=root_needed,
        seconds=seconds,
    )
    # No clause here for what nothing could measure. `output.tallies` prints that
    # count on every row of both verbs, so a sentence saying "1 unmeasurable"
    # beside a tally saying "1 unmeasured" was the same fact in two spellings,
    # three words apart.
    if not kept:
        return row(verdict=ResourceVerdict.CONVERGED, detail=converged)

    if lens is Lens.PLAN:
        # Said here rather than at a prompt: root is acquired when a write needs
        # it, so the only warning anyone gets is the one the plan prints.
        root = f', {root_needed} {Phrase.NEEDING_ROOT}' if root_needed else ''
        return row(verdict=ResourceVerdict.DRIFT, detail=f'{counted_phrase(len(kept), Phrase.DIFFER_FROM_DECLARED)}{root}')
    return row(verdict=ResourceVerdict.ISSUE, detail=f'{counted_phrase(len(kept), Phrase.NEED_ATTENTION)}{lead(kept)}')


def unreported(examined: Sequence[Examined], changes: Sequence[Change]) -> tuple[Examined, ...]:
    """The listed items that no finding already covers.

    **Keyed on `item`, so a resource's `inventory` must address a thing the way its
    `diff` does.** Keyed two ways, both spellings print and neither subtracts.
    """
    reported = {change.item for change in changes}
    return tuple(row for row in examined if row.item not in reported)


def lead(kept: Sequence[Change]) -> str:
    """Which items, and the fix if every one of them takes the same one.

    A bare count answers nothing once the reader is at this line, having the rows
    themselves underneath it — this is the line a scheduled-run summary carries on
    its own, with those rows long gone. Naming the items makes
    a scrollback search find them again; naming the fix too, when it is the one
    fix, means this line alone is the answer.
    """
    if not kept:
        return ''
    names = named([change.item for change in kept])
    distinct_fixes = {change.advice for change in kept if change.advice}
    only = next(iter(distinct_fixes)) if len(distinct_fixes) == 1 else ''
    # A one-line heading takes a short one-line fix, and only that. Advice is
    # assembled from what a diagnosis measured — the owning package, then the
    # command that removes it, or a path to delete — so it runs long and sometimes
    # over several lines. Folded in whole it wrapped this row across five and
    # pushed the item names it exists to carry off the first of them, which is a
    # heading that has stopped being one.
    fix = f' — {only}' if 0 < len(only) <= SHORT_FIX and '\n' not in only else ''
    return f': {names}{fix}'


def named(items: Sequence[str], limit: int = 4) -> str:
    """The first few of a set, and how many more there were.

    One phrasing for every line that carries item names with the rows out of
    reach — a resource's verdict, and the closing line of an `apply`. Written out at
    each of them the cut-off is what drifts, and eleven items then read as
    four-and-seven on one line and as all eleven on the next.
    """
    shown = ', '.join(items[:limit])
    return shown if len(items) <= limit else f'{shown} and {len(items) - limit} more'


SHORT_FIX = 60
"""How long a shared fix may be before the heading names the items alone.

Both halves matter. `log in with \\`atuin login\\`` is the whole answer and belongs
where a scheduled summary will carry this line with no rows under it;
a sentence naming an absolute path to delete is not, and it is already printed in
full on its own row directly below."""


def fold(events: Iterable[Event], lens: Lens = Lens.PLAN) -> list[ResourceResult]:
    """One row per resource, from the stream the engine yielded.

    The converged sentence belongs to each observation, so this has to know only
    the three payload kinds. Folding per resource instead means one near-identical
    function each, every one of them reaching into a field of another module's
    observation to build that sentence for itself.

    A refusal is an Issue under either lens: `check` because a checker that could
    not run is exactly what it exists to report, and `plan` because a resource
    that could not be measured cannot be said to have nothing to change.
    """
    grouped: dict[str, list[Event]] = {}
    for event in events:
        grouped.setdefault(event.resource, []).append(event)

    results = []
    for address, group in grouped.items():
        # The engine clocks a whole resource and hangs the timing off its summary,
        # so a refused one has none — the measurement that would have carried it is
        # the thing that failed. Zero rather than absent, for `elapsed`'s sake.
        seconds = next((event.timing.duration_seconds for event in group if event.timing is not None), 0.0)
        refusal = next((event.payload for event in group if isinstance(event.payload, Refusal)), None)
        if refusal is not None:
            results.append(ResourceResult(address, ResourceVerdict.ISSUE, refusal.reason, lens=lens, seconds=seconds))
            continue
        changes = [event.payload for event in group if isinstance(event.payload, Change)]
        told = next((event.payload for event in group if isinstance(event.payload, Summary)), None)
        detail = told.detail if told is not None else ''
        results.append(from_changes(address, changes, detail, lens, seconds, told.examined if told is not None else ()))
    return results


class NothingSelected(refusal.Refusal):
    """A narrowing that left the run with nothing to walk.

    An `--owner` no entry this machine declares answers to, or a `--skip` set
    covering every resource. A usage error rather than a verdict, for the reason
    `engine._valid` makes a misspelt `--skip` one: a run that accepts a scope it
    cannot honor reports success for work it never looked at.
    """

    code = ExitCode.USAGE


class Unreachable(refusal.Refusal):
    """A named entry that this run will not walk.

    `USAGE` for the reason `NothingSelected` is: retyping the command is what
    fixes it, and a run that accepted the name would report success for work it
    never looked at.
    """

    code = ExitCode.USAGE


class NoBundle(refusal.Refusal):
    """`--offline`, with nothing on this machine to install from.

    An Issue rather than a usage error, unlike its two neighbors: the flag is
    typed correctly and the machine is the thing that cannot answer it, so retyping
    the command fixes nothing. Staging a bundle does, which is what `advice`
    carries at each raise site.
    """


def narrowed(selection: engine.Selection, session: Session) -> engine.Selection:
    """This selection, reduced to the providers the narrowed plan still needs.

    **One function for all three doors**, or they disagree about the empty case: a
    read verb folding an empty selection to converged answers `nothing to change`
    about a machine nothing measured, which is what `plan` must never say.

    The refusal names whichever narrowing was given rather than assuming `--owner`.
    A named entry cannot empty this today, but a message whose accuracy rests on
    an argument elsewhere in the file goes wrong quietly.
    """
    confirm_reachable(session, selection)
    if session.owner is None and not session.entries:
        return selection
    narrowed_selection = selection.narrowed_to(session.plan.providers)
    if not narrowed_selection.resources:
        asked = f'owner {session.owner}' if session.owner else ', '.join(sorted(session.entries))
        raise NothingSelected(f'nothing selected for {asked}')
    return narrowed_selection


def confirm_reachable(session: Session, selection: engine.Selection) -> None:
    """Refuse a named entry this run does not reach, before anything is measured.

    Against the *selection*, not `plan.items` alone: a name the machine declares
    and the narrowing excludes is accepted, matches nothing, and reads as a
    reinstall that ran and did nothing.

    Two refusals because the fixes differ. A name nothing declares is retyped, so
    that refusal lists every name the run reaches. A name outside the narrowing is
    reached by widening or by naming the address carrying it, so that refusal
    names the address, which a caller cannot work out alone.
    """
    if not session.entries:
        return
    plan = session.plan
    if undeclared := session.entries - {item.name for item in plan.items}:
        raise Unreachable(undeclared_finding(undeclared, session.plan_before_entry_narrowing, selection))
    if unreached := session.entries - {item.name for item in plan.items if selection.covers(item)}:
        carries = sorted({addressed(item.resource, item.provider) for item in plan.items if item.name in unreached})
        raise Unreachable(
            f'this run does not reach {", ".join(sorted(unreached))}',
            advice=f'{", ".join(carries)} installs it — narrow to that, or drop the narrowing',
        )


def undeclared_finding(names: frozenset[str], candidates: Plan, selection: engine.Selection) -> str:
    """The finding, a close match where one exists, then every name the run reaches.

    Listed rather than pointed at `packages list`, which prints the declaration.
    The declaration is not what a run reaches: it lists an unsubscribed entry this
    refuses, and it has no row for uv, whose name the registry gives.
    """
    reachable = sorted({item.name for item in candidates.items if selection.covers(item)})
    lines = [f'nothing this machine declares is named {", ".join(sorted(names))}']
    near = {name: match[0] for name in sorted(names) if (match := difflib.get_close_matches(name, reachable, n=1))}
    if len(names) == 1 and near:
        lines.append(f'did you mean {next(iter(near.values()))}?')
    elif near:
        lines.append(f'did you mean {", ".join(f"{match} for {name}" for name, match in near.items())}?')
    lines.append(f'this run reaches: {", ".join(reachable)}' if reachable else 'this run reaches no entry that can be named')
    return '\n'.join(lines)


@dataclass(frozen=True)
class Surveyed:
    """One read-only walk, in both the shapes its readers want.

    Two, because they are genuinely different things rather than one derived from
    the other: `events` is what the machine turned out to be and is what the run
    record and the `--json` document are built from, while `results` is the fold
    of it under one verb's question. Walking once per reader is three measurements
    pretending to be one.
    """

    events: list[Event]
    results: list[ResourceResult]


def survey(
    lens: Lens,
    skip: frozenset[str],
    session: Session,
    *,
    announce_bundle: bool = True,
    report: Callable[[ResourceResult], None] | None = None,
) -> Surveyed:
    """Measure the machine once, folding and reporting each resource as it lands.

    A skipped address is absent rather than a fourth verdict: inventing a row would
    put something in `--json` that no checker produced.

    The caller's Session, so the manifest and catalog it already read are the ones
    walked. The session's `owner` and `entries` go through the same `narrowed`
    `apply_machine` does, refusals included — a rehearsal walking a scope the write
    refuses rehearses a run that never happens.

    **Reported a resource at a time, not once at the end**, because the walk is a
    generator and materializing it makes a slow resource look like a hung one.

    An offline session takes blocked items from the staged bundle and never stages
    one. `Session.resolve` says when it drops `refresh`.
    """
    # `announce_bundle` is off for a caller that is not rehearsing an install.
    # `status show` walks offline to get versions rather than to install anything,
    # and on a machine with nothing staged the note read "holds no manifest.txt,
    # so nothing can be installed from it" and pointed at `bundle stage` — advice
    # away from the next real step, in the state that is the first turn of the
    # loop. Not gated on `report is not None`: `plan --offline --json` and
    # `check --offline --json` both pass None and both genuinely install from it.
    if session.offline and announce_bundle:
        report_bundle(offline_bundle.describe(), session.machine_name)
    selection = narrowed(engine.Selection.excluding(skip), session)

    results: list[ResourceResult] = []

    def keep(result: ResourceResult) -> None:
        results.append(result)
        if report is not None:
            report(result)

    for row in declaration_rows(skip, session) if lens is Lens.CHECK else []:
        keep(row)

    collected: list[Event] = []

    def observed() -> Iterator[Event]:
        for event in engine.assess(session, selection):
            if isinstance(event.payload, Started):
                announce(event.resource, event.payload.detail)
            collected.append(event)
            yield event

    # `retract` only for these, never for the declaration row: it erases whatever
    # `announce` last wrote, and nothing announces a row that measured no resource.
    for row in fold_walk(observed(), lens):
        retract()
        keep(row)
    return Surveyed(collected, results)


def fold_walk(events: Iterable[Event], lens: Lens) -> Iterator[ResourceResult]:
    """One verdict per resource, each folded as that resource's last event lands.

    A generator, and folded per resource rather than over the whole stream, so a
    caller can report a verdict while the next resource is still being measured.
    Folding at the end is the same answer arrived at later, which is what made a
    slow resource indistinguishable from a hung one.

    Separate from `survey` because `survey` needs a Session and this needs only
    the events. That is what lets the walk's invariants — a skipped address being
    absent, a refusal becoming an issue without ending the stream — be pinned
    against the code that actually runs, rather than against a second fold written
    beside it and free to disagree.
    """
    measuring: list[Event] = []
    for event in events:
        measuring.append(event)
        # A resource ends on one or the other — `engine._measure` yields a Summary
        # when it answered and a Refusal when it could not, and never both.
        if isinstance(event.payload, Summary | Refusal):
            yield fold(measuring, lens)[0]
            measuring = []
    if measuring:
        yield fold(measuring, lens)[0]


def declaration_rows(skip: frozenset[str], session: Session) -> list[ResourceResult]:
    """The `profile` verdict, unless it was skipped.

    `check`'s and never `plan`'s: an invalid `packages.yml` is something *wrong*,
    and a plan refusing because a profile names a retired tool would answer a
    question nobody asked.
    """
    return [] if DECLARATION_ROW in skip else [check_declaration(session)]


def verdict_line(results: Sequence[ResourceResult], lens: Lens) -> str:
    """What this verb answered, named, and what it deliberately left alone.

    Always printed, including when there is nothing to report: the run that most
    needs this line is the one that found nothing.

    **Every clause names its subjects, and no clause names another verb.** A bare
    count sends the reader hunting for what is on screen; naming the other verb
    asks for a second full walk to produce those names.

    Each verb carries the other's half — drift is `check`'s, attention is `plan`'s
    — because a verdict omitting it reads as a machine with nothing else to say.
    """
    blind = clause([result.address for result in results if refused(result)], Phrase.COULD_NOT_BE_MEASURED, 'resource')
    # Read off the changes rather than off the counts beside them, and asked with
    # the same properties `sift` classifies by. A verb's own half is `findings` and
    # the other verb's is `others`, so the two are gathered from opposite fields
    # under opposite lenses.
    own = [change.item for change in chain.from_iterable(result.findings for result in results)]
    others = list(chain.from_iterable(result.others for result in results))

    if lens is Lens.PLAN:
        if own:
            return sentence(clause(own, Phrase.TO_CHANGE), blind)
        attention = clause([change.item for change in others if change.declined], Phrase.NEED_ATTENTION)
        head = Phrase.NOTHING_FOR_APPLY_TO_CHANGE if attention or blind else Phrase.NOTHING_TO_CHANGE
        return sentence(head, attention, blind)

    # A declaration finding has no Change to carry it and is the same kind of thing
    # as one: `profile` is the resource nobody but a person can put right.
    troubled = own + [section for section, _ in chain.from_iterable(result.invalid for result in results)]
    drift = [change.item for change in others if change.actionable]
    # `nothing wrong` survives beside a drift clause, and is this verb's own answer
    # rather than a filler. The verdict word beside it is green, because drift is
    # not this verb's subject and does not move it — so a line that opened on the
    # drift alone would read as a contradiction of the word to its left.
    answered = sentence(clause(troubled, Phrase.NEED_ATTENTION), blind) or Phrase.NOTHING_WRONG
    return sentence(answered, clause(drift, Phrase.DIFFER_FROM_DECLARED))


def verdict_standing(results: Sequence[ResourceResult], lens: Lens) -> str:
    """What `plan` and `check` say the machine is, read off the sets `verdict_line` names.

    `check` reports drift in its predicate even though drift leaves its mark green:
    the mark answers "is anything wrong", and `is converged` beside a drift clause
    would claim the machine matches its declaration when it does not.
    """
    own = any(result.findings for result in results)
    others = list(chain.from_iterable(result.others for result in results))
    blind = any(refused(result) for result in results)

    if lens is Lens.PLAN:
        if own:
            return Phrase.HAS_DRIFTED
        return Phrase.NOT_FULLY_CONVERGED if blind or any(change.declined for change in others) else Phrase.IS_CONVERGED

    if own or blind or any(result.invalid for result in results):
        return Phrase.NEED_ATTENTION.heading
    return Phrase.HAS_DRIFTED if any(change.actionable for change in others) else Phrase.IS_CONVERGED


def refused(result: ResourceResult) -> bool:
    """Whether this resource produced no evidence at all and still failed.

    A checker that could not run, which `fold` turns into an Issue carrying its
    reason and nothing else. It has no item to name, so the resource is the
    subject — and it must not be counted as an item needing attention, which is a
    different thing someone can actually go and do.
    """
    return result.verdict is ResourceVerdict.ISSUE and not result.findings and not result.invalid


def clause(subjects: Sequence[str], phrase: Phrase, noun: str = 'item') -> str:
    """How many, what about them, and which ones — or nothing at all.

    Empty for an empty set, so `sentence` decides the punctuation rather than
    every caller deciding whether its clause needs a leading separator.

    The count and the wording come from `output.counted_phrase`, which is the same shape
    a resource's own detail and both closing lines are built from. Only the naming
    is this function's own, because only this end knows the limit `named` applies.
    """
    return f'{counted_phrase(len(subjects), phrase, noun)}: {named(subjects)}' if subjects else ''


def sentence(*clauses: str) -> str:
    return '; '.join(clause for clause in clauses if clause)


def report_summary(results: Sequence[ResourceResult], lens: Lens, machine: str) -> None:
    """Close a read verb: the sections that found something, repeated in one place,
    then the verdict.

    A run prints a dozen sections and the two that matter are wherever the walk put
    them, so the answer to "what is wrong with this machine" was a scroll. The
    checkout row is inside the block for the same reason it now names its clone:
    printed under the verdict sentence it read as a continuation of it.

    On stdout, because a read verb's answer is what a caller redirects.
    """
    render_rule(f'{lens} summary', console)
    for result in results:
        if result.verdict is not ResourceVerdict.CONVERGED:
            render_summary_row(str(result.verdict), result.address, result.detail.replace('\n', '; '), console)

    standing, behind = checkout.standing(dt.datetime.now(dt.UTC))
    render_summary_row(str(ResourceVerdict.DRIFT if behind else ResourceVerdict.CONVERGED), 'repo', standing, console)
    checkout.report_stray_branch()

    console.print()
    render_verdict(str(worst(results)), machine, verdict_standing(results, lens), verdict_line(results, lens), console)


def worst(results: Sequence[ResourceResult]) -> ResourceVerdict:
    """One verdict from many. An Issue outranks drift, and drift outranks nothing.

    Three readers now: the exit code, the interchange document, and the closing
    line — which is the only place the word itself is printed, since a run's
    answer is about the run rather than about each part of it. Written out at each
    of them it was the same three-branch fold three times.
    """
    verdicts = {result.verdict for result in results}
    if ResourceVerdict.ISSUE in verdicts:
        return ResourceVerdict.ISSUE
    return ResourceVerdict.DRIFT if ResourceVerdict.DRIFT in verdicts else ResourceVerdict.CONVERGED


def exit_code(results: list[ResourceResult]) -> ExitCode:
    """One number from many verdicts.

    Both read-only verbs use it, and after the split each reaches only part of its
    range: `plan` answers 0 or 1, and 3 when something refused to be measured;
    `check` answers 0 or 3 and never 1, because drift is not its subject.
    """
    return {
        ResourceVerdict.CONVERGED: ExitCode.CONVERGED,
        ResourceVerdict.DRIFT: ExitCode.DRIFT,
        ResourceVerdict.ISSUE: ExitCode.ISSUE,
    }[worst(results)]


# ─────────────────────────────────────────────────────────────────────────────
# apply
# ─────────────────────────────────────────────────────────────────────────────


def stage_bundle(machine: str, box: str, *, offline: bool = False, required: bool = True, requesting: bool = False) -> ExitCode | None:
    """Put a bundle where the providers read one, and say which bundle that is.

    Called whenever this run routes an item to the bundle. With nothing staged and
    nothing on disk the run goes on: everything the network serves still installs,
    and each item the bundle would have supplied says a bundle is needed. `required`
    is the exception, where every host counts as blocked and so nothing could
    install. `offline` keeps the remote out of it, since `--offline` contacts no
    remote. `requesting` says this run asks a builder for what it lacks once it has
    measured, so an empty stack is a note rather than a warning.

    **Both identities are passed in, never resolved from the ambient environment.**
    `machine` is the profile's machine and `box` is the discriminator telling two
    boxes sharing one apart. A resolve from the ambient profile under `apply
    --profile <file> --offline` measures a correct bundle against the wrong name
    and refuses it. A rebuild types `--profile` explicitly, which is exactly when
    this path runs.

    **The newest archive is staged whether or not something is staged already.** A
    bundle is downloaded precisely because the staged one is out of date, so the
    condition for skipping is that archive's own identity rather than the stack
    being non-empty — which is also what keeps a machine part way through an
    offline install from re-unpacking the same tarball on every run.

    The remote is consulted only when nothing is staged and nothing is on disk.

    **Both branches report**, because the bundle is the upstream for every item
    routed to it, and the already-staged branch is the one every run after the
    first takes.

    **An unreadable or foreign bundle ends the run as a `Refusal`**, so a walk that
    never happened closes in the grammar `apply_machine` keeps for that. The
    unreadable branch refuses on top of `report_bundle`'s warning rather than
    instead of it: that warning is shared with `plan` and `check`, where it is a
    caveat rather than a stop.
    """
    already = {path.name for path in providers.staged_bundles()}
    # A resolved machine name is what makes a peer's archive skippable, so without
    # one nothing is staged on top of a stack that already works.
    archive = offline_bundle.newest(machine=machine) if machine or not already else None
    if archive is None and not already and not offline:
        archive = fetched_bundle(machine)

    if archive is None and not already:
        # Two different findings, and the second is the one a person cannot
        # work out from the first. A directory under staging that carries no
        # manifest is not a bundle — every provider reads through the manifest,
        # so a run started on one installs nothing and reports each tool as its
        # own mystery. "There is none" would be true and would send the reader
        # looking for a tarball they already have.
        unusable = [path.name for path in paths.staging_dir().iterdir() if path.is_dir()] if paths.staging_dir().is_dir() else []
        because = (
            f'nothing under {paths.staging_dir()} is a bundle: {", ".join(sorted(unusable))} carries no {providers.MANIFEST}'
            if unusable
            else f'offline needs a staged bundle at {paths.staging_dir()}, and there is none'
            if required
            else f'no bundle is staged at {paths.staging_dir()}, so what this network blocks cannot be installed'
        )
        advice = f'copy a {offline_bundle.ARCHIVES} to {Path.cwd()} or {Path.home()}, or name one: dotfiles bundle stage PATH'
        if required:
            return output.report(NoBundle(because, advice=advice))
        if requesting and not unusable:
            render_note(f'no bundle is staged at {paths.under_home(paths.staging_dir())}, so this run asks a builder for what it needs')
            return None
        warn(because)
        hint(advice)
        return None

    extracted = None
    # Ordering rather than membership. An archive on disk older than the top of the
    # stack changes nothing a provider reads, so unpacking it spends the transfer
    # and then puts a bundle in the headline that no version here came out of.
    if archive is not None and (not already or offline_bundle.outranks(archive, already)):
        try:
            offline_bundle.stage(archive, machine, box)
        except offline_bundle.StagingError as unreadable:
            return output.report(NoBundle(str(unreadable), advice=unreadable.advice or 'name a readable one: dotfiles bundle stage PATH'))
        extracted = archive

    staged = offline_bundle.describe(extracted)
    report_bundle(staged, machine)
    if not staged.readable:
        return output.report(NoBundle('the staged bundle has nothing to install from, so there is nothing to apply'))
    # Every description rather than the newest, because `providers.locate` reads
    # across the whole stack — a peer's bundle underneath a good one still supplies
    # files. `stage` refuses at the moment of unpacking and this catches what is
    # already there, staged by hand or left by an earlier run under another name.
    foreign = sorted({one.machine for one in staged.descriptions if one.machine and machine and one.machine != machine})
    if foreign:
        return output.report(
            NoBundle(
                f'a staged bundle was built for {", ".join(foreign)} and this machine is {machine}',
                advice=f'remove it from {paths.staging_dir()}, or apply with --profile naming the machine it was built for',
            )
        )
    return None


def fetched_bundle(machine: str) -> Path | None:
    """The newest bundle the remote holds, where this machine asked to be sent one.

    Off unless `remote.fetch_bundle_when_none_is_staged` says otherwise, and the
    default is what a machine that declares nothing gets. The machine this exists
    for sits on a monitored network where the concern is observation rather than
    capability, so an apply that reaches a server unasked is a change in posture
    and not a convenience — it has to be something somebody turned on.

    Reached only when nothing is staged and no archive was found locally. A failure
    here answers None, and the run warns that no bundle is staged, because that is
    what the caller can act on and is true either way.
    """
    found = remote.read()
    if found.remote is None or not found.remote.fetch_bundle_when_none_is_staged:
        return None
    try:
        # Probed first, so a network that is down reports itself as one rather
        # than as a machine with nothing on its shelf. Both end this run the same
        # way — for want of a bundle — and only one of them is worth going to look
        # at the network about.
        answer = remote.answered(found.remote)
        if not answer.ok:
            warn(f'could not reach the remote after {answer.attempts} attempt(s), so nothing was fetched')
            return None
        listed = offline_bundle.on_remote(found.remote, machine)
        if not listed:
            return None
        warn(f'nothing staged; fetching {listed[0]} from the remote')
        directory = remote.bundles_for(found.remote, machine)
        record = offline_bundle.record_on_remote(found.remote, directory, listed[0])
        return offline_bundle.fetch(found.remote, machine, listed[0], record)
    except refusal.Refusal as failed:
        warn(f'could not fetch a bundle from the remote: {failed}')
        return None


def report_bundle(staged: offline_bundle.Staging, machine: str) -> None:
    """Name the bundle a run is installing from, in the read verbs' own shape.

    Public because all three offline paths print it — the gate in `apply`, and the
    `--offline` rehearsals of `plan` and `check` — and a fourth wording of the same
    fact is what "the bundle is the upstream" cannot survive. Rendered as a resource
    section rather than as a `success` line so it sits in the same column as the
    verdict rows beneath it, and reads as part of one report.

    `machine` is what the staleness check needs, and it has no default: the archive
    search filters on the manifest name, so guessing it would compare this machine
    against a peer's shelf. `''` is a live answer — `bundle check` and `bundle show`
    describe a staged bundle without one — and the parser is what makes each caller
    say which it means.
    """
    if not staged.readable:
        warn(f'{paths.under_home(staged.directory)} holds no {bundle.MANIFEST}, so nothing can be installed from it')
        hint('stage a bundle built by `dotfiles bundle create`: dotfiles bundle stage PATH')
        return

    render_section('bundle', staged.headline())
    if breakdown := staged.breakdown():
        render_note(breakdown)
    else:
        render_note(f'{bundle.MANIFEST} lists no files, so every tool will report its own miss')
    report_newer_archive(staged, machine)


def report_newer_archive(staged: offline_bundle.Staging, machine: str) -> None:
    """Say when an archive on disk is newer than anything staged, and name it.

    A read verb stages nothing, so a bundle downloaded a minute ago answers every
    version here from the old one — a machine reported up to date against a bundle
    nobody meant to consult.
    """
    archive = unstaged_newer(staged, machine)
    if archive is None:
        return
    warn(f'{archive.name} is newer than anything staged, and this run measured against {staged.newest.name}')
    hint(f'stage it first: dotfiles bundle stage {paths.under_home(archive)}')


def unstaged_newer(staged: offline_bundle.Staging, machine: str) -> Path | None:
    """The archive on disk that outranks everything staged, where one does.

    Its own answer rather than a sentence, so what the comparison decided is a
    value a caller can read. The rendering above is one of its readers.

    `''` for the machine answers None: the archive search filters on the manifest
    name, so with none resolved a peer's tarball is indistinguishable from this
    box's and the comparison has no subject.
    """
    if not machine:
        return None
    archive = offline_bundle.newest(machine=machine)
    if archive is None or not offline_bundle.outranks(archive, [path.name for path in staged.bundles]):
        return None
    return archive


def gating(broken: tuple[validate.Finding, ...], selection: engine.Selection) -> tuple[validate.Finding, ...]:
    """Which declaration errors stop this run.

    A finding names either a `packages.yml` section or a resource. The
    section-to-resource map is read off `registry.PROVIDERS`, where a provider
    already declares which section it plans from.

    A finding gates a run selecting that resource and lets one aimed elsewhere
    proceed, so `dotfiles symlinks apply` still works on a machine whose
    `packages.yml` is broken.

    **What resolves to no resource gates every run** — not because it was traced to
    all of them, but because it was traced to none, and a fault nobody can
    attribute is one nobody can rule out.
    """
    owner = {provider.section: provider.resource for provider in registry.PROVIDERS if provider.section}
    selected = set(selection.resources)

    def concerns(finding: validate.Finding) -> str:
        return owner.get(finding.section, finding.section)

    return tuple(finding for finding in broken if concerns(finding) not in vocabulary.RESOURCES or concerns(finding) in selected)


def run_engine_built_from_base(session: Session, *, offline: bool) -> None:
    """Reinstall the engine and run again from it, where the engine is not a build of the base this apply deploys.

    Offline, the newest staged bundle that carries an engine is the base: its base
    replaces `paths.installed_base()` and its wheel the engine. An editable engine
    is replaced too, because the clone it runs from is no longer the base. Online,
    the base is the checkout. An editable engine there carries no commit and is the
    base already, so it is left alone, and so is the run an earlier relaunch started.
    """
    if installed_engine.relaunched():
        return
    engine = installed_engine.commit()
    if offline and (carried := bundled_engine(session)) is not None:
        wheel, base, built_from = carried
        if built_from == engine and session.repo == paths.installed_base():
            return
        hint(f'the staged bundle carries the engine and base at {built_from[:12]}, so installing them')
        if not installed_engine.install_wheel(wheel, wheel.parent.parent / 'wheels', base):
            raise installed_engine.EngineError(
                f'uv would not install the engine from {wheel.name}', advice='the installed base is left as it was'
            )
        installed_engine.relaunch(built_from, installed_engine.adopt_base(base))
    if not engine:
        return
    built_from = installed_engine.base_commit(session.repo)
    if not built_from or built_from == engine:
        return
    hint(f'the engine was built from {engine[:12]} and the base is {built_from[:12]}, so reinstalling the engine')
    if not installed_engine.install_from(session.repo):
        raise installed_engine.EngineError(f'uv would not reinstall the engine from {paths.under_home(session.repo)}')
    installed_engine.relaunch(built_from, session.repo)


def bundled_engine(session: Session) -> tuple[Path, Path, str] | None:
    """The newest staged bundle's wheel, base and commit, refused where the bundle was built for another machine."""
    staged = offline_bundle.describe()
    for directory, described in zip(staged.bundles, staged.descriptions, strict=True):
        wheels = sorted((directory / installed_engine.ENGINE_DIR).glob('dotfiles-*.whl'))
        base = directory / installed_engine.BASE_DIR
        if not wheels or not base.is_dir():
            continue
        if described.machine and described.machine != session.profile.machine:
            raise installed_engine.EngineError(
                f"{directory.name} was built for {described.machine}, and this box's profile names {session.profile.machine}",
                advice='stage the bundle built for this box, or request one: dotfiles bundle request',
            )
        return wheels[-1], base, installed_engine.base_commit(base)
    return None


def apply_machine(
    selection: engine.Selection,
    profile: Path | None = None,
    *,
    offline: bool = False,
    owner: str | None = None,
    entries: frozenset[str] = frozenset(),
    force: bool = False,
    reinstall: bool = False,
    discard_drift: bool = False,
    generation: int | None = None,
    remove_clone: bool = False,
    flags: dict | None = None,
    as_json: bool = False,
    request_bundle: RequestBundle | None = None,
) -> ExitCode:
    """Measure the machine, then act on what was decided, in stage order.

    The declaration check, the machine's resolution and the offline check all come
    before the walk: a run measured against a declaration that will not hold
    together installs whatever survived the parse and reports success.

    **An apply always asks to refresh, and each item asks only the hosts its route
    reaches.** Where `[network] blocked` names hosts, an item whose download reaches
    one installs from the staged bundle and the rest install from the network. An
    `--offline` run with no list declared drops the refresh and reaches no network.

    **A blocked item no staged bundle can satisfy is asked for, where
    `request_bundle` is given.** The builder's bundle is staged between the measure
    pass and the walk, and the resources waiting on it are measured again, so one
    apply installs it.

    **A whole-machine apply refuses on any error; a scoped one refuses on the errors
    concerning what it was asked to converge.** Keyed on what the fault is, never on
    whether the selection holds a resource with a *provider*.

    **Every human line goes to stderr, the closing verdict included**, so no branch
    has to remember to fall silent under `--json` and no refusal can hand a caller a
    heading where the document should be.

    **A run that measured something closes on a verdict line; one that never started
    closes through `output.report`.** A verdict line is composed from counts this
    walk decided, and a refusal has none — so a verdict word in front of a sentence
    about how the command was typed claims a measurement nobody made.
    """
    began = dt.datetime.now(dt.UTC)
    checkout.report_stray_branch()

    try:
        session = Session.resolve(
            profile,
            owner,
            entries=entries,
            offline=offline,
            refresh=True,
            force=force,
            reinstall=reinstall,
            discard_drift=discard_drift,
            generation=generation,
            remove_clone=remove_clone,
        )
    except refusal.Refusal as refused:
        # Every one of these carries its own code — `MachineRetired` is USAGE
        # because unsetting a variable is what fixes it, and a profile that will
        # not parse is an Issue — so the mapping is the exception's to state and
        # never this frame's. Reported through the shared boundary, which is what
        # every other door in the tool prints a refusal with, marker and advice
        # line included.
        return output.report(refused)

    try:
        run_engine_built_from_base(session, offline=offline)
    except refusal.Refusal as refused:
        return output.report(refused)

    # After the profile is read, so the gate holds this box's own declaration
    # too, and before the plan, so a catalog that will not load is a finding.
    found = validate.declaration(session.repo, catalog=lambda: session.catalog, machine=session.machine)
    if broken := gating(validate.errors(found), selection):
        # The row decides all three: `declaration_row` already carries the verdict,
        # `exit_code` is the one mapping from a verdict to a status, and spelling
        # either out again here is a second opinion that can disagree with it.
        gate = declaration_row(found, broken)
        render_result(gate, err_console)
        problems = broken_declaration(broken)
        render_verdict(
            str(gate.verdict),
            machine_or_this_machine(),
            Phrase.CANNOT_CONVERGE,
            f'{problems}, so there is nothing safe to apply; run: dotfiles profile check',
            err_console,
        )
        return exit_code([gate])

    try:
        _ = session.plan
    except refusal.Refusal as refused:
        return output.report(refused)

    if not selection.resources:
        return output.report(NothingSelected('nothing selected', advice='drop a --skip, or name the resource you meant'))

    # Every scope refusal above the run record, and none below it: a run refused
    # for how it was typed never measured this machine, and filing one under it
    # puts a record in `dotfiles report` that answers for nothing.
    try:
        selection = narrowed(selection, session)
    except (NothingSelected, Unreachable) as refused:
        # Reported here rather than raised past this frame, so the function keeps
        # answering in exit codes. A run that completed and found drift is a
        # result, and one idiom covering both would make the ordinary outcome an
        # exception.
        return output.report(refused)

    if not writes_generation(selection):
        return walked_apply(session, selection, began, entries=entries, flags=flags, as_json=as_json, request_bundle=request_bundle)
    # Held from here to the end of the run, so a second writer cannot stage a
    # generation between this run's measuring and its switch.
    try:
        with generations.apply_lock(generations.default_root()) as held:
            code = walked_apply(
                session.holding(held), selection, began, entries=entries, flags=flags, as_json=as_json, request_bundle=request_bundle
            )
    except generations.ApplyRunning as running:
        return output.report(running)
    if code is ExitCode.CONVERGED:
        retire_clone(session)
    return code


def retire_clone(session: Session, clone: Path | None = None) -> None:
    """Remove the clone a box no longer reads, once its first apply from a bundle's base has linked `~`.

    Last, so a failed apply leaves the clone it could still go back to. It asks
    first: y/N on a terminal, default no, and `--remove-clone` off one. A clone
    that is dirty or holds a commit no remote has moves aside instead, and the
    line names where.
    """
    clone = clone or Path.home() / 'dotfiles'
    if session.repo != paths.installed_base() or not paths.looks_like_repo(clone):
        return
    if not session.remove_clone:
        if not questions.asking(None):
            hint(f'{paths.under_home(clone)} is no longer read; remove it with: dotfiles apply --offline --remove-clone')
            return
        if not questions.confirmed(f'{paths.under_home(clone)} is no longer read. Remove it?', 'removed it', yes=False, no_input=False):
            return
    dirty = checkout.git(clone, 'status', '--porcelain').stdout.strip()
    unpushed = checkout.git(clone, 'log', '--branches', '--not', '--remotes', '--oneline').stdout.strip()
    if dirty or unpushed:
        aside = clone.with_name(f'dotfiles-moved-aside-{dt.datetime.now(dt.UTC):%Y%m%dT%H%M%SZ}')
        clone.rename(aside)
        held = 'uncommitted changes' if dirty else 'unpushed commits'
        hint(f'{paths.under_home(clone)} held {held}, so it moved to {paths.under_home(aside)}')
        return
    shutil.rmtree(clone)
    hint(f'removed {paths.under_home(clone)}, which no apply reads now')


def writes_generation(selection: engine.Selection) -> bool:
    """Whether this run reaches the stage that writes a generation, which is the only thing the apply lock guards."""
    return 'symlinks' in selection.resources and selection.reaches(Stage.SYMLINKS)


def walked_apply(
    session: Session,
    selection: engine.Selection,
    began: dt.datetime,
    *,
    entries: frozenset[str],
    flags: dict | None,
    as_json: bool,
    request_bundle: RequestBundle | None,
) -> ExitCode:
    """The measure pass, the walk and the closing line of one apply whose session is resolved and narrowed."""
    # Here rather than at the top, because a run is filed under the machine it
    # ran on and nothing before this knows which that is. `began` is carried down
    # so the span still covers the declaration gate, which is part of the run
    # whether or not there was a name to file it under yet.
    identity = runs.begin(session.machine_name, 'apply', began)
    sinks.open_log(identity)

    if session.routes.restricts:
        report_routes(session)
        box = publishing.discriminator(publishing.configured_hostname())
        requesting = request_bundle is not None
        if unstaged := stage_bundle(
            session.machine_name,
            box,
            offline=session.routes.offline,
            required=session.routes.everything and not requesting,
            requesting=requesting,
        ):
            return unstaged

    planned = measured_walk(session, selection)
    if again := requested_bundle(session, planned, request_bundle):
        planned = remeasured(session, selection, planned, again)

    # Before acting, because a resource nothing could examine is a part of the
    # machine this run is about to skip without touching. Folded rather than
    # warned, so the line saying part of the machine went unmeasured names the
    # resource it is about — at column 0 it reads as belonging to whichever section
    # happens to precede it.
    for unexamined in fold([event for event in planned if isinstance(event.payload, Refusal)], Lens.CHECK):
        render_result(unexamined, err_console)

    planned, performed = perform(session, selection, planned)

    # After the walk rather than inside it: the three jobs are consequences of a
    # deployment rather than measured drift, and nothing between the symlink stage
    # and here reads what they write. Run whether or not the pass changed
    # anything, because the git entry point has to exist on a converged machine too.
    #
    # Gated on the ceiling as well as the selection, because every one of the jobs
    # is justified by "the pass above just deployed these files": git needs
    # somewhere to write that is not this repo, Hyprland has to reload the config
    # that landed, and WSL copies the shell profile onto the Windows host. Under a
    # ceiling below this stage nothing was deployed, and reloading a compositor
    # over files nobody wrote is a narrowing applied to the data and not the work.
    if 'symlinks' in selection.resources and selection.reaches(Stage.SYMLINKS):
        deploy.epilogue(session)

    changes = [event.payload for event in planned if isinstance(event.payload, Change)]
    _, deferred, unmeasured = sift(changes)
    # Reported after the epilogue, which retires a `~/.gitconfig` holding no
    # identity, so no row asks a reader to remove a file this run already removed.
    if gitconfig.masking(session.home) is None:
        deferred = [
            change for change in deferred if not (change.resource == git_identity.NAME and change.item == git_identity.HOME_GITCONFIG_ITEM)
        ]
    report_untouched(deferred, unmeasured)
    # A refused install wrote nothing, so the item is still not what was declared.
    deferred = [*deferred, *refused_changes(performed)]

    # Both halves, which is what `sinks.record` is built for: a `Change` is what
    # was decided and an `Outcome` is what was done, so a record of an `apply`
    # carries the pair where a record of a `plan` carries verdicts alone.
    recorded = sinks.keep([*planned, *performed], identity, flags or {})

    # The record just written, read back rather than assembled again here. What
    # gets piped and what `dotfiles report show --json` prints for the same run
    # are then the same bytes by construction, which two builders of one document
    # could not promise.
    #
    # Deliberately not the document `plan --json` emits: that one is the versioned
    # interchange artifact a network-blocked machine hands to one that can reach
    # the network, so a partial bundle can be built from it. This is an execution
    # transcript. Everything human already goes to stderr, so stdout is a stream.
    if as_json and recorded:
        emit_json(dc.asdict(runs.read(recorded)))

    unsuccessful = unsuccessful_items(planned) + unsuccessful_items(performed)
    changed = len([event for event in performed if isinstance(event.payload, Outcome) and event.payload.status is OutcomeStatus.DONE])
    render_verdict(
        str(applied_verdict(unsuccessful, deferred, unmeasured)),
        session.machine_name,
        applied_standing(changed, unsuccessful, deferred, unmeasured),
        applied_line(changed, unsuccessful, deferred, unmeasured, matched_under_entries(planned, entries)),
        err_console,
    )
    name_the_shared_fix(unmeasured)
    if unsuccessful and recorded:
        # The path, not the command that would print it. What a person does with a
        # failed offline install is send the record to the fleet, and naming
        # `dotfiles report latest` left them hunting `$XDG_STATE_HOME` for a file
        # this line was already holding.
        hint(f'the full record is {recorded}')
    return ExitCode.ISSUE if unsuccessful else ExitCode.CONVERGED


RequestBundle = Callable[[Path | None, Sequence[str]], Path | None]
"""`bundle_requests.obtain_bundle`, answering the archive it staged. Handed in by
the command layer, because what it calls imports this module."""


def measured_walk(session: Session, selection: engine.Selection) -> list[Event]:
    """Measure what `selection` covers, rendering each section as it lands.

    Streamed rather than collected, for the reason `survey` is: an `apply` measures
    the whole machine before it writes anything, and on WSL that stretch is minutes
    of blank screen.
    """
    planned = []
    measured: dict[str, list[Change]] = {}
    for event in engine.assess(session, selection):
        if isinstance(event.payload, Started):
            announce(event.resource, event.payload.detail)
        elif isinstance(event.payload, Change):
            measured.setdefault(event.resource, []).append(event.payload)
        elif isinstance(event.payload, Summary) and event.timing is not None:
            # Same pairing the read-only verbs make: the progress line is a
            # statement in the present tense, and what replaces it is the answer.
            retract()
            mark, color = measured_mark(measured.get(event.resource, []))
            render_section(event.resource, event.payload.detail, event.timing.duration_seconds, mark=mark, color=color)
        planned.append(event)
    return planned


def requested_bundle(session: Session, planned: Sequence[Event], request: RequestBundle | None) -> frozenset[str]:
    """The resources to measure again because a bundle this run asked a builder for is staged.

    Empty when nothing routed to the bundle is missing or behind, when this run may
    not ask, or when no bundle arrived. The log says which.
    """
    changes = [event.payload for event in planned if isinstance(event.payload, Change)]
    need = packages.bundle_need(changes)
    if not need:
        return frozenset()
    render_section('bundle', bundle_need_line(need), mark=PROGRESS_MARK, color='blue')
    render_note(', '.join(need))
    if request is None:
        hint('ask a builder for one: dotfiles apply --request-bundle')
        return frozenset()
    archive = request(session.profile_path, need)
    if archive is None:
        warn('no bundle arrived, so those items stay as they are and the rest of the run goes ahead')
        return frozenset()
    report_bundle(offline_bundle.describe(archive), session.machine_name)
    again = frozenset(change.resource for change in changes if change.awaits_bundle)
    render_note(f'measuring {", ".join(sorted(again))} again against it')
    return again


def bundle_need_line(need: Sequence[str]) -> str:
    """The heading over the blocked items an apply is about to ask a builder for."""
    return counted_phrase(len(need), Phrase.NEED_A_BUNDLE, noun='blocked item')


def remeasured(session: Session, selection: engine.Selection, planned: Sequence[Event], resources: frozenset[str]) -> list[Event]:
    """`planned` with `resources` measured again against the bundle just staged, in place."""
    again = dc.replace(selection, resources=tuple(name for name in selection.resources if name in resources))
    fresh = measured_walk(session, again)
    walk: list[Event] = []
    for event in planned:
        if event.resource not in resources:
            walk.append(event)
        elif not any(kept.resource == event.resource for kept in walk):
            walk.extend(one for one in fresh if one.resource == event.resource)
    return walk


def matched_under_entries(planned: Sequence[Event], entries: frozenset[str]) -> tuple[str, ...]:
    """What a run narrowed to named entries matched, worded for the closing line.

    `Examined` is kept out of the run record on purpose — a whole-machine apply
    matches hundreds of rows and the count already answers for them. A run the
    caller narrowed to named entries is the opposite case: it matched a handful,
    and the closing verdict is unreadable without them.

    Keyed on the named entries and not on `--owner`, because one names the
    entries and the other is a bulk filter that can still cover most of the
    machine.
    """
    if not entries:
        return ()
    examined = chain.from_iterable(event.payload.examined for event in planned if isinstance(event.payload, Summary))
    return tuple(f'{row.item} {row.detail}'.strip() for row in examined)


def applied_line(
    changed: int,
    unsuccessful: Sequence[str],
    deferred: Sequence[Change],
    unmeasured: Sequence[Change],
    matched: Sequence[str] = (),
) -> str:
    """What this run did, what it walked past, and which verb owns the rest.

    **The repaired count is joined to the failure clause, never chosen against it.**
    One failure after eleven repairs is a run that mostly worked, and dropping the
    eleven makes it read as a run that did nothing.

    **What nothing could measure is named, not just counted**, because this is the
    line a scheduled run's summary keeps once the rows are gone.

    **A run that changed nothing names what it matched against.** `nothing to
    change` is a verdict with its operand missing: it reads identically whether the
    entry was measured and found current or the provider never ran at all. A reader
    who cannot separate those two reaches for `--reinstall` to force the write, and
    a caller who narrowed to one entry gets a whole-machine sentence about it.
    `matched` carries the figure the comparison turned on, which is what `plan`
    already prints for the same entry at the same instant.
    """
    repaired = counted_phrase(changed, Phrase.CHANGED) if changed else ''
    failed = clause(unsuccessful, Phrase.DID_NOT_CONVERGE)
    idle = sentence(Phrase.NOTHING_TO_CHANGE, clause(matched, Phrase.MATCHED))
    head = sentence(repaired, failed) or idle
    attention = counted_phrase(len(deferred), Phrase.NEED_ATTENTION) if deferred else ''
    return sentence(head, attention, clause([change.item for change in unmeasured], Phrase.COULD_NOT_BE_MEASURED))


def applied_verdict(unsuccessful: Sequence[str], deferred: Sequence[Change], unmeasured: Sequence[Change]) -> ResourceVerdict:
    """The mark the closing line carries, read off the same sets as its standing.

    A run that left work behind closes on the drift mark, so no tick stands beside
    `is not fully converged`.
    """
    if unsuccessful:
        return ResourceVerdict.ISSUE
    if deferred or unmeasured:
        return ResourceVerdict.DRIFT
    return ResourceVerdict.CONVERGED


def measured_mark(changes: Sequence[Change]) -> tuple[str, str]:
    """The mark in front of a section on an apply's measure pass.

    A tick only where nothing differs. Work about to happen takes the progress mark,
    and drift apply will walk past takes the notice mark, so no section claims to be
    converged beside the rows saying it is not.
    """
    if any(change.actionable for change in changes):
        return PROGRESS_MARK, 'blue'
    if any(change.drifted for change in changes):
        return NOTICE_MARK, 'yellow'
    return VERDICT_MARKS[str(ResourceVerdict.CONVERGED)], 'green'


def report_routes(session: Session) -> None:
    """The line an apply opens with on a network that blocks hosts: how many, from where, and what goes where."""
    target = coordinates.target_for(session.machine.coordinates)
    reaching = [item for item in session.plan.items if registry.hosts(item, target).every]
    bundled = sum(1 for item in reaching if registry.route(session, item).bundled)
    render_section('network', session.routes.opening(), mark=PROGRESS_MARK, color='blue')
    networked = len(reaching) - bundled
    render_note(f'{bundled} of the {len(reaching)} items that reach a network install from the bundle, and {networked} from the network')


def applied_standing(changed: int, unsuccessful: Sequence[str], deferred: Sequence[Change], unmeasured: Sequence[Change]) -> str:
    """What an `apply` says the machine is, from the same four sets `applied_line` names.

    The tense follows the run. A machine this run changed `converged`; one it found
    already matching `is converged`, because nothing moved.
    """
    if unsuccessful:
        return Phrase.DID_NOT_CONVERGE
    if deferred or unmeasured:
        return Phrase.NOT_FULLY_CONVERGED
    return Phrase.CONVERGED if changed else Phrase.IS_CONVERGED


def name_the_shared_fix(changes: Sequence[Change]) -> None:
    """The one command, where every item agrees on it.

    Which offline is the case for: a bundle carrying nothing to compare against is
    one fix for all of them rather than one each, and the closing line has room for
    a count and not for a command. Silent where the items disagree, because each
    one's own row already carries its own.
    """
    fixes = {change.advice for change in changes if change.advice}
    if len(fixes) == 1:
        hint(next(iter(fixes)))


def report_untouched(deferred: Sequence[Change], unmeasured: Sequence[Change]) -> None:
    """The two sets `apply` walked past, each as a section saying which it is.

    Reported, never counted into the exit status: `apply` answers whether the work
    it attempted succeeded, and whether anything is *wrong* is `check`'s question.

    `NOTICE_MARK` on both, because one is drift and the other is an absence of
    evidence — borrowing `~` or `✗` would state something the run did not measure.

    The section's name is `heading` and the sentence under it is the member itself,
    which is what makes the singular reading unreachable from here: the subject of
    a heading is the section and the subject of the sentence is a count of items.
    """
    for section, color, group, why in (
        (Phrase.NEED_ATTENTION, 'yellow', deferred, Phrase.NOT_REPAIRED_BY_APPLY),
        (Phrase.NOT_MEASURABLE, 'magenta', unmeasured, Phrase.NO_EVIDENCE_EITHER_WAY),
    ):
        if not group:
            continue
        render_section(section.heading, counted_phrase(len(group), why), mark=NOTICE_MARK, color=color)
        width = max([SUBJECT_COLUMN, *(len(change.item) for change in group)])
        for change in group:
            render_change(change, min(width, SUBJECT_CEILING))


def perform(session: Session, selection: engine.Selection, planned: Sequence[Event]) -> tuple[list[Event], list[Event]]:
    """Act stage by stage, announcing each group of work before it happens.

    Returns what the run decided and what it did. The first is `planned` with
    whatever `engine.remeasure` found in place of the rows it supersedes, so the
    record and the closing line answer for the work that ran.

    **A stage is measured again once an earlier stage has changed the machine.**
    `assess` ran before anything was written, and a row can read what an earlier
    stage writes — `check-schedule` reads a config the symlink pass deploys. The
    measurement reuses one non-refreshing session until the next change, so a
    converged machine measures once and a fresh one measures each stage at most
    twice.

    The section's name is the address `plan` prints and `--skip` takes, so one run's
    output and the next run's `--skip` argument are the same vocabulary.

    **Announced before the group runs, not as its first outcome arrives.** A
    batched provider hands `apt-get install` every declared package at once and
    returns one list of outcomes minutes later, so printing on the first outcome
    leaves the longest stretch of a fresh install looking hung — the same defect
    `effects.Output.STREAM` exists to record.

    `PROGRESS_MARK` rather than a verdict, because at the moment this prints the
    work has not happened. The password count rides on it for the same reason it
    rides on a `plan` row: root is acquired at the write, so the only warning
    anybody gets is the one printed before the write asks.
    """
    privilege = privileges.Privilege()
    decided = list(planned)
    performed: list[Event] = []
    remeasuring: Session | None = None
    changed = False
    for stage in (stage for stage in Stage if stage.writes):
        found: list[Event] = []
        if changed:
            remeasuring = remeasuring or dc.replace(session, refresh=False)
            found = engine.remeasure(remeasuring, selection, stage, decided)
            for unexamined in fold([event for event in found if isinstance(event.payload, Refusal)], Lens.CHECK):
                render_result(unexamined, err_console)
        earlier = without(decided, found)
        decided = [*earlier, *found]

        for group in engine.batches(joined(at(earlier, stage), at(found, stage))):
            changes = [event.payload for event in group if isinstance(event.payload, Change)]
            render_section(address(group[0]), converging_line(changes), mark=PROGRESS_MARK, color='blue')
            for event in engine.execute(session, group, privilege):
                render(event)
                performed.append(event)
                if isinstance(event.payload, Outcome) and event.payload.status is OutcomeStatus.DONE:
                    changed = True
                    remeasuring = None
    if changed:
        decided = settings_after_run(remeasuring or dc.replace(session, refresh=False), selection, decided)
    return decided, performed


SETTINGS = (env_file.NAME, git_identity.NAME, auth.NAME, git_credentials.NAME)
"""The resources reading what a run writes or installs: `~/.env` and the config it names, git's config, and each tool's login."""


def settings_after_run(session: Session, selection: engine.Selection, decided: Sequence[Event]) -> list[Event]:
    """`decided`, with each settings resource's by-hand rows measured again after the run.

    `engine.remeasure` keeps only rows apply acts on, so a row left to a person
    stays as `assess` found it, before anything was written. Without this a fresh
    machine closes without the `~/.env` values its own write leaves unset, or the
    logins of tools this run put on PATH, and a second run reports them as new.
    A resource is printed again only where what it found has changed.
    """
    for name in (name for name in SETTINGS if name in selection.resources):
        before = left_to_a_person(decided, name)
        again = list(engine.measure(session, name, engine.resources()[name], selection.plan_for(name, session.plan)))
        after = left_to_a_person(again, name)
        if rows(before) == rows(after):
            continue
        installed = [
            change.item for change in rows_of(before) if change.detail == auth.uninstalled(change.item).detail and shutil.which(change.item)
        ]
        because = f'asked again once the install put {", ".join(installed)} on PATH' if installed else 'measured again after this run'
        for event in again:
            if isinstance(event.payload, Summary):
                mark, color = measured_mark(rows_of(after))
                render_section(name, f'{event.payload.detail}, {because}', mark=mark, color=color)
        decided = [*(event for event in decided if event not in before), *after]
    return list(decided)


def left_to_a_person(events: Sequence[Event], name: str) -> list[Event]:
    return [event for event in events if event.resource == name and isinstance(event.payload, Change) and not event.payload.actionable]


def rows_of(events: Sequence[Event]) -> list[Change]:
    return [event.payload for event in events if isinstance(event.payload, Change)]


def rows(events: Sequence[Event]) -> set[tuple[str, str]]:
    return {(change.item, str(change.verdict)) for change in rows_of(events)}


def without(decided: Sequence[Event], found: Sequence[Event]) -> list[Event]:
    """`decided`, less every row a re-measurement found again, which it supersedes."""
    again = {(event.resource, event.payload.item) for event in found if isinstance(event.payload, Change)}
    return [event for event in decided if not (isinstance(event.payload, Change) and (event.resource, event.payload.item) in again)]


def at(events: Sequence[Event], stage: Stage) -> list[Event]:
    return [event for event in events if isinstance(event.payload, Change) and event.payload.stage is stage]


def joined(first: Sequence[Event], found: Sequence[Event]) -> list[Event]:
    """One stage's rows, with each re-measured row placed after its own provider's.

    `engine.batches` groups consecutive rows of one provider, so a row appended at
    the end would split that provider's work into two groups, and two package
    transactions where one would do. The first measurement's rows keep their order,
    because a `diff` can order rows within a stage on purpose: `toolchains` puts
    the Go module setting after the runtime that provides `go`.
    """
    joined = list(first)
    for event in found:
        same = [index for index, existing in enumerate(joined) if address(existing) == address(event)]
        joined.insert(same[-1] + 1 if same else len(joined), event)
    return joined


def converging_line(changes: Sequence[Change]) -> str:
    """The heading over one group of work, said before the group runs.

    A builder rather than an expression inside the loop, which is what every other
    line this module composes already is — `applied_line` and `verdict_line` are
    both a set of counts in and one sentence out. A line assembled where it prints
    can only be read by driving a whole `apply`, so what pins its wording is a
    walk that had to arrange for work to exist.
    """
    return f'{counted_phrase(len(changes), Phrase.TO_CONVERGE)}{tally((len(privileged(changes)), Phrase.NEED_A_PASSWORD))}'


def address(event: Event) -> str:
    """`packages/ghrelease`, or the bare resource for a change nothing declares."""
    change = event.payload.change if isinstance(event.payload, Outcome) else event.payload
    desired = change.desired if isinstance(change, Change) else None
    return addressed(event.resource, desired.provider if desired else None)


def render(event: Event) -> None:
    """Three marks for three outcomes.

    A refusal is `ok` — it wrote nothing and must not read as a failure — but it
    is not a success either, and a green tick in front of "neovim is not
    installed" reads as one.
    """
    payload = event.payload
    if isinstance(payload, Refusal):
        warn(payload.reason)
        return
    if not isinstance(payload, Outcome):
        return

    label, color = OUTCOME_MARKS[payload.status]
    # A vendor script that streamed its own output reports nothing more, and its
    # address already sits in the column beside an empty detail.
    fallback = '' if payload.status is OutcomeStatus.DONE else payload.change.item
    cause, *diagnosed = (payload.message or fallback).splitlines() or ['']
    render_row(label, payload.change.item, cause, color)
    # One row per line: a diagnosed failure carries the cause and the command that
    # fixes it under the provider's own message, and the command wants a line of its
    # own rather than a place inside a paragraph. Aligned through the shared
    # continuation, because this indented by two and `render_change` by the width of
    # the two columns above — so one run's failures and its findings hung their
    # advice in different places.
    for line in diagnosed:
        render_advice(line)


OUTCOME_MARKS = {
    OutcomeStatus.DONE: ('done', 'green'),
    OutcomeStatus.SKIPPED: ('skipped', 'yellow'),
    OutcomeStatus.REFUSED: ('refused', 'yellow'),
    OutcomeStatus.FAILED: ('failed', 'red'),
    OutcomeStatus.ABSENT: ('absent', 'red'),
}
"""The word each outcome carries in the verdict column, and its color.

A word rather than a bare tick, dash or cross. Those three had to cover five
statuses, so `refused` and `skipped` shared a dash and `failed` and `absent` shared
a cross — and the pairs are exactly the ones whose distinction decides where to go
and look. `ABSENT` means read the declaration where `FAILED` means read the command,
which is a difference its own docstring spells out and the mark erased.

A refusal keeps a color that is not red: it wrote nothing and did nothing wrong,
and an offline machine skipping a source the bundle was never built to stage must
not read as a broken install."""


def refused_changes(events: Iterable[Event]) -> list[Change]:
    """The changes a provider refused at apply time, which left the item as it was."""
    return [
        event.payload.change for event in events if isinstance(event.payload, Outcome) and event.payload.status is OutcomeStatus.REFUSED
    ]


def unsuccessful_items(events: Iterable[Event]) -> list[str]:
    """Every item this run tried and could not do, plus anything it could not measure.

    A resource that refused to be examined counts: it was in the selection, so
    part of the machine went unconverged, and reporting success on the strength of
    a checker that crashed is what `Refusal` exists to prevent.
    """
    named = []
    for event in events:
        if isinstance(event.payload, Refusal):
            named.append(event.resource)
        elif isinstance(event.payload, Outcome) and not event.payload.ok:
            named.append(event.payload.change.item)
    return named
