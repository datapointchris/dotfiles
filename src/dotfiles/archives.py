"""Unpacking a downloaded file, deliberately ignorant of what is being unpacked.

`unpack` sniffs a container rather than reading a declared archive kind, so a
declaration's archive vocabulary stays a statement about what upstream publishes
and never becomes a second thing that has to be right for extraction to work.
"""

from __future__ import annotations

import gzip
import shutil
import tarfile
import time
import zipfile
import zlib
from pathlib import Path

from dotfiles import logging

log = logging.get_logger('archives')


def unpack(archive: Path, into: Path) -> bool:
    """Extract a tar or zip, whichever it turns out to be.

    Sniffed rather than told, because the container is a property of the bytes and
    a caller that has to say which one is a caller that can be wrong about it.
    `tarfile` reads gzip, xz and bzip2 transparently, so the compression never
    needs naming either.

    Members are extracted under `filter='data'`, which refuses absolute paths,
    `..` traversal and device nodes. The tar these unpack came off the internet,
    and a plain `tar -xf` applies no such filter.

    **A zip's permissions are restored by hand**, because `zipfile` discards them:
    `extractall` writes every member 0644 whatever the archive recorded. Every
    zip-distributed tool is therefore extracted non-executable, and the symptom is
    not an obvious one — `awscli` installed, symlinked, and answered `Permission
    denied`, which `shutil.which` reports as *not on PATH* because it tests for the
    execute bit. `tar -xf` and `unzip` both preserve the mode, so this is a
    regression the shell never had.
    """
    began = time.perf_counter()

    def extracted(container: str, ok: bool) -> bool:
        log.debug(
            'unpacked',
            archive=str(archive),
            into=str(into),
            container=container,
            ok=ok,
            seconds=round(time.perf_counter() - began, 3),
        )
        return ok

    into.mkdir(parents=True, exist_ok=True)
    try:
        if zipfile.is_zipfile(archive):
            with zipfile.ZipFile(archive) as zipped:
                for member in zipped.infolist():
                    restore_mode(member, zipped.extract(member, into))
            return extracted('zip', True)
        if tarfile.is_tarfile(archive):
            # A name of its own, not the zip's reused. One name bound to two
            # container types reads as one thing and typechecks as neither.
            with tarfile.open(archive) as tarred:
                tarred.extractall(into, filter='data')
            return extracted('tar', True)
    except (OSError, EOFError, zlib.error, tarfile.TarError, zipfile.BadZipFile):
        return extracted('unreadable', False)
    # Neither sniffer recognized it, which is a different failure from one that
    # threw halfway through and worth being able to tell apart in the stream.
    return extracted('unrecognized', False)


def restore_mode(member: zipfile.ZipInfo, landed: str) -> None:
    """Put back the permission bits `extractall` dropped, on the file it wrote.

    **`landed` comes from the extractor, never from the member's name.** A zip
    records whatever name its author chose, and `ZipFile._extract_member` sanitizes
    that — stripping drive letters, leading separators, `.` and `..` — before
    deciding where to write. Reconstructing the path instead means chmod-ing
    somewhere the extractor never touched: `into / '/etc/hosts'` is `/etc/hosts`,
    because `pathlib` resets on an absolute segment, and `into / '../x'` climbs out.
    A downloaded archive would then get an arbitrary chmod as the invoking user,
    while the file that *was* extracted kept the 0644 this exists to fix.
    `ZipFile.extract` returns the path it wrote, so there is one answer rather than
    two that can disagree.

    A zip records the creating system's mode in the high half of `external_attr`,
    and only when that system was unix — a zip written on Windows records nothing
    to restore, so a zero there is left alone rather than turned into 0000.

    Only the permission bits are taken. The file type bits in the same field would
    reintroduce exactly what `tarfile`'s `data` filter exists to refuse, and
    nothing here needs a zip to describe anything but a regular file or directory.
    """
    mode = (member.external_attr >> 16) & 0o7777
    if mode:
        Path(landed).chmod(mode)


def gunzip(source: Path, destination: Path) -> bool:
    """Decompress a bare gzipped file — a compressed binary, not an archive."""
    began = time.perf_counter()
    destination.parent.mkdir(parents=True, exist_ok=True)
    ok = True
    try:
        with gzip.open(source, 'rb') as compressed, destination.open('wb') as plain:
            shutil.copyfileobj(compressed, plain)
    except (OSError, EOFError, zlib.error):
        ok = False
    log.debug('gunzipped', source=str(source), destination=str(destination), ok=ok, seconds=round(time.perf_counter() - began, 3))
    return ok
