"""The console pair, asserted on what it can silently get wrong.

A color map keyed on a verdict's string raises `KeyError` at render time the day an
enum gains a member, while a run is already reporting something unusual. And the
stdout/stderr split is a machine contract: one diagnostic on stdout turns a `--json`
parse into a syntax error. `tests/matrix/test_env_identity.py` holds the split for a
whole run.
"""

from __future__ import annotations

import contextlib
import functools
import json
import os
import pty
from collections.abc import Callable

import pytest
from rich.segment import ControlType
from rich.text import Text

from dotfiles import logging
from dotfiles import output
from dotfiles.commands.render_declared_packages import use_color
from dotfiles.plan import Stage
from dotfiles.refusal import Refusal
from dotfiles.resources import Change
from dotfiles.resources import Examined
from dotfiles.resources import Repair
from dotfiles.resources import Verdict
from dotfiles.results import Lens
from dotfiles.results import ResourceResult
from dotfiles.results import ResourceVerdict


def a_change(**overrides) -> Change:
    """One stale package, which is the shape every renderer test starts from."""
    fields = {
        'resource': 'packages',
        'stage': Stage.ENVIRONMENT,
        'item': 'ripgrep',
        'verdict': Verdict.STALE,
        'repair': Repair.AUTOMATIC,
        'detail': 'behind',
    }
    return Change(**(fields | overrides))  # type: ignore[arg-type]


def test_every_verdict_has_a_color_a_mark_and_a_column_it_fits() -> None:
    """The maps are indexed on the verdict's string value, so a member added without an
    entry raises. A label wider than its column pushes the subject out of line on that
    row alone. `invalid` is a label that no enum holds, because `render_finding` writes it."""
    assert set(output.VERDICT_COLORS) == set(output.VERDICT_MARKS) == {str(verdict) for verdict in ResourceVerdict}
    assert set(output.CHANGE_COLORS) >= {str(verdict) for verdict in Verdict}
    assert max(len(label) for label in [*(str(verdict) for verdict in Verdict), 'invalid']) <= output.VERDICT_COLUMN
    assert output.MATCHED == str(Verdict.MATCHED) == str(output.Phrase.MATCHED)


def test_a_document_reaches_stdout_as_it_was_given(capsys: pytest.CaptureFixture) -> None:
    """Rich wraps at the terminal width, which puts a newline inside a JSON string, and it
    reads `[bold]` as markup. A wrapped `~/.env` line is a different file from the one that
    was asked for, and so is one with a newline added."""
    document = {'url': 'https://github.com/' + 'a' * 200, 'detail': 'matched [bold] literally'}
    body = 'OPENAI_API_KEY=' + 'x' * 200 + '\n'

    output.emit_json(document)
    written = capsys.readouterr()
    output.emit_text(body)

    assert (json.loads(written.out), written.err) == (document, '')
    assert capsys.readouterr().out == body


def test_every_diagnostic_goes_to_stderr(capsys: pytest.CaptureFixture) -> None:
    """A diagnostic on stdout is indistinguishable from data to the caller parsing it.
    `render_section` is an `apply`'s whole human report, whose stdout is the run record."""
    section = functools.partial(output.render_section, 'packages')
    renderers: tuple[Callable[[str], None], ...] = (section, output.error, output.success, output.warn, output.hint)

    for number, render in enumerate(renderers):
        render(f'line-{number}')

    written = capsys.readouterr()
    assert [f'line-{number}' in written.err for number in range(len(renderers))] == [True] * len(renderers)
    assert written.out == ''


@pytest.fixture
def console_at():
    """`logging.choose_console`, put back to its default afterwards."""
    yield logging.choose_console
    logging.choose_console()


def test_quiet_drops_the_evidence_and_keeps_the_verdict(console_at, capsys: pytest.CaptureFixture) -> None:
    """A check reporting by exit code alone is a worse command rather than a quieter one.
    The blank line closes each section, so nine of them read as nine answers."""
    result = ResourceResult('auth', ResourceVerdict.ISSUE, 'one is logged out', findings=(a_change(item='nomad'),))

    output.render_result(result, output.console)
    loud = capsys.readouterr()
    console_at(quiet=True)
    output.render_result(result, output.console)
    output.render_section('packages', 'everything installed from a package manager')
    output.render_finding('go_tools', 'no such section')
    quiet = capsys.readouterr()

    assert 'nomad' in loud.err
    assert quiet.err == ''
    assert loud.out == quiet.out
    assert loud.out.endswith('\n\n')


