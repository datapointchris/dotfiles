"""Putting a file or a link at its path, and giving one its execute bit.

A replacement lands in one rename, so a reader sees the old file or the new one.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

from dotfiles import logging

log = logging.get_logger('file_placement')


def make_executable(path: Path) -> None:
    """chmod +x, preserving whatever else the mode says."""
    path.chmod(path.stat().st_mode | 0o111)


def write_through_rename(path: Path, write: Callable[[Path], object]) -> None:
    """Replace `path` whole with what `write` puts in a file beside it, so a reader sees the old file or the new one.

    The staged file takes a unique name in `path`'s own directory, so two writers never share it.
    It is synced before the rename and removed if anything fails.
    """
    handle, staged = tempfile.mkstemp(dir=path.parent, prefix=f'.{path.name}.')
    os.close(handle)
    try:
        write(Path(staged))
        with open(staged, 'rb+') as written:
            os.fsync(written.fileno())
        os.replace(staged, path)
    except BaseException:
        Path(staged).unlink(missing_ok=True)
        raise


def link_through_rename(path: Path, points_to: Path | str) -> None:
    """Replace `path` with a symlink to `points_to` in one rename, staged in a uniquely named directory beside it."""
    holder = Path(tempfile.mkdtemp(dir=path.parent, prefix=f'.{path.name}.'))
    try:
        (holder / path.name).symlink_to(points_to)
        os.replace(holder / path.name, path)
    finally:
        shutil.rmtree(holder, ignore_errors=True)


def replace_tree(staged: Path, root: Path) -> None:
    """Swap a whole directory tree at `root` for `staged`, which sits on the same filesystem.

    Two renames, so a reader that starts during the swap finds no tree for two
    system calls rather than half a tree for the length of a copy or an unpack.
    The old tree is moved aside first and removed only once the new one is in
    place. A rename that fails puts the old tree back and raises the OSError.
    """
    retired = root.with_name(f'{root.name}.retired')
    shutil.rmtree(retired, ignore_errors=True)
    try:
        if root.exists():
            root.rename(retired)
        staged.rename(root)
    except OSError:
        if retired.exists() and not root.exists():
            retired.rename(root)
        raise
    shutil.rmtree(retired, ignore_errors=True)


def install(source: Path, target: Path, *, executable: bool = True) -> bool:
    """Put a downloaded file at `target`, even when `target` is running.

    Through a temporary name in the target's own directory and `os.replace`. The
    kernel answers ETXTBSY to a write into a running executable, so writing into
    `target` would fail on every apply while a service holds its binary open. A
    process still executing the replaced binary keeps its own inode, and the next
    start picks up the new one.

    **`shutil.move` is not a way round it.** The download is staged under `/tmp`, and
    across two filesystems a move falls back to a copy into the live path.
    """
    began = time.perf_counter()
    target.parent.mkdir(parents=True, exist_ok=True)

    def staged_copy(beside: Path) -> None:
        shutil.copy2(source, beside)
        # A binary earns the bit; a systemd unit is read rather than run, so the
        # mode would only mislead whoever next lists the directory.
        if executable:
            beside.chmod(beside.stat().st_mode | 0o111)
        else:
            beside.chmod(beside.stat().st_mode & ~0o111)

    ok = True
    try:
        write_through_rename(target, staged_copy)
    except OSError:
        ok = False
    log.debug('installed', source=str(source), target=str(target), ok=ok, seconds=round(time.perf_counter() - began, 3))
    return ok
