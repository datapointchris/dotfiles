"""The grammar is a contract, so it is asserted rather than reviewed.

Every command in the tree is walked, and its name and its flags are held to one
vocabulary and one table. A verb or a flag that means something different on one
subcommand is then an edit to a documented list with a written reason, instead of
something that happens where it was typed.
"""

from __future__ import annotations

import ast
import datetime as dt
import functools
from itertools import chain
from pathlib import Path

import click
import pytest
from typer.main import get_command
from typer.testing import CliRunner

import dotfiles
from dotfiles import create_bundle
from dotfiles import output
from dotfiles import paths
from dotfiles import questions
from dotfiles import registry
from dotfiles import resources
from dotfiles import vocabulary
from dotfiles.main import app
from dotfiles.results import Lens
from dotfiles.results import ResourceResult
from dotfiles.results import ResourceVerdict


def walk(command: click.Command, path: tuple[str, ...] = ()) -> list[tuple[tuple[str, ...], click.Command]]:
    """Every command in the tree, with the path it is reached by."""
    found = [(path, command)] if path else []
    if isinstance(command, click.Group):
        for name, child in command.commands.items():
            found.extend(walk(child, (*path, name)))
    return found


def options_of(command: click.Command) -> set[str]:
    """`secondary_opts` too, where click keeps the `--cached` half of a `--refresh/--cached` pair."""
    return set(chain.from_iterable((*parameter.opts, *parameter.secondary_opts) for parameter in command.params))


TREE = walk(get_command(app))
LEAVES = {path: options_of(command) for path, command in TREE if not isinstance(command, click.Group)}
GROUPS = {path: options_of(command) for path, command in TREE if isinstance(command, click.Group)}


def test_every_command_is_named_from_the_vocabulary_and_every_entry_there_is_used() -> None:
    """An exception to the core verbs that nothing uses makes the bar for the next one look lower than it is."""
    used = {path[-1] for path in LEAVES}

    assert used <= vocabulary.VERBS, f'add to EXCEPTION_VERBS, with why no core verb fits: {sorted(used - vocabulary.VERBS)}'
    assert set(vocabulary.EXCEPTION_VERBS) <= used, 'documented and unused'
    assert {path[-1] for path in GROUPS} == vocabulary.NOUNS


REFUSED = {
    'plan': {'--through', '--force'},
    'check': {'--through', '--force', '--source', '--owner', '--entry', '--package'},
    'apply': {'--refresh', '--cached'},
}
"""The flags no command with this verb may offer.

A read verb converges nothing, so it has no ceiling to stop at and no write to authorize.
`check` asks whether anything is wrong, and a logged-out CLI belongs to no owner, section
or entry. Every `apply` measures upstream, because a cached answer is the one that it was
told to distrust.
"""

NARROWING = {'--machine', '--source', '--owner', '--entry', '--package', '--offline'}
"""Options that change what a verb covers, rather than how it writes.

`--offline` is one, because the staged bundle is then the upstream that every currency
verdict is measured against. A plan that ignores it rehearses a different run.
"""


def test_a_flag_is_offered_where_its_verb_reads_it_and_nowhere_else() -> None:
    """A reader who learns `-v` on one `check` has learned it everywhere, so the rule is the verb rather than the resource."""
    wrong = []
    for path, options in LEAVES.items():
        verb = path[-1]
        owed = set()
        if verb in vocabulary.RECONCILE_VERBS or path[0] == 'bundle':
            owed |= {'-v', '--verbose', '-q', '--quiet'}
        if '--yes' in options:
            owed |= {'--no-input'}
        if verb == 'plan':
            owed |= LEAVES.get((*path[:-1], 'apply'), set()) & NARROWING
        # Every row that `packages` reaches is a package. Every other door also reaches steps, units or runtimes.
        refused = REFUSED.get(verb, set()) | {'--entry' if path[0] == 'packages' else '--package'}
        # `bundle request` prints the document that it would send, from the one composer that the request uses.
        refused |= set() if path == ('bundle', 'request') else {'--dry-run'}
        wrong += [f'{" ".join(path)} lacks {flag}' for flag in sorted(owed - options)]
        wrong += [f'{" ".join(path)} offers {flag}' for flag in sorted(refused & options)]
    # Click parses a group's options before the subcommand's name, so `dotfiles apply --offline` would be refused.
    wrong += [f'the {" ".join(path)} group offers {flag}' for path, options in GROUPS.items() for flag in NARROWING & options]

    assert wrong == []


def branches_on_refresh(resource: str) -> bool:
    module = Path(resources.__file__).parent / f'{resource}.py'
    return module.is_file() and 'session.refresh' in module.read_text()


def test_every_resource_that_reads_currency_offers_the_flag_on_both_read_verbs() -> None:
    """A resource whose answer changes with `session.refresh` has two answers, so its own doors let a caller pick.

    Two sources, because `system` never names it. Its `ManagerProvider` row takes its
    verdict from an inventory that was built from the session's answer.
    """
    currency = {
        provider.resource
        for provider in registry.PROVIDERS
        if isinstance(provider, registry.ManagerProvider) or branches_on_refresh(provider.resource)
    }

    assert {'packages', 'plugins', 'system'} <= currency
    assert [(resource, verb) for resource in currency for verb in ('plan', 'check') if '--refresh' not in LEAVES[resource, verb]] == []


