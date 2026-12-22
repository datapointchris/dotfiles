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


def install(source: Path, target: Path, *, executable: bool = True) -> bool:
    """Put a downloaded file at `target`, even when `target` is running.

    Through a temporary name in the target's own directory and `os.replace`,
    never by writing into `target` itself. The kernel refuses to open a running
    executable for writing and returns ETXTBSY, and `shutil.copy2` and a
    `destination.open('wb')` both do exactly that.

    **`shutil.move` is not a way round it.** It renames only within one
    filesystem and falls back to copy-then-unlink across two, and here it is
    always across two: the download is staged in a `TemporaryDirectory` under
    `/tmp`, which is tmpfs, while `~/.local/bin` is on the root ext4. So the move
    that looks atomic degrades to a copy into the live path.

    Replacing unlinks the old inode instead of writing through it. A process
    still executing the old binary keeps its own inode and is undisturbed; the
    next start picks up the new one. That is why nothing has to be stopped before
    an apply, and why this needs no knowledge of what happens to be running.

    Writing through instead is a permanent failure for any long-running tool
    installed from a release: a service under `Restart=always` holds its binary
    open indefinitely, so every apply refuses with ETXTBSY and the tool stays at
    whatever version it was when the service started.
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
