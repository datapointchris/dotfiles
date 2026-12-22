"""How a walk's events become one row each, and how the rows become one answer.

What a caller binds to, the exit code and each verb's rows, is `tests/matrix`.
"""

from __future__ import annotations

import dataclasses as dc
from pathlib import Path

import pytest
from matrix.harness import git_checkout

from dotfiles import installed_engine
from dotfiles import output
from dotfiles import reconcile
from dotfiles.event import Event
from dotfiles.event import Refusal
from dotfiles.event import Summary
from dotfiles.plan import Stage
from dotfiles.resources import Change
from dotfiles.resources import Repair
from dotfiles.resources import Verdict
from dotfiles.results import Lens
from dotfiles.results import ResourceResult
from dotfiles.results import ResourceVerdict
from dotfiles.runs import Timing


def change(verdict: Verdict, repair: Repair = Repair.AUTOMATIC, item: str = 'ghrelease/lazygit', advice: str = '') -> Change:
    filled = advice or ('do it by hand' if repair is Repair.BY_HAND else '')
    return Change('packages', Stage.TOOLS, item, verdict, repair=repair, advice=filled)


def by_hand(item: str, advice: str = '') -> Change:
    return change(Verdict.MISSING, Repair.BY_HAND, item, advice)


def test_an_issue_outranks_drift() -> None:
    """A checker that could not answer must not be reported as ordinary drift:
    `apply` would be offered as the fix for something apply cannot fix."""
    results = [ResourceResult(verdict, verdict, 'detail') for verdict in (ResourceVerdict.DRIFT, ResourceVerdict.ISSUE)]

    assert reconcile.worst(results) is ResourceVerdict.ISSUE


def test_a_resource_that_cannot_answer_is_an_issue_and_the_rows_after_it_survive() -> None:
    """A crashed checker must not read as a machine with nothing left to examine.
    Each row carries what measuring it cost, a refused one above all: only the
    duration says whether it went wrong at once or after minutes of waiting."""
    measured = [
        Event('packages', Refusal('boom'), timing=Timing(started_at='', duration_seconds=9.0)),
        Event('symlinks', Summary('all fine'), timing=Timing(started_at='', duration_seconds=4.25)),
    ]

    rows = [row.as_dict() for row in reconcile.fold_walk(measured, Lens.CHECK)]

    assert [(row['address'], row['verdict'], row['seconds']) for row in rows] == [
        ('packages', 'issue', 9.0),
        ('symlinks', 'converged', 4.25),
    ]


# ─────────────────────────────────────────────────────────────────────────────
# Folding a resource's changes into one row
# ─────────────────────────────────────────────────────────────────────────────


def test_an_unknown_someone_could_repair_is_reported_by_check_not_plan() -> None:
    """`Repair.NONE` is what marks a measurement gap, and this is not one: someone
    can fix it, just not `apply`. So it belongs to the verb that asks what is wrong
    rather than what would change."""
    changes = [change(Verdict.UNKNOWN, Repair.BY_HAND)]

    assert reconcile.from_changes('packages', changes, 'all installed', Lens.PLAN).verdict is ResourceVerdict.CONVERGED
    assert reconcile.from_changes('packages', changes, 'all installed', Lens.CHECK).verdict is ResourceVerdict.ISSUE


def test_a_plan_counts_what_will_ask_for_a_password() -> None:
    """Root is acquired at the write, so the plan's count is the only warning anyone
    gets. It counts what `apply` would reach, not every privileged row."""
    changes = [
        dc.replace(change(Verdict.MISSING, item='system/curl'), privileged=True),
        dc.replace(by_hand('file/zshenv'), privileged=True),
        change(Verdict.MISSING, item='ghrelease/zk'),
    ]

    folded = reconcile.from_changes('system', changes, 'all installed', Lens.PLAN)

    assert (folded.pending, folded.privileged) == (2, 1)


def test_a_short_shared_fix_rides_on_the_heading() -> None:
    """It is the whole answer, and the line a scheduled summary carries on its own
    with no rows under it.

    **The one place the issue wording is pinned**, spelled out rather than
    interpolated from `output.Phrase.NEED_ATTENTION`. Every other test builds its
    expectation from the member, so a typo in the table itself would reach a
    screen with the suite green. Rewording edits this line and the table.
    """
    changes = [by_hand(item, 'log in with `atuin login`') for item in ('atuin', 'atuin-daemon')]

    folded = reconcile.from_changes('auth', changes, '3 of 7 authenticated', Lens.CHECK)

    assert folded.detail == '2 item(s) need attention: atuin, atuin-daemon — log in with `atuin login`'


