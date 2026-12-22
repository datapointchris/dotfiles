"""Following a stream that a run is still writing.

`logs show --follow` polls, so its one input besides the directory is the clock.
A fake `time.sleep` is where a test opens the next run's file between two polls,
and where it ends the follow with the interrupt a person types.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
from runlogs import ran
from runlogs import stream
from typer.testing import CliRunner

from dotfiles.commands import logs
from dotfiles.main import app


def follow(monkeypatch: pytest.MonkeyPatch, on_poll: dict[int, Callable[[], object]], *argv: str):
    """`logs show --follow`, running each callable at the poll it is filed under and interrupted three polls after the last."""
    polls: list[float] = []

    def sleep(seconds: float) -> None:
        polls.append(seconds)
        on_poll.get(len(polls), lambda: None)()
        if len(polls) == max(on_poll) + 3:
            raise KeyboardInterrupt

    monkeypatch.setattr(logs.time, 'sleep', sleep)
    return CliRunner().invoke(app, ['logs', 'show', '--follow', *argv])


@pytest.mark.parametrize('as_json', [False, True], ids=['console', 'json'])
def test_a_pane_waits_for_the_first_run_and_names_each_one_unless_the_stream_has_to_parse(
    runs_dir: Path, monkeypatch: pytest.MonkeyPatch, as_json: bool
) -> None:
    first, second = ran('git status'), ran('go install')
    opened: list[Path] = []

    result = follow(
        monkeypatch,
        {
            2: lambda: opened.append(stream(runs_dir, '20260815T160000Z', first)),
            4: lambda: opened.append(stream(runs_dir, '20260815T170000Z', second)),
        },
        *(['--json'] if as_json else []),
    )

    assert result.exit_code == 0
    if as_json:
        assert [json.loads(line) for line in result.stdout.splitlines() if line] == [first, second]
    else:
        said = [result.stdout.index(text) for text in (opened[0].stem, 'git status', opened[1].stem, 'go install')]
        assert said == sorted(said)


@pytest.mark.parametrize(('limit', 'opens_on'), [('1', 1), ('0', 0)], ids=['the-newest-line', 'only-what-happens-next'])
def test_a_limit_bounds_what_a_named_run_opens_on_and_not_the_run_it_moves_to(
    runs_dir: Path, monkeypatch: pytest.MonkeyPatch, limit: str, opens_on: int
) -> None:
    """`--limit` is `tail -n N -F`: N once, at the opening. The next run is there from the start, so only the name picks the older one."""
    older = [ran('git status'), ran('go install')]
    newer = [ran(f'step {index}') for index in range(3)]
    stream(runs_dir, '20260815T170000Z', *older)
    stream(runs_dir, '20260815T180000Z', *newer)

    result = follow(monkeypatch, {1: lambda: None}, '20260815T17', '--limit', limit, '--json')

    assert result.exit_code == 0
    assert [json.loads(line) for line in result.stdout.splitlines() if line] == [*older[len(older) - opens_on :], *newer]
