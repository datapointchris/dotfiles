"""The line a timer run appends is what a log agent parses, so its shape is pinned here."""

import json
import stat
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from dotfiles import catalog
from dotfiles import profile as profiles
from dotfiles import timer_reports
from dotfiles.main import app
from dotfiles.providers import periodic_job
from dotfiles.providers import timers
from dotfiles.redaction import redacted
from dotfiles.resources import Repair
from dotfiles.resources import Verdict
from dotfiles.vocabulary import ExitCode


def timer(*argv: str) -> catalog.UserTimer:
    return catalog.UserTimer(name='probe', argv=argv, every='1h')


def test_a_run_records_its_outcome_summary_and_report_in_a_line_that_opens_with_its_timestamp(tmp_path):
    # In two halves, because push protection blocks a literal with a real token's shape.
    token = 'gh' + 'p_A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8'
    failed = timer_reports.run(timer('sh', '-c', 'echo partial; echo "$0 was refused" >&2; exit 4', token))
    refused = redacted(f'{token} was refused')
    assert (failed['outcome'], failed['exit_code'], failed['summary']) == ('fail', 4, refused)
    assert failed['report'] == {'stdout': 'partial\n', 'stderr': f'{refused}\n'}
    assert token not in json.dumps(failed), 'the line leaves the box'

    passed = timer_reports.run(timer('sh', '-c', 'echo \'{"summary": "3 tools checked", "failing": []}\''))
    assert (passed['outcome'], passed['timer'], passed['summary']) == ('pass', 'probe', '3 tools checked')
    assert passed['report'] == {'summary': '3 tools checked', 'failing': []}
    assert timer_reports.run(timer('sh', '-c', 'echo plain text'))['report'] == {}, 'a pass ships no stream it was not asked for'
    assert timer_reports.run(timer('sh', '-c', 'echo "sent note n1 as note/ab" >&2'))['summary'] == 'sent note n1 as note/ab'

    row = {'name': 'probe', 'argv': ['sh', '-c', 'echo "1 capture stays held" >&2; exit 4'], 'every': '1h', 'passing_exit_codes': [4]}
    waiting = timer_reports.run(catalog.UserTimer.from_mapping(row))
    assert (waiting['outcome'], waiting['exit_code'], waiting['summary']) == ('pass', 4, '1 capture stays held')

    path = timer_reports.record(passed, tmp_path)
    line = path.read_text().splitlines()[0]
    assert line.startswith('{"timestamp": "'), 'a file tailer tells files apart by their first bytes'
    assert json.loads(line) == passed


@pytest.fixture
def installed_probe(tmp_path: Path, fake_bin: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The probe row's units installed on a Linux box whose systemctl answers yes."""
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    monkeypatch.setattr(periodic_job, 'is_darwin', lambda: False)
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'state'))
    systemctl = fake_bin / 'systemctl'
    systemctl.write_text('#!/bin/sh\nexit 0\n')
    systemctl.chmod(systemctl.stat().st_mode | stat.S_IEXEC)
    assert timers.apply(timer('true')).ok
    return tmp_path / 'config' / 'systemd' / 'user'


def test_a_box_with_no_agent_hears_of_a_failing_run_from_check(installed_probe: Path) -> None:
    probe = timer('false')
    assert timers.observe(probe).verdict is Verdict.MATCHED

    timer_reports.record(timer_reports.run(probe))
    failing = timers.observe(probe)

    assert (failing.verdict, failing.repair, failing.advice) == (Verdict.STALE, Repair.BY_HAND, 'dotfiles timers run probe')
    assert 'failed: probe exited 1' in failing.detail


def test_an_overlay_s_rows_list_and_show_beside_each_newest_recorded_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The rows come from an overlay the profile names, as a unit's `timers run` reads them."""
    probe = timer('false')
    overlay = tmp_path / 'overlay'
    (overlay / 'install').mkdir(parents=True)
    (overlay / 'install' / 'system.yml').write_text(
        yaml.safe_dump(
            {
                'user_timers': [
                    {'name': 'probe', 'description': 'Fails', 'argv': ['false'], 'every': '1h'},
                    {'name': 'idle', 'description': 'Passes', 'argv': ['true'], 'every': '1d', 'at': '07:00'},
                ]
            }
        )
    )
    profiles.default_path().write_text(f'schema_version: 1\nmachine: box\nplatform: linux\noverlays: [{overlay}]\n')
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'state'))
    timer_reports.record(timer_reports.run(probe))
    newest = timer_reports.record(timer_reports.run(probe)).read_text().splitlines()[-1]

    shown = CliRunner().invoke(app, ['timers', 'show', 'probe', '--json'], catch_exceptions=False)
    listed = CliRunner().invoke(app, ['timers', 'list', '--json'], catch_exceptions=False)

    assert json.loads(shown.stdout) == {'name': 'probe', 'argv': ['false'], 'every': '1h', 'at': '', 'latest': json.loads(newest)}
    overlay_rows = [row for row in json.loads(listed.stdout) if row['name'] in {'idle', 'probe'}]
    assert [(row['name'], row['at'], row['latest'] and row['latest']['outcome']) for row in overlay_rows] == [
        ('idle', '07:00', None),
        ('probe', '', 'fail'),
    ]
    assert [CliRunner().invoke(app, ['timers', *argv]).exit_code for argv in (['list'], ['show', 'probe'], ['show', 'idle'])] == [0, 0, 0]
    assert CliRunner().invoke(app, ['timers', 'show', 'absent']).exit_code == ExitCode.USAGE


def test_a_timer_runs_while_an_overlay_names_a_tool_set_this_engine_predates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The update timer is what installs the newer engine, so composing the profile first would hold the box behind forever."""
    overlay = tmp_path / 'overlay'
    (overlay / 'install' / 'tool-sets').mkdir(parents=True)
    (overlay / 'install' / 'system.yml').write_text(
        yaml.safe_dump({'user_timers': [{'name': 'probe', 'description': 'Passes', 'argv': ['true'], 'every': '30m'}]})
    )
    (overlay / 'install' / 'tool-sets' / 'agent-box.yml').write_text('tool_sets: [only-a-newer-engine-declares]\n')
    profiles.default_path().write_text(f'schema_version: 1\nmachine: box\nplatform: linux\noverlays: [{overlay}]\ntool_sets: [agent-box]\n')
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'state'))

    ran = CliRunner().invoke(app, ['timers', 'run', 'probe', '--json'])

    assert ran.exit_code == ExitCode.CONVERGED, ran.output
    assert json.loads(ran.stdout)['outcome'] == 'pass'
    assert CliRunner().invoke(app, ['plan']).exit_code != ExitCode.CONVERGED, 'every other verb still refuses the profile'


def test_a_retired_row_leaves_its_units_and_check_names_them_with_the_removal(installed_probe: Path) -> None:
    (installed_probe / 'dotfiles-timer-retired.timer').write_text('[Timer]\n')

    assert timers.strays({'probe'}) == {'retired': timers.removal('retired')}
    assert 'systemctl --user disable --now dotfiles-timer-retired.timer' in timers.removal('retired')
