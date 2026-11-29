"""The commit gate: every tool set that base declares, resolved alone and checked against the catalog.

It reads no profile, so it runs the same on a box with none, in CI and in the
pre-commit hook. `dotfiles profile check` adds one box's profile and overlays.
"""

from __future__ import annotations

import typer

from dotfiles import validate
from dotfiles.commands import QuietOption
from dotfiles.commands import VerboseOption
from dotfiles.commands import verbosity
from dotfiles.commands.profile import render_findings
from dotfiles.output import emit_json
from dotfiles.vocabulary import ExitCode

app = typer.Typer(
    no_args_is_help=True,
    help="Base's tool sets: the names each one reaches, checked against the catalog",
    epilog='Examples:\n\ndotfiles tool-sets check — every tool set validated, after editing one',
)


@app.command(
    'check',
    epilog=(
        'Examples:\n\ndotfiles tool-sets check — every tool set validated\n\ndotfiles tool-sets check --json — the findings, for a script'
    ),
)
def check_tool_sets(
    as_json: bool = typer.Option(False, '--json', help='Emit the findings as JSON'),
    verbose: int = VerboseOption,
    quiet: bool = QuietOption,
) -> None:
    """Validate the declaration: every base tool set, and packages.yml's own structure.

    Each tool set is resolved as the only thing a box takes, so every name it
    reaches is checked. Two files declaring one name are refused, and so are two
    catalog rows naming one config path. Every platform bundle's templates are
    checked against what `flags.yml` requires there.

    Exits 3 on an error and 0 on warnings alone. An invalid declaration is the
    archetypal Issue — nothing `apply` can repair — so it takes `check`'s code
    rather than drift's.
    """
    verbosity(verbose, quiet)
    found = validate.declaration()
    if as_json:
        emit_json([finding.as_dict() for finding in found])
    else:
        render_findings(found)
    raise typer.Exit(ExitCode.ISSUE if validate.errors(found) else ExitCode.CONVERGED)
