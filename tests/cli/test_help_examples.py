"""Every help screen and hint, held to the commands it tells a reader to type.

A reader, and an agent more often than not, lifts a command from a help screen
or a recovery hint verbatim rather than composing one from the flag lists. A
quoted command the CLI refuses is indistinguishable from a correct one until it
runs, so each one is parsed here.
"""

from __future__ import annotations

import ast
import re
import shlex
from collections.abc import Iterator
from pathlib import Path

import click
from click.testing import CliRunner
from typer.main import get_command

import dotfiles
from dotfiles.main import app

ROOT = get_command(app)

QUOTED = re.compile(r'`dotfiles ([^`]+)`')
"""A command quoted inline in the description."""

EXAMPLE = re.compile(r'^dotfiles (.+?) — ', re.MULTILINE)
"""A command opening a line of an examples block.

Read from the click command rather than from the screen, so the rendering's wrapping
and box drawing cannot split a command across two lines and hide it from the pattern.
"""


def nodes(command: click.Command, path: tuple[str, ...] = ()) -> Iterator[tuple[tuple[str, ...], click.Command]]:
    """Every command and group under `command`, with the words that reach it."""
    yield path, command
    if isinstance(command, click.Group):
        for name, child in command.commands.items():
            yield from nodes(child, (*path, name))


def test_every_screen_carries_an_example_and_a_bare_group_shows_its_own() -> None:
    """The examples sit in the epilog, which only some help renderers print, so each group's screen is rendered.

    `plan` then `apply` is the order a session takes, and `check` is the verb readers
    confuse with `plan`. The root screen has to spell out all three as commands.
    """
    for path, command in nodes(ROOT):
        assert EXAMPLE.search(command.epilog or ''), f'`dotfiles {" ".join(path)}` shows no example'
        if isinstance(command, click.Group):
            shown = CliRunner().invoke(ROOT, list(path)).output
            assert 'Examples:' in shown, f'`dotfiles {" ".join(path)}` does not show its screen'

    assert {'plan', 'apply', 'check'} <= {*QUOTED.findall(ROOT.help or ''), *EXAMPLE.findall(ROOT.epilog or '')}


def test_every_command_a_help_screen_spells_out_parses() -> None:
    """Appending `--help` resolves the whole path and parses every option before
    anything runs, so an unknown subcommand or flag fails here without the command
    touching the machine."""
    spelled_out = {*QUOTED.findall(ROOT.help or '')}.union(*(EXAMPLE.findall(command.epilog or '') for _, command in nodes(ROOT)))

    refused = {
        example: ran.output
        for example in sorted(spelled_out)
        if (ran := CliRunner().invoke(ROOT, [*shlex.split(example), '--help'], catch_exceptions=False)).exit_code
    }

    assert refused == {}


SOURCE = Path(dotfiles.__file__).parent

PRINTED = re.compile(r'(?:`|: )dotfiles((?: [a-z][\w-]*(?![\w/.-]))+)')
"""A command a string prints for its reader to run: quoted in backticks, or after
the `run: ` or `with: ` that introduces a recovery hint. A word running into a
`/` or a `.` is a path argument, not a subcommand. A line opening on `dotfiles`
is left to the examples test above, because elsewhere it is a sentence about the
tool, such as `dotfiles is up to date`."""


def printed_strings(source: Path) -> Iterator[str]:
    """Every string literal in a module that reaches a reader, docstrings left out.

    A docstring is a bare expression statement, and it is read by whoever edits
    the code rather than printed. An f-string's literal parts are constants of
    their own, so a hint ending in an interpolated path is still read.
    """
    tree = ast.parse(source.read_text())
    docstrings = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr)}
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
            yield node.value


def unknown_word(words: tuple[str, ...]) -> str | None:
    """The first word that names no subcommand where the tree has a group, or None.

    The walk stops at a leaf, because what follows a leaf is its arguments.
    """
    command: click.Command = ROOT
    for word in words:
        if not isinstance(command, click.Group):
            return None
        if word not in command.commands:
            return word
        command = command.commands[word]
    return None


def test_every_command_a_hint_names_is_in_the_command_tree() -> None:
    """A hint names a sibling of the command that prints it, so renaming that
    sibling breaks the hint while every test of the printing command still passes."""
    hinted = [
        (source.relative_to(SOURCE), tuple(match.group(1).split()))
        for source in sorted(SOURCE.rglob('*.py'))
        for text in printed_strings(source)
        for match in PRINTED.finditer(text)
    ]
    missing = [f'{source}: dotfiles {" ".join(words)}' for source, words in hinted if unknown_word(words)]

    assert len(hinted) > 20
    assert missing == []
