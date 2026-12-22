"""Which tree the package deploys.

A wrong answer is silent. A tool install puts the package under `site-packages`,
where walking up three parents reaches a real directory that is no checkout, and
every path built on it points somewhere empty.
"""

from __future__ import annotations

import importlib.util
import shutil
from pathlib import Path
from types import ModuleType

import pytest

from dotfiles import paths


def installed_in(package: Path) -> ModuleType:
    """The module as it runs from another directory, because `repo_root` starts from the file it is in."""
    package.mkdir(parents=True)
    spec = importlib.util.spec_from_file_location('installed_paths', shutil.copy(paths.__file__, package))
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def make_checkout(root: Path) -> Path:
    (root / paths.REPO_MARKER).parent.mkdir(parents=True)
    (root / paths.REPO_MARKER).write_text('system_packages: []\n')
    return root.resolve()


def test_a_checkout_deploys_itself_unless_the_environment_names_another_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The directory named is often a fixture holding only the few files one check reads,
    so it wins with no `packages.yml` in it. A name with no directory behind it is passed over."""
    checkout = make_checkout(tmp_path / 'checkout')
    installed = installed_in(checkout / 'src' / 'dotfiles')

    monkeypatch.delenv('DOTFILES_DIR')
    assert installed.repo_root() == checkout
    monkeypatch.setenv('DOTFILES_DIR', str(tmp_path / 'absent'))
    assert installed.repo_root() == checkout
    monkeypatch.setenv('DOTFILES_DIR', str(tmp_path))
    assert installed.repo_root() == tmp_path.resolve()


def test_a_tool_install_reads_its_packaged_base_even_beside_a_clone(tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A clone at `~/dotfiles` is what `update` builds from, never what apply deploys."""
    make_checkout(home / 'dotfiles')
    package = tmp_path / 'tools' / 'dotfiles' / 'lib' / 'python3.13' / 'site-packages' / 'dotfiles'
    monkeypatch.delenv('DOTFILES_DIR')

    assert installed_in(package).repo_root() == package.resolve() / 'base'
