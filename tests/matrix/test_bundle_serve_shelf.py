"""`dotfiles bundle serve --once` against shelves written by boxes that the builder cannot answer."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from relay import declare
from relay import install_relay

from dotfiles import bundle_requests
from dotfiles.vocabulary import ExitCode
from matrix.harness import Invocation
from matrix.harness import Sandbox


def shelve(server: Path, shelf: str, request_id: str, profile: dict[str, Any] | None) -> Path:
    document = {
        'id': request_id,
        'machine': shelf,
        'arch': 'x86_64',
        'status': f'{shelf}.json',
        'requested_at': '2026-11-29T12:00:00Z',
        'dotfiles_commit': '1a2c9a0e',
        'profile': profile,
    }
    directory = server / 'artifacts' / 'requests' / shelf
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f'{request_id}{bundle_requests.REQUEST_SUFFIX}'
    path.write_text(json.dumps(document))
    return path


def failure_of(request: Path) -> str:
    marker = request.with_name(request.name.removesuffix(bundle_requests.REQUEST_SUFFIX) + bundle_requests.FAILED_SUFFIX)
    return ' '.join(json.loads(marker.read_text())['error'].split())


def test_a_manifest_request_fails_naming_update_and_the_pass_ends_ok(sandbox: Sandbox, cli: Callable[..., Invocation]) -> None:
    server = sandbox.root / 'server'
    install_relay(sandbox.bin, server)
    declare(sandbox.config)
    request = shelve(server, 'work-box', '20261129T120000Z-work-box', profile=None)

    served = cli('bundle', 'serve', '--once')
    assert served.exit_code == ExitCode.CONVERGED, served.output
    assert 'run `dotfiles update` on work-box, then request again' in failure_of(request)

    slashed = shelve(server, 'other-box', '20261129T130000Z-other-box', profile={'machine': 'other-box/../work-box', 'platform': 'linux'})
    served = cli('bundle', 'serve', '--once')
    assert served.exit_code == ExitCode.ISSUE, served.output
    assert 'other-box/../work-box' in failure_of(slashed)
