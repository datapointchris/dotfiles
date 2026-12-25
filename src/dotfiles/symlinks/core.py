"""Dotfiles symlink manager: configuration constants, utilities, and management functions."""

import dataclasses as dc
import enum
import fnmatch
import os
import tomllib
from collections.abc import Callable
from collections.abc import Collection
from collections.abc import Iterable
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

from dotfiles import coordinates as axes
from dotfiles import paths
from dotfiles import refusal
from dotfiles import tool_homes
from dotfiles.output import err_console
from dotfiles.symlinks import template
from dotfiles.vocabulary import ExitCode


class Ownership(enum.StrEnum):
    """Who put a target where a declared link belongs.

    An enum rather than the three bare strings it replaced, because the caller
    that reads it is a dispatch with a branch per member and a fallthrough meaning
    converged. Over strings a fourth answer added here reads as converged at that
    fallthrough with nothing failing; over members, `verdict`'s `assert_never`
    is a type error the moment this class grows.
    """

    ABSENT = 'absent'
    """Nothing is at the target, not even a broken link."""

    OURS = 'ours'
    """A symlink resolving inside the repo, which this manager may replace."""

    FOREIGN = 'foreign'
    """Anything else, including every regular file — so on a copy machine this is
    the only answer available, which is why `Observed.ownership` is left empty
    there rather than filled with it."""


# ─── Configuration ────────────────────────────────────────────────────────────

# The deepest deployed paths sit exactly on this ceiling with no margin —
# `.config/nvim/lua/plugins/<plugin>.lua` is most of them, five components
# below `$HOME`. Lowering this, or deploying anything a level deeper, drops
# those links out of the orphan scan silently: they are still deployed, and
# nothing ever reports them stale. `test_no_declared_config_sits_below_the_
# search_ceiling` is what fails instead of the silence.
SEARCH_DEPTH = 5

CLEANUP_DIRS = ['.config', '.local/shell', '.local/share/applications']

PROTECTED_DIRS = {
    '.local/state/claude',
    '.local/state/claude/locks',
    '.local/state/nvim',
    '.local/share/nvim',
    '.cache',
    '.venv',
    '.git',
}

EXCLUDE_PATTERNS = [
    'tmux/plugins/',
    '.tmux/plugins/',
    '.git/',
    '.DS_Store',
    'Thumbs.db',
    'desktop.ini',
    '*.tmp',
    '*.temp',
    '*.log',
    '*.cache',
    '*.swap',
    '*.swp',
    '*~',
    'node_modules/',
    '.venv/',
    '__pycache__/',
    '*.pyc',
    '.pytest_cache/',
]

TOOL_DATA_HOMES = tuple(f'{home.place}/' for home in tool_homes.HOMES if home.place.parts[:2] == ('.local', 'share'))
"""Each tool home under `~/.local/share`, where a tool keeps its installs and data and
nothing is deployed. Read from `tool_homes`, which owns where each one is."""

# Directories to skip entirely during symlink searches (never descend into these)
#
# `~/Library` names its expensive subtrees rather than the whole directory.
# It is a reachable deployment target on macOS, so an exclusion on the parent
# would take anything deployed under it too — silently, because a link the scan
# never reaches is a link nothing reports stale. Excluding `Application Support`
# with a carve-out for a deployed path was rejected for the same reason: that
# writes one file's location into a general exclusion list, so the next thing
# deployed beside it stops being scanned with nothing to say so.
#
# `Messages/Attachments` and `Mail` are named because scanning `~/Library` is a
# cost paid on every plan, apply and check, and neither is reachable as a
# deployment target. `Attachments` fans out over two levels of hex, both inside
# `SEARCH_DEPTH`, so the walk would iterate the whole of it.
EXCLUDE_SEARCH_DIRS = [
    'Library/Caches/',
    'Library/Containers/',
    'Library/Group Containers/',
    'Library/Developer/',
    'Library/Mobile Documents/',
    'Library/Messages/Attachments/',
    'Library/Mail/',
    '.Trash/',
    'Applications/',
    'Movies/',
    'Music/',
    'Pictures/',
    'Downloads/',
    '.cache/',
    '.local/share/Trash/',
    'snap/',
    'node_modules/',
    '.nvm/',
    '.pyenv/',
    *TOOL_DATA_HOMES,
    '.rbenv/',
    '.git/',
    'venv/',
    '.venv/',
    'env/',
    '__pycache__/',
    '.pytest_cache/',
    '.mypy_cache/',
    '.ruff_cache/',
    'vendor/',
    '.bundle/',
    'target/',
    'dist/',
    'build/',
    '.idea/',
    '.vscode/',
    '.vim/',
]

