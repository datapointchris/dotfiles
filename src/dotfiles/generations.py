"""Each apply's whole snapshot of base and every overlay, which one rename makes current.

`docs/architecture/generations.md` holds why a generation is whole, why one rename flips it,
and why the lock covers only generation writers.
"""

from __future__ import annotations

import contextlib
import dataclasses as dc
import datetime as dt
import enum
import hashlib
import json
import os
import shutil
import stat
import sys
import tempfile
from collections.abc import Iterable
from collections.abc import Iterator
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from dotfiles import paths
from dotfiles.effects import Output
from dotfiles.effects import run
from dotfiles.profile import Profile
from dotfiles.refusal import Refusal
from dotfiles.resources import symlinks
from dotfiles.symlinks import core
from dotfiles.symlinks import template
from dotfiles.vocabulary import ExitCode

if sys.platform == 'win32':
    import msvcrt
else:
    import fcntl

KEPT = 5
CURRENT = 'current'
HOME = 'home'
BASE = 'base'
RECORD = 'generation.json'
LOCK = 'apply.lock'
STAGING_PREFIX = '.staging-'
STAGED_SUFFIX = '.dotfiles-new'
INSTALL_TREE = 'install'
RECORD_SCHEMA_VERSION = 1
RESERVED_NAMES = frozenset({BASE, HOME, RECORD, CURRENT, LOCK})
DIRTY_PATHSPECS = (*(tree for tree, _, _ in symlinks.TREES), INSTALL_TREE)

WINDOWS_LOCKED_OFFSET = 1 << 30
"""The byte `msvcrt.locking` holds, far past the holder's record, because Windows refuses reads inside a locked range."""


def default_root() -> Path:
    """Where this box keeps its generations, re-read on every call so `$XDG_DATA_HOME` redirects it."""
    return paths.xdg_home('XDG_DATA_HOME', '.local/share') / 'dotfiles' / 'generations'


# ─── Refusals ──────────────────────────────────────────────────────────────────


class OverlayAbsent(Refusal):
    """A profile names an overlay path that holds nothing, and skipping it would drop every file it deploys."""

    code = ExitCode.USAGE


class OverlayNamesClash(Refusal):
    """Two overlays would share one directory name inside a generation."""

    code = ExitCode.USAGE


class Collision(Refusal):
    """Within one overlay, two files land at one path, which is a collision and never an override."""


class TemplateValuesUnset(Refusal):
    """A template in the stack names a placeholder that `~/.env` leaves unset, so no whole generation can be written."""

    code = ExitCode.USAGE


class Drifted(Refusal):
    """The current generation holds an edit made through a link, and replacing it needs `--discard-drift`."""

    code = ExitCode.USAGE


class NoSuchGeneration(Refusal):
    """`--generation` names no kept generation."""

    code = ExitCode.USAGE


class ApplyRunning(Refusal):
    """Another process holds the apply lock, so this one writes nothing."""


class UnreadableRecord(Refusal):
    """A generation's record that this engine cannot read."""


# ─── The apply lock ────────────────────────────────────────────────────────────


@dc.dataclass(frozen=True, slots=True)
class HeldLock:
    """Proof that this process holds the apply lock on one generations directory."""

    path: Path

    def require(self, root: Path) -> None:
        if self.path != lock_path(root):
            raise ValueError(f'the lock held is {self.path}, and {root} is locked by {lock_path(root)}')


def lock_path(root: Path) -> Path:
    return root / LOCK


if sys.platform == 'win32':

    def try_lock(descriptor: int) -> bool:
        os.lseek(descriptor, WINDOWS_LOCKED_OFFSET, os.SEEK_SET)
        try:
            msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True

    def unlock(descriptor: int) -> None:
        os.lseek(descriptor, WINDOWS_LOCKED_OFFSET, os.SEEK_SET)
        msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)

else:

    def try_lock(descriptor: int) -> bool:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return True

    def unlock(descriptor: int) -> None:
        fcntl.flock(descriptor, fcntl.LOCK_UN)


@contextlib.contextmanager
def apply_lock(root: Path, *, command: str = '') -> Iterator[HeldLock]:
    """Hold the apply lock on `root` for the block, or refuse naming the holder. The file is never removed."""
    path = lock_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, 'O_BINARY', 0), 0o644)
    try:
        if not try_lock(descriptor):
            raise ApplyRunning(
                running_message(path, holder_of(descriptor)), advice='this apply changed nothing; run it again once that one ends'
            )
        try:
            os.ftruncate(descriptor, 0)
            os.lseek(descriptor, 0, os.SEEK_SET)
            os.write(descriptor, json.dumps(holder_record(command)).encode())
            yield HeldLock(path)
        finally:
            unlock(descriptor)
    finally:
        os.close(descriptor)


