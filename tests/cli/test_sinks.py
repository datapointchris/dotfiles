"""Turning a run's events into the record `dotfiles report` reads.

Recording works because it is one more reader of a stream that yields values. A
reader that called the walk and printed on the way past would leave `runs.py`
with nothing to record.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest

from dotfiles import logging as log
from dotfiles import runs
from dotfiles import sinks
from dotfiles.event import Event
from dotfiles.event import Refusal
from dotfiles.event import Summary
from dotfiles.plan import Stage
from dotfiles.resources import Change
from dotfiles.resources import Outcome
from dotfiles.resources import OutcomeStatus
from dotfiles.resources import Repair
from dotfiles.resources import Verdict
from dotfiles.results import ResourceVerdict

IDENTITY = runs.Identity(
    id='abc123abc123', machine='linux-lxc-server', verb='apply', started=dt.datetime(2026, 8, 9, 0, 0, 0, tzinfo=dt.UTC)
)

PLANNED = Change('packages', Stage.TOOLS, 'zk', Verdict.MISSING, repair=Repair.AUTOMATIC)
UNMEASURABLE = Change('packages', Stage.TOOLS, 'fd', Verdict.UNKNOWN, repair=Repair.NONE)
BY_HAND = Change('env', Stage.ENVIRONMENT, 'FRESHRSS_URL', Verdict.MISSING, repair=Repair.BY_HAND, advice='set FRESHRSS_URL')

MEASURED = Event('packages', Summary('all installed'), timing=runs.Timing(started_at='2026-08-09T00:00:00Z', duration_seconds=0.44))


def test_a_record_says_what_was_decided_what_was_done_and_what_it_cost(tmp_path: Path) -> None:
    """The record crosses machines as a file, so it is read back before it is
    asserted on. A failed write is an outcome and an issue both: `issues` holding
    refusals alone sent a failed install to the fleet as a run where nothing had
    gone wrong. Time belongs to the resource, because an inventory is one query per
    manager, and a decision nobody clocked is a measured zero."""
    written = sinks.record(
        [
            Event('packages', PLANNED),
            Event('packages', UNMEASURABLE),
            Event('env', BY_HAND),
            MEASURED,
            Event('packages', Outcome(PLANNED, OutcomeStatus.FAILED, 'checksum mismatch')),
            Event('symlinks', Refusal('could not be examined')),
        ],
        IDENTITY,
    )

    stored = runs.read(runs.write(written, runs_dir=tmp_path))

    assert stored == written
    assert [(one.address, one.verdict, one.action, one.message, one.timing.duration_seconds) for one in stored.outcomes] == [
        ('packages/zk', 'missing', 'planned', '', 0.0),
        ('packages/fd', 'unknown', 'unmeasured', '', 0.0),
        ('env/FRESHRSS_URL', 'missing', 'declined', '', 0.0),
        ('packages', 'examined', 'observed', '', 0.44),
        ('packages/zk', 'missing', 'failed', 'checksum mismatch', 0.0),
    ]
    assert [(issue.address, issue.kind, issue.message) for issue in stored.issues] == [
        ('packages', 'failed', 'zk: checksum mismatch'),
        ('symlinks', 'refused', 'could not be examined'),
    ]


@pytest.mark.parametrize(
    ('events', 'verdict'),
    [
        pytest.param(
            [MEASURED, Event('packages', UNMEASURABLE)], ResourceVerdict.CONVERGED, id='nothing-differs-that-anyone-could-measure'
        ),
        pytest.param([MEASURED, Event('packages', PLANNED)], ResourceVerdict.DRIFT, id='apply-would-repair-it'),
        pytest.param([Event('packages', Outcome(PLANNED, OutcomeStatus.DONE))], ResourceVerdict.DRIFT, id='apply-repaired-it'),
        pytest.param([Event('packages', PLANNED), Event('env', BY_HAND)], ResourceVerdict.ISSUE, id='only-a-person-can-repair-one-of-them'),
        pytest.param([Event('packages', Refusal('no pacman'))], ResourceVerdict.ISSUE, id='a-resource-could-not-be-examined'),
    ],
)
def test_a_record_is_graded_by_what_the_run_found(events: list[Event], verdict: ResourceVerdict) -> None:
    """What the run found, never what it left behind, so an apply that fixed two
    things found a machine that differed. Built through `sinks.record`, because the
    grade reads `action` and `sinks` is the only thing that writes one."""
    assert sinks.record(events, IDENTITY).verdict is verdict


def test_the_three_action_sets_partition_the_vocabulary() -> None:
    """Adding an `Intention` or an `OutcomeStatus` fails this, and the message
    says which set it is missing from. A subset assertion cannot: both sides
    derive from the same enums, so nothing it can produce is ever outside."""
    written = {str(word) for word in runs.Intention} | {str(status) for status in OutcomeStatus}
    graded = runs.UNREPAIRABLE | runs.REPAIRABLE | runs.NEUTRAL

    assert written - graded == set(), 'these grade nothing, so a run carrying one reports converged'
    assert graded - written == set(), 'these are graded and no writer produces them'
    assert set() == runs.UNREPAIRABLE & runs.REPAIRABLE
    assert set() == runs.NEUTRAL & (runs.UNREPAIRABLE | runs.REPAIRABLE)


def test_the_log_and_the_record_are_one_run_under_two_extensions(runs_dir: Path) -> None:
    """Opened at the start, written at the end, and they have to meet. Nothing
    reconciles them afterwards — an id minted at either end would file half a run
    under a name the other half never used."""
    sinks.open_log(IDENTITY)
    log.get_logger('test').debug('something happened')
    written = sinks.keep([Event('packages', PLANNED)], IDENTITY)

    assert written is not None
    assert json.loads(written.read_text())['id'] == IDENTITY.id
    assert json.loads(written.with_suffix('.jsonl').read_text().splitlines()[0])['run_id'] == IDENTITY.id


def test_a_state_directory_that_cannot_be_written_does_not_fail_the_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`$XDG_STATE_HOME` is read-only in more containers than it should be, and that
    is no reason for a verb to fail a question it can answer. A file where the
    directory should be refuses the write for every user, root included."""
    blocked = tmp_path / 'state'
    blocked.write_text('')
    monkeypatch.setenv('XDG_STATE_HOME', str(blocked))

    sinks.open_log(IDENTITY)

    assert sinks.keep([Event('packages', PLANNED)], IDENTITY) is None