EXCLUDED_SEARCH_SEQUENCES = tuple(tuple(Path(pattern).parts) for pattern in EXCLUDE_SEARCH_DIRS)


# ─── Utilities ────────────────────────────────────────────────────────────────


def ends_in_an_excluded_run(parts: tuple[str, ...]) -> bool:
    """Whether an excluded run finishes at the last of these components.

    Whole components, never substrings: `.config/environment.d` contains `env` and
    `.local/share/buildkit` contains `build`, and both are real deployment targets.
    """
    return any(parts[-len(sequence) :] == sequence for sequence in EXCLUDED_SEARCH_SEQUENCES if len(sequence) <= len(parts))


def is_excluded_search_dir(path: Path) -> bool:
    """Whether an excluded run appears anywhere in this path.

    The walk does not ask this. It asks `ends_in_an_excluded_run` about a path whose
    parent it has already admitted, because testing every prefix at each step would
    take most of the walk's time.
    """
    parts = path.parts
    return any(ends_in_an_excluded_run(parts[:end]) for end in range(1, len(parts) + 1))


def should_exclude(path: Path) -> bool:
    """Check if a file should be excluded from symlinking."""
    path_str = str(path)
    filename = path.name

    for pattern in EXCLUDE_PATTERNS:
        if pattern.endswith('/'):
            # e.g. ".git/" must match path components, not prefix-match filenames like ".gitconfig"
            dir_name = pattern.rstrip('/')
            if f'/{dir_name}/' in path_str or path_str.startswith(f'{dir_name}/'):
                return True
        elif '*' in pattern and fnmatch.fnmatch(filename, pattern) or filename == pattern:
            return True

    return False


def make_relative_symlink(source: Path, target: Path) -> Path:
    """Calculate relative path from target's parent to source for symlink creation."""
    return source.relative_to(target.parent, walk_up=True)


def resolve_broken_symlink(symlink: Path) -> Path | None:
    """Resolve a broken symlink's target path, returning None if it can't be resolved."""
    if not symlink.is_symlink():
        return None

    try:
        target = symlink.readlink()
        if target.is_absolute():
            return target
        return (symlink.parent / target).resolve()
    except (OSError, RuntimeError):
        return None


def cleanup_empty_directories(base_dir: Path, dirs_to_clean: list[Path]) -> list[Path]:
    """Remove empty directories within specified paths, skipping protected dirs."""
    removed = []
    for cleanup_dir in dirs_to_clean:
        if not cleanup_dir.exists():
            continue

        # Walk deepest-first so parent dirs become empty after children are removed
        for dirpath in sorted(cleanup_dir.rglob('*'), key=lambda p: len(p.parts), reverse=True):
            if not dirpath.is_dir() or any(dirpath.iterdir()):
                continue

            try:
                relative = dirpath.relative_to(base_dir)
                if any(str(relative) == p or str(relative).startswith(f'{p}/') for p in PROTECTED_DIRS):
                    continue
            except ValueError:
                pass

            try:
                dirpath.rmdir()
                try:
                    removed.append(dirpath.relative_to(base_dir))
                except ValueError:
                    removed.append(dirpath)
            except (OSError, PermissionError):
                pass

    return removed


def stands_in_for_an_excluded_directory(entry: os.DirEntry[str], parts: tuple[str, ...]) -> bool:
    """Whether this link is indistinguishable from an excluded directory to
    everything downstream, and so is refused rather than returned.

    Both halves have to be established. A target that cannot be stat'd is not a
    directory as far as this can tell, which is the same answer a broken link gets
    — and a broken link is the one thing the orphan scan exists to find.

    The distinction it draws is the subtlest in the walk and is not visible from
    either caller: a link *named* `Downloads` that points at a directory is refused,
    and `Downloads.txt` beside it pointing at a file is kept. At module level
    because it closes over nothing and because a decision that fine is owed a test
    of its own rather than reaching it through a traversal.
    """
    try:
        points_at_a_directory = entry.is_dir()
    except OSError:
        return False
    return points_at_a_directory and ends_in_an_excluded_run((*parts, entry.name))