def holder_record(command: str) -> dict[str, Any]:
    return {'pid': os.getpid(), 'command': command or ' '.join(sys.argv), 'started': now()}


def holder_of(descriptor: int) -> dict[str, Any]:
    os.lseek(descriptor, 0, os.SEEK_SET)
    try:
        found = json.loads(os.read(descriptor, 4096) or b'{}')
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def running_message(path: Path, holder: Mapping[str, Any]) -> str:
    if 'pid' not in holder:
        return f'another apply holds {paths.under_home(path)}, and it has not yet written its pid'
    where = paths.under_home(path)
    return f'another apply holds {where}: pid {holder["pid"]}, `{holder.get("command", "")}`, since {local_time(holder.get("started", ""))}'


def local_time(instant: str) -> str:
    """A recorded UTC instant as this box's local clock reads it, for a person."""
    try:
        return dt.datetime.fromisoformat(instant).astimezone().strftime('%Y-%m-%d %H:%M %Z')
    except ValueError:
        return instant


# ─── What a generation stacks ──────────────────────────────────────────────────


@dc.dataclass(frozen=True, slots=True)
class Box:
    """One box's inputs to its generations: its profile, base's tree, its home, the generations directory, and its template values."""

    profile: Profile
    base: Path
    home: Path
    root: Path
    values: Mapping[str, str] = dc.field(default_factory=dict)

    @property
    def copying(self) -> bool:
        return bool(self.profile.deploy_by_copy)


@dc.dataclass(frozen=True, slots=True)
class Overlay:
    """Base or one of the profile's overlays, which share base's layout. Base is always first."""

    name: str
    path: Path
    shown: str


@dc.dataclass(frozen=True, slots=True)
class Placed:
    """One file an overlay deploys: where it lands below home, and where it sits in its overlay."""

    target: str
    overlay: str
    source: str

    @property
    def rendered(self) -> bool:
        return template.is_template(Path(self.source))

    @property
    def snapshot(self) -> str:
        return template.deployed_as(Path(self.source)).as_posix()


@dc.dataclass(frozen=True, slots=True)
class Stack:
    """What a generation written now would hold: each target's file, and the lower files it replaced."""

    overlays: tuple[Overlay, ...]
    deployed: Mapping[str, Placed]
    replaced: Mapping[str, tuple[Placed, ...]]

    def overlay(self, name: str) -> Overlay:
        return next(overlay for overlay in self.overlays if overlay.name == name)


def overlay_path(given: str, home: Path) -> Path:
    return home / given[2:] if given.startswith(('~/', '~\\')) else Path(given)


def overlays(box: Box) -> tuple[Overlay, ...]:
    """Base, then each overlay in the profile's order, refusing an absent path or a name two of them share."""
    stacked = [Overlay(BASE, box.base, paths.under_home(box.base, box.home))]
    absent = []
    for given in box.profile.overlays:
        path = overlay_path(given, box.home)
        if not path.is_dir():
            absent.append(given)
        stacked.append(Overlay(path.name, path, given))
    if absent:
        raise OverlayAbsent(
            '\n'.join(f'the profile names the overlay {given}, which holds nothing' for given in absent),
            advice='clone or restore it there, or take it out of the profile',
        )
    names = [overlay.name for overlay in stacked[1:]]
    clashing = sorted({name for name in names if names.count(name) > 1 or name in RESERVED_NAMES})
    if clashing:
        raise OverlayNamesClash(
            f'overlays named {", ".join(clashing)} would share a directory in a generation',
            advice=f'rename an overlay directory; {", ".join(sorted(RESERVED_NAMES))} are taken',
        )
    return tuple(stacked)