SOURCE = {path: ast.parse(path.read_text()) for path in sorted(Path(dotfiles.__file__).parent.rglob('*.py'))}

RETURNS = {
    node.name: ast.unparse(node.returns)
    for tree in SOURCE.values()
    for node in ast.walk(tree)
    if isinstance(node, ast.FunctionDef) and node.returns is not None
}


def names_an_exit_code(argument: ast.expr | None) -> bool:
    """A member of `ExitCode`, a choice between two, or a call to a function annotated to return one."""
    if isinstance(argument, ast.Attribute):
        return ast.unparse(argument).startswith('ExitCode.')
    if isinstance(argument, ast.IfExp):
        return names_an_exit_code(argument.body) and names_an_exit_code(argument.orelse)
    if isinstance(argument, ast.Call):
        callee = argument.func
        return RETURNS.get(callee.attr if isinstance(callee, ast.Attribute) else getattr(callee, 'id', '')) == 'ExitCode'
    return False


def test_no_leaf_exits_with_an_integer_from_somewhere_else() -> None:
    """A leaf that hands `typer.Exit` git's return code lands on 1 and means DRIFT.
    `ExitCode` is an `IntEnum`, so that wrong answer also type-checks."""
    exits = [
        (path.name, node.lineno, node.args[0] if node.args else None)
        for path, tree in SOURCE.items()
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == 'Exit'
    ]

    assert len(exits) > 30
    assert [f'{where}:{line}' for where, line, argument in exits if not names_an_exit_code(argument)] == []


def test_every_question_goes_through_the_one_helper_that_can_be_declined() -> None:
    """A prompt written out beside its caller hangs a scheduled run, because it takes no `--no-input`."""
    asking = {
        function.name
        for tree in SOURCE.values()
        for function in ast.walk(tree)
        if isinstance(function, ast.FunctionDef)
        for node in ast.walk(function)
        if isinstance(node, ast.Attribute) and node.attr == 'confirm'
    }

    assert asking == {questions.confirmed.__name__}


def test_a_question_defaults_to_no_on_stderr_and_names_its_flag_where_nobody_can_answer() -> None:
    """Stdout carries the document that a `--json` caller parses. A usage error rather than
    click's `Abort`, which exits 1, so a pipeline that forgot a flag would read as drift."""
    ask = functools.partial(questions.confirmed, 'Remove 3 bundle(s)?', 'removed 3 locally', yes=False)

    with CliRunner().isolation(input='\n') as (stdout, stderr, _):
        assert ask(no_input=False, interactive=True) is False
        assert b'Remove 3 bundle(s)? [y/N]' in stderr.getvalue()
        assert b'Remove' not in stdout.getvalue()

    for no_input, interactive in ((True, True), (False, False)):
        with pytest.raises(click.BadParameter, match='--yes is required.*removed 3 locally'):
            ask(no_input=no_input, interactive=interactive)


def test_every_report_opens_its_section_in_one_column_that_fits_every_resource(capsys: pytest.CaptureFixture[str]) -> None:
    """A read verb's row, a detail that runs to a second line, an `apply`'s section and the closing summary."""
    detail = 'what-this-section-found'
    for name in vocabulary.RESOURCES:
        output.render_result(ResourceResult(name, ResourceVerdict.DRIFT, f'first line\n{detail}', lens=Lens.CHECK), output.err_console)
        output.render_section(name, detail)
        output.render_summary_row('drift', name, detail, output.err_console)

    opened = [line.index(detail) for line in capsys.readouterr().err.splitlines() if detail in line]
    assert len(opened) == 3 * len(vocabulary.RESOURCES)
    assert len(set(opened)) == 1


def test_a_sweep_of_one_machines_bundles_leaves_anothers_alone(home: Path) -> None:
    """A box cannot fetch a peer's bundle again, so a sweep that widens past `--machine` loses it."""
    day = functools.partial(dt.datetime, 2026, 1, tzinfo=dt.UTC)
    mine, peers = (
        [create_bundle.bundle_name(machine, 'linux', 'x86_64', day(number), sparse=True) for number in (1, 2)]
        for machine in ('archlinux', 'wsl-workstation')
    )
    paths.archive_dir().mkdir(parents=True)
    for name in (*mine, *peers):
        (paths.archive_dir() / f'{name}.tar.gz').touch()

    ran = CliRunner().invoke(app, ['bundle', 'prune', '--keep', '1', '--machine', 'archlinux', '--yes'])

    assert ran.exit_code == vocabulary.ExitCode.CONVERGED, ran.stderr
    assert {path.name.removesuffix('.tar.gz') for path in paths.archive_dir().iterdir()} == {mine[1], *peers}
