"""Generations on fixture boxes: a fixture base, a team overlay, a local overlay and profiles, each under `tmp_path`."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from dotfiles import generations
from dotfiles import profile
from dotfiles.generations import Box
from dotfiles.generations import Row
from dotfiles.vocabulary import ExitCode

VALUES = {'PRS_HOST': 'prs.example.invalid'}

BASE_FILES = {
    'configs/common/.config/atuin/config.toml': 'base atuin\n',
    'configs/common/.config/nvim/lazy-lock.json': '{"base": 1}\n',
    'configs/common/.config/prs/config.yml.tmpl': 'host: ${PRS_HOST}\n',
    'configs/common/.config/syncer/config.toml': 'base syncer\n',
    'configs/os/linux/.config/hypr/hyprland.conf': 'linux only\n',
    'configs/os/windows/AppData/Roaming/terminal.json': '{"windows": true}\n',
    'shell/common/aliases.sh': 'alias base=1\n',
    'apps/common/hello': '#!/bin/sh\necho hello\n',
    'install/packages.yml': 'base: true\n',
}

TEAM_OVERLAY = '~/code/team-overlay'
TEAM_OVERLAY_FILES = {
    'configs/common/.config/atuin/config.toml': 'team atuin\n',
    'configs/common/.config/team/config.yml': 'team: true\n',
    'install/tool-sets/team-member.yml': 'tools: []\n',
}

LOCAL_OVERLAY = '~/.config/dotfiles/local-overlay'
LOCAL_OVERLAY_FILES = {
    'configs/common/.config/atuin/config.toml': 'local atuin\n',
    'configs/common/.config/dotfiles/config.toml': 'local: true\n',
}

WINDOWS_PLATFORM = {'package_manager': 'winget', 'os_family': 'windows', 'display_stack': 'none', 'virtualization': 'none'}


def write_tree(root: Path, files: Mapping[str, str]) -> Path:
    for relative, text in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    if (script := root / 'apps/common/hello').exists():
        script.chmod(0o755)
    return root


def commit_all(repo: Path) -> str:
    """Commit the tree as it stands, with no hook, and return the commit."""
    identity = {**os.environ, 'GIT_AUTHOR_NAME': 'T', 'GIT_AUTHOR_EMAIL': 't@t', 'GIT_COMMITTER_NAME': 'T', 'GIT_COMMITTER_EMAIL': 't@t'}
    git = ['git', '-c', 'core.hooksPath=/dev/null', '-C', str(repo)]
    if not (repo / '.git').exists():
        subprocess.run(['git', 'init', '-q', str(repo)], check=True)
    subprocess.run([*git, 'add', '-A'], check=True, env=identity)
    subprocess.run([*git, 'commit', '-qm', 'change'], check=True, env=identity)
    return subprocess.run([*git, 'rev-parse', 'HEAD'], check=True, capture_output=True, text=True).stdout.strip()


def fixture_box(tmp_path: Path, *overlays: str, platform: Any = 'archlinux', deploy_by_copy: bool = False) -> Box:
    """A box whose home holds base at `~/dotfiles` and each named overlay at its profile path."""
    home = tmp_path / 'home'
    base = write_tree(home / 'dotfiles', BASE_FILES)
    for given, files in ((TEAM_OVERLAY, TEAM_OVERLAY_FILES), (LOCAL_OVERLAY, LOCAL_OVERLAY_FILES)):
        if given in overlays:
            write_tree(generations.overlay_path(given, home), files)
    declared: dict[str, Any] = {'schema_version': 1, 'machine': 'fixture-box', 'platform': platform, 'overlays': list(overlays)}
    if deploy_by_copy:
        declared['deploy_by_copy'] = True
    return Box(profile.from_mapping(declared, 'fixture profile'), base, home, home / '.local/share/dotfiles/generations', VALUES)


def apply(box: Box, **options: Any) -> generations.Applied:
    with generations.apply_lock(box.root) as held:
        return generations.apply(box, held, **options)


def rows_of(box: Box, *kinds: Row) -> list[tuple[Row, str]]:
    return [(row.row, row.subject) for row in generations.plan(box) if not kinds or row.row in kinds]


# ─── Overlays stack over base ──────────────────────────────────────────────────


def test_higher_overlay_replaces_lower_file_and_plan_names_it(tmp_path: Path) -> None:
    box = fixture_box(tmp_path, TEAM_OVERLAY, LOCAL_OVERLAY)
    first = commit_all(box.base)
    write_tree(box.home, {'.config/prs/config.yml': 'host: rendered.before.generations\n'})
    applied = apply(box)
    assert applied.refused == ()

    atuin = box.home / '.config/atuin/config.toml'
    assert atuin.read_text() == 'local atuin\n'
    assert atuin.resolve().is_relative_to(box.root / str(applied.generation) / 'local-overlay')
    assert (box.home / '.config/syncer/config.toml').resolve().is_relative_to(box.root / str(applied.generation) / 'base')
    assert (box.home / '.config/team/config.yml').read_text() == 'team: true\n'
    assert (box.home / '.config/prs/config.yml').read_text() == 'host: prs.example.invalid\n'
    assert (box.home / '.config/hypr/hyprland.conf').exists()
    assert not (box.home / 'AppData').exists()
    assert rows_of(box) == [(Row.REPLACE, '~/.config/atuin/config.toml, local-overlay over team-overlay over base')]

    (box.base / 'configs/common/.config/atuin/config.toml').write_text('base atuin, edited\n')
    (box.base / 'configs/common/.config/syncer/config.toml').write_text('base syncer, edited\n')
    second = commit_all(box.base)
    assert rows_of(box, Row.SHADOWED, Row.CHANGE) == [
        (Row.SHADOWED, "~/.config/atuin/config.toml, base changed under local-overlay's copy"),
        (Row.CHANGE, f'1 file, base {first[:7]} to {second[:7]}'),
    ]

    shutil.rmtree(generations.overlay_path(TEAM_OVERLAY, box.home))
    with pytest.raises(generations.OverlayAbsent, match=TEAM_OVERLAY):
        generations.plan(box)
    with pytest.raises(generations.OverlayAbsent, match=TEAM_OVERLAY):
        apply(box)
    assert generations.kept(box.root) == (applied.generation,)


# ─── Drift ─────────────────────────────────────────────────────────────────────


def test_desk_edit_reads_as_drift_and_apply_refuses(tmp_path: Path) -> None:
    box = fixture_box(tmp_path, TEAM_OVERLAY)
    apply(box)
    lazy_lock = box.home / '.config/nvim/lazy-lock.json'
    lazy_lock.write_text('{"edited": 1}\n')

    drift = [row for row in generations.plan(box) if row.row is Row.DRIFT]
    assert [(row.subject, row.detail) for row in drift] == [
        ('~/.config/nvim/lazy-lock.json changed since generation 1', 'its source is ~/dotfiles/configs/common/.config/nvim/lazy-lock.json')
    ]
    with pytest.raises(generations.Drifted) as refused:
        apply(box)
    assert refused.value.code is ExitCode.USAGE
    assert generations.kept(box.root) == (1,)
    assert lazy_lock.read_text() == '{"edited": 1}\n'

    applied = apply(box, discard_drift=True)
    assert applied.generation == 2
    assert lazy_lock.read_text() == '{"base": 1}\n'
    assert rows_of(box, Row.DRIFT, Row.CHANGE) == []


# ─── The apply lock ────────────────────────────────────────────────────────────

HOLDS_THE_LOCK = """
import sys
from pathlib import Path
from dotfiles import generations
with generations.apply_lock(Path(sys.argv[1]), command='fixture holder'):
    print('held', flush=True)
    sys.stdin.read()