def placed_by(overlay: Overlay, box: Box, reserved: set[str]) -> dict[str, Placed]:
    """Each file this overlay deploys on this box, keyed by where it lands below home."""
    found: dict[str, Placed] = {}
    clashes = []
    claimable = Path(*next(below for tree, below, _ in symlinks.TREES if tree == symlinks.APPS_TREE))
    for source_dir, destination, _ in symlinks.sources(overlay.path, box.profile.coordinates, Path()):
        for item in symlinks.files_in(source_dir):
            relative = item.relative_to(source_dir)
            if core.should_exclude(relative):
                continue
            lands = destination / template.deployed_as(relative)
            if destination == claimable and lands.name in reserved:
                continue
            target, source = lands.as_posix(), item.relative_to(overlay.path).as_posix()
            if target in found:
                clashes.append(f'{overlay.name}: {found[target].source} and {source} both land at ~/{target}')
                continue
            found[target] = Placed(target, overlay.name, source)
    if clashes:
        raise Collision('\n'.join(clashes), advice='keep one of each pair; within one overlay a path lives in one directory')
    return found


def stack(box: Box) -> Stack:
    """Base and each overlay stacked in order, a higher overlay's file replacing a lower one's at the same path."""
    stacked = overlays(box)
    reserved = core.console_script_names(box.base / 'pyproject.toml')
    deployed: dict[str, Placed] = {}
    replaced: dict[str, list[Placed]] = {}
    for overlay in stacked:
        for target, placed in placed_by(overlay, box, reserved).items():
            if target in deployed:
                replaced.setdefault(target, []).append(deployed[target])
            deployed[target] = placed
    return Stack(stacked, dict(sorted(deployed.items())), {target: tuple(lower) for target, lower in sorted(replaced.items())})


def refuse_unrenderable(box: Box, built: Stack) -> None:
    """Refuse a stack holding a template that this box's values cannot fill, naming each."""
    problems = []
    for target, placed in built.deployed.items():
        if not placed.rendered:
            continue
        source = built.overlay(placed.overlay).path / placed.source
        if problem := template.malformed(source):
            problems.append(f'~/{target}: {problem}')
        elif unset := template.render(source, box.values).unset:
            problems.append(f'~/{target}: nothing sets {", ".join(unset)}')
    if problems:
        raise TemplateValuesUnset('\n'.join(problems), advice='set each in ~/.env, then apply again')


def wanted_bytes(built: Stack, placed: Placed, values: Mapping[str, str]) -> bytes:
    source = built.overlay(placed.overlay).path / placed.source
    return template.render(source, values).text.encode() if placed.rendered else source.read_bytes()


def wanted_mode(built: Stack, placed: Placed) -> int:
    return template.MODE if placed.rendered else stat.S_IMODE((built.overlay(placed.overlay).path / placed.source).stat().st_mode)


# ─── A generation's record ─────────────────────────────────────────────────────


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class ReplacedFile:
    """A lower overlay's file at a target that a higher one replaced, as it stood when the generation was written."""

    overlay: str
    source: str
    sha256: str


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class SnapshotFile:
    """One file in a generation: its overlay, its path there, its bytes' sha256, and where it lands below home."""

    overlay: str
    source: str
    sha256: str
    mode: int
    target: str | None = None
    replaces: tuple[ReplacedFile, ...] = ()

    @property
    def snapshot(self) -> str:
        return template.deployed_as(Path(self.source)).as_posix()


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class OverlayRecord:
    """One overlay as a generation copied it: its name there, its path, its commit, and whether its tree differed from that commit."""

    name: str
    path: str
    commit: str | None
    dirty: bool | None


@dc.dataclass(frozen=True, slots=True, kw_only=True)
class Record:
    """`generation.json`: what one generation holds and what it was written from."""

    schema_version: int
    number: int
    machine: str
    written_at: str
    deploy_by_copy: bool
    directories: tuple[str, ...]
    overlays: tuple[OverlayRecord, ...]
    files: tuple[SnapshotFile, ...]

    @property
    def deployed(self) -> dict[str, SnapshotFile]:
        return {file.target: file for file in self.files if file.target is not None}

    def overlay(self, name: str) -> OverlayRecord | None:
        return next((overlay for overlay in self.overlays if overlay.name == name), None)

    def as_json(self) -> str:
        return json.dumps(dc.asdict(self), indent=2) + '\n'


def read_record(root: Path, number: int) -> Record:
    source = root / str(number) / RECORD
    try:
        data = json.loads(source.read_text())
        if data.get('schema_version') != RECORD_SCHEMA_VERSION:
            raise UnreadableRecord(
                f'{paths.under_home(source)} is schema version {data.get("schema_version")}; this dotfiles reads {RECORD_SCHEMA_VERSION}'
            )
        return Record(
            schema_version=data['schema_version'],
            number=data['number'],
            machine=data['machine'],
            written_at=data['written_at'],
            deploy_by_copy=data['deploy_by_copy'],
            directories=tuple(data['directories']),
            overlays=tuple(OverlayRecord(**overlay) for overlay in data['overlays']),
            files=tuple(
                SnapshotFile(**{**file, 'replaces': tuple(ReplacedFile(**lower) for lower in file.get('replaces', ()))})
                for file in data['files']
            ),
        )
    except (OSError, ValueError, KeyError, TypeError) as unreadable:
        raise UnreadableRecord(f'{paths.under_home(source)} cannot be read: {unreadable}') from unreadable


