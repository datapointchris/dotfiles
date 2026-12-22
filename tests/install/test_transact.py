"""A zero exit code is not evidence that a package arrived.

`yay` and `pacman` are executables the test put on PATH. The first reports success whatever it
is asked for, and the second answers `-Qq`, which is what `transact` reads the arrival from.

`aur` is the manager under test because it shares pacman's inventory query while being absent
from `syspkg.ESCALATES`, so nothing here asks for root.

Two managers exit 0 having installed nothing: `yay -S --needed` prints "up to date -- skipping"
for a name that resolves to no package at all, and `brew install pkg-config` installs a
formula renamed to `pkgconf`.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from spies import install_spy
from spies import recorded

from dotfiles import registry
from dotfiles.plan import Stage
from dotfiles.privilege import Privilege
from dotfiles.resources import Change
from dotfiles.resources import OutcomeStatus
from dotfiles.resources import Repair
from dotfiles.resources import Verdict

ITEM = 'sioyek'
PACKAGE = 'sioyek-git'


@pytest.mark.parametrize(
    ('listed', 'code', 'status'),
    [
        pytest.param('curl\ngit\n', 0, OutcomeStatus.ABSENT, id='never-arrived'),
        pytest.param(f'curl\n{PACKAGE}\n', 0, OutcomeStatus.DONE, id='arrived'),
        pytest.param('', 1, OutcomeStatus.DONE, id='inventory-unreadable'),
    ],
)
def test_an_install_that_exits_zero_is_done_unless_the_inventory_lacks_it(
    home: Path, fake_bin: Path, tmp_path: Path, unprivileged: Privilege, listed: str, code: int, status: OutcomeStatus
) -> None:
    """An inventory that cannot be read says nothing about the package, so it names no fault."""
    asked = tmp_path / 'yay-argv'
    install_spy(fake_bin, asked, name='yay')
    install_spy(fake_bin, tmp_path / 'pacman-argv', name='pacman', said=listed, code=code)
    change = Change('packages', Stage.TOOLS, ITEM, Verdict.MISSING, repair=Repair.AUTOMATIC)

    outcome = registry.transact('aur', [(change, PACKAGE)], unprivileged)[ITEM]

    assert (outcome.status, outcome.ok) == (status, status is OutcomeStatus.DONE)
    assert status is OutcomeStatus.DONE or PACKAGE in outcome.message
    assert [argv[-1] for argv in recorded(asked)] == [PACKAGE]
