"""The run record survives being written and read back.

Every field a report verb will read has to round-trip, because a record that
loses one is only discovered by the report that needed it, long after the run it
described. These land before anything writes records so the format is settled
while it is still free to change.
"""

import datetime as dt
import importlib
import json

import derivations
import pytest

from dotfiles import paths
from dotfiles import runs
from dotfiles.resources import OutcomeStatus
from dotfiles.resources import Verdict

HOST = 'thisbox'
"""Who the box running the suite claims to be, so no desk's real hostname reaches a path here."""


@pytest.fixture
def runs_dir(tmp_path, monkeypatch):
    """The directory `$XDG_STATE_HOME` puts records in, so `paths` and the fixture agree.

    `runs.latest()` with no argument reads `paths.RUNS_DIR`. A fixture that
    invented a path would leave it answering about another place.
    """
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'state'))
    derivations.rerun(monkeypatch, hostname=HOST)
    paths.RUNS_DIR.mkdir(parents=True)
    return paths.RUNS_DIR


def timed(**steps) -> runs.Timing:
    stopwatch = runs.Stopwatch()
    for name in steps:
        with stopwatch.step(name):
            pass
    return stopwatch.finish()


def a_run(machine='macos-personal-workstation', verb='apply', host=None) -> runs.RunRecord:
    """Verdicts and actions spelled by the enums the writer serializes, never by
    hand. A fixture typing its own words agrees with whatever it typed, so the
    shape the writer emits is the one thing a record built here cannot check —
    which is why every property read off `action` is pinned in
    `tests/cli/test_sinks.py` instead, against records `sinks.record` produced.

    `host` is explicit rather than left to default, because the default is the
    real hostname of whatever box runs the suite — which put `archlinux` in the
    filenames these tests assert on.
    """
    record = runs.start(runs.begin(machine, verb, host=machine if host is None else host), flags={'skip': ['system']})
    record.record_outcome('packages/github/fzf', str(Verdict.STALE), str(OutcomeStatus.DONE), timed(observe=1, fetch=1, act=1))
    record.record_outcome('symlinks', runs.EXAMINED, str(runs.Intention.OBSERVED), timed(observe=1))
    record.record_issue('packages/github/yq', 'checksum', 'no checksum published')
    return runs.finish(record)


class TestRoundTrip:
    def test_every_field_survives_being_written_and_read(self, runs_dir):
        written = a_run()
        recovered = runs.read(runs.write(written, runs_dir))

        assert recovered == written

    def test_the_record_is_plain_json_anything_can_read(self, runs_dir):
        path = runs.write(a_run(), runs_dir)
        payload = json.loads(path.read_text())

        assert payload['schema'] == runs.SCHEMA
        assert payload['outcomes'][0]['timing']['steps']['fetch'] >= 0

    def test_a_pre_4_record_is_read_through_its_old_spelling(self, runs_dir):
        """`phases` became `steps` at schema 4, and a rename is the one schema
        change a default cannot absorb: the retired key reaches the constructor and
        raises, where a merely-absent field would take its default. The fleet's
        pre-4 records must stay readable.
        """
        path = runs.write(a_run(), runs_dir)
        payload = json.loads(path.read_text())
        payload['schema'] = 3
        payload['outcomes'][0]['timing']['phases'] = payload['outcomes'][0]['timing'].pop('steps')
        path.write_text(json.dumps(payload))

        recovered = runs.read(path)

        assert recovered.outcomes[0].timing.steps['fetch'] >= 0

    def test_every_outcome_carries_a_step_breakdown(self, runs_dir):
        """A resource that lands untimed drops silently out of every duration
        report, so the record is the place to catch it."""
        recovered = runs.read(runs.write(a_run(), runs_dir))

        for outcome in recovered.outcomes:
            assert outcome.timing.started_at
            assert outcome.timing.steps, f'{outcome.address} recorded no steps'
            assert set(outcome.timing.steps) <= set(runs.STEPS)

    def test_an_outcome_cannot_be_recorded_without_a_timing(self):
        record = runs.start(runs.begin('m', 'apply'))
        with pytest.raises(TypeError):
            record.record_outcome('packages/github/fzf', str(Verdict.MATCHED), 'planned')  # type: ignore[call-arg]

    def test_why_a_failure_failed_survives_the_round_trip(self, runs_dir):
        """The record is what leaves the machine when an offline install goes
        wrong, so a failure whose reason lives only in the console is a record
        that cannot answer the one question it was uploaded for."""
        record = runs.start(runs.begin('m', 'apply'))
        record.record_outcome(
            'packages/ghrelease/win32yank',
            str(Verdict.MISSING),
            str(OutcomeStatus.FAILED),
            timed(act=1),
            'checksum mismatch',
        )

        recovered = runs.read(runs.write(runs.finish(record), runs_dir))
        assert recovered.outcomes[0].message == 'checksum mismatch'

    def test_an_unknown_step_is_refused_rather_than_recorded(self):
        with pytest.raises(ValueError, match='unknown step'), runs.Stopwatch().step('sprint'):
            pass

    def test_re_entering_a_step_adds_to_it(self):
        """One item fetching several assets should report fetching once."""
        stopwatch = runs.Stopwatch()
        with stopwatch.step('fetch'):
            pass
        first = stopwatch.steps['fetch']
        with stopwatch.step('fetch'):
            pass

        assert stopwatch.steps['fetch'] > first
        assert list(stopwatch.finish().steps) == ['fetch']