# ─── Generations on disk ───────────────────────────────────────────────────────


def kept(root: Path) -> tuple[int, ...]:
    """Every complete generation, oldest first. A staged one has no number yet."""
    if not root.is_dir():
        return ()
    return tuple(sorted(int(entry.name) for entry in root.iterdir() if entry.name.isdigit() and (entry / RECORD).is_file()))


def current(root: Path) -> int | None:
    """The generation `current` names: a link to `<n>` where `~` holds links, a file holding `<n>` where it holds copies."""
    pointer = root / CURRENT
    try:
        if pointer.is_symlink():
            named = Path(os.readlink(pointer)).name
        elif pointer.is_file():
            named = pointer.read_text().strip()
        else:
            return None
        return int(named)
    except (OSError, ValueError):
        return None


def current_record(root: Path) -> Record | None:
    number = current(root)
    return read_record(root, number) if number is not None and number in kept(root) else None


def commit_of(path: Path) -> tuple[str | None, bool | None]:
    """The overlay's commit and whether its deployed trees differ from it, or neither where it is no checkout of its own."""
    found = run(['git', '-C', str(path), 'rev-parse', '--show-toplevel', 'HEAD'], output=Output.QUIET)
    lines = found.stdout.split()
    if not found.ok or len(lines) != 2 or Path(lines[0]).resolve() != path.resolve():
        return None, None
    status = run(['git', '-C', str(path), 'status', '--porcelain', '--', *DIRTY_PATHSPECS], output=Output.QUIET)
    return lines[1], bool(status.stdout.strip()) if status.ok else None


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def now() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec='seconds')


def install_files(overlay: Overlay) -> Iterator[str]:
    tree = overlay.path / INSTALL_TREE
    if not tree.is_dir():
        return
    for item in sorted(tree.rglob('*')):
        relative = item.relative_to(overlay.path)
        if item.is_file() and not core.should_exclude(relative):
            yield relative.as_posix()


def write_generation(box: Box, held: HeldLock, built: Stack | None = None) -> int:
    """Write the stack as the next numbered generation: staged under a unique name, renamed to `<n>` once whole."""
    held.require(box.root)
    built = built or stack(box)
    refuse_unrenderable(box, built)
    box.root.mkdir(parents=True, exist_ok=True)
    staged = Path(tempfile.mkdtemp(dir=box.root, prefix=STAGING_PREFIX))
    try:
        os.chmod(staged, 0o755)
        files = [*snapshot_deployed(box, built, staged), *snapshot_install(built, staged)]
        number = max(kept(box.root), default=0) + 1
        record = Record(
            schema_version=RECORD_SCHEMA_VERSION,
            number=number,
            machine=box.profile.machine,
            written_at=now(),
            deploy_by_copy=box.copying,
            directories=box.profile.coordinates.directories,
            overlays=tuple(overlay_record(overlay) for overlay in built.overlays),
            files=tuple(files),
        )
        (staged / RECORD).write_text(record.as_json())
        os.rename(staged, box.root / str(number))
    except BaseException:
        shutil.rmtree(staged, ignore_errors=True)
        raise
    return number


def overlay_record(overlay: Overlay) -> OverlayRecord:
    commit, dirty = commit_of(overlay.path)
    return OverlayRecord(name=overlay.name, path=overlay.shown, commit=commit, dirty=dirty)


