"""The generation scenarios, driven through `dotfiles` the way a desk runs them.

`tests/generations/test_generations.py` pins each mechanism on a fixture box. This
module asks what only the front door answers: which verb names a replaced or an
edited file, which exit code a caller branches on, and what a second command does
while an apply holds the lock.
"""

from __future__ import annotations

import errno
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from dotfiles import generations
from dotfiles.vocabulary import ExitCode
from matrix.harness import Invocation
from matrix.harness import Sandbox
from matrix.harness import unwrapped

PROFILE = {'machine': 'box', 'platform': 'linux'}

TASK_ROW = {'name': 'task', 'package': 'github.com/go-task/task/v3/cmd/task', 'config': ['.config/task']}
"""A program whose config deploys only where a profile installs it."""


def write(root: Path, relative: str, text: str) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def generations_root(sandbox: Sandbox) -> Path:
    return sandbox.data / 'dotfiles' / 'generations'


def test_config_lands_only_where_its_program_installs(sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
    write(sandbox.repo, 'configs/common/.config/task/taskrc', 'task config\n')
    sandbox.declare(packages={'go_tools': [TASK_ROW]}, profile=PROFILE)

    assert cli('symlinks', 'apply').exit_code == ExitCode.CONVERGED
    assert not (sandbox.home / '.config/task/taskrc').exists()

    sandbox.declare(packages={'go_tools': [TASK_ROW]}, profile={**PROFILE, 'go_tools': ['task']})
    assert cli('symlinks', 'apply').exit_code == ExitCode.CONVERGED
    assert (sandbox.home / '.config/task/taskrc').read_text() == 'task config\n'

    sandbox.declare(
        packages={'go_tools': [TASK_ROW, {**TASK_ROW, 'name': 'task-twin', 'package': 'github.com/go-task/task/v3/cmd/twin'}]},
        profile=PROFILE,
    )
    checked = cli('tool-sets', 'check')
    assert checked.exit_code == ExitCode.ISSUE, checked.output
    assert '.config/task' in unwrapped(checked.output)


def test_higher_overlay_replaces_lower_file_and_plan_names_it(sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
    write(sandbox.repo, 'configs/common/.config/app/app.conf', 'base\n')
    overlay = sandbox.root / 'team-overlay'
    write(overlay, 'configs/common/.config/app/app.conf', 'team\n')
    sandbox.declare(profile={**PROFILE, 'overlays': [str(overlay)]})

    planned = cli('symlinks', 'plan')
    assert planned.exit_code == ExitCode.DRIFT, planned.output
    assert '~/.config/app/app.conf, team-overlay over base' in unwrapped(planned.output)
    assert cli('symlinks', 'apply').exit_code == ExitCode.CONVERGED

    deployed = sandbox.home / '.config/app/app.conf'
    assert deployed.read_text() == 'team\n'
    assert '/team-overlay/' in str(deployed.resolve())

    overlay.rename(sandbox.root / 'moved-aside')
    refused = cli('symlinks', 'plan')
    assert refused.exit_code == ExitCode.ISSUE, refused.output
    assert str(overlay) in unwrapped(refused.output)


def test_desk_edit_reads_as_drift_and_apply_refuses(sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
    write(sandbox.repo, 'configs/common/.config/app/app.conf', 'base\n')
    assert cli('symlinks', 'apply').exit_code == ExitCode.CONVERGED
    deployed = sandbox.home / '.config/app/app.conf'
    deployed.write_text('edited at the desk\n')

    planned = unwrapped(cli('symlinks', 'plan').output)
    assert '~/.config/app/app.conf changed since generation 1' in planned
    assert 'configs/common/.config/app/app.conf' in planned

    left = cli('symlinks', 'apply')
    assert 'dotfiles symlinks apply --discard-drift' in unwrapped(left.output)
    assert deployed.read_text() == 'edited at the desk\n'
    assert cli('symlinks', 'check').exit_code == ExitCode.ISSUE

    assert cli('symlinks', 'apply', '--discard-drift').exit_code == ExitCode.CONVERGED
    assert deployed.read_text() == 'base\n'


HOLDS_THE_LOCK = """
import sys
from pathlib import Path
from dotfiles import generations
with generations.apply_lock(Path(sys.argv[1]), command='a desk apply'):
    print('held', flush=True)
    sys.stdin.read()
"""


def test_second_apply_refuses_while_one_runs(sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
    """A package install writes no generation, so it runs beside a held lock."""
    write(sandbox.repo, 'configs/common/.config/app/app.conf', 'base\n')
    sandbox.declare(
        packages={'uv_tools': {'lint': [{'name': 'ruff'}]}},
        profile={**PROFILE, 'uv_tools': ['ruff']},
    )
    sandbox.uv_installed('ruff')
    root = generations_root(sandbox)
    holder = subprocess.Popen([sys.executable, '-c', HOLDS_THE_LOCK, str(root)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout is not None and holder.stdout.readline() == 'held\n'
        second = cli('symlinks', 'apply')
        assert second.exit_code != ExitCode.CONVERGED
        assert f'pid {holder.pid}' in unwrapped(second.output)
        assert not (sandbox.home / '.config/app/app.conf').exists()

        beside = cli('packages', 'apply', '--package', 'ruff')
        assert beside.exit_code == ExitCode.CONVERGED, beside.output
    finally:
        holder.communicate('', timeout=30)
    assert (root / '.lock').is_file() or any(root.glob('*lock*'))


def test_failed_apply_keeps_the_previous_generation_and_rollback_restores_one(
    sandbox: Sandbox, cli: Callable[..., Invocation], monkeypatch: pytest.MonkeyPatch
) -> None:
    source = write(sandbox.repo, 'configs/common/.config/app/app.conf', 'first\n')
    write(sandbox.repo, 'configs/common/.config/app/other.conf', 'other\n')
    assert cli('symlinks', 'apply').exit_code == ExitCode.CONVERGED
    deployed = sandbox.home / '.config/app/app.conf'
    root = generations_root(sandbox)
    source.write_text('second\n')

    copies = iter(range(1_000))
    copyfile = shutil.copyfile
    disk_full = True

    def disk_fills_on_the_second_copy(*args: Any, **kwargs: Any) -> Any:
        if disk_full and next(copies) == 1:
            raise OSError(errno.ENOSPC, 'No space left on device')
        return copyfile(*args, **kwargs)

    monkeypatch.setattr(generations.shutil, 'copyfile', disk_fills_on_the_second_copy)
    failed = cli('symlinks', 'apply')
    assert failed.exit_code != ExitCode.CONVERGED, failed.output
    assert 'No space left on device' in unwrapped(failed.output), failed.output
    assert (generations.kept(root), generations.current(root)) == ((1,), 1)
    assert deployed.read_text() == 'first\n'
    disk_full = False

    assert cli('symlinks', 'apply').exit_code == ExitCode.CONVERGED
    assert (generations.kept(root), deployed.read_text()) == ((1, 2), 'second\n')
    assert not any(entry.name.startswith(generations.STAGING_PREFIX) for entry in root.iterdir())

    assert cli('symlinks', 'apply', '--generation', '1').exit_code == ExitCode.CONVERGED
    assert deployed.read_text() == 'first\n'


def test_windows_copy_applies_from_the_generation(sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
    write(sandbox.repo, 'configs/common/.config/app/app.conf', 'copied\n')
    sandbox.declare(profile={**PROFILE, 'machine': 'copybox', 'deploy_by_copy': True})

    assert cli('symlinks', 'apply').exit_code == ExitCode.CONVERGED
    deployed = sandbox.home / '.config/app/app.conf'
    assert not deployed.is_symlink()
    assert deployed.read_text() == 'copied\n'
    assert generations.current(generations_root(sandbox)) == 1
    assert cli('symlinks', 'plan').exit_code == ExitCode.CONVERGED
