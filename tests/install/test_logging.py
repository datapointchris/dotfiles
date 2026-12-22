"""Two sinks at two levels: a console for people, a full stream for machines.

The property worth pinning is that the file keeps what the terminal drops. A
configuration where both sinks share a level reads the same on the terminal, and
silently discards exactly the detail the run record exists to keep.
"""

import json
import logging as stdlib_logging

import httpcore2  # noqa: F401
import httpx2  # noqa: F401
import pytest
import structlog

from dotfiles import logging as dotfiles_logging


@pytest.fixture(autouse=True)
def restore_logging():
    """configure() calls basicConfig(force=True), which would otherwise leave
    pytest's own capture handlers detached for every later test."""
    handlers = list(stdlib_logging.root.handlers)
    level = stdlib_logging.root.level
    yield
    dotfiles_logging.clear_run()
    dotfiles_logging.choose_console()
    structlog.reset_defaults()
    stdlib_logging.root.handlers = handlers
    stdlib_logging.root.setLevel(level)


def events_in(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


@pytest.mark.parametrize(
    ('declared', 'flags', 'shown'),
    [
        (None, {}, ['info', 'warning']),
        ('debug', {}, ['debug', 'info', 'warning']),
        ('basic_format', {}, ['info', 'warning']),
        ('ERROR', {'verbose': 1}, ['debug', 'info', 'warning']),
        ('DEBUG', {'quiet': True}, ['warning']),
    ],
    ids=['neither', 'the variable, in either case', 'a variable naming no level', '-v over the variable', '-q over the variable'],
)
def test_the_variable_and_the_flags_set_what_the_console_shows_and_the_file_keeps_everything(
    tmp_path, monkeypatch, capsys, declared, flags, shown
):
    """`$DOTFILES_LOG_LEVEL` is the machine's standing answer and a flag is this
    run's, so the flag wins. A verb that ran quiet leaves the next one its own
    answer, because the choice is module state."""
    monkeypatch.delenv('DOTFILES_LOG_LEVEL', raising=False)
    if declared:
        monkeypatch.setenv('DOTFILES_LOG_LEVEL', declared)
    dotfiles_logging.choose_console(quiet=True)
    dotfiles_logging.choose_console(**flags)
    event_log = tmp_path / 'run.jsonl'
    dotfiles_logging.configure(event_log=event_log)

    log = dotfiles_logging.get_logger('test')
    levels = ('debug', 'info', 'warning')
    for level in levels:
        getattr(log, level)(f'a_{level}_event')

    console = capsys.readouterr().err
    assert [level for level in levels if f'a_{level}_event' in console] == shown
    assert [event['level'] for event in events_in(event_log)] == list(levels)


def test_the_console_is_json_or_colored_where_the_environment_says_so(monkeypatch, capsys):
    """JSON is for a caller parsing stderr. Forcing color matters in a container,
    where TTY detection says no and the operator reading the output says otherwise."""
    monkeypatch.setenv('DOTFILES_LOG_FORMAT', 'json')
    dotfiles_logging.configure()
    dotfiles_logging.get_logger('test').info('tool_installed', tool='fzf')
    emitted = json.loads(capsys.readouterr().err)
    assert (emitted['event'], emitted['tool']) == ('tool_installed', 'fzf')

    monkeypatch.delenv('DOTFILES_LOG_FORMAT')
    monkeypatch.setenv('DOTFILES_LOG_COLORS', 'true')
    dotfiles_logging.configure()
    dotfiles_logging.get_logger('test').info('tool_installed', tool='fzf')
    assert '\x1b[' in capsys.readouterr().err


def test_a_line_in_the_file_opens_with_the_run_it_belongs_to_and_names_what_wrote_it(tmp_path):
    """`host`, not `machine`. The record and the status document both key `machine`
    on the manifest, and two boxes share one, so a stream keyed on the box under
    that word would put its lines and its record in different groups.

    A library's own line carries the logger it came from, or finding which one
    filled a stream means recognizing its prose."""
    event_log = tmp_path / 'run.jsonl'
    dotfiles_logging.configure(event_log=event_log)
    dotfiles_logging.bind_run('abc123', 'box-a')

    dotfiles_logging.get_logger('test').info('phase_started', phase='packages')
    stdlib_logging.getLogger('some_library.transport').warning('connect_tcp.started')

    ours, theirs = events_in(event_log)
    assert list(ours)[:3] == ['timestamp', 'run_id', 'host']
    assert ours['timestamp'].endswith('Z')
    assert {key: ours[key] for key in list(ours)[1:]} == {
        'run_id': 'abc123',
        'host': 'box-a',
        'event': 'phase_started',
        'phase': 'packages',
        'level': 'info',
        'logger': 'test',
    }
    assert (theirs['event'], theirs['level'], theirs['logger']) == ('connect_tcp.started', 'warning', 'some_library.transport')


def test_only_a_second_v_lets_the_http_client_narrate_its_requests():
    """DEBUG is already the bottom, so `-vv` has to mean something other than a lower level.

    Every logger with `http` in its name is read, because a pin on `httpcore` misses
    a fork that vendors it as `httpcore2`. Its DEBUG records carry whole
    response-header tuples, and unpinned they are the bulk of a log kept for good.
    Both modules are imported above, because a logger is registered on import."""
    registered = {name for name in stdlib_logging.Logger.manager.loggerDict if 'http' in name}

    def narrating() -> set[str]:
        return {name for name in registered if stdlib_logging.getLogger(name).getEffectiveLevel() < stdlib_logging.WARNING}

    dotfiles_logging.choose_console(verbose=1)
    dotfiles_logging.configure()
    assert registered
    assert narrating() == set()

    dotfiles_logging.choose_console(verbose=2)
    dotfiles_logging.configure()
    assert narrating() == registered
