"""What a check says when it cannot leave its answer behind.

A state directory that cannot be written leaves the previous status file in
place, so every later reader gets an answer with nothing marking it as out of
date. Nothing downstream can tell that from a check that ran, which is why the
failure has to announce itself here or nowhere.
"""

from __future__ import annotations

import datetime as dt
import os
import socket
from pathlib import Path

import pytest

from dotfiles import paths
from dotfiles import status
from dotfiles.results import ResourceResult
from dotfiles.results import ResourceVerdict

CONVERGED = ResourceResult('packages', ResourceVerdict.CONVERGED, 'all declared packages are installed')
WHEN = dt.datetime(2026, 8, 12, 9, 0, tzinfo=dt.UTC)


@pytest.mark.skipif(os.geteuid() == 0, reason='root is refused nothing, so the directory stays writable')
def test_a_check_that_cannot_record_names_the_file_it_left_out_of_date(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """The host is answered as `Box.local` and the file is `status-box.json`, because the
    name carries the box rather than the machine its profile declares."""
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path))
    monkeypatch.setattr(socket, 'gethostname', lambda: 'Box.local')

    tmp_path.chmod(0o500)
    refused = status.record([CONVERGED], 'desk', WHEN)
    tmp_path.chmod(0o700)

    assert refused is False
    assert 'status-box.json' in capsys.readouterr().err

    assert status.record([CONVERGED], 'desk', WHEN) is True
    assert (paths.state_home() / 'status-box.json').is_file()
    assert capsys.readouterr().err == ''
