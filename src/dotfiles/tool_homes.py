"""Where each tool keeps its state under the XDG homes, and the move out of `~` that gets it there.

Each tool is pointed there by a variable of its own, so the declaration is one row
per variable. Three readers have to agree on it, and each reads it differently:

- `configs/common/.config/environment.d/tool-homes.conf` sets the variables for the
  systemd user manager. `.zshenv`, `.bash_profile` and `.bashrc` source that same
  file, and a test holds it to these rows.
- `processes.run` hands them to every child whose environment sets none, so
  `rustup-init`, `cargo binstall` and `go install` write where the providers look. A
  home the launching shell exported wins.
- `move_into_place` runs at the start of every apply, before anything is measured.
  A provider measured against an empty new home would plan a reinstall of every tool
  the old home still holds.

**A rename keeps the data and is instant on one filesystem.** A running process keeps
its open files across it, and a bind mount keeps its inode. So the move never copies:
a home on another filesystem is reported and left.

**The move leaves a link at the old path until nothing this repo writes names it.** A
process started before the move holds the old path: a shell that exported it, a desk
runner handing it to the units it starts. A file can name it too: a unit's `ExecStart`,
or a launchd job's `PATH`. Each reaches the new place through the link. `retire_links`
removes it once the box has booted since the move. The caller runs it only after a
walk that wrote again every such file this repo deploys or generates. A file another
repo writes is outside that walk, so each one finds the new place before this move
ships. A box that cannot make a link keeps each home where it is.

**The move never deletes anything a person could lose.** Where the new place already
exists, the old one is left and reported, unless it holds only what its tool writes
again, such as a cache.
"""

from __future__ import annotations

import dataclasses as dc
import fnmatch
import os
import shutil
import time
from pathlib import Path

GO_CACHE = Path('.cache/go-build')
"""Go's build cache. The Go env file names it rather than an export, so a run that exports a scratch GOCACHE keeps it."""


@dc.dataclass(frozen=True, slots=True)
class ToolHome:
    """One tool's home: the variable naming it, where it goes, and where it used to sit."""

    variable: str | None
    """The variable the tool reads, or None where nothing exports it from this table.

    Bash's `HISTFILE` is one case. zsh reads the same name for its own history, so only
    bash's rc file sets it. Go's build cache is the other, set in the Go env file.
    """

    place: Path
    """What the variable names, relative to home."""

    left: Path | None = None
    """Where the tool kept its state with the variable unset, relative to home, or None
    where nothing is left there to move."""

    holds: Path | None = None
    """Where the state from `left` goes, where that is not `place` itself.

    minikube appends `.minikube` to a `MINIKUBE_HOME` that does not end in it.
    """

    written_again: tuple[str, ...] = ()
    """The entries of `left` that its tool writes again, as globs: `*` for a cache, or a
    default config in place of the one this repo deploys. Where the new place already
    exists, `left` is removed only when every entry in it matches one."""

    def destination(self, home: Path) -> Path:
        return home / (self.holds or self.place)


HOMES: tuple[ToolHome, ...] = (
    ToolHome('GOPATH', Path('.local/share/go'), Path('go')),
    ToolHome('GOMODCACHE', Path('.local/share/go/pkg/mod')),
    ToolHome('CARGO_HOME', Path('.local/share/cargo'), Path('.cargo')),
    ToolHome('RUSTUP_HOME', Path('.local/share/rustup'), Path('.rustup')),
    ToolHome('NPM_CONFIG_CACHE', Path('.cache/npm'), Path('.npm'), written_again=('*',)),
    ToolHome('DOCKER_CONFIG', Path('.config/docker'), Path('.docker')),
    ToolHome('KUBECONFIG', Path('.config/kube')),
    ToolHome('KUBECACHEDIR', Path('.cache/kube'), Path('.kube/cache'), written_again=('*',)),
    ToolHome('IPYTHONDIR', Path('.config/ipython'), Path('.ipython')),
    ToolHome('PARALLEL_HOME', Path('.config/parallel'), Path('.parallel')),
    ToolHome('TENV_ROOT', Path('.local/share/tenv'), Path('.tenv')),
    ToolHome('MINIKUBE_HOME', Path('.local/share/minikube'), Path('.minikube'), holds=Path('.local/share/minikube/.minikube')),
    # atuin 18.29 ignores XDG_DATA_HOME and keeps a new history in `~/.atuin/data`.
    # Before the next row, so `~/.atuin` stays until this row's link retires.
    ToolHome('ATUIN_DATA_DIR', Path('.local/share/atuin'), Path('.atuin/data')),
    # atuin 18 reads `~/.atuin/config.toml` unless this is set, and writes a commented
    # default there, so the deployed `~/.config/atuin/config.toml` went unread.
    ToolHome('ATUIN_CONFIG_DIR', Path('.config/atuin'), Path('.atuin'), written_again=('config.toml',)),
    ToolHome(None, Path('.local/state/bash/history'), Path('.bash_history')),
    # Go's default build cache on macOS and on Windows.
    ToolHome(None, GO_CACHE, Path('Library/Caches/go-build'), written_again=('*',)),
    ToolHome(None, GO_CACHE, Path('AppData/Local/go-build'), written_again=('*',)),
)


def environment(home: Path | None = None) -> dict[str, str]:
    """Each exported variable, naming its place under `home`."""
    root = home or Path.home()
    return {row.variable: str(root / row.place) for row in HOMES if row.variable}


