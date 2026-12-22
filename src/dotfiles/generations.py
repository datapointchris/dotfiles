"""Each apply's whole snapshot of base and every overlay, which one rename makes current.

`docs/architecture/generations.md` holds why a generation is whole, why one rename flips it,
and why the lock covers only generation writers.
"""

from __future__ import annotations

import contextlib
import dataclasses as dc
import datetime as dt
import enum
import functools
import hashlib
import json
import os
import shutil
import stat
import sys
import tempfile
from collections.abc import Collection
from collections.abc import Iterable
from collections.abc import Iterator
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from dotfiles import paths
from dotfiles import settings
from dotfiles.file_placement import link_through_rename
from dotfiles.file_placement import write_through_rename
from dotfiles.processes import Output
from dotfiles.processes import run
from dotfiles.profile import Profile
from dotfiles.profile import overlay_path
from dotfiles.refusal import Refusal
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
UNPLACED = 'unplaced.json'
STAGING_PREFIX = '.staging-'
INSTALL_TREE = 'install'
RECORD_SCHEMA_VERSION = 1
UNPLACED_SCHEMA_VERSION = 1
RESERVED_NAMES = frozenset({BASE, HOME, RECORD, CURRENT, LOCK})
DIRTY_PATHSPECS = (*(tree for tree, _, _ in core.TREES), INSTALL_TREE)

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
    """A file that `~` holds through the current generation has changed since, and replacing it needs leave to discard the drift."""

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
    withheld: frozenset[str] = frozenset()
    """Each `config:` path of a catalog row this box does not install, below home. No tree's file at or below one deploys."""

    @property
    def copying(self) -> bool:
        return bool(self.profile.deploy_by_copy)

    def withholds(self, target: str) -> bool:
        return any(target == path or target.startswith(f'{path}/') for path in self.withheld)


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


def placed_by(overlay: Overlay, box: Box, reserved: Collection[str]) -> dict[str, Placed]:
    """Each file this overlay deploys on this box, keyed by where it lands below home, refusing two at one path."""
    found: dict[str, Placed] = {}
    clashes = []
    for placement in core.placements(overlay.path, box.profile.coordinates, Path(), reserved):
        target, source = placement.target.as_posix(), placement.source.relative_to(overlay.path).as_posix()
        if box.withholds(target):
            continue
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
    """Refuse a stack holding a template that this box's values cannot fill, naming each.

    The advice for an unset name comes from `settings.where_to_name`, as the env
    check's does. So a shared path names the variable and the config key that
    supply it, rather than the bare placeholder the template spells.
    """
    problems = []
    unanswered: dict[str, None] = {}
    for target, placed in built.deployed.items():
        if not placed.rendered:
            continue
        source = built.overlay(placed.overlay).path / placed.source
        if problem := template.malformed(source):
            problems.append(f'~/{target}: {problem}')
        elif unset := template.render(source, box.values).unset:
            problems.append(f'~/{target}: nothing sets {", ".join(unset)}')
            unanswered.update(dict.fromkeys(unset))
    if problems:
        places = [settings.where_to_name(name, box.home / '.env') for name in unanswered] or ['fix each template']
        raise TemplateValuesUnset('\n'.join(problems), advice=f'{"; ".join(places)}, then apply again')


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
            # The source's mtime too, so systemd reads an unchanged unit file as loaded across a switch.
            shutil.copyfile(source, written)
            shutil.copystat(source, written)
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
    """Copy each overlay's `install/` tree into the generation."""
    for overlay in built.overlays:
        for source in install_files(overlay):
            written = staged / overlay.name / source
            written.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(overlay.path / source, written)
            shutil.copymode(overlay.path / source, written)
            yield SnapshotFile(overlay=overlay.name, source=source, sha256=sha256_of(written), mode=stat.S_IMODE(written.stat().st_mode))


def flip(root: Path, number: int) -> None:
    """Point `current` at generation `number` in one rename."""
    link_through_rename(root / CURRENT, str(number))


def name_current_in_file(root: Path, number: int) -> None:
    """Write `current` as a file holding `number`, by write-then-rename, for a box that deploys by copy."""
    write_through_rename(root / CURRENT, lambda staged: staged.write_text(f'{number}\n'))


def write_unplaced(root: Path, chosen: Record, switched: Pass) -> None:
    """Record each target of `chosen` that the pass making it current refused or failed on, so the next run reads `~` as it is."""
    left = {target: why for target, why in (*switched.refused, *switched.failed) if target in chosen.deployed}
    document = {'schema_version': UNPLACED_SCHEMA_VERSION, 'generation': chosen.number, 'targets': dict(sorted(left.items()))}
    write_through_rename(root / UNPLACED, lambda staged: staged.write_text(json.dumps(document, indent=2) + '\n'))


