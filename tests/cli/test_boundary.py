"""The one boundary that turns a failure into an exit status.

Raised through a real command rather than by calling `Boundary.invoke` directly,
because what is being asserted is that click's nesting carries a leaf's exception
up to the root group. Calling the handler proves the handler works and says
nothing about whether anything reaches it.
"""

from __future__ import annotations

import pytest
import typer
from typer.testing import CliRunner

from dotfiles.main import app
from dotfiles.refusal import Refusal
from dotfiles.vocabulary import ExitCode


class Mistyped(Refusal):
    code = ExitCode.USAGE


def invoke(error: BaseException):
    """Run a leaf that does nothing but raise, under a name that nothing else uses."""

    def leaf() -> None:
        raise error

    app.command('boundary-probe')(leaf)
    try:
        return CliRunner().invoke(app, ['boundary-probe'], catch_exceptions=False)
    finally:
        app.registered_commands = [entry for entry in app.registered_commands if entry.name != 'boundary-probe']


@pytest.mark.parametrize(
    ('error', 'code', 'said'),
    [
        pytest.param(Refusal('no readable bundle', advice='stage one'), ExitCode.ISSUE, ['no readable bundle', 'stage one'], id='refusal'),
        pytest.param(Mistyped('name a machine'), ExitCode.USAGE, ['name a machine'], id='a kind the class declares'),
        pytest.param(Refusal('name a machine', code=ExitCode.USAGE), ExitCode.USAGE, ['name a machine'], id='a kind the instance declares'),
        pytest.param(typer.Abort(), ExitCode.ISSUE, [], id='end of input at a prompt'),
        pytest.param(KeyboardInterrupt(), ExitCode.ISSUE, [], id='interrupt'),
    ],
)
def test_a_failure_in_a_leaf_exits_with_its_own_kind(error: BaseException, code: ExitCode, said: list[str]) -> None:
    """click exits 1 on `Abort`, and python on an interrupt, and 1 is DRIFT here. So leaving
    a prompt would report pending changes about a run that measured nothing."""
    ran = invoke(error)

    assert ran.exit_code == code
    assert all(words in ran.stderr for words in said)


def test_anything_that_is_not_a_refusal_is_left_alone() -> None:
    """A boundary catching every exception would turn a bug into a tidy sentence
    and hide the traceback that says where it is."""
    with pytest.raises(RuntimeError, match='a real bug'):
        invoke(RuntimeError('a real bug'))