def place(variable: str, home: Path | None = None) -> Path:
    """Where `variable`'s tool keeps its state under `home`."""
    return Path(environment(home)[variable])


def relative_place(variable: str) -> Path:
    """What `variable` names, relative to home."""
    return next(row.place for row in HOMES if row.variable == variable)


@dc.dataclass(frozen=True, slots=True)
class Moved:
    """What the move did with one old home, as a line a person reads."""

    left: Path
    done: bool
    said: str


def pending(home: Path | None = None) -> list[ToolHome]:
    """Each row whose old home, or the link the move left there, is still there."""
    root = home or Path.home()
    return [row for row in HOMES if row.left and ((root / row.left).exists() or (root / row.left).is_symlink())]


def move_into_place(home: Path | None = None) -> list[Moved]:
    """Move each old home that is still there to its place, and say what became of each."""
    root = home or Path.home()
    return [moved for row in pending(root) if (moved := moved_home(row, root))]


LINKED_UNTIL = 'until an apply after the next boot writes again every file that names it'
"""How long the link at an old home stays, as each move's line says it."""


def moved_home(row: ToolHome, home: Path) -> Moved | None:
    """What became of one old home, or None for a link the move left there.

    Any refusal from the file system is reported against the row it stopped, so the
    rows after it still move and the apply goes on.
    """
    assert row.left is not None
    old, new = home / row.left, row.destination(home)
    try:
        return home_moved_or_refused(row, old, new)
    except OSError as refused:
        return Moved(old, False, f'could not move {tilde(old)} to {tilde(new)}: {refused.strerror or refused}')


def home_moved_or_refused(row: ToolHome, old: Path, new: Path) -> Moved | None:
    if old.is_symlink():
        if old.resolve() == new.resolve():
            return None
        return Moved(old, False, f'{tilde(old)} is a link that does not lead to {tilde(new)}, so it stays')
    if new.exists() or new.is_symlink():
        if not written_again(old, row.written_again):
            return Moved(old, False, f'{tilde(old)} and {tilde(new)} both exist, so {tilde(old)} stays: remove it once nothing reads it')
        if not links_here(old.parent):
            return Moved(old, False, f'{tilde(old)} stays, because this box cannot make the link that would replace it')
        remove(old)
        old.symlink_to(new)
        return Moved(old, True, f'removed {tilde(old)}, because {tilde(new)} holds what its tool reads, and linked it there {LINKED_UNTIL}')
    new.parent.mkdir(parents=True, exist_ok=True)
    os.rename(old, new)
    try:
        old.symlink_to(new)
    except OSError as unlinkable:
        # Back where it was, because a home moved with no link strands every reader
        # that still names the old path, such as a PATH that rustup-init wrote.
        os.rename(new, old)
        return Moved(
            old, False, f'{tilde(old)} stays, because this box cannot link it to {tilde(new)}: {unlinkable.strerror or unlinkable}'
        )
    return Moved(old, True, f'moved {tilde(old)} to {tilde(new)}, and linked it there {LINKED_UNTIL}')


def links_here(directory: Path) -> bool:
    """Whether this box lets a link be made in `directory`, tried with one that is removed at once.

    Group policy forbids it on some Windows boxes, and the move then keeps each home
    where it is.
    """
    probe = directory / f'.tool-homes-link-probe-{os.getpid()}'
    try:
        probe.symlink_to(directory)
    except OSError:
        return False
    probe.unlink()
    return True


def retire_links(home: Path | None = None) -> list[Moved]:
    """Remove each link the move left, where the box has booted since the link was made.

    The caller knows whether its walk wrote again every file that names an old home, so
    it calls this only after such a walk.
    """
    root = home or Path.home()
    booted = booted_at()
    retired = []
    for row in pending(root):
        assert row.left is not None
        old = root / row.left
        if old.is_symlink() and old.resolve() == row.destination(root).resolve() and os.lstat(old).st_mtime < booted:
            old.unlink()
            remove_empty_parents(old, root)
            retired.append(
                Moved(
                    old,
                    True,
                    f'removed the link at {tilde(old)}: the box has booted since the move, and this apply wrote every file that named it',
                )
            )
    return retired


def booted_at() -> float:
    """When this box booted, as a Unix time, or minus infinity where the clock cannot say.

    Linux's `CLOCK_BOOTTIME` and macOS's `CLOCK_MONOTONIC` each count from boot, sleep
    included. Windows has neither, so no link reads as older than the boot, and each
    link the move left there stays.
    """
    if not hasattr(time, 'clock_gettime'):
        return float('-inf')
    clock = getattr(time, 'CLOCK_BOOTTIME', time.CLOCK_MONOTONIC)
    return time.time() - time.clock_gettime(clock)


def written_again(old: Path, globs: tuple[str, ...]) -> bool:
    """Whether every entry in `old` matches one of `globs`, so its tool writes each again."""
    if not globs or not old.is_dir() or old.is_symlink():
        return False
    return all(any(fnmatch.fnmatch(entry, glob) for glob in globs) for entry in os.listdir(old))


def remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink()


def remove_empty_parents(path: Path, home: Path) -> None:
    """Remove each directory above `path` that its removal left empty, stopping at `home`."""
    for parent in path.parents:
        if parent == home or home not in parent.parents:
            return
        try:
            parent.rmdir()
        except OSError:
            return


def tilde(path: Path) -> str:
    home = Path.home()
    return f'~/{path.relative_to(home)}' if path.is_relative_to(home) else str(path)
