"""Reading a run's debug stream back, and asking which runs left one.

`tests/cli/test_logs_follow.py` holds a stream that is still being written.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from runlogs import ran
from runlogs import stream
from typer.testing import CliRunner

from dotfiles.main import app

runner = CliRunner()


@pytest.fixture
def three_runs(runs_dir: Path) -> dict[str, Path]:
    """The newest one opened its log and wrote nothing, and the oldest one's file was written last."""
    recorded = {
        'silent': stream(runs_dir, '20260815T120000Z'),
        'newer': stream(runs_dir, '20260815T110000Z', ran('go install', run_id='444455556666')),
        'older': stream(runs_dir, '20260815T100000Z', ran('git status', run_id='111122223333')),
    }
    for written_at, path in enumerate(recorded.values()):
        os.utime(path, (written_at, written_at))
    return recorded


@pytest.mark.parametrize(
    ('extra', 'first'), [([], 0), (['--limit', '1'], 1), (['--limit', '0'], 2), (['--limit', '9'], 0)], ids=['all', 'one', 'none', 'more']
)
def test_a_stream_is_passed_through_one_object_a_line_from_its_newest_end(runs_dir: Path, extra: list[str], first: int) -> None:
    """The long argument is there because a console would wrap it, and a wrapped line parses as nothing."""
    entries = [ran('go install github.com/x/' + 'y' * 90, returncode=0, seconds=5.8), ran('git status', returncode=1)]
    stream(runs_dir, '20260815T100000Z', *entries)

    result = runner.invoke(app, ['logs', 'show', '--json', *extra])

    assert result.exit_code == 0
    assert [json.loads(line) for line in result.stdout.splitlines()] == entries[first:]


def test_a_rendered_line_keeps_what_the_entry_said_and_a_half_written_one_is_shown(runs_dir: Path) -> None:
    """Rich reads `[abc]` as a style, and a live run's last line is routinely cut short."""
    entries = (
        ran('eza -1 [abc] --color', returncode=7, seconds=1.25),
        {'event': 'measured', 'logger': 'engine', 'resource': 'packages', 'seconds': 0.369, 'changes': 5},
    )
    path = stream(runs_dir, '20260815T100000Z', *entries)
    with path.open('a') as handle:
        handle.write('{"argv": ["go", "inst')

    result = runner.invoke(app, ['logs', 'show'])

    assert result.exit_code == 0
    command, measured, cut_short = result.stdout.splitlines()
    assert 'eza -1 [abc] --color' in command
    assert '1.250' in command
    assert command.split()[-1] == '7'
    assert 'changes=5' in measured
    assert measured.count('0.369') == 1
    assert cut_short == '{"argv": ["go", "inst'


@pytest.mark.parametrize(('extra', 'kept'), [([], 3), (['--limit', '2'], 2), (['--limit', '0'], 0)], ids=['every-run', 'two', 'none'])
def test_a_listing_is_newest_first_by_name_and_carries_both_of_a_runs_identifiers(
    three_runs: dict[str, Path], extra: list[str], kept: int
) -> None:
    ids = {'silent': '', 'newer': '444455556666', 'older': '111122223333'}
    wanted = [{'stem': path.stem, 'run_id': ids[key], 'bytes': path.stat().st_size, 'path': str(path)} for key, path in three_runs.items()]

    listed = runner.invoke(app, ['logs', 'list', '--json', *extra])
    rendered = runner.invoke(app, ['logs', 'list', *extra])

    assert (listed.exit_code, rendered.exit_code) == (0, 0)
    assert json.loads(listed.stdout) == wanted[:kept]
    assert [line.split()[1] for line in rendered.stdout.splitlines()] == [row['stem'] for row in wanted[:kept]]


@pytest.mark.parametrize(
    ('identifier', 'expected', 'code'),
    [(None, 'silent', 0), ('20260815T10', 'older', 0), ('4444', 'newer', 0), ('nosuchrun', '', 2), ('202608', '', 2)],
    ids=['newest', 'by-stem', 'by-run-id', 'no-match', 'ambiguous'],
)
def test_the_path_verb_answers_with_one_bare_path_on_stdout(
    three_runs: dict[str, Path], identifier: str | None, expected: str, code: int
) -> None:
    result = runner.invoke(app, ['logs', 'path', *([] if identifier is None else [identifier])])

    assert result.exit_code == code
    assert result.stdout.strip() == (str(three_runs[expected]) if expected else '')


@pytest.mark.parametrize('verb', ['list', 'path', 'show'])
def test_a_box_that_has_recorded_nothing_exits_three_with_nothing_on_stdout(runs_dir: Path, verb: str) -> None:
    result = runner.invoke(app, ['logs', verb])

    assert result.exit_code == 3
    assert result.stdout == ''
