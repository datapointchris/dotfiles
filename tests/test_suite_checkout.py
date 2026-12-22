"""The suite measures the checkout it lives in, whatever `$DOTFILES_DIR` says.

`tests/conftest.py` assigns `DOTFILES_DIR` the test tree's own root, which is the
pin. Every declaration a test reads without naming a path resolves through it:
`catalog.load` falls back to `paths.packages_file()`, which is built from
`paths.repo_root()`. Dozens of call sites take that default, so the pin is what
makes a bare load name the branch under test.

A shell can hand the run a `DOTFILES_DIR` naming the primary checkout. A run from
a worktree that took that value would read what the primary checkout declares
while the branch under test sat unread.

`tests/shell/test_repo_root.py` is the same question asked of the shell scripts,
which resolve the checkout themselves rather than through a pin.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from dotfiles import catalog
from dotfiles import paths

REPO = Path(__file__).resolve().parent.parent

DECOY_MESSAGE = 'a bare load read a declaration this checkout does not carry'
"""What the pinned case says when it resolved against some other checkout."""


def test_the_suite_measures_the_checkout_it_lives_in() -> None:
    assert catalog.load().section('system_packages'), DECOY_MESSAGE
    assert paths.repo_root() == REPO


PINNED = test_the_suite_measures_the_checkout_it_lives_in.__name__
"""Read off the function so a rename cannot leave the two halves asserting
different things. The subprocess below runs this same test by node id."""


def decoy_checkout(root: Path) -> Path:
    """A checkout declaring nothing, which is what makes an unpinned run silent.

    `catalog.load` parses this and answers with an empty `system_packages`, so a
    child that resolved here reports on a declaration the branch never wrote rather
    than dying on a missing file.
    """
    decoy = root / 'decoy'
    (decoy / 'install').mkdir(parents=True)
    (decoy / paths.REPO_MARKER).write_text('system_packages: []\n')
    return decoy


def run_pinned_case(decoy: Path) -> subprocess.CompletedProcess[str]:
    """The pinned test, run again in a child that `$DOTFILES_DIR` points elsewhere.

    A subprocess rather than a monkeypatch, because the pin runs as
    `tests/conftest.py` loads and a test that is already running is past it.
    """
    return subprocess.run(
        [sys.executable, '-m', 'pytest', f'{__file__}::{PINNED}', '-q', '-p', 'no:cacheprovider'],
        cwd=REPO,
        env={**os.environ, 'DOTFILES_DIR': str(decoy)},
        capture_output=True,
        text=True,
        check=False,
    )


def test_a_shell_pointed_at_another_checkout_does_not_move_the_suite(tmp_path: Path) -> None:
    """The pin, proved against a decoy it should ignore.

    `'1 passed'` rather than the exit code, which a child that collected nothing or
    skipped the case also returns. That is reachable rather than hypothetical:
    `tests/conftest.py` adds `pytest.mark.skip` from `pytest_collection_modifyitems`
    for every opt-in tier and every missing interpreter.
    """
    ran = run_pinned_case(decoy_checkout(tmp_path))

    assert '1 passed' in ran.stdout, ran.stdout + ran.stderr