def snapshot_deployed(box: Box, built: Stack, staged: Path) -> Iterator[SnapshotFile]:
    """Copy or render each deployed file into the staged generation, with a one-hop link under `home/` where `~` holds links."""
    for target, placed in built.deployed.items():
        overlay = built.overlay(placed.overlay)
        source = overlay.path / placed.source
        written = staged / overlay.name / placed.snapshot
        written.parent.mkdir(parents=True, exist_ok=True)
        if placed.rendered:
            written.write_bytes(wanted_bytes(built, placed, box.values))
            os.chmod(written, template.MODE)
        else:
            shutil.copyfile(source, written)
            shutil.copymode(source, written)
        if not box.copying:
            link = staged / HOME / target
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(os.path.relpath(written, link.parent))
        yield SnapshotFile(
            overlay=overlay.name,
            source=placed.source,
            sha256=sha256_of(written),
            mode=stat.S_IMODE(written.stat().st_mode),
            target=target,
            replaces=tuple(
                ReplacedFile(overlay=lower.overlay, source=lower.source, sha256=sha256_of(built.overlay(lower.overlay).path / lower.source))
                for lower in built.replaced.get(target, ())
            ),
        )


def snapshot_install(built: Stack, staged: Path) -> Iterator[SnapshotFile]:
    """Copy each overlay's `install/` tree, which the package and system stages read from the generation."""
    for overlay in built.overlays:
        for source in install_files(overlay):
            written = staged / overlay.name / source
            written.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(overlay.path / source, written)
            shutil.copymode(overlay.path / source, written)
            yield SnapshotFile(overlay=overlay.name, source=source, sha256=sha256_of(written), mode=stat.S_IMODE(written.stat().st_mode))


def flip(root: Path, number: int) -> None:
    """Point `current` at generation `number` in one rename."""
    staged = root / f'.{CURRENT}{STAGED_SUFFIX}'
    staged.unlink(missing_ok=True)
    staged.symlink_to(str(number))
    os.replace(staged, root / CURRENT)


def name_current_in_file(root: Path, number: int) -> None:
    """Write `current` as a file holding `number`, by write-then-rename, for a box that deploys by copy."""
    staged = root / f'.{CURRENT}{STAGED_SUFFIX}'
    staged.unlink(missing_ok=True)
    staged.write_text(f'{number}\n')
    os.replace(staged, root / CURRENT)


def clear_staging(root: Path, held: HeldLock) -> tuple[Path, ...]:
    """Remove what a killed apply left staged. Under the lock, no staged directory belongs to a live writer."""
    held.require(root)
    if not root.is_dir():
        return ()
    left = tuple(entry for entry in root.iterdir() if entry.name.startswith(STAGING_PREFIX) and entry.is_dir())
    for entry in left:
        shutil.rmtree(entry, ignore_errors=True)
    return left


def prune(root: Path, held: HeldLock, keep: int = KEPT) -> tuple[int, ...]:
    """Remove all but the newest `keep` generations, counting the current one among them wherever it sits."""
    held.require(root)
    numbers = kept(root)
    named = current(root)
    survivors = {named} if named in numbers else set()
    for number in reversed(numbers):
        if len(survivors) >= keep:
            break
        survivors.add(number)
    removed = tuple(number for number in numbers if number not in survivors)
    for number in removed:
        shutil.rmtree(root / str(number))
    return removed


# ─── plan ──────────────────────────────────────────────────────────────────────


class Row(enum.StrEnum):
    DRIFT = 'drift'
    REPLACE = 'replace'
    SHADOWED = 'shadowed'
    CHANGE = 'change'
    PARTLY_APPLIED = 'partly applied'
    FOREIGN = 'foreign'


@dc.dataclass(frozen=True, slots=True)
class PlanRow:
    """One line of `dotfiles plan`'s config section, and the line under it where it has one."""

    row: Row
    subject: str
    detail: str = ''
    target: str | None = None

    @property
    def text(self) -> str:
        first = f'config  {self.row:<9} {self.subject}'
        return f'{first}\n{" " * 18}{self.detail}' if self.detail else first


def plan(box: Box) -> tuple[PlanRow, ...]:
    """What applying now would do and what stands in its way. Reads, and never writes."""
    built = stack(box)
    refuse_unrenderable(box, built)
    record = current_record(box.root)
    return (
        *drift_rows(box, record),
        *partly_applied_rows(box, record),
        *replace_rows(built),
        *shadowed_rows(built, record),
        *foreign_rows(box, built, record),
        *change_rows(box, built, record),
    )


def shown(box: Box, target: str) -> str:
    return paths.under_home(box.home / target, box.home)


def source_shown(record: Record, file: SnapshotFile) -> str:
    overlay = record.overlay(file.overlay)
    return f'{overlay.path.rstrip("/")}/{file.source}' if overlay else file.source