class Unreadable(NamedTuple):
    """One path the walk could not read, and why.

    `errno` is the field a caller branches on; `strerror` is libc's sentence for
    it and varies by platform and locale, so a test comparing that string is
    asserting on rendered output, which no test may do.
    """

    path: Path
    errno: int
    strerror: str


@dc.dataclass(frozen=True, slots=True)
class Scan:
    """What the walk found, and what it could not read.

    `skipped` is carried rather than only printed because a shorter list and a
    complete one are otherwise the same answer to the caller, and the warning that
    distinguishes them is prose on a stream nobody parses.

    **Neither field has a default.** An empty `skipped` is the claim that every
    directory was read, and a `Scan()` that promised it by omission would be the
    conflation this type exists to end.
    """

    found: tuple[Path, ...]
    skipped: tuple[Unreadable, ...]


def find_symlinks(base_dir: Path) -> Scan:
    """Every symlink under base_dir, depth-limited and exclusion-aware.

    `os.scandir` departs from using `pathlib.Path` for every filesystem
    operation, with a number behind it: over one home directory,
    `iterdir` 0.59s, `Path.walk` 0.54s, this 0.13s. Both alternatives discard the
    entry type the directory read already carried, so every is-it-a-link question
    costs another syscall.

    A symlink is a result rather than a place to descend, whatever it points at,
    which is what stops a link to an ancestor turning the walk into a loop.

    Failure is caught per entry, never around the loop: an orphan scan that stops
    early reports a machine with no orphans.

    **The exclusions apply below the root, never to the root.** A caller naming a
    directory has said to scan it, so `find_symlinks(~/Downloads/x)` scans where
    `is_excluded_search_dir` answers True about that same path.
    """
    symlinks: list[Path] = []
    skipped: list[Unreadable] = []

    def walk(directory: Path, depth: int = 0) -> None:
        if depth >= SEARCH_DEPTH:
            return
        try:
            with os.scandir(directory) as scan:
                entries = list(scan)
        except OSError as unreadable:
            skipped.append(Unreadable(directory, unreadable.errno or 0, unreadable.strerror or ''))
            err_console.print(f'[yellow]not scanned for orphans:[/] {directory} ({unreadable.strerror})')
            return
        parts = directory.parts
        for entry in entries:
            try:
                is_link = entry.is_symlink()
                descend = not is_link and entry.is_dir(follow_symlinks=False)
            except OSError as unreadable:
                skipped.append(Unreadable(Path(entry.path), unreadable.errno or 0, unreadable.strerror or ''))
                err_console.print(f'[yellow]not examined:[/] {entry.path} ({unreadable.strerror})')
                continue
            if is_link and not stands_in_for_an_excluded_directory(entry, parts):
                symlinks.append(Path(entry.path))
            elif descend and not ends_in_an_excluded_run((*parts, entry.name)):
                walk(Path(entry.path), depth + 1)

    walk(base_dir)
    return Scan(tuple(symlinks), tuple(skipped))


# ─── Symlink Management ───────────────────────────────────────────────────────


def console_script_names(pyproject: Path | None = None) -> set[str]:
    """Names `[project.scripts]` claims in ~/.local/bin.

    Read from pyproject rather than from the installed distribution's entry
    points, because during a bootstrap nothing is installed yet and the answer
    has to be the same either way — the declaration is what reserves the name,
    not the state of the machine.

    `uv tool dir --bin` is ~/.local/bin, the same directory the apps tree links
    into, so a console script and an apps/ file of the same name are two things
    competing for one path. The declaration wins; linking the other over it would
    replace the executable that is running.
    """
    declaration = pyproject or paths.pyproject_file()
    if not declaration.exists():
        return set()
    return set(tomllib.loads(declaration.read_text()).get('project', {}).get('scripts', {}))


# ─── Where each tree's files land ─────────────────────────────────────────────

TREES: tuple[tuple[str, tuple[str, ...], bool], ...] = (
    ('configs', (), False),
    ('shell', ('.local', 'shell'), True),
    ('apps', ('.local', 'bin'), False),
)
"""The three deployed trees: name, destination below `$HOME`, and whether a
coordinate directory keeps its `<axis>/<value>` path at the destination.

`shell/` nests and the other two flatten. A config has to land where the program
reading it looks, so `configs/display/wayland/.config/hypr/` deploys to
`~/.config/hypr/`; nothing but `.zshrc` reads `~/.local/shell`, so keeping the
axis in the path there costs nothing and makes a sourced file say which
coordinate asked for it.
"""

