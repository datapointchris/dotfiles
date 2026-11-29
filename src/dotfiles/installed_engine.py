"""The engine as a box runs it: the commit it was built from, and putting the base's own build in its place.

A box runs dotfiles as a uv tool built from its base, never editable against it,
so a commit that reaches the base changes nothing until the engine is rebuilt
from it. An apply compares the two, reinstalls where they differ, and runs again
from the new engine, so an apply never runs one commit's engine over another's
base.

The commit rides inside the package as `built_from.txt`. uv_build has no dynamic
version, so `build_wheel` and `install_from` export the commit to a scratch
directory, write the file into that copy, and build from it. The checkout's own
tree never holds the stamp, so an editable install of it reports no commit, and
an apply leaves that engine alone. A build from the export also carries exactly
the commit it names, never an edit nobody committed.

The stamp, rather than `direct_url.json`'s `vcs_info`, answers for both installs.
A bundle's wheel installs with `archive_info` and no commit, so `vcs_info` would
answer only on a desk. `dotfiles --version` prints the stamp's first eight
characters after the version.

A desk's base is its clone. A box that takes its bundles keeps the base at
`paths.installed_base()`, copied out of the bundle that carried the engine beside it.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import sys
import tarfile
import tempfile
from collections.abc import Iterator
from importlib import resources
from pathlib import Path

from dotfiles import checkout
from dotfiles import paths
from dotfiles import uv_lock
from dotfiles.effects import Output
from dotfiles.effects import run
from dotfiles.refusal import Refusal
from dotfiles.vocabulary import ExitCode

STAMP = 'built_from.txt'
"""The file inside the package that names the commit it was built from."""

BASE_STAMP = '.built-from'
"""The file at the root of a base copied out of a bundle, which holds no git history to ask."""

BASE_PATHS = (
    'apps',
    'configs',
    'shell',
    'install',
    'schemas',
    'src',
    'install.sh',
    'pyproject.toml',
    'uv.lock',
    'README.md',
    '.pre-commit-config.yaml',
)
"""What a bundle's base carries: the trees an apply deploys, and what `uv export` reads to hold an install to the lock."""

ENGINE_DIR = 'engine'
"""Where a bundle carries the engine's wheel."""

BASE_DIR = 'base'
"""Where a bundle carries the base, at the commit its wheel was built from."""

RELAUNCHED = 'DOTFILES_RELAUNCHED_FROM'
"""Set on the run an apply starts from the engine it just installed, so that run never relaunches again."""


class EngineError(Refusal):
    code = ExitCode.ISSUE


def commit() -> str:
    """Which commit built this engine, or '' for an editable install or any build that carries no stamp."""
    try:
        return resources.files('dotfiles').joinpath(STAMP).read_text(encoding='utf-8').strip()
    except (OSError, ValueError):
        return ''


def base_commit(base: Path) -> str:
    """Which commit the base holds: its HEAD where it is a checkout, else the stamp a bundle left beside it."""
    stamp = base / BASE_STAMP
    if stamp.is_file():
        return stamp.read_text(encoding='utf-8').strip()
    found = checkout.git(base, 'rev-parse', 'HEAD')
    return found.stdout.strip() if found.returncode == 0 else ''


@contextlib.contextmanager
def stamped_copy(base: Path) -> Iterator[Path]:
    """The base at its commit in a scratch directory, its package stamped with that commit, for one build."""
    with tempfile.TemporaryDirectory(prefix='dotfiles-engine-') as scratch:
        tree = Path(scratch) / BASE_DIR
        export_base(base, tree)
        package = tree / 'src' / 'dotfiles'
        if package.is_dir():
            (package / STAMP).write_text(f'{base_commit(tree)}\n', encoding='utf-8')
        yield tree


def build_wheel(base: Path, destination: Path) -> Path:
    """Build the engine's wheel from the base's commit, stamped with it, into `destination`."""
    destination.mkdir(parents=True, exist_ok=True)
    with stamped_copy(base) as tree:
        built = run(['uv', 'build', '--wheel', '--out-dir', str(destination), str(tree)], output=Output.QUIET)
    if not built.ok:
        raise EngineError(f'uv build would not build the engine from {paths.under_home(base)}', advice=built.transcript.strip())
    wheels = sorted(destination.glob('dotfiles-*.whl'))
    if not wheels:
        raise EngineError(f'uv build wrote no dotfiles wheel to {destination}')
    return wheels[-1]