def newer_shas(box: Box, record: Record | None) -> dict[str, set[str]]:
    """Each target's sha256 in every generation newer than the current one, which a stopped copy pass may have copied."""
    after = record.number if record else 0
    found: dict[str, set[str]] = {}
    for number in kept(box.root):
        if number > after:
            for target, file in read_record(box.root, number).deployed.items():
                found.setdefault(target, set()).add(file.sha256)
    return found


def is_regular(path: Path) -> bool:
    return path.is_file() and not path.is_symlink()


def drift_rows(box: Box, record: Record | None) -> tuple[PlanRow, ...]:
    """Each file the current generation deployed that has changed since: through its link, or in `~` where it is a copy."""
    if record is None:
        return ()
    rows = []
    newer = newer_shas(box, record) if box.copying else {}
    for target, file in record.deployed.items():
        held = box.home / target
        detail = f'its source is {source_shown(record, file)}'
        if box.copying:
            if is_regular(held) and (found := sha256_of(held)) != file.sha256 and found not in newer.get(target, set()):
                rows.append(PlanRow(Row.DRIFT, f'{shown(box, target)} changed since generation {record.number}', detail, target))
            continue
        snapshot = box.root / str(record.number) / file.overlay / file.snapshot
        if not is_regular(snapshot) or sha256_of(snapshot) != file.sha256:
            rows.append(PlanRow(Row.DRIFT, f'{shown(box, target)} changed since generation {record.number}', detail, target))
        elif is_regular(held) and sha256_of(held) != file.sha256:
            rows.append(
                PlanRow(
                    Row.DRIFT, f'{shown(box, target)} was replaced by a file that differs from generation {record.number}', detail, target
                )
            )
    return tuple(rows)


def partly_applied_rows(box: Box, record: Record | None) -> tuple[PlanRow, ...]:
    """Where `~` holds copies, a newer generation whose copy pass stopped before `current` named it."""
    numbers = [number for number in kept(box.root) if number > (record.number if record else 0)]
    if not box.copying or not numbers:
        return ()
    newest = read_record(box.root, numbers[-1])
    before = record.deployed if record else {}
    telling = [file for target, file in newest.deployed.items() if target not in before or before[target].sha256 != file.sha256]
    copied = [file for file in telling if is_regular(path := box.home / str(file.target)) and sha256_of(path) == file.sha256]
    if not copied:
        return ()
    return (
        PlanRow(
            Row.PARTLY_APPLIED, f'generation {newest.number} stopped after {len(copied)} of {len(telling)} copies', 'apply finishes it'
        ),
    )


def replace_rows(built: Stack) -> tuple[PlanRow, ...]:
    return tuple(
        PlanRow(
            Row.REPLACE,
            f'~/{target}, {" over ".join([built.deployed[target].overlay, *(lower.overlay for lower in reversed(lowers))])}',
            target=target,
        )
        for target, lowers in built.replaced.items()
    )


def shadowed_rows(built: Stack, record: Record | None) -> tuple[PlanRow, ...]:
    """Each replaced file whose lower copy changed since the last apply, which would otherwise never reach the box."""
    if record is None:
        return ()
    rows = []
    for target, lowers in built.replaced.items():
        held = record.deployed.get(target)
        if held is None:
            continue
        recorded = {(lower.overlay, lower.source): lower.sha256 for lower in held.replaces}
        winner = built.deployed[target].overlay
        for lower in lowers:
            if recorded.get((lower.overlay, lower.source)) != sha256_of(built.overlay(lower.overlay).path / lower.source):
                rows.append(PlanRow(Row.SHADOWED, f"~/{target}, {lower.overlay} changed under {winner}'s copy", target=target))
    return tuple(rows)


def owns_link(box: Box, path: Path, stacked: Iterable[Overlay]) -> bool:
    """A link into the generations directory, or one an earlier engine made into base's or an overlay's tree."""
    if Path(os.path.normpath(path.parent / os.readlink(path))).is_relative_to(box.root):
        return True
    return core.link_ownership(path, *(overlay.path for overlay in stacked)) is core.Ownership.OURS


def owns_file(held: Path, stacked: Iterable[Overlay], overlay: str, source: str) -> bool:
    """A file at a template's target that an earlier engine rendered from that template, with any values."""
    tree = next((candidate.path for candidate in stacked if candidate.name == overlay), None)
    if tree is None or not template.is_template(Path(source)):
        return False
    try:
        return template.is_rendering_of(tree / source, held.read_text())
    except (OSError, UnicodeDecodeError):
        return False