APPS_TREE = 'apps'
"""The one tree a `[project.scripts]` name can take a path from.

A console script is installed into `~/.local/bin`, which is where this tree
deploys and nowhere else does. So the reservation is scoped to links headed
there: a `configs/` file named `dotfiles` lands in `$HOME` and a `shell/` one in
`~/.local/shell`, and neither is competing with the declaration for anything.
"""


def sources(repo: Path, coordinates: axes.Coordinates, home: Path) -> Iterator[tuple[Path, Path, str]]:
    """The declared (source tree, destination, origin) triples, in deployment order.

    `common` first, then one directory per coordinate axis. Every coordinate
    directory is optional and most are absent: an axis earns one only when
    something actually differs along it, and implying a directory per axis value
    is the explosion this design exists to avoid.

    One walk for three trees that mean different things by it, which is why
    nothing here is called a layer or a variant. `nested` is the difference:
    `shell/` keeps the coordinate in its deployed path and every directory it has
    is sourced together, so those are layers. `configs/` and `apps/` flatten, so
    one file arrives at the destination and the others are variants of it that
    this machine did not select.
    """
    for tree, below, nested in TREES:
        destination = home.joinpath(*below)
        yield repo / tree / 'common', destination, f'{tree}/common'
        for directory in coordinates.directories:
            yield repo / tree / directory, destination / directory if nested else destination, f'{tree}/{directory}'


def script_apps(trees: Iterable[Path], coordinates: axes.Coordinates) -> frozenset[str]:
    """The program names that these trees' `apps/` directories link into `~/.local/bin`."""
    names: set[str] = set()
    for tree in trees:
        for source_dir, _, origin in sources(tree, coordinates, Path('/')):
            if origin.startswith(f'{APPS_TREE}/'):
                names.update(
                    item.name
                    for item in files_in(source_dir)
                    if item.parent == source_dir and not should_exclude(item.relative_to(source_dir))
                )
    return frozenset(names)


def files_in(source_dir: Path) -> list[Path]:
    if not source_dir.exists():
        return []
    return [item for item in sorted(source_dir.rglob('*')) if item.is_file() or item.is_symlink()]


class Placement(NamedTuple):
    """One file in a tree, where it lands, which source directory selected it, and that directory."""

    source: Path
    target: Path
    origin: str
    root: Path


def placements(
    repo: Path,
    coordinates: axes.Coordinates,
    home: Path,
    reserved: Collection[str],
    files: Callable[[Path], Iterable[Path]] = files_in,
) -> Iterator[Placement]:
    """Where each file that `files` names under each source directory lands below `home`.

    It leaves out an excluded name, and an apps file whose name a console script in `reserved` holds.
    """
    claimable = home.joinpath(*next(below for tree, below, _ in TREES if tree == APPS_TREE))
    for source_dir, destination, origin in sources(repo, coordinates, home):
        for item in files(source_dir):
            relative = item.relative_to(source_dir)
            if should_exclude(relative):
                continue
            lands = template.deployed_as(relative)
            if destination == claimable and lands.name in reserved:
                continue
            yield Placement(item, destination / lands, origin, source_dir)


FORCE_ADVICE = 'run it without the flag: a copy overwrites whatever is at the target, so no target is ever refused for you to force'
"""What a person who typed `--force` on a copy machine needs to hear instead."""


class ForceUnavailable(refusal.Refusal):
    """`--force` at a machine that deploys by copy, where the flag decides nothing.

    A usage error rather than a warning, because a warning leaves the run's answer
    unchanged and the exit code is the part a caller reads. `--force` authorizes
    replacing a target this manager did not create, and `link_ownership`
    answers `FOREIGN` for every regular file a copy machine has — so the refusal
    the flag exists to answer is one that is never raised there. Accepted, it
    exits 0 having deployed exactly what a bare apply deploys, and nothing at the
    terminal separates that from the flag having worked.

    Unlike the other unreachable-on-copy behavior, this one has a person behind
    it. Foreign-target advice going unprinted costs nobody anything; a flag typed on
    purpose and silently discarded is a question that was asked and not answered.

    `USAGE` for the reason `reconcile.Unreachable` is: retyping is what fixes it.
    Refusing costs the machine nothing, because the composite `dotfiles apply`
    carries no `--force` — converging this machine never comes through this door.
    """

    code = ExitCode.USAGE


