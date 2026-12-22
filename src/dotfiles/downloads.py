"""Downloading one file for an install, through `github_release`'s requests.

Each download is written to the debug event stream from here. The question asked
after a failed install is what did it actually download, and it is answered one
level *below* the run record, which names the item and not its bytes.
"""

from __future__ import annotations

import time
from pathlib import Path

from dotfiles import github_release
from dotfiles import logging

log = logging.get_logger('downloads')


def fetch(url: str, destination: Path, *, repo: str = '', tag: str = '', asset_name: str = '') -> github_release.Fetched:
    """Download one file. The release-asset arguments are how a private repo works.

    `Fetched` is truthy exactly when the download happened, and its `.reason` says why
    one failed.
    """
    began = time.perf_counter()
    answered = github_release.download_asset(url, destination, repo, tag, asset_name)
    log.debug(
        'fetched',
        url=url,
        destination=str(destination),
        repo=repo,
        tag=tag,
        ok=answered.ok,
        # A TLS-intercepting proxy is invisible in every other field.
        reason=answered.reason,
        seconds=round(time.perf_counter() - began, 3),
        # The literal answer to "what did it actually download", which a machine
        # behind a captive portal needs most: a fetch that reports success having
        # written a 900-byte login page looks identical to one that worked.
        bytes=destination.stat().st_size if destination.exists() else 0,
    )
    return answered