@pytest.mark.parametrize(
    ('kept', 'line'),
    [
        pytest.param([by_hand('a', 'set it in ~/.env'), by_hand('b', 'log in')], ': a, b', id='two-fixes-cannot-both-be-the-fix'),
        pytest.param([by_hand('a', f'remove {"/deep" * 12} and re-run')], ': a', id='a-long-fix-is-left-to-its-row'),
        pytest.param([by_hand('a', 'belongs to nothing\nrun: rm it')], ': a', id='a-fix-over-two-lines-is-left-to-its-row'),
        pytest.param([by_hand(item, 'fix it') for item in 'abcdef'], ': a, b, c, d and 2 more — fix it', id='four-items-are-named'),
    ],
)
def test_the_heading_stays_one_line(kept: list[Change], line: str) -> None:
    """It carries the item names on its first line, and whatever would wrap it over
    several is already printed in full on the row directly under it."""
    assert reconcile.lead(kept) == line


# ─────────────────────────────────────────────────────────────────────────────
# The closing line that tells the two verbs apart
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ('lens', 'found', 'line'),
    [
        pytest.param(
            Lens.PLAN,
            {'auth': [by_hand('meso'), by_hand('atuin')]},
            '{NOTHING_FOR_APPLY_TO_CHANGE}; 2 item(s) {NEED_ATTENTION}: meso, atuin',
            id='a-plan-with-nothing-to-do-names-what-check-owns',
        ),
        pytest.param(
            Lens.PLAN,
            {'packages': [change(Verdict.MISSING, item='zk'), change(Verdict.STALE, item='forge')]},
            '2 item(s) {TO_CHANGE}: zk, forge',
            id='a-plan-names-what-would-change',
        ),
        pytest.param(
            Lens.CHECK,
            {'env': [by_hand('WINDOWS_USER')], 'auth': [by_hand('atuin')], 'packages': None},
            '2 item(s) {NEED_ATTENTION}: WINDOWS_USER, atuin; 1 resource(s) {COULD_NOT_BE_MEASURED}: packages',
            id='a-check-names-every-item-and-every-resource-it-could-not-measure',
        ),
        pytest.param(
            Lens.CHECK,
            {'packages': [change(Verdict.UNKNOWN, Repair.NONE, item='yazi'), change(Verdict.STALE, item='forge')]},
            '{NOTHING_WRONG}; 1 item(s) {DIFFER_FROM_DECLARED}: forge',
            id='a-clean-check-names-the-drift-and-not-the-unmeasurable',
        ),
    ],
)
def test_the_closing_line_names_both_halves(lens: Lens, found: dict[str, list[Change] | None], line: str) -> None:
    """Always printed, and worded for the run that found nothing: a converged `check`
    that stays silent about drift reads as a machine with nothing to apply."""
    results = [
        ResourceResult(address, ResourceVerdict.ISSUE, 'unreadable', lens=lens)
        if changes is None
        else reconcile.from_changes(address, changes, 'all installed', lens)
        for address, changes in found.items()
    ]

    assert reconcile.verdict_line(results, lens) == line.format(**{phrase.name: phrase for phrase in output.Phrase})


# ─────────────────────────────────────────────────────────────────────────────
# The closing summary block
# ─────────────────────────────────────────────────────────────────────────────


def test_the_summary_repeats_what_was_found_then_the_checkout_then_the_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """A recap worded afresh makes the reader compare phrasings to decide whether it
    is the same finding. Printed under the verdict sentence, the checkout row read
    as a continuation of it."""
    monkeypatch.setenv('DOTFILES_DIR', str(git_checkout(tmp_path / 'dotfiles', {'install/packages.yml': ''})))
    results = [
        ResourceResult('auth', ResourceVerdict.ISSUE, 'however the fold worded it', lens=Lens.CHECK, attention=3),
        ResourceResult('symlinks', ResourceVerdict.CONVERGED, '144 in place', lens=Lens.CHECK),
    ]

    reconcile.report_summary(results, Lens.CHECK, 'archlinux')

    said = ' '.join(capsys.readouterr().out.split())
    assert said.startswith('check summary ─')
    assert 'symlinks' not in said
    assert said.index('auth however the fold worded it') < said.index('tracking no upstream branch') < said.index('✗ archlinux')


def test_a_box_with_no_clone_names_the_engine_version_it_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    monkeypatch.setenv('DOTFILES_DIR', str(tmp_path))

    reconcile.report_summary([], Lens.CHECK, 'archlinux')

    assert f'dotfiles {installed_engine.version()}, with its base inside it' in ' '.join(capsys.readouterr().out.split())