def export_base(base: Path, destination: Path) -> None:
    """Copy the base at its commit into `destination`, with the stamp that says which commit it is.

    A checkout is exported from git, so only what the commit holds arrives. A base
    copied out of a bundle has no history to export from, and is copied whole.
    """
    destination.mkdir(parents=True, exist_ok=True)
    if (base / BASE_STAMP).is_file():
        shutil.copytree(base, destination, dirs_exist_ok=True, symlinks=True)
        return
    built_from = base_commit(base)
    if not built_from:
        raise EngineError(f'{paths.under_home(base)} names no commit, so an engine built from it could not say which one it is')
    listed = checkout.git(base, 'ls-tree', '--name-only', built_from)
    present = set(listed.stdout.split())
    with tempfile.TemporaryDirectory(prefix='dotfiles-base-') as scratch:
        archive = Path(scratch) / 'base.tar'
        held = [path for path in BASE_PATHS if path in present]
        archived = checkout.git(base, 'archive', '--format=tar', '-o', str(archive), built_from, '--', *held)
        if archived.returncode != 0:
            raise EngineError(f'git archive would not copy the base at {built_from}', advice=archived.transcript.strip())
        with tarfile.open(archive) as members:
            members.extractall(destination, filter='data')
    (destination / BASE_STAMP).write_text(f'{built_from}\n', encoding='utf-8')


def held_to_lock(base: Path, scratch: Path) -> list[str]:
    """The constraint and override flags that hold an install to the base's lock, as install.sh passes them."""
    try:
        pins = uv_lock.read(base)
    except uv_lock.Unexportable as unexportable:
        raise EngineError(f'uv export would not read {base / uv_lock.LOCK_FILE}', advice=str(unexportable)) from unexportable
    return pins.arguments(scratch) if pins is not None else []


def install_from(base: Path) -> bool:
    """Reinstall the engine from the base's commit, held to its lock, as a tool rather than editable."""
    with stamped_copy(base) as tree:
        held = held_to_lock(tree, tree.parent)
        return run(['uv', 'tool', 'install', '--reinstall', *held, str(tree)], output=Output.STREAM).ok


def install_wheel(wheel: Path, wheels: Path, base: Path) -> bool:
    """Reinstall the engine from a bundle's wheel, resolving every dependency from the wheels beside it."""
    offline = ['--offline', '--no-index', '--find-links', str(wheels), '--no-python-downloads']
    with tempfile.TemporaryDirectory(prefix='dotfiles-engine-') as scratch:
        held = held_to_lock(base, Path(scratch))
        return run(['uv', 'tool', 'install', '--reinstall', *offline, *held, str(wheel)], output=Output.STREAM).ok


def adopt_base(bundled: Path) -> Path:
    """Put a bundle's base at `paths.installed_base()`, staged beside it and renamed into place once whole."""
    target = paths.installed_base()
    target.parent.mkdir(parents=True, exist_ok=True)
    staged = Path(tempfile.mkdtemp(prefix='.base-', dir=target.parent))
    retired = target.with_name(f'.base-retired-{os.getpid()}')
    try:
        shutil.copytree(bundled, staged, dirs_exist_ok=True, symlinks=True)
        if target.exists():
            target.rename(retired)
        try:
            staged.rename(target)
        except OSError:
            if retired.exists():
                retired.rename(target)
            raise
    except OSError as unplaced:
        shutil.rmtree(staged, ignore_errors=True)
        raise EngineError(f"the bundle's base could not be put at {paths.under_home(target)}: {unplaced}") from unplaced
    shutil.rmtree(retired, ignore_errors=True)
    return target


def relaunch(built_from: str, base: Path) -> None:
    """Run this command again from the engine just installed, marked so that run does not relaunch.

    `DOTFILES_DIR` names the base that engine was built from. A shell started
    before the switch still exports the clone, and the new run would deploy it.
    """
    entry_point = shutil.which('dotfiles')
    if entry_point is None:
        raise EngineError('the engine was reinstalled, and no dotfiles is on PATH to run again', advice='check `uv tool dir --bin`')
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        os.execve(entry_point, [entry_point, *sys.argv[1:]], {**os.environ, RELAUNCHED: built_from, 'DOTFILES_DIR': str(base)})
    except OSError as unstarted:
        raise EngineError(
            f'the engine was reinstalled, and {entry_point} would not start: {unstarted}', advice='run the command again'
        ) from unstarted


def relaunched() -> bool:
    return bool(os.environ.get(RELAUNCHED))