def foreign_targets(box: Box, built: Stack, record: Record | None) -> dict[str, str]:
    """Each target holding what this manager did not create, with why, where `~` holds links. A copy cannot tell."""
    if box.copying:
        return {}
    before = record.deployed if record else {}
    found = {}
    for target, placed in built.deployed.items():
        held = box.home / target
        if held.is_symlink():
            if not owns_link(box, held, built.overlays):
                found[target] = f'a link this manager did not create; {symlinks.FOREIGN_ADVICE}'
        elif held.is_dir():
            found[target] = 'a directory, which no apply replaces'
        elif (
            held.exists()
            and target not in before
            and not core.is_untouched_skeleton(held)
            and not owns_file(held, built.overlays, placed.overlay, placed.source)
        ):
            found[target] = f'a file this manager did not create; {symlinks.FOREIGN_ADVICE}'
    return found


def foreign_rows(box: Box, built: Stack, record: Record | None) -> tuple[PlanRow, ...]:
    return tuple(PlanRow(Row.FOREIGN, shown(box, target), why, target) for target, why in foreign_targets(box, built, record).items())


def removable(box: Box, held: Path, file: SnapshotFile) -> bool:
    """Whether a dropped path in `~` is this manager's: a link into the generations, or a copy holding the generation's bytes."""
    if box.copying:
        return is_regular(held) and sha256_of(held) == file.sha256
    return held.is_symlink() and Path(os.path.normpath(held.parent / os.readlink(held))).is_relative_to(box.root)


def in_place(box: Box, target: str, file: SnapshotFile) -> bool:
    held = box.home / target
    if box.copying:
        return is_regular(held) and sha256_of(held) == file.sha256
    return held.is_symlink() and os.readlink(held) == str(box.root / CURRENT / HOME / target)


def change_rows(box: Box, built: Stack, record: Record | None) -> tuple[PlanRow, ...]:
    """How many files applying would place or remove, and each overlay's commit from the current generation's to now."""
    before = record.deployed if record else {}
    foreign = foreign_targets(box, built, record)
    differs = 0
    for target, placed in built.deployed.items():
        if target in foreign:
            continue
        held = before.get(target)
        if (
            held is None
            or (held.overlay, held.source) != (placed.overlay, placed.source)
            or held.sha256 != hashlib.sha256(wanted_bytes(built, placed, box.values)).hexdigest()
            or held.mode != wanted_mode(built, placed)
            or not in_place(box, target, held)
        ):
            differs += 1
    differs += sum(1 for target, file in before.items() if target not in built.deployed and removable(box, box.home / target, file))
    if not differs:
        return ()
    said = [f'{differs} file{"" if differs == 1 else "s"}', *commits_moved(built, record)]
    return (PlanRow(Row.CHANGE, ', '.join(said)),)


def commits_moved(built: Stack, record: Record | None) -> Iterator[str]:
    for overlay in built.overlays:
        commit, dirty = commit_of(overlay.path)
        was = record.overlay(overlay.name) if record else None
        marked = ' dirty' if dirty else ''
        if commit is None:
            continue
        if was is None or was.commit is None:
            yield f'{overlay.name} {commit[:7]}{marked}'
        elif was.commit != commit:
            yield f'{overlay.name} {was.commit[:7]} to {commit[:7]}{marked}'
        elif dirty:
            yield f'{overlay.name} {commit[:7]} dirty'


# ─── apply ─────────────────────────────────────────────────────────────────────


@dc.dataclass(frozen=True, slots=True)
class Applied:
    """What one apply did: the generation it made current, and each target it placed, removed, refused or failed on."""

    generation: int
    previous: int | None
    written: bool
    current: bool
    placed: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()
    refused: tuple[tuple[str, str], ...] = ()
    failed: tuple[tuple[str, str], ...] = ()


@dc.dataclass(slots=True)
class Pass:
    placed: list[str] = dc.field(default_factory=list)
    removed: list[str] = dc.field(default_factory=list)
    refused: list[tuple[str, str]] = dc.field(default_factory=list)
    failed: list[tuple[str, str]] = dc.field(default_factory=list)