def unplaced(root: Path, number: int) -> frozenset[str]:
    """The targets that the pass making `number` current left unplaced, or none where `unplaced.json` names another generation."""
    try:
        document = json.loads((root / UNPLACED).read_text())
    except (OSError, ValueError):
        return frozenset()
    if not isinstance(document, dict) or document.get('schema_version') != UNPLACED_SCHEMA_VERSION or document.get('generation') != number:
        return frozenset()
    return frozenset(document.get('targets', {}))


def held_in_home(box: Box, record: Record | None) -> dict[str, SnapshotFile]:
    """Each target that `~` holds through the current generation: every one it deploys, less those its pass left unplaced."""
    if record is None:
        return {}
    left = unplaced(box.root, record.number)
    return {target: file for target, file in record.deployed.items() if target not in left}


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


def plan(box: Box, built: Stack | None = None) -> tuple[PlanRow, ...]:
    """What applying now would do and what stands in its way. Reads, and never writes."""
    built = built or stack(box)
    refuse_unrenderable(box, built)
    record = current_record(box.root)
    in_home = held_in_home(box, record)
    foreign = foreign_rows(box, built, in_home)
    return (
        *drift_rows(box, record, in_home),
        *partly_applied_rows(box, record),
        *replace_rows(built),
        *shadowed_rows(built, record),
        *foreign,
        *change_rows(box, built, record, in_home, {row.target for row in foreign}),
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


def drift_rows(box: Box, record: Record | None, in_home: Mapping[str, SnapshotFile]) -> tuple[PlanRow, ...]:
    """Each file that `~` holds through the current generation and that has changed since: through its link, or in `~` itself."""
    if record is None:
        return ()
    rows = []
    newer = newer_shas(box, record) if box.copying else {}
    for target, file in in_home.items():
        path = box.home / target
        detail = f'its source is {source_shown(record, file)}'
        if box.copying:
            if is_regular(path) and (found := sha256_of(path)) != file.sha256 and found not in newer.get(target, set()):
                rows.append(PlanRow(Row.DRIFT, f'{shown(box, target)} changed since generation {record.number}', detail, target))
            continue
        snapshot = box.root / str(record.number) / file.overlay / file.snapshot
        if not is_regular(snapshot) or sha256_of(snapshot) != file.sha256:
            rows.append(PlanRow(Row.DRIFT, f'{shown(box, target)} changed since generation {record.number}', detail, target))
        elif is_regular(path) and sha256_of(path) != file.sha256:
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
    copied = [file for file in telling if holds(box.home / str(file.target), file.sha256)]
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


@dc.dataclass(frozen=True, slots=True)
class Foreign:
    """What stands at a target that this manager did not put there, and whether `force` may replace it."""

    why: str
    forcible: bool = True


FOREIGN_LINK = Foreign('a link this manager did not create; move it aside, or apply with force to replace it')
FOREIGN_FILE = Foreign('a file this manager did not create; move it aside, or apply with force to replace it')
UNRENDERED_FILE = Foreign("a file that is no rendering of this path's template; move it aside, then apply again", forcible=False)
DIRECTORY = Foreign('a directory, which no apply replaces', forcible=False)


def links_into(root: Path, path: Path) -> bool:
    """Whether `path` is a link that resolves into `root`, read without following it any further."""
    return path.is_symlink() and Path(os.path.normpath(path.parent / os.readlink(path))).is_relative_to(root)


def holds(path: Path, *sha256: str) -> bool:
    """Whether `path` is a regular file whose bytes have one of these sha256s."""
    return is_regular(path) and sha256_of(path) in sha256


def owns_link(box: Box, path: Path, stacked: Iterable[Overlay]) -> bool:
    """A link into the generations directory, or one an earlier engine made into base's or an overlay's tree."""
    return links_into(box.root, path) or core.link_ownership(path, *(overlay.path for overlay in stacked)) is core.Ownership.OURS


def owns_file(held: Path, stacked: Iterable[Overlay], overlay: str, source: str) -> bool:
    """A file at a template's target that an earlier engine rendered from that template, with any values."""
    tree = next((candidate.path for candidate in stacked if candidate.name == overlay), None)
    if tree is None or not template.is_template(Path(source)):
        return False
    try:
        return template.is_rendering_of(tree / source, held.read_text())
    except (OSError, UnicodeDecodeError):
        return False


def foreign_at(
    box: Box, target: str, file: Placed | SnapshotFile, in_home: Mapping[str, SnapshotFile], stacked: Iterable[Overlay]
) -> Foreign | None:
    """What stands at `target` that this manager did not put there, or None where applying may write it.

    plan and apply both read this one answer. On a box that deploys by copy, every link counts as this manager's,
    and only a template's target can tell somebody's file apart, because a rendering shows its template.
    """
    path = box.home / target
    if path.is_symlink():
        return None if box.copying or owns_link(box, path, stacked) else FOREIGN_LINK
    if path.is_dir():
        return DIRECTORY
    if not path.exists() or target in in_home or core.is_untouched_skeleton(path) or owns_file(path, stacked, file.overlay, file.source):
        return None
    if box.copying:
        return UNRENDERED_FILE if template.is_template(Path(file.source)) else None
    return FOREIGN_FILE


def foreign_rows(box: Box, built: Stack, in_home: Mapping[str, SnapshotFile]) -> tuple[PlanRow, ...]:
    return tuple(
        PlanRow(Row.FOREIGN, shown(box, target), found.why, target)
        for target, placed in built.deployed.items()
        if (found := foreign_at(box, target, placed, in_home, built.overlays))
    )


def left_behind(box: Box, record: Record | None, in_home: Mapping[str, SnapshotFile]) -> dict[str, set[str]]:
    """Each target that `~` may hold from the current generation or a newer one, with each sha256 that its copy could hold.

    A newer generation is one whose copy pass stopped, or one that a rollback stepped back from.
    """
    found = {target: {file.sha256} for target, file in in_home.items()}
    for target, shas in newer_shas(box, record).items():
        found.setdefault(target, set()).update(shas)
    return found


def dropped(box: Box, record: Record | None, in_home: Mapping[str, SnapshotFile], wanted: Collection[str]) -> list[str]:
    """Each path in `~` that this manager placed for an earlier generation and that `wanted` no longer deploys."""
    return sorted(
        target
        for target, shas in left_behind(box, record, in_home).items()
        if target not in wanted and (holds(box.home / target, *shas) if box.copying else links_into(box.root, box.home / target))
    )


def in_place(box: Box, target: str, file: SnapshotFile) -> bool:
    path = box.home / target
    if box.copying:
        return holds(path, file.sha256)
    return path.is_symlink() and os.readlink(path) == str(box.root / CURRENT / HOME / target)


def change_rows(
    box: Box, built: Stack, record: Record | None, in_home: Mapping[str, SnapshotFile], foreign: Collection[str | None]
) -> tuple[PlanRow, ...]:
    """How many files applying would place or remove, and each overlay's commit from the current generation's to now."""
    differs = len(placing(box, built, in_home, foreign)) + len(dropped(box, record, in_home, built.deployed.keys()))
    if not differs:
        return ()
    said = [f'{differs} file{"" if differs == 1 else "s"}', *commits_moved(built, record)]
    return (PlanRow(Row.CHANGE, ', '.join(said)),)


def placing(box: Box, built: Stack, in_home: Mapping[str, SnapshotFile], foreign: Collection[str | None]) -> tuple[str, ...]:
    """Each deployed target that applying would place again, leaving out a foreign one."""
    found = []
    for target, placed in built.deployed.items():
        if target in foreign:
            continue
        held = in_home.get(target)
        if (
            held is None
            or (held.overlay, held.source) != (placed.overlay, placed.source)
            or held.sha256 != hashlib.sha256(wanted_bytes(built, placed, box.values)).hexdigest()
            or held.mode != wanted_mode(built, placed)
            or not in_place(box, target, held)
        ):
            found.append(target)
    return tuple(found)


def differing(box: Box, built: Stack | None = None) -> tuple[str, ...]:
    """Each deployed target that applying now would place again, foreign ones included. Reads, and never writes."""
    built = built or stack(box)
    return placing(box, built, held_in_home(box, current_record(box.root)), ())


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
    """Write a generation from the working trees, or take a kept one with `generation`, and switch `~` to it.

    A rollback reads only the kept generation, so a working tree that cannot be stacked never stops one.
    """
    held.require(box.root)
    if force and box.copying:
        raise core.ForceUnavailable(
            f'force decides nothing on {box.profile.machine}, which deploys by copy rather than by symlink', advice=core.FORCE_ADVICE
        )
    if generation is not None and generation not in kept(box.root):
        raise NoSuchGeneration(f'no generation {generation} is kept', advice=f'kept: {", ".join(map(str, kept(box.root))) or "none"}')
    built = stack(box) if generation is None else None
    record = current_record(box.root)
    in_home = held_in_home(box, record)
    drifted = drift_rows(box, record, in_home)
    if record and drifted and not discard_drift:
        raise Drifted(
            '\n'.join(row.text for row in drifted),
            advice='copy each edit into its source and apply again, or apply discarding the drift, '
            f'which keeps each edit in generation {record.number} until it is pruned',
        )
    clear_staging(box.root, held)
    number, written = (generation, False) if generation is not None else (write_generation(box, held, built), True)
    if record and drifted:
        keep_edits(box, record, drifted)
    chosen = read_record(box.root, number)
    stacked = built.overlays if built else recorded_overlays(box, chosen)
    switched = Pass()
    if box.copying:
        named = copy_into_home(box, chosen, record, in_home, stacked, switched)
    else:
        flip(box.root, number)
        link_into_home(box, chosen, record, in_home, stacked, switched, force=force)
        named = True
    if named:
        write_unplaced(box.root, chosen, switched)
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


def recorded_overlays(box: Box, record: Record) -> tuple[Overlay, ...]:
    """The trees that a kept generation was written from, as its record names them, whether or not each is still there."""
    return tuple(
        Overlay(overlay.name, box.base if overlay.name == BASE else overlay_path(overlay.path, box.home), overlay.path)
        for overlay in record.overlays
    )


def keep_edits(box: Box, record: Record, drifted: Iterable[PlanRow]) -> None:
    """Copy each drifted file that sits in `~` itself into the current generation, so that discarding the drift keeps it there.

    An edit made through a link already sits in the generation.
    """
    for row in drifted:
        path = box.home / str(row.target)
        if row.target is None or not is_regular(path):
            continue
        file = record.deployed[row.target]
        write_through_rename(box.root / str(record.number) / file.overlay / file.snapshot, functools.partial(copy_with_mode, path))


def copy_with_mode(source: Path, staged: Path) -> None:
    shutil.copyfile(source, staged)
    shutil.copymode(source, staged)


def remove_dropped(box: Box, record: Record | None, in_home: Mapping[str, SnapshotFile], chosen: Record, switched: Pass) -> None:
    """Remove each path in `~` that an earlier generation placed and `chosen` drops, and each directory that the removal empties."""
    for target in dropped(box, record, in_home, chosen.deployed.keys()):
        path = box.home / target
        try:
            path.unlink()
            remove_empty_parents(path.parent, box.home)
        except OSError as problem:
            switched.failed.append((target, str(problem)))
            continue
        switched.removed.append(target)


def withdraw(box: Box, held: HeldLock) -> tuple[tuple[str, ...], tuple[tuple[str, str], ...]]:
    """Remove from `~` each file the current generation placed, and name each target that now holds something else.

    The store keeps every generation, so the next apply places them again. A
    target that an edit or another program replaced is left exactly as found.
    """
    held.require(box.root)
    removed: list[str] = []
    kept: list[tuple[str, str]] = []
    for target, file in held_in_home(box, current_record(box.root)).items():
        path = box.home / target
        if in_place(box, target, file):
            try:
                path.unlink()
                remove_empty_parents(path.parent, box.home)
            except OSError as problem:
                kept.append((target, str(problem)))
                continue
            removed.append(target)
        elif path.exists() or path.is_symlink():
            kept.append((target, 'holds a file the current generation did not place'))
    return tuple(removed), tuple(kept)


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


def link_into_home(
    box: Box,
    chosen: Record,
    record: Record | None,
    in_home: Mapping[str, SnapshotFile],
    stacked: Iterable[Overlay],
    switched: Pass,
    *,
    force: bool,
) -> None:
    """After the flip: link each path new to `~` through `current/home/`, then remove each link that the generation dropped."""
    for target, file in chosen.deployed.items():
        path = box.home / target
        through = box.root / CURRENT / HOME / target
        try:
            if path.is_symlink() and os.readlink(path) == str(through):
                continue
            if (found := foreign_at(box, target, file, in_home, stacked)) and not (force and found.forcible):
                switched.refused.append((target, found.why))
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            link_through_rename(path, through)
            switched.placed.append(target)
        except OSError as problem:
            switched.failed.append((target, str(problem)))
    remove_dropped(box, record, in_home, chosen, switched)


def copy_into_home(
    box: Box, chosen: Record, record: Record | None, in_home: Mapping[str, SnapshotFile], stacked: Iterable[Overlay], switched: Pass
) -> bool:
    """Copy each file that differs into `~`. Only once every copy lands and every dropped copy is gone, name the generation current."""
    for target, file in chosen.deployed.items():
        path = box.home / target
        try:
            if holds(path, file.sha256) and stat.S_IMODE(path.stat().st_mode) == file.mode:
                continue
            if found := foreign_at(box, target, file, in_home, stacked):
                switched.refused.append((target, found.why))
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            write_through_rename(path, functools.partial(copy_with_mode, box.root / str(chosen.number) / file.overlay / file.snapshot))
            switched.placed.append(target)
        except OSError as problem:
            switched.failed.append((target, str(problem)))
    if switched.failed:
        return False
    remove_dropped(box, record, in_home, chosen, switched)
    if switched.failed:
        return False
    name_current_in_file(box.root, chosen.number)
    return True
