"""Running a subprocess: what comes back, and what never raises.

`processes.run` is the door this package starts a child through, so a crash here is
a crash in whatever stage happened to call it. The rule it enforces is a shell's:
a command that cannot be executed is an exit code, not an exception.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from dotfiles import redaction
from dotfiles.logging import bound
from dotfiles.processes import NOT_FOUND
from dotfiles.processes import TIMED_OUT
from dotfiles.processes import Output
from dotfiles.processes import run

# Assembled at runtime, because GitHub push protection blocks a literal with a real token's shape.
TOKEN = 'gh' + 'p_' + 'A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8'


def logged(caplog: pytest.LogCaptureFixture) -> list[dict]:
    """Every `ran` line this test produced, as the fields it carries.

    Off `record.msg`, which is where `wrap_for_formatter` leaves the whole event
    dict — structlog hands stdlib one positional argument rather than setting an
    attribute per key, so `getattr(record, 'argv')` finds nothing.
    """
    return [record.msg for record in caplog.records if isinstance(record.msg, dict) and record.msg.get('event') == 'ran']


@pytest.mark.parametrize('output', list(Output))
def test_a_command_that_cannot_start_is_an_exit_code_that_names_it_and_reaches_the_log(
    output: Output, caplog: pytest.LogCaptureFixture
) -> None:
    """Each Output mode takes a different subprocess path. A symlink pass on a container
    with no compositor reaches `hyprctl` through one of them."""
    with caplog.at_level('DEBUG'):
        completed = run(['no-such-program', 'reload'], output=output)

    assert (completed.returncode, completed.ok) == (NOT_FOUND, False)
    assert 'no-such-program' in completed.transcript
    assert [line['returncode'] for line in logged(caplog)] == [NOT_FOUND]


@pytest.mark.parametrize(
    ('output', 'answer', 'transcript'),
    [(Output.QUIET, 'answer', {'answer', 'noise'}), (Output.STREAM, '', {'answer', 'noise'}), (Output.DATA, '', set())],
)
def test_only_a_quiet_run_offers_an_answer_and_it_holds_stdout_alone(output: Output, answer: str, transcript: set[str]) -> None:
    """A parser reads `stdout`. brew writes its auto-update progress to stderr, and read
    from the merged transcript a progress mark is one more outdated package. STREAM
    merges the two, so it offers no answer rather than a wrong one."""
    said = run(['sh', '-c', 'echo answer; echo noise >&2'], output=output)

    assert said.stdout.strip() == answer
    assert set(said.transcript.split()) == transcript


def test_a_child_is_given_a_directory_and_the_inherited_environment_with_the_additions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv('INHERITED', 'from-the-shell')

    said = run(['sh', '-c', 'echo "$INHERITED $ADDED"; pwd -P'], cwd=tmp_path, env={'ADDED': 'by-the-caller'}, output=Output.QUIET)

    assert said.stdout.splitlines() == ['from-the-shell by-the-caller', str(tmp_path.resolve())]


def test_git_answers_github_from_the_token_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    """A box with no `gh` and no git config still clones a private repo."""
    monkeypatch.setenv('GITHUB_TOKEN', TOKEN)
    monkeypatch.setenv('GIT_CONFIG_GLOBAL', '/dev/null')
    monkeypatch.setenv('GIT_CONFIG_NOSYSTEM', '1')
    monkeypatch.setenv('GIT_TERMINAL_PROMPT', '0')
    asked = run(['git', 'credential', 'fill'], output=Output.QUIET, stdin_text='protocol=https\nhost=github.com\n\n')
    assert f'password={TOKEN}' in asked.stdout.splitlines()


@pytest.mark.parametrize('output', [Output.QUIET, Output.DATA])
def test_a_command_that_will_not_answer_is_a_timeout_rather_than_a_hang(output: Output) -> None:
    """The binary being run is whatever a declaration names, and a GUI blocks on its
    event loop until a person closes a window. The scheduled check has no person."""
    completed = run(['sleep', '5'], output=output, timeout=0.1)

    assert (completed.returncode, completed.ok) == (TIMED_OUT, False)
    assert 'sleep' in completed.transcript


def test_streaming_refuses_a_deadline() -> None:
    """The reader loop would not observe one, so it is refused rather than ignored."""
    with pytest.raises(ValueError, match='no deadline'):
        run(['echo', 'hi'], output=Output.STREAM, timeout=1)


@pytest.fixture
def typed_ahead(tmp_path: Path) -> Iterator[None]:
    """Bytes waiting on this process's own descriptor 0, which is what a child inherits."""
    waiting = tmp_path / 'typed'
    waiting.write_text('2\n')
    kept, typed = os.dup(0), os.open(waiting, os.O_RDONLY)
    os.dup2(typed, 0)
    os.close(typed)
    yield
    os.dup2(kept, 0)
    os.close(kept)


@pytest.mark.parametrize('output', list(Output))
def test_no_child_reads_what_is_waiting_on_the_callers_stdin(output: Output, typed_ahead: None, tmp_path: Path) -> None:
    """`yay -S --noconfirm` still opens a provider menu when a name has several AUR
    candidates, and the menu reads its answer from stdin. End of input takes the listed
    default, where a terminal would block with nobody watching."""
    heard = tmp_path / 'heard'

    assert run(['sh', '-c', 'cat > "$1"', 'sh', str(heard)], output=output).ok

    assert heard.read_text() == ''


@pytest.mark.parametrize(
    ('command', 'kept'),
    [
        pytest.param(['printf', 'v1.2'], {'answer': 'v1.2'}, id='a short answer is kept'),
        pytest.param(['printf', '%01000d', '0'], {}, id='a long answer is not'),
        pytest.param(['printf', 'shhh', '--token'], {}, id='nor one a credential was asked for'),
        pytest.param(['sh', '-c', 'echo why >&2; exit 3'], {'returncode': 3, 'transcript': 'why\n'}, id='a failure keeps its transcript'),
    ],
)
def test_the_run_log_holds_each_command_and_what_a_reader_needs_of_its_output(
    command: list[str], kept: dict, caplog: pytest.LogCaptureFixture
) -> None:
    """A successful `apt-get install` is thousands of lines that nobody reads, and a
    failure is what the stream exists for. A command run for one resource names it, and the next does not."""
    with caplog.at_level('DEBUG'):
        with bound(resource='packages'):
            run(command, output=Output.QUIET)
        run(['true'], output=Output.QUIET)

    line, after = logged(caplog)
    assert (line.get('resource'), after.get('resource')) == ('packages', None)
    assert line['seconds'] >= 0
    said = {name: line[name] for name in ('argv', 'returncode', 'answer', 'transcript') if name in line}
    assert said == {'argv': command, 'returncode': 0, **kept}


@pytest.mark.parametrize('ending', ['', '; exit 1'], ids=['answer', 'transcript'])
def test_a_token_is_masked_wherever_the_run_log_would_carry_it(ending: str, caplog: pytest.LogCaptureFixture) -> None:
    """The run log leaves the machine, and a token reaches it as an argument, as an
    answer, or in what a failed command said."""
    with caplog.at_level('DEBUG'):
        run(['sh', '-c', f'echo {TOKEN}{ending}'], output=Output.QUIET)

    assert TOKEN not in caplog.text
    assert caplog.text.count(redaction.SECRET_MASK) == 2