"""


def test_second_apply_refuses_while_one_runs(tmp_path: Path) -> None:
    root = tmp_path / 'generations'
    holder = subprocess.Popen([sys.executable, '-c', HOLDS_THE_LOCK, str(root)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout is not None and holder.stdout.readline() == 'held\n'
        with pytest.raises(generations.ApplyRunning) as refused, generations.apply_lock(root):
            pytest.fail('a second holder took the lock')
        assert f'pid {holder.pid}' in str(refused.value)
        assert refused.value.code is not ExitCode.CONVERGED
    finally:
        holder.communicate('', timeout=30)
    assert generations.lock_path(root).is_file()
    with generations.apply_lock(root) as held:
        assert held.path == generations.lock_path(root)
    assert generations.lock_path(root).is_file()


# ─── A failure keeps the previous generation, and a kept one rolls back ────────

KILLED_MID_SNAPSHOT = """
import os, signal, sys
from collections.abc import Mapping
from pathlib import Path
from dotfiles import generations, profile

class DiesOnSecondRead(Mapping):
    def __init__(self, values):
        self.values, self.reads = values, 0
    def __getitem__(self, name):
        return self.values[name]
    def __iter__(self):
        return iter(self.values)
    def __len__(self):
        return len(self.values)
    def get(self, name, default=None):
        self.reads += 1
        if self.reads == 2:
            os.kill(os.getpid(), signal.SIGKILL)
        return self.values.get(name, default)

