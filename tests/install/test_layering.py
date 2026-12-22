"""The layering contract, driven the way the `import-linter` hook drives it.

The hook reports a violation in the package. What it cannot report is a contract
that has stopped forbidding anything, because a gate on a clean graph prints
exactly what a hollow one prints. So this hands `lint-imports` a layer order the
package is known to violate and requires it to go red.

**The mutation is the declared contract with two layers moved, read off disk
rather than restated.** That exercises the whole tool: the config parser, grimp's
build of this package, and the layer check. A second copy of the layer list would
drift from the real one.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

from dotfiles import paths

LINT_IMPORTS = Path(sys.executable).parent / 'lint-imports'
"""Beside the interpreter running the tests, which is what declaring it a dependency buys.

Resolved off `PATH` it would find a `uv tool` copy in an environment this package
is not installed into, and that exits `Could not find package 'dotfiles' in your
Python path` rather than reporting a contract.
"""

CONTRACT = 'name = "Layered architecture"\n'
OPENS = 'layers = [\n'
CLOSES = ']\n'


def relayered(config: str, *moves: tuple[str, str]) -> str:
    """The declared contract with each named layer lifted to sit directly above another.

    A move rather than an insert: a layer named twice is rejected before the graph
    is built, with `Modules can only belong to one layer`.

    Found from the contract's `name` rather than from the first `layers = [`,
    because a second contract stands beside it.
    """
    lines = config.splitlines(keepends=True)
    opens = lines.index(OPENS, lines.index(CONTRACT))
    closes = lines.index(CLOSES, opens)
    declared = lines[opens + 1 : closes]
    for move, above in moves:
        moving = next(line for line in declared if move in line)
        declared.remove(moving)
        declared.insert(declared.index(next(line for line in declared if above in line)), moving)
    return ''.join(lines[: opens + 1] + declared + lines[closes:])


def test_an_import_against_the_layer_order_is_reported_whether_direct_or_through_other_modules(tmp_path: Path) -> None:
    """`resolve` imports `registry` at module scope. `context` reaches `paths` only through
    other modules, and every import on the way is ordinary, which is the shape a real
    violation has. `lint-imports` names a broken pair on one line and each import of a route
    between them on a line of its own, so a direct import would name the second pair twice.
    It prints one route per pair and picks a different one between runs.

    Written as `pyproject.toml`, because that name is how `lint-imports` decides to parse
    TOML. `--no-cache`, because its cache keys on mtime.
    """
    config = tmp_path / 'pyproject.toml'
    config.write_text(
        relayered(paths.pyproject_file().read_text(), ('dotfiles.registry', 'dotfiles.resolve'), ('dotfiles.paths', 'dotfiles.context'))
    )

    ran = subprocess.run([str(LINT_IMPORTS), '--config', str(config), '--no-cache'], capture_output=True, text=True, cwd=paths.repo_root())

    named = [set(re.findall(r'dotfiles(?:\.\w+)+', line)) for line in ran.stdout.splitlines()]
    assert ran.returncode == 1, ran.stdout
    assert any(modules >= {'dotfiles.resolve', 'dotfiles.registry'} for modules in named), ran.stdout
    assert sum(modules >= {'dotfiles.context', 'dotfiles.paths'} for modules in named) == 1, ran.stdout
