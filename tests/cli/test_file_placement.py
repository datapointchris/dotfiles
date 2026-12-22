"""Placing a file whole: over a binary that is running, and with nothing left behind on a failure."""

from __future__ import annotations

import errno
import shutil as sh
import subprocess
import sys
import time
from pathlib import Path

import pytest

from dotfiles import file_placement

HOLDS_RUNNING_BINARIES = pytest.mark.skipif(
    sys.platform != 'linux',
    reason='ETXTBSY on a running executable is a Linux guarantee; XNU permits the write and the assertion has nothing to catch',
)


@pytest.fixture
def running_binary(tmp_path: Path):
    """A real executable, copied and then executed, so the kernel holds it.

    A `#!` script will not do. The kernel executes the *interpreter* and merely
    reads the script, so writing to a running script raises nothing and the test
    would pass against the bug it exists to catch.

    The bytes alone, never `copy2`: on macOS `/bin/sleep` lives on the sealed
    system volume and carries a `restricted` flag that `copystat` cannot
    reproduce, so copying its metadata raises `PermissionError` before the test
    starts. Only the executable content matters here, and `chmod` supplies the
    one bit of metadata that does.

    The copy keeps the name `sleep`. On Ubuntu `/bin/sleep` is the uutils
    multi-call binary, which picks its utility from the name of the file it runs
    and exits at once under any other.
    """
    target = tmp_path / 'sleep'
    target.write_bytes(Path('/bin/sleep').read_bytes())
    target.chmod(0o755)
    child = subprocess.Popen([str(target), '60'])
    time.sleep(0.2)
    yield target
    child.kill()
    child.wait()


@HOLDS_RUNNING_BINARIES
def test_copying_onto_a_running_binary_is_refused(running_binary: Path, tmp_path: Path) -> None:
    """The failure being fixed, pinned first so the fix below is not vacuous.

    This is what `shutil.move` degrades to whenever staging and target are on
    different filesystems — always here, since a download lands in `/tmp` on
    tmpfs and the binary belongs on the root disk.
    """
    replacement = tmp_path / 'replacement'
    sh.copy2('/bin/true', replacement)

    with pytest.raises(OSError) as refused:
        sh.copy2(replacement, running_binary)

    assert refused.value.errno == errno.ETXTBSY


@HOLDS_RUNNING_BINARIES
def test_install_replaces_a_running_binary(running_binary: Path, tmp_path: Path) -> None:
    """Replacing unlinks the old inode rather than writing through it, so the
    running process keeps what it is executing and the next start gets the new
    one. Nothing has to be stopped before an apply.

    The cost of not doing it: a tool whose service holds its binary open stays at
    whatever version the service started with, across every apply, indefinitely.
    """
    replacement = tmp_path / 'replacement'
    sh.copy2('/bin/true', replacement)
    before = running_binary.stat().st_ino

    assert file_placement.install(replacement, running_binary) is True

    assert running_binary.stat().st_ino != before, 'the file was written through rather than replaced'
    assert running_binary.stat().st_mode & 0o111, 'the replacement is not executable'


def test_install_leaves_nothing_behind_when_it_fails(tmp_path: Path) -> None:
    """A half-written temporary beside the target would be picked up by nothing
    and cleaned by nothing."""
    unwritable = tmp_path / 'readonly'
    unwritable.mkdir()
    target = unwritable / 'tool'
    source = tmp_path / 'source'
    source.write_bytes(b'#!/bin/true\n')
    unwritable.chmod(0o500)

    try:
        assert file_placement.install(source, target) is False
        assert not list(unwritable.iterdir())
    finally:
        unwritable.chmod(0o700)
