"""What `report` says of the runs on this box, read from records that the real writer serialized.

`tests/matrix/test_report_bundle_network.py` holds how a run is found, what each
verb does with an empty store or an unreadable record, and what ends a streak.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest
from runlogs import MACHINE
from runlogs import ran
from typer.testing import CliRunner

from dotfiles import runs
from dotfiles import sinks
from dotfiles.commands import report
from dotfiles.event import Event
from dotfiles.event import Refusal
from dotfiles.main import app
from dotfiles.output import Phrase
from dotfiles.plan import Stage
from dotfiles.providers import Kind
from dotfiles.resources import Change
from dotfiles.resources import Outcome
from dotfiles.resources import OutcomeStatus
from dotfiles.resources import Repair
from dotfiles.resources import Verdict

runner = CliRunner()


def change(resource: str, item: str, verdict: Verdict = Verdict.MISSING) -> Change:
    return Change(resource, Stage.TOOLS, item, verdict, repair=Repair.AUTOMATIC)


def by_hand(item: str) -> Change:
    return Change('env', Stage.ENVIRONMENT, item, Verdict.MISSING, repair=Repair.BY_HAND, advice=f'set {item}')


def recorded(runs_dir: Path, *events: Event, verb: str = 'apply') -> Path:
    identity = runs.Identity(id='abc123abc123', machine=MACHINE, verb=verb, started=dt.datetime(2026, 8, 10, tzinfo=dt.UTC))
    return runs.write(sinks.record(events, identity), runs_dir=runs_dir)


UNSET = ('LOGIN', 'PASSWORD', 'PORT', 'TOKEN', 'URL')
LISTED = {
    'converged': ('check', [Event('packages', change('packages', 'zk', Verdict.MATCHED))], 'converged', [], [], 'ok'),
    'drift-that-an-apply-repairs': ('plan', [Event('packages', change('packages', 'zk'))], 'drift', [], [], 'ok'),
    'what-only-a-person-can-set': (
        'check',
        [Event('env', by_hand(name)) for name in reversed(UNSET)],
        'issue',
        [],
        [f'env/{name}' for name in UNSET],
        f'5 {Phrase.NEED_ATTENTION}: env/LOGIN, env/PASSWORD, env/PORT',
    ),
    'every-kind-of-fault': (
        'apply',
        [
            Event('packages', Outcome(change('packages', 'zk'), OutcomeStatus.FAILED, 'pacman exited 1')),
            Event('packages', Refusal('pacman is not installed')),
            Event('plugins', Outcome(change('plugins', 'tpm'), OutcomeStatus.FAILED, 'git exited 128')),
            Event('plugins', Outcome(change('plugins', 'yazi'), OutcomeStatus.REFUSED, 'no git')),
            Event('symlinks', Refusal('no checkout')),
            Event('env', by_hand('URL')),
        ],
        'issue',
        ['packages', 'packages/zk', 'plugins/tpm', 'plugins/yazi', 'symlinks'],
        ['env/URL'],
        f'5 unconverged: packages, packages/zk, plugins/tpm; 1 {Phrase.NEED_ATTENTION}: env/URL',
    ),
}


@pytest.mark.parametrize(('verb', 'events', 'verdict', 'unconverged', 'attention', 'outcome'), LISTED.values(), ids=LISTED.keys())
def test_a_listed_run_names_each_fault_that_no_later_apply_clears_once(
    runs_dir: Path, verb: str, events: list[Event], verdict: str, unconverged: list[str], attention: list[str], outcome: str
) -> None:
    """A failed write is recorded at its resource and at its item, and a refused resource is recorded at the resource alone."""
    recorded(runs_dir, *events, verb=verb)

    (row,) = json.loads(runner.invoke(app, ['report', 'list', '--json']).stdout)

    assert (row['verdict'], row['outcome']) == (verdict, outcome)
    assert (row[report.UNCONVERGED_KIND], row[report.ATTENTION_KIND]) == (unconverged, attention)


def test_an_unreadable_record_keeps_a_row_of_the_same_shape_and_stops_no_lookup_by_id(runs_dir: Path) -> None:
    good = recorded(runs_dir, Event('env', by_hand('URL')), verb='check')
    broken = runs_dir / f'20260810T150000Z-{MACHINE}-check.json'
    broken.write_text('{"id": "abc')

    unreadable, readable = json.loads(runner.invoke(app, ['report', 'list', '--json']).stdout)
    shown = runner.invoke(app, ['report', 'show', 'abc123abc123'])

    assert (unreadable['run'], readable['run']) == (broken.stem, good.stem)
    assert set(unreadable) == set(readable)
    assert (unreadable[report.UNCONVERGED_KIND], unreadable[report.ATTENTION_KIND]) == ([], [])
    assert shown.exit_code == 0
    assert str(good) in shown.stdout
    assert broken.name in ''.join(shown.stderr.split())


def test_a_rendering_says_where_the_record_is_why_an_item_failed_and_where_the_time_went(runs_dir: Path) -> None:
    """A provider hands back a detail line for a success too, which would bury the ones that say why something failed."""
    written = recorded(
        runs_dir,
        Event('packages', Outcome(change('packages', 'zk'), OutcomeStatus.DONE, 'installed zk 0.14')),
        Event('packages', Outcome(change('packages', 'win32yank'), OutcomeStatus.FAILED, 'no asset for this platform')),
    )
    commands = (ran('git status', seconds=0.5), ran('go install', seconds=9.0))
    written.with_suffix('.jsonl').write_text(''.join(json.dumps(command) + '\n' for command in commands))

    said = runner.invoke(app, ['report', 'latest']).stdout

    assert said.splitlines()[0].endswith(str(runs.read(written).verdict))
    assert str(written) in said.splitlines()
    assert 'packages/zk' in said
    assert 'packages/win32yank: no asset for this platform' in said
    assert 'installed zk 0.14' not in said
    assert said.index('go install') < said.index('git status')
    assert 'dotfiles logs show abc123abc123' in said


def test_stats_ranks_what_is_slow_what_fails_most_and_what_the_newest_applies_keep_installing(runs_dir: Path) -> None:
    """`gone` was installed by three applies and left alone by the newest one, so it converged."""
    applies = (
        [('gone', 'done', '', 1.0)],
        [('gone', 'done', '', 1.0), ('zk', 'done', '', 1.0), *((name, 'failed', '', 0.5) for name in 'edcba')],
        [('gone', 'done', '', 1.0), ('zk', 'done', '', 7.0), ('b', 'failed', '', 0.5), ('held', 'skipped', '', 0.0)],
        [('zk', 'done', '', 1.0), ('held', 'skipped', '', 0.0)],
        [('zk', 'done', '', 1.0), ('held', 'skipped', '', 0.0), ('net', 'failed', str(Kind.DOWNLOAD_FAILED), 0.1)],
    )
    for day, items in enumerate(applies, start=1):
        started = f'2026-08-{day:02d}T00:00:00Z'
        outcomes = [
            runs.RunOutcome(f'packages/{name}', str(Verdict.MISSING), action, runs.Timing(started, seconds), kind=kind)
            for name, action, kind, seconds in items
        ]
        runs.write(runs.RunRecord(f'run{day}', MACHINE, 'apply', {}, started, outcomes=outcomes), runs_dir)

    document = json.loads(runner.invoke(app, ['report', 'stats', '--json']).stdout)
    tables = runner.invoke(app, ['report', 'stats'], env={'COLUMNS': '200'}).stdout

    assert list(document['durations'])[:3] == ['packages/zk', 'packages/gone', 'packages/b']
    assert document['durations']['packages/zk'] == {'runs': 4, 'total': 10.0, 'median': 1.0, 'slowest': 7.0}
    unnamed, network = document['failures_by_cause']
    assert (unnamed['cause'], unnamed['items']) == (report.CAUSE_NOT_RECORDED, 6)
    assert [(one['address'], one['items']) for one in unnamed['addresses']] == [
        (f'packages/{name}', 2 if name == 'b' else 1) for name in 'bacde'
    ]
    assert (network['cause'], network['items']) == (str(Kind.DOWNLOAD_FAILED), 1)
    assert document['unconverged'] == [{'address': 'packages/zk', 'applies': 4}]
    assert 'packages/b 2, packages/a 1, packages/c 1, +2' in tables
    assert (tables.count('packages/zk'), tables.count('packages/gone')) == (2, 1)