def link_ownership(target_path: Path, *roots: Path) -> Ownership:
    """Who put this target here.

    `OURS` is a symlink pointing anywhere inside the repo or inside one of
    `roots`, including a broken one left by a deleted source — that is still
    this manager's to replace. `roots` carries the tree currently being linked,
    so a caller pointed at a tree that is not the installed repo still
    recognizes its own links.

    Containment is compared by path component, never by string prefix.
    `~/dotfiles-backup` and `~/dotfiles.bak` both start with `~/dotfiles`, and
    calling a link into one of them `OURS` is what lets an apply replace the copy
    somebody took before a risky change — without the foreign refusal and without
    `--force`.
    """
    if not (target_path.exists() or target_path.is_symlink()):
        return Ownership.ABSENT
    if not target_path.is_symlink():
        return Ownership.FOREIGN

    destination = resolve_broken_symlink(target_path) if not target_path.exists() else target_path.resolve()
    if not destination:
        return Ownership.FOREIGN

    owned = (paths.repo_root(), *(root.resolve() for root in roots))
    return Ownership.OURS if any(destination.is_relative_to(root) for root in owned) else Ownership.FOREIGN


SKEL_DIR = Path('/etc/skel')


def is_untouched_skeleton(target_path: Path) -> bool:
    """A distro default the user has never edited, and so not their content.

    `useradd` copies `/etc/skel` into every new home, so a fresh Debian or Ubuntu
    account starts with a `.bashrc` and `.bash_profile` nobody wrote. Refusing
    them means the very first `apply` on every such machine reports the symlink
    stage failed, having correctly deployed everything else — and the advice it
    prints is `--force`, which on any other machine is the dangerous answer.

    Byte equality is what makes this safe rather than a special case for two
    filenames: the moment a file differs from the skeleton it is someone's work,
    and refusing it is right again.
    """
    skeleton = SKEL_DIR / target_path.name
    if target_path.is_symlink() or not target_path.is_file() or not skeleton.is_file():
        return False
    try:
        return target_path.read_bytes() == skeleton.read_bytes()
    except OSError:
        return False


def remove_symlinks(
    source_dir: Path,
    origin: str,
    *,
    verbose: bool = False,
    target_dir: Path | None = None,
) -> int:
    """Remove all symlinks in target_dir that point into source_dir.

    Containment by path component, for the reason `link_ownership` gives: a
    string prefix makes `common-backup` part of `common`, and this verb unlinks
    what it matches.
    """
    _target_dir = (target_dir or Path.home()).resolve()
    source_dir = source_dir.resolve()

    err_console.print(f'[blue]Removing {origin} symlinks...[/]')
    count = 0

    for symlink in find_symlinks(_target_dir).found:
        try:
            target = resolve_broken_symlink(symlink) if not symlink.exists() else symlink.resolve()
            if target and target.is_relative_to(source_dir):
                symlink.unlink()
                if verbose:
                    err_console.print(f'[green]✓[/] Removed: {symlink.relative_to(_target_dir)}')
                count += 1
        except (OSError, ValueError):
            continue

    removed_dirs = cleanup_empty_directories(_target_dir, [_target_dir / d for d in CLEANUP_DIRS])
    if removed_dirs and verbose:
        err_console.print(f'Cleaned up {len(removed_dirs)} empty directories')

    err_console.print(f'[green]Removed {count} symlinks[/]')
    return count


def find_broken_symlinks(
    target_dir: Path | None = None,
    dotfiles_dir: Path | None = None,
) -> Scan:
    """Broken symlinks under target_dir pointing into dotfiles_dir, and what was unread.

    A `Scan` rather than the list alone, because a scan that could not read a
    subtree returns a shorter list and no other sign of it. A caller pruning from
    that list is pruning from a set nothing can say is complete, and a caller
    reporting it converged is reporting a machine it did not finish measuring.
    """
    _target_dir = (target_dir or Path.home()).resolve()
    _dotfiles_dir = (dotfiles_dir or paths.repo_root()).resolve()
    scanned = find_symlinks(_target_dir)
    broken = []

    for symlink in scanned.found:
        if symlink.exists():
            continue
        target = resolve_broken_symlink(symlink)
        if target and target.is_relative_to(_dotfiles_dir):
            broken.append(symlink)

    return Scan(tuple(broken), scanned.skipped)
