"""repos-registry list prints every repo's name, absolute checkout and status.

Run with: pytest tests/apps/test_repos_registry.py
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

REPOS_REGISTRY = Path(__file__).resolve().parents[2] / 'apps' / 'common' / 'repos-registry'


def test_list_prints_each_row_with_its_checkout_expanded(tmp_path) -> None:
    registry = tmp_path / 'repos.json'
    registry.write_text(
        json.dumps(
            {
                'repos': [
                    {'name': 'alpha', 'path': '~/code/alpha', 'status': 'active'},
                    {'name': 'beta', 'path': '/srv/beta', 'status': 'retired'},
                ]
            }
        )
    )
    done = subprocess.run(
        [REPOS_REGISTRY, 'list'],
        capture_output=True,
        text=True,
        timeout=30,
        env={**os.environ, 'HOME': str(tmp_path), 'DOTFILES_REPOS_REGISTRY': str(registry)},
    )
    assert done.returncode == 0, done.stderr
    rows = [line.split('\t') for line in done.stdout.splitlines()]
    assert rows == [
        ['alpha', f'{tmp_path}/code/alpha', 'active'],
        ['beta', '/srv/beta', 'retired'],
    ]
