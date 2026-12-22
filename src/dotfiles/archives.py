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

    A tar's members are extracted under `filter='data'`, which refuses absolute paths,
    `..` traversal and device nodes, because the archive came off the internet.

    **A zip's permissions are restored by hand**, because `zipfile` writes every
    member 0644 whatever the archive recorded. A tool left that way reads as *not on
    PATH*, because `shutil.which` tests for the execute bit.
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
    """Put back the permission bits `ZipFile.extract` dropped, on the file it wrote.

    **`landed` is the path the extractor returned, never one built from the member's
    name.** The extractor sanitizes that name before writing. `into / '/etc/hosts'` is
    `/etc/hosts` and `into / '../x'` climbs out, so a path built from it would give a
    downloaded archive an arbitrary chmod.

    A zip records the mode in the high half of `external_attr`, and one written on
    Windows records none, so a zero is left alone. Only the permission bits are taken,
    because the file type bits beside them are what the `data` filter refuses in a tar.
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