@pytest.mark.parametrize(
    ('lens', 'counts'),
    [
        (Lens.PLAN, [(3, output.Phrase.NEED_ATTENTION), (1, output.Phrase.UNMEASURED), (2, output.Phrase.NEED_A_PASSWORD)]),
        (Lens.CHECK, [(4, output.Phrase.DIFFER), (1, output.Phrase.UNMEASURED)]),
    ],
)
def test_a_row_counts_only_what_its_own_sentence_does_not_say(lens: Lens, counts: list) -> None:
    """`plan` answers what apply would change and `check` what is wrong, and each verb's
    answer is already in the sentence beside the count. The other verb's count stays: a
    converged `plan` row may still hold four CLIs that are logged out."""
    counted = ResourceResult('packages', ResourceVerdict.DRIFT, '', lens=lens, pending=4, attention=3, unmeasured=1, privileged=2)
    clean = ResourceResult('packages', ResourceVerdict.CONVERGED, '', lens=lens)

    assert output.tallies(counted) == output.tally(*counts)
    assert output.tallies(clean) == ''


def test_a_section_opens_on_its_name_and_aligns_a_second_sentence_that_carries_the_counts(capsys: pytest.CaptureFixture) -> None:
    """The verdict is a mark in front of the name, because the word nine deep down one
    column hides the names. A tally between two halves of a sentence separates them."""
    result = ResourceResult('system', ResourceVerdict.CONVERGED, 'packages installed\nrows match', lens=Lens.CHECK, unmeasured=1)

    output.render_result(result, output.console)

    first, second, *_ = capsys.readouterr().out.splitlines()
    assert first.split() == [output.VERDICT_MARKS['converged'], 'system', 'packages', 'installed']
    assert second.index('rows match') == first.index('packages installed')
    assert output.Phrase.UNMEASURED in second


@pytest.mark.parametrize(
    ('value', 'shown'),
    [('one\ntwo', r"'one\ntwo'"), ('delta ', "'delta '"), (r'/mnt/c/Program\ Files/gcm.exe', r"'/mnt/c/Program\ Files/gcm.exe'")],
)
def test_a_measured_value_is_quoted_with_its_backslashes_left_alone(value: str, shown: str) -> None:
    """A raw newline would break one row into two, and a trailing space shows only inside
    quotes. `repr` doubles a backslash, and a credential helper is a shell command line
    where the count is the question."""
    assert output.quoted(value) == shown


