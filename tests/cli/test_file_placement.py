"""Placing a file whole: over a binary that is running, and with nothing left behind on a failure."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from dotfiles import file_placement


@pytest.mark.skipif(
    sys.platform != 'linux',
    reason='ETXTBSY on a running executable is a Linux guarantee; XNU permits the write and the assertion has nothing to catch',
)
def test_install_replaces_a_running_binary(tmp_path: Path) -> None:
    """The running process keeps the file it is executing and the next start gets the new
    one. Written through, a tool whose service holds its binary open stays at the version
    that the service started with, across every apply.

    A real executable and not a `#!` script, because the kernel holds the interpreter and
    lets the script be written. It keeps the name `sleep`: on Ubuntu `/bin/sleep` is a
    multi-call binary that picks its utility from the name it runs under.
    """
    running, replacement = tmp_path / 'sleep', tmp_path / 'replacement'
    running.write_bytes(Path('/bin/sleep').read_bytes())
    running.chmod(0o755)
    replacement.write_bytes(b'the next version')

    with subprocess.Popen([str(running), '60']) as child:
        try:
            assert file_placement.install(replacement, running) is True
        finally:
            child.kill()

    assert running.read_bytes() == b'the next version'
    assert running.stat().st_mode & 0o111 == 0o111


def test_install_leaves_nothing_behind_when_it_fails(tmp_path: Path) -> None:
    """A half-written temporary beside the target would be picked up by nothing and
    cleaned by nothing."""
    source, target = tmp_path / 'source', tmp_path / 'bin' / 'tool'
    source.write_text('a tool')
    target.mkdir(parents=True)

    assert file_placement.install(source, target) is False

    assert list(target.parent.iterdir()) == [target]
