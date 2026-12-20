"""The click group that turns a `Refusal` into an exit status.

It prints a refusal through `output.report`, which a reconcile also calls to close
a run, so that function lives in `output` and this module holds the group alone.
"""

from __future__ import annotations

from typing import Any

import typer
from typer.core import TyperGroup

from dotfiles.output import error
from dotfiles.output import report
from dotfiles.refusal import Refusal
from dotfiles.vocabulary import ExitCode


class Boundary(TyperGroup):
    """The one place a `Refusal` becomes an exit status.

    On the *root* group, because click nests invocation — so one handler sees every
    command's failure and a new sub-app cannot forget its own `cls=`.

    **Inside click rather than around `app()` in the console script.**
    `typer.testing.CliRunner` never calls the entry point, so a handler outside
    click is one the suite cannot reach, on the branch where being wrong is silent.

    **`ctx` is untyped because its type is whichever click the installed typer
    carries.** typer 0.24 subclasses the real `click.Context`; 0.27 vendors its own
    and ships no `click` at all.
    """

    def invoke(self, ctx: Any) -> Any:
        """Every exit this tool owns, including the ones the framework hardcodes to 1.

        **A tool that spends 1 on a verdict owes a branch for the framework's
        default.** click exits 1 on `Abort`, and 1 is `DRIFT` here — so Ctrl-D at a
        prompt reports the machine as differing from its declaration.

        **`Abort` and `KeyboardInterrupt` do not get the same sentence, because
        only one of them knows.** A prompt raises `Abort` before anything has
        happened, so `nothing was done` is a fact. `KeyboardInterrupt` arrives at
        any instant — after eighty downloads, after an upload has landed — and
        claiming nothing happened would assert something unmeasured.
        """
        try:
            return super().invoke(ctx)
        except Refusal as refused:
            raise typer.Exit(report(refused)) from refused
        except typer.Abort as aborted:
            error('nothing was done')
            raise typer.Exit(ExitCode.ISSUE) from aborted
        except KeyboardInterrupt as interrupted:
            error('interrupted')
            raise typer.Exit(ExitCode.ISSUE) from interrupted
        except Exception as failure:
            name_takers(failure, ctx.find_root())
            raise


NAMED_AT_MOST = 3
"""How many takers the hint names when none sits beside the refused command.

An option such as `--json` is taken by most of the tree, and a sentence naming
every one buries the answer. Siblings are named in full, because they are the
commands the reader was choosing between.
"""


def name_takers(failure: Exception, root: Any) -> None:
    """Append the commands that do take an option this one refused.

    The refused command's siblings come first. Where none of them takes the option,
    the first `NAMED_AT_MOST` takers anywhere are named, and the count of the rest
    points at the root's `--help`.

    click's `NoSuchOption` is recognized by its `option_name`, `possibilities` and
    `message` rather than by class, because naming the class means importing click.
    """
    option = getattr(failure, 'option_name', None)
    if not option or not hasattr(failure, 'possibilities') or not hasattr(failure, 'message'):
        return
    program = root.info_name or 'dotfiles'
    takers = commands_taking(root.command, option, program)
    if not takers:
        return
    refused = getattr(getattr(failure, 'ctx', None), 'command_path', '') or ''
    siblings = [path for path in takers if group_of(path) == group_of(refused)] if refused else []
    named = [f'`{path}`' for path in (siblings or takers[:NAMED_AT_MOST])]
    listed = named[0] if len(named) == 1 else f'{", ".join(named[:-1])} and {named[-1]}'
    message = f'{failure.message}. {listed} {"takes" if len(named) == 1 else "take"} it.'
    if not siblings and len(takers) > len(named):
        message += f' {len(takers) - len(named)} more do. `{program} --help` lists every command.'
    failure.message = message


def group_of(path: str) -> tuple[str, ...]:
    """The groups between the program and a leaf, which is what makes two leaves siblings."""
    return tuple(path.split()[1:-1])


def commands_taking(group: Any, option: str, path: str) -> list[str]:
    """Every visible leaf command under `group` that declares `option`, by its full path.

    Both halves of a boolean pair count, so `--cached` finds the commands that
    declare `--refresh/--cached`.
    """
    found = []
    for name, command in sorted(group.commands.items()):
        if command.hidden:
            continue
        if hasattr(command, 'commands'):
            found.extend(commands_taking(command, option, f'{path} {name}'))
        elif any(option in (*getattr(param, 'opts', ()), *getattr(param, 'secondary_opts', ())) for param in command.params):
            found.append(f'{path} {name}')
    return found