def test_a_change_row_carries_what_was_measured_who_set_it_and_a_line_for_each_step(
    capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A registry absent at a path that a shell chose and one absent at a path that a
    config file chose are different problems. An empty `observed` prints nothing, because
    `(is '')` would read as a measured empty string."""
    monkeypatch.setenv('COLUMNS', '200')

    output.render_change(a_change(observed='14.1.0', source='$REGISTRY', advice='belongs to pacman\nrun: sudo pacman -Rs ripgrep'))
    row, *steps = capsys.readouterr().err.splitlines()
    output.render_change(a_change(observed='14.1.0'))
    unattributed = capsys.readouterr().err.rstrip()
    output.render_change(a_change())

    assert row.endswith('$REGISTRY)')
    assert row.startswith(unattributed.removesuffix(')'))
    assert unattributed.endswith(f'{output.quoted("14.1.0")})')
    assert [step.partition('→')[2].strip() for step in steps] == ['belongs to pacman', 'run: sudo pacman -Rs ripgrep']
    assert capsys.readouterr().err.split() == [str(Verdict.STALE), 'ripgrep', 'behind']


def test_a_path_wider_than_the_detail_column_is_kept_whole_as_a_part_of_its_own() -> None:
    """A path cut mid-name is a different path once copied out of the terminal, so
    the word that cannot fit is handed to the renderer whole rather than folded."""
    path = '/etc/systemd/user/app-com.mitchellh.ghostty.service.d/'

    parts = output.pieces(Text(f'the drop-in {path} holds no file'), room=35)

    assert [(part.plain, wide) for part, wide in parts] == [('the drop-in', False), (path, True), ('holds no file', False)]


def test_a_refusal_line_too_long_for_the_terminal_wraps_under_its_indent(
    capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A refused `--entry` lists every name the run reaches, which on a real
    machine is over a hundred. A piece wrapped to column 0 reads as a line nobody
    attributed."""
    monkeypatch.setenv('COLUMNS', '40')

    output.report(Refusal('one finding\nthis run reaches: ' + ', '.join(f'name{index}' for index in range(14))))

    continuation = capsys.readouterr().err.splitlines()[1:]
    assert len(continuation) > 1
    assert all(line.startswith(output.CONTINUATION) and len(line) <= 40 for line in continuation)


def test_a_group_too_long_to_read_is_a_count_until_verbose_lists_it(console_at, capsys: pytest.CaptureFixture) -> None:
    """The threshold is per group. `system` measures a hundred packages and nine
    `system.yml` rows, and the nine are worth naming on every run."""
    packages = [Examined(f'pacman/pkg{index}', 'installed', group='system') for index in range(output.LISTED_MAX + 1)]
    docker = Examined('group/docker', 'a-member', group='configuration')
    result = ResourceResult('system', ResourceVerdict.CONVERGED, 'all installed', examined=(*packages, docker))

    output.render_result(result, output.console)
    (listed,) = capsys.readouterr().err.splitlines()
    console_at(verbose=1)
    output.render_result(result, output.console)

    assert listed.split() == [output.MATCHED, 'group/docker', 'a-member']
    assert 'pacman/pkg7' in capsys.readouterr().err


@pytest.mark.parametrize('longest', [40, 200])
def test_the_subject_column_widens_to_the_longest_item_up_to_a_ceiling(longest: int, capsys: pytest.CaptureFixture) -> None:
    """An alignment that breaks for a few rows reads as a broken table. Past the ceiling
    the column costs every other row more than the long one gains."""
    rows = (Examined('a' * longest, 'here'), Examined('tpm/tpm', 'here'))

    output.render_result(ResourceResult('plugins', ResourceVerdict.CONVERGED, 'all present', examined=rows), output.console)

    (short,) = (line for line in capsys.readouterr().err.splitlines() if 'tpm/tpm' in line)
    assert short.index('here') - short.index('tpm/tpm') == min(longest, output.SUBJECT_CEILING) + 1


@pytest.mark.parametrize(
    ('terminal', 'console', 'announced', 'erased'),
    [
        pytest.param('1', {}, True, True, id='a terminal'),
        pytest.param('1', {'verbose': 1}, True, False, id='-v'),
        pytest.param('1', {'quiet': True}, False, False, id='-q'),
        pytest.param('', {}, False, False, id='a pipe'),
    ],
)
def test_the_progress_line_is_taken_back_when_its_answer_arrives(
    terminal: str, console: dict, announced: bool, erased: bool, console_at, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Left on screen, nine lines in the present tense read as a second report. The erase
    takes the line above the cursor, and at `-v` that is a log line."""
    monkeypatch.setenv('TERM', 'xterm')
    monkeypatch.setenv('FORCE_COLOR', terminal)
    console_at(**console)
    sent: list = []
    monkeypatch.setattr(output.err_console, 'control', lambda control: sent.extend(control.segment.control))

    output.announce('packages', 'everything installed from a package manager')
    output.retract()

    assert ('packages' in capsys.readouterr().err, (ControlType.CURSOR_UP, 1) in sent) == (announced, erased)


@pytest.mark.parametrize(
    ('environment', 'terminal', 'colored'),
    [
        pytest.param({'NO_COLOR': '1', 'FORCE_COLOR': '1'}, True, False, id='NO_COLOR outranks FORCE_COLOR'),
        pytest.param({'FORCE_COLOR': '1'}, False, True, id='FORCE_COLOR outranks a pipe'),
        pytest.param({'TERM': 'dumb'}, True, False, id='a dumb terminal'),
        pytest.param({'TERM': 'xterm'}, True, True, id='a terminal'),
        pytest.param({'TERM': 'xterm'}, False, False, id='a pipe'),
    ],
)
def test_packages_list_colors_what_a_terminal_will_show(
    environment: dict[str, str], terminal: bool, colored: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`packages list` prints its own escapes rather than going through Rich, so it answers
    the question itself. A pipe left colored writes escape codes into the file."""
    for name in ('NO_COLOR', 'FORCE_COLOR', 'TERM'):
        monkeypatch.delenv(name, raising=False)
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    ours, theirs = pty.openpty() if terminal else os.pipe()

    with os.fdopen(ours, 'rb'), os.fdopen(theirs, 'w') as stdout, contextlib.redirect_stdout(stdout):
        assert use_color() is colored