class TestSpan:
    def test_the_run_is_as_long_as_the_caller_says_it_was(self):
        """A record assembled from an event stream is assembled once the run is
        over, so measuring from here times the walk over an already-collected list
        — which is how an apply that installed 112 things recorded 0.0003s."""
        began = dt.datetime.now(dt.UTC) - dt.timedelta(minutes=4)
        record = runs.finish(runs.start(runs.begin('m', 'apply', began)))

        assert record.duration_seconds > 200

    def test_the_file_is_named_after_the_start_not_the_finish(self, runs_dir):
        began = dt.datetime(2026, 8, 10, 14, 0, 0, tzinfo=dt.UTC)
        identity = runs.begin('wsl-work-workstation', 'apply', began, host='box-a')
        path = runs.write(runs.finish(runs.start(identity)), runs_dir)

        assert path.stem == '20260810T140000Z-box-a-apply'


class TestCaller:
    def test_a_run_a_session_started_carries_its_trace_session_and_flow(self, runs_dir, monkeypatch):
        """The log shipper files the record under the `traceparent` it finds in the
        file, and a reader joins on `flow_id` and `session_id` without parsing a
        header."""
        flow = '4bf92f3577b34da6a3ce929d0e0e4736'
        monkeypatch.setenv('TRACEPARENT', f'00-{flow}-00f067aa0ba902b7-01')
        monkeypatch.setenv('BAGGAGE', f'other=1, fleet.flow.id={flow};origin=queue')
        monkeypatch.setenv('CLAUDE_CODE_SESSION_ID', 's-1')

        payload = json.loads(runs.write(a_run(), runs_dir).read_text())

        assert {key: payload[key] for key in ('traceparent', 'baggage', 'flow_id', 'session_id')} == {
            'traceparent': f'00-{flow}-00f067aa0ba902b7-01',
            'baggage': f'other=1, fleet.flow.id={flow};origin=queue',
            'flow_id': flow,
            'session_id': 's-1',
        }


class TestWhereRecordsLand:
    """The destination an unargued `write` resolves, which nothing else measures.

    Every other test here hands `write` a directory, so the default was covered
    only by the constant being read correctly at import. A record found loose in
    the checkout is the failure that made this worth pinning: whatever put it
    there, a record inside the repo is committable, and `dotfiles report` reads
    the state directory and would never find it.
    """

    def test_records_live_outside_the_checkout(self):
        assert paths.RUNS_DIR.is_relative_to(paths.STATE_HOME)
        assert not paths.STATE_HOME.is_relative_to(paths.REPO_ROOT)

    def test_the_default_destination_follows_xdg_state_home(self, tmp_path, monkeypatch):
        """Through the environment variable rather than the constant, because a
        path assembled at import is exactly what a monkeypatched `RUNS_DIR` would
        stop testing."""
        monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path))
        importlib.reload(paths)
        try:
            written = runs.write(a_run())
            assert written.parent == tmp_path / 'dotfiles' / 'runs'
        finally:
            monkeypatch.undo()
            importlib.reload(paths)


class TestListing:
    def test_runs_come_back_newest_first(self, runs_dir):
        for index in range(3):
            record = a_run()
            record.started_at = f'2026-08-0{index + 1}T00:00:00Z'
            runs.write(record, runs_dir)

        listed = runs.list_runs(runs_dir)
        assert [path.stem.split('-')[0] for path in listed] == ['20260803T000000Z', '20260802T000000Z', '20260801T000000Z']

    def test_a_record_written_before_the_host_field_still_names_its_machine(self, runs_dir):
        """A pre-schema-3 record carries no host, so `box` falls back to the manifest."""
        record = a_run()
        record.host = ''
        written = runs.write(record, runs_dir)

        assert runs.read(written).box == 'macos-personal-workstation'

    def test_filtering_by_verb(self, runs_dir):
        runs.write(a_run(verb='apply'), runs_dir)
        record = a_run(verb='check')
        record.started_at = '2026-08-01T00:00:00Z'
        runs.write(record, runs_dir)

        assert [runs.read(path).verb for path in runs.list_runs(runs_dir, verb='check')] == ['check']

    def test_latest_is_the_newest_record(self, runs_dir):
        older = a_run()
        older.started_at = '2026-08-01T00:00:00Z'
        runs.write(older, runs_dir)
        newest = runs.write(a_run(), runs_dir)

        assert runs.latest() == newest