def apply(box: Box, held: HeldLock, *, discard_drift: bool = False, force: bool = False, generation: int | None = None) -> Applied:
    """Write a generation from the working trees, or take a kept one with `generation`, and switch `~` to it."""
    held.require(box.root)
    built = stack(box)
    record = current_record(box.root)
    if (drifted := drift_rows(box, record)) and not discard_drift:
        raise Drifted(
            '\n'.join(row.text for row in drifted),
            advice='copy each edit into its source and apply again, or apply with --discard-drift, '
            f'which leaves the edit in generation {record.number if record else ""} until it is pruned',
        )
    clear_staging(box.root, held)
    if generation is None:
        number, written = write_generation(box, held, built), True
    elif generation in kept(box.root):
        number, written = generation, False
    else:
        raise NoSuchGeneration(f'no generation {generation} is kept', advice=f'kept: {", ".join(map(str, kept(box.root))) or "none"}')
    chosen = read_record(box.root, number)
    switched = Pass()
    if box.copying:
        named = copy_into_home(box, chosen, record, switched)
    else:
        flip(box.root, number)
        link_into_home(box, chosen, record, built.overlays, switched, force=force)
        named = True
    prune(box.root, held)
    return Applied(
        generation=number,
        previous=record.number if record else None,
        written=written,
        current=named,
        placed=tuple(switched.placed),
        removed=tuple(switched.removed),
        refused=tuple(switched.refused),
        failed=tuple(switched.failed),
    )


def replace_with_link(path: Path, through: Path) -> None:
    staged = path.with_name(f'.{path.name}{STAGED_SUFFIX}')
    staged.unlink(missing_ok=True)
    staged.symlink_to(through)
    os.replace(staged, path)


def remove_empty_parents(directory: Path, home: Path) -> None:
    """Remove each directory emptied by a removal, inside the trees the symlink engine cleans and never their roots."""
    roots = [home / cleaned for cleaned in core.CLEANUP_DIRS]
    while any(directory != root and directory.is_relative_to(root) for root in roots):
        if directory.relative_to(home).as_posix() in core.PROTECTED_DIRS:
            return
        try:
            directory.rmdir()
        except OSError:
            return
        directory = directory.parent


def link_into_home(box: Box, chosen: Record, record: Record | None, stacked: tuple[Overlay, ...], switched: Pass, *, force: bool) -> None:
    """After the flip: link each path new to `~` through `current/home/`, and remove each link whose path the generation dropped."""
    before = record.deployed if record else {}
    for target in chosen.deployed:
        held = box.home / target
        through = box.root / CURRENT / HOME / target
        try:
            if held.is_symlink():
                if os.readlink(held) == str(through):
                    continue
                if not force and not owns_link(box, held, stacked):
                    switched.refused.append((target, f'a link this manager did not create; {symlinks.FOREIGN_ADVICE}'))
                    continue
            elif held.is_dir():
                switched.refused.append((target, 'a directory, which no apply replaces'))
                continue
            elif (
                held.exists()
                and target not in before
                and not (force or core.is_untouched_skeleton(held))
                and not owns_file(held, stacked, chosen.deployed[target].overlay, chosen.deployed[target].source)
            ):
                switched.refused.append((target, f'a file this manager did not create; {symlinks.FOREIGN_ADVICE}'))
                continue
            held.parent.mkdir(parents=True, exist_ok=True)
            replace_with_link(held, through)
            switched.placed.append(target)
        except OSError as problem:
            switched.failed.append((target, str(problem)))
    for target in sorted(before.keys() - chosen.deployed.keys()):
        held = box.home / target
        if removable(box, held, before[target]):
            held.unlink()
            remove_empty_parents(held.parent, box.home)
            switched.removed.append(target)


def copy_into_home(box: Box, chosen: Record, record: Record | None, switched: Pass) -> bool:
    """Copy each file that differs into `~`. Only once every copy lands, remove dropped copies and name the generation current."""
    for target, file in chosen.deployed.items():
        held = box.home / target
        source = box.root / str(chosen.number) / file.overlay / file.snapshot
        staged = held.with_name(f'.{held.name}{STAGED_SUFFIX}')
        try:
            if is_regular(held) and sha256_of(held) == file.sha256 and stat.S_IMODE(held.stat().st_mode) == file.mode:
                continue
            held.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, staged)
            shutil.copymode(source, staged)
            os.replace(staged, held)
            switched.placed.append(target)
        except OSError as problem:
            with contextlib.suppress(OSError):
                staged.unlink(missing_ok=True)
            switched.failed.append((target, str(problem)))
    if switched.failed:
        return False
    for target, file in (record.deployed if record else {}).items():
        held = box.home / target
        if target not in chosen.deployed and removable(box, held, file):
            held.unlink()
            remove_empty_parents(held.parent, box.home)
            switched.removed.append(target)
    name_current_in_file(box.root, chosen.number)
    return True
