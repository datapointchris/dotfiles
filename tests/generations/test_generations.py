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
from dotfiles.symlinks import core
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
    assert apply(box).generation == 2
    team = 'team-overlay/configs/common/.config/team/config.yml'
    assert (box.root / '2' / team).stat().st_mtime_ns == (box.root / '1' / team).stat().st_mtime_ns, 'a switch reloads no unit file'

    shutil.rmtree(generations.overlay_path(TEAM_OVERLAY, box.home))
    with pytest.raises(generations.OverlayAbsent, match=TEAM_OVERLAY):
        generations.plan(box)
    with pytest.raises(generations.OverlayAbsent, match=TEAM_OVERLAY):
        apply(box)
    assert generations.kept(box.root) == (1, 2)

    # A profile naming an overlay whose clone is missing, while the user rolls back to a kept generation.
    rolled_back = apply(box, generation=1)
    assert (rolled_back.refused, rolled_back.failed, generations.current(box.root)) == ((), (), 1)
    assert (box.home / '.config/syncer/config.toml').read_text() == 'base syncer\n'


# ─── Drift ─────────────────────────────────────────────────────────────────────


def test_desk_edit_reads_as_drift_and_a_file_of_the_box_s_own_stays_foreign(tmp_path: Path) -> None:
    box = fixture_box(tmp_path, TEAM_OVERLAY)
    # A box holding a file of its own at a path that the profile deploys, with no earlier generation.
    own = write_tree(box.home, {'.config/team/config.yml': 'mine\n'}) / '.config/team/config.yml'
    assert [target for target, _ in apply(box).refused] == ['.config/team/config.yml']
    lazy_lock = box.home / '.config/nvim/lazy-lock.json'
    lazy_lock.write_text('{"edited": 1}\n')
    # A program that saves by write-then-rename, which replaces the link with a file.
    syncer = box.home / '.config/syncer/config.toml'
    syncer.unlink()
    syncer.write_text('saved by rename\n')

    drift = [row for row in generations.plan(box) if row.row is Row.DRIFT]
    assert [row.subject for row in drift] == [
        '~/.config/nvim/lazy-lock.json changed since generation 1',
        '~/.config/syncer/config.toml was replaced by a file that differs from generation 1',
    ]
    assert drift[0].detail == 'its source is ~/dotfiles/configs/common/.config/nvim/lazy-lock.json'
    assert rows_of(box, Row.FOREIGN) == [(Row.FOREIGN, '~/.config/team/config.yml')]
    with pytest.raises(generations.Drifted) as refused:
        apply(box)
    assert refused.value.code is ExitCode.USAGE
    assert generations.kept(box.root) == (1,)
    assert lazy_lock.read_text() == '{"edited": 1}\n'

    applied = apply(box, discard_drift=True)
    assert applied.generation == 2
    assert (lazy_lock.read_text(), syncer.read_text()) == ('{"base": 1}\n', 'base syncer\n')
    kept_edits = box.root / '1/base/configs/common/.config'
    assert (kept_edits / 'nvim/lazy-lock.json').read_text() == '{"edited": 1}\n'
    assert (kept_edits / 'syncer/config.toml').read_text() == 'saved by rename\n'
    assert [target for target, _ in applied.refused] == ['.config/team/config.yml'] and own.read_text() == 'mine\n'
    assert rows_of(box, Row.DRIFT, Row.FOREIGN, Row.CHANGE) == [(Row.FOREIGN, '~/.config/team/config.yml')]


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
    # A copy box holding somebody's own file at a template's target, and a person who asks for force there.
    prs = write_tree(box.home, {'.config/prs/config.yml': 'my own notes\n'}) / '.config/prs/config.yml'
    with pytest.raises(core.ForceUnavailable):
        apply(box, force=True)
    assert [target for target, _ in apply(box).refused] == ['.config/prs/config.yml'] and prs.read_text() == 'my own notes\n'

    terminal = box.home / 'AppData/Roaming/terminal.json'
    lazy_lock = box.home / '.config/nvim/lazy-lock.json'
    assert terminal.read_text() == '{"windows": true}\n' and not terminal.is_symlink()
    assert (box.home / '.config/atuin/config.toml').read_text() == 'local atuin\n'
    assert (box.root / generations.CURRENT).read_text() == '1\n'
    assert not [path for path in box.home.rglob('*') if path.is_symlink()]

    (box.base / 'configs/common/.config/nvim/lazy-lock.json').write_text('{"base": 2}\n')
    (box.base / 'configs/common/.config/syncer/config.toml').write_text('base syncer, second\n')
    added = write_tree(box.base, {'configs/common/.config/added/added.conf': 'added\n'}) / 'configs/common/.config/added/added.conf'
    syncer_directory = box.home / '.config/syncer'
    shutil.rmtree(syncer_directory)
    syncer_directory.write_text('a file where a directory belongs\n')
    stopped = apply(box)
    assert (stopped.generation, stopped.current, [target for target, _ in stopped.failed]) == (2, False, ['.config/syncer/config.toml'])
    assert generations.current(box.root) == 1
    assert rows_of(box, Row.PARTLY_APPLIED, Row.DRIFT) == [(Row.PARTLY_APPLIED, 'generation 2 stopped after 2 of 3 copies')]

    # The source drops a file that the stopped pass copied, before the pass that finishes.
    added.unlink()
    syncer_directory.unlink()
    finished = apply(box)
    assert (finished.generation, finished.current, finished.removed) == (3, True, ('.config/added/added.conf',))
    assert not (box.home / '.config/added').exists()
    assert (box.root / generations.CURRENT).read_text() == '3\n'
    assert lazy_lock.read_text() == '{"base": 2}\n'
    assert (box.home / '.config/syncer/config.toml').read_text() == 'base syncer, second\n'
    assert rows_of(box, Row.PARTLY_APPLIED, Row.DRIFT, Row.FOREIGN, Row.CHANGE) == [(Row.FOREIGN, '~/.config/prs/config.yml')]
