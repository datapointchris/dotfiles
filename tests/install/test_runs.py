"""The run record survives being written and read back.

Every field a report verb reads has to round-trip, because a record that loses
one is only discovered by the report that needed it, long after the run it
described. `tests/matrix/test_report_bundle_network.py` drives `dotfiles report`,
which covers the listing, its filters and the records it cannot read.
"""

import datetime as dt
import json
import socket

import pytest

from dotfiles import runs
from dotfiles.providers import Kind
from dotfiles.resources import OutcomeStatus
from dotfiles.resources import Verdict

FLOW = '4bf92f3577b34da6a3ce929d0e0e4736'


def test_a_run_reads_back_whole_from_the_file_report_looks_for(home, monkeypatch):
    """Named for the box and the start, and holding who started the run and why its failure failed.

    The log shipper files the record under the `traceparent` it finds in the file,
    and a reader joins on `flow_id` and `session_id` without parsing a header.

    `socket.gethostname` is patched because no variable reaches it.
    """
    monkeypatch.setattr(socket, 'gethostname', lambda: 'box-a')
    monkeypatch.setenv('TRACEPARENT', f'00-{FLOW}-00f067aa0ba902b7-01')
    monkeypatch.setenv('BAGGAGE', f'other=1, fleet.flow.id={FLOW};origin=queue')
    monkeypatch.setenv('CLAUDE_CODE_SESSION_ID', 's-1')
    stopwatch = runs.Stopwatch()
    with stopwatch.step('fetch'):
        pass

    record = runs.start(runs.begin('wsl-work', 'apply', dt.datetime(2026, 8, 10, 14, tzinfo=dt.UTC)), flags={'skip': ['system']})
    failed = ('packages/ghrelease/win32yank', str(Verdict.MISSING), str(OutcomeStatus.FAILED))
    record.record_outcome(*failed, stopwatch.finish(), 'checksum mismatch', str(Kind.COMMAND_FAILED))
    record.record_issue('packages/github/yq', 'checksum', 'no checksum published')
    path = runs.write(runs.finish(record))

    written = json.loads(path.read_text())
    outcome = written['outcomes'][0]
    assert path == home / '.local' / 'state' / 'dotfiles' / 'runs' / '20260810T140000Z-box-a-apply.json'
    assert runs.read(path) == record
    assert {key: written[key] for key in ('machine', 'host', 'flags', 'traceparent', 'baggage', 'flow_id', 'session_id')} == {
        'machine': 'wsl-work',
        'host': 'box-a',
        'flags': {'skip': ['system']},
        'traceparent': f'00-{FLOW}-00f067aa0ba902b7-01',
        'baggage': f'other=1, fleet.flow.id={FLOW};origin=queue',
        'flow_id': FLOW,
        'session_id': 's-1',
    }
    assert written['duration_seconds'] > 200, 'measured from the start the caller gave, not from when the record was assembled'
    assert (outcome['address'], outcome['verdict'], outcome['action']) == failed
    assert (outcome['message'], outcome['kind']) == ('checksum mismatch', 'command-failed')
    assert outcome['timing']['started_at']
    assert list(outcome['timing']['steps']) == ['fetch']


def test_a_step_entered_twice_adds_up_and_one_the_record_does_not_know_is_refused():
    """One item fetching several assets reports fetching once."""
    stopwatch = runs.Stopwatch()
    with stopwatch.step('fetch'):
        pass
    first = stopwatch.steps['fetch']
    with stopwatch.step('fetch'):
        pass
    assert stopwatch.steps['fetch'] > first

    with pytest.raises(ValueError, match='sprint'), stopwatch.step('sprint'):
        pass
