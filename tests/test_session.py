"""An offline run never carries a refresh, whichever door asked for one.

`Session.resolve` is the only statement of that rule, and every caller depends on
it rather than restating it. `reconcile.apply_machine` asks for `refresh=True`
outright and gets a cached run when the machine is offline.

What an unpinned version costs is a whole apply spending the network it was told
not to: GitHub per declared release, a fetch per plugin clone, and every manager
in `syspkg.NETWORKED`.

The session is also the one place that looks `MACHINE` up, to refuse a box that
still sets it, and a walk over the package holds every other module to it.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from typer.testing import CliRunner

import dotfiles
from dotfiles import profile as profiles
from dotfiles.main import app
from dotfiles.session import MachineRetired
from dotfiles.session import RetirementStep
from dotfiles.session import Session
from dotfiles.session import refuse_retired_machine
from dotfiles.vocabulary import ExitCode

PACKAGE = Path(dotfiles.__file__).parent


def names_machine(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value == 'MACHINE'


def is_environ(node: ast.AST) -> bool:
    return (isinstance(node, ast.Attribute) and node.attr == 'environ') or (isinstance(node, ast.Name) and node.id == 'environ')


def reads_a_value(func: ast.AST) -> bool:
    """`mapping.get`, `os.getenv` or a bare `getenv`: every way a value is looked up by name."""
    if isinstance(func, ast.Attribute):
        return func.attr in {'get', 'getenv'}
    return isinstance(func, ast.Name) and func.id == 'getenv'


def machine_reads() -> list[str]:
    """Every `path:line` in the package that looks `MACHINE` up, from the environment or a parsed `~/.env`."""
    found = []
    for path in sorted(PACKAGE.rglob('*.py')):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call):
                hit = bool(node.args) and names_machine(node.args[0]) and reads_a_value(node.func)
            elif isinstance(node, ast.Subscript):
                hit = is_environ(node.value) and names_machine(node.slice)
            else:
                continue
            if hit:
                found.append(f'{path.relative_to(PACKAGE)}:{node.lineno}')
    return found


def test_only_the_session_looks_machine_up() -> None:
    """`session.refuse_retired_machine` reads `$MACHINE`, then `~/.env`.

    A second reader of only the environment answers differently under a systemd
    timer, launchd or `docker exec`, none of which inherit `~/.env`: one command
    refuses while another converges what the profile says. The session's own reads
    are asserted too, so a walk that finds nothing cannot pass.
    """
    reads = machine_reads()

    assert reads, 'the walk found no read of MACHINE at all, so it proves nothing'
    assert all(read.startswith('session.py:') for read in reads), f'look MACHINE up only in session.py: {reads}'


@pytest.mark.parametrize(
    ('offline', 'asked', 'carried'),
    [
        (False, False, False),
        (False, True, True),
        (True, False, False),
        (True, True, False),
    ],
)
def test_refresh_survives_only_when_the_run_has_a_network(offline: bool, asked: bool, carried: bool) -> None:
    session = Session.resolve(offline=offline, refresh=asked)

    assert session.refresh is carried
    assert session.offline is offline


def test_an_apply_asking_to_refresh_offline_is_narrowed_rather_than_refused() -> None:
    """`apply_machine` passes `refresh=True` unconditionally, so the narrowing is
    what stops `apply --offline` reaching the network. A refusal here would make
    the flag pair unusable rather than redundant."""
    session = Session.resolve(offline=True, refresh=True)

    assert session.refresh is False


def test_direct_construction_keeps_the_pair_a_caller_set() -> None:
    """The narrowing is a guarantee of the front door, not of the dataclass. A
    test building the contradictory pair on purpose still gets it, which is what
    makes the assertions above measure `resolve` rather than `__init__`."""
    session = Session(offline=True, refresh=True)

    assert session.refresh is True


@pytest.mark.parametrize(
    ('profile_written', 'step'),
    [(True, RetirementStep.REMOVE_THE_EXPORT), (False, RetirementStep.WRITE_THE_PROFILE)],
    ids=['with-a-profile', 'before-the-profile'],
)
def test_a_machine_still_named_in_the_env_file_is_refused_with_the_step_that_ends_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, profile_written: bool, step: RetirementStep
) -> None:
    """A box configured for a manifest still exports `MACHINE`, and reading a profile
    there would converge something other than what the box was set up as."""
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    (tmp_path / '.env').write_text('export MACHINE=old-box\n')
    if profile_written:
        profiles.default_path().parent.mkdir(parents=True)
        profiles.default_path().write_text('schema_version: 1\nmachine: old-box\nplatform: linux\n')

    ran = CliRunner().invoke(app, ['plan'])

    assert ran.exit_code == ExitCode.USAGE, ran.output
    with pytest.raises(MachineRetired) as refused:
        refuse_retired_machine(profiles.default_path(), tmp_path)
    assert refused.value.step == step


@pytest.mark.parametrize('inherited', ['old-box', 'other-box'], ids=['matching-the-profile', 'naming-another-box'])
def test_a_machine_inherited_after_the_env_file_dropped_it_names_tmux_and_refuses_only_another_box(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], inherited: str
) -> None:
    """A tmux server started while `~/.env` still exported `MACHINE` hands it to every new pane.

    The profile's own name sends the run nowhere else, so it warns. Another box's
    name is a choice the profile would override in silence, so it refuses."""
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    monkeypatch.setenv('MACHINE', inherited)
    monkeypatch.setenv('TMUX', '/tmp/tmux-1000/default,1,0')
    (tmp_path / '.env').write_text('export OTHER=1\n')
    profiles.default_path().parent.mkdir(parents=True)
    profiles.default_path().write_text('schema_version: 1\nmachine: old-box\nplatform: linux\n')

    if inherited == 'old-box':
        refuse_retired_machine(profiles.default_path(), tmp_path)
        advice = ' '.join(capsys.readouterr().err.split())
    else:
        with pytest.raises(MachineRetired) as refused:
            refuse_retired_machine(profiles.default_path(), tmp_path)
        advice = refused.value.advice

    assert 'tmux set-environment -g -u MACHINE' in advice
    assert 'perl' not in advice