profile_file, base, home, root = (Path(argument) for argument in sys.argv[1:])
box = generations.Box(profile.load(profile_file), base, home, root, DiesOnSecondRead({'PRS_HOST': 'prs.example.invalid'}))
with generations.apply_lock(root) as held:
    generations.apply(box, held)
"""


def test_failed_apply_keeps_the_previous_generation_and_rollback_restores_one(tmp_path: Path) -> None:
    box = fixture_box(tmp_path)
    apply(box)
    syncer = box.home / '.config/syncer/config.toml'
    (box.base / 'configs/common/.config/syncer/config.toml').write_text('base syncer, second\n')
    profile_file = profile.write(box.profile, tmp_path / 'profile.yml')

    killed = subprocess.run(
        [sys.executable, '-c', KILLED_MID_SNAPSHOT, str(profile_file), str(box.base), str(box.home), str(box.root)], check=False
    )
    assert killed.returncode == -signal.SIGKILL
    assert [entry.name.startswith(generations.STAGING_PREFIX) for entry in box.root.iterdir() if entry.is_dir()].count(True) == 1
    assert generations.kept(box.root) == (1,)
    assert generations.current(box.root) == 1
    assert syncer.read_text() == 'base syncer\n'

    added = box.home / '.config/added/added.conf'
    write_tree(box.base, {'configs/common/.config/added/added.conf': 'added\n'})
    assert apply(box).generation == 2
    assert not any(entry.name.startswith(generations.STAGING_PREFIX) for entry in box.root.iterdir())
    assert syncer.read_text() == 'base syncer, second\n'
    assert added.read_text() == 'added\n'

    rolled_back = apply(box, generation=1)
    assert (rolled_back.generation, rolled_back.written, generations.current(box.root)) == (1, False, 1)
    assert syncer.read_text() == 'base syncer\n'
    assert not added.exists() and not added.parent.exists()

    for _ in range(5):
        apply(box)
    assert generations.kept(box.root) == (3, 4, 5, 6, 7)


# ─── A box that deploys by copy ────────────────────────────────────────────────


def test_windows_copy_applies_from_the_generation(tmp_path: Path) -> None:
    box = fixture_box(tmp_path, LOCAL_OVERLAY, platform=WINDOWS_PLATFORM, deploy_by_copy=True)
    apply(box)

    terminal = box.home / 'AppData/Roaming/terminal.json'
    lazy_lock = box.home / '.config/nvim/lazy-lock.json'
    assert terminal.read_text() == '{"windows": true}\n' and not terminal.is_symlink()
    assert (box.home / '.config/atuin/config.toml').read_text() == 'local atuin\n'
    assert (box.root / generations.CURRENT).read_text() == '1\n'
    assert not [path for path in box.home.rglob('*') if path.is_symlink()]

    (box.base / 'configs/common/.config/nvim/lazy-lock.json').write_text('{"base": 2}\n')
    (box.base / 'configs/common/.config/syncer/config.toml').write_text('base syncer, second\n')
    syncer_directory = box.home / '.config/syncer'
    shutil.rmtree(syncer_directory)
    syncer_directory.write_text('a file where a directory belongs\n')
    stopped = apply(box)
    assert (stopped.generation, stopped.current, [target for target, _ in stopped.failed]) == (2, False, ['.config/syncer/config.toml'])
    assert generations.current(box.root) == 1
    assert rows_of(box, Row.PARTLY_APPLIED, Row.DRIFT) == [(Row.PARTLY_APPLIED, 'generation 2 stopped after 1 of 2 copies')]

    syncer_directory.unlink()
    finished = apply(box)
    assert (finished.generation, finished.current) == (3, True)
    assert (box.root / generations.CURRENT).read_text() == '3\n'
    assert lazy_lock.read_text() == '{"base": 2}\n'
    assert (box.home / '.config/syncer/config.toml').read_text() == 'base syncer, second\n'
    assert rows_of(box, Row.PARTLY_APPLIED, Row.DRIFT, Row.CHANGE) == []
