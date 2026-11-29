"""The overlay that a box which kept its own answers writes from the checkout's history.

A box that keeps its own answers holds its dotfiles `config.toml` and three
required files that base does not declare. An earlier commit holds both, as
`configs/trust/nonfleet/` and three `install/flags.yml` rows. `profile init
--local-overlay-from <commit>` reads them through the clone and writes them as
an overlay under the box's own config.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from dotfiles import checkout
from dotfiles import paths
from dotfiles.refusal import Refusal
from dotfiles.vocabulary import ExitCode

TRUST_VARIANT = 'configs/trust/nonfleet'
"""The variant directory that held a box's own answers, in the commits before overlays."""

NONFLEET_CONFIG = f'{TRUST_VARIANT}/.config/dotfiles/config.toml'
"""Where the commit holds the box's dotfiles config, `[remote]` table included."""

DEPLOYED_CONFIG = Path('configs/common/.config/dotfiles/config.toml')
FLAGS = Path('install/flags.yml')

MOVED_ROWS = ('local.sh', 'remote-hook-secret', 'safekeep config')
"""The `required_files` rows that left base, by name."""

RETIRED_KEYS = ('network_trust', 'capacity')

FLAGS_HEADER = """\
# This box's own required files, which base does not declare. Written by
# `dotfiles profile init --local-overlay-from`, from install/flags.yml at the
# commit it names.
"""


class LocalOverlayError(Refusal):
    code = ExitCode.USAGE


def default_path() -> Path:
    return paths.xdg_home('XDG_CONFIG_HOME', '.config') / 'dotfiles' / 'local-overlay'


def shown(repo: Path, commit: str, path: str) -> str:
    found = checkout.git(repo, 'show', f'{commit}:{path}')
    if found.returncode != 0:
        raise LocalOverlayError(
            f'{paths.under_home(repo)} holds no {path} at {commit}',
            advice='name the last commit that holds configs/trust/nonfleet/, which the refusal that printed this step names',
        )
    return found.stdout


def moved_rows(flags_text: str) -> list[dict[str, Any]]:
    """The three rows as the commit declared them, without the axes that no longer exist."""
    declared = yaml.safe_load(flags_text) or {}
    rows = {row.get('name'): row for row in declared.get('required_files') or () if isinstance(row, dict)}
    return [{key: value for key, value in rows[name].items() if key not in RETIRED_KEYS} for name in MOVED_ROWS if name in rows]


def write(repo: Path, commit: str, target: Path | None = None, *, force: bool = False) -> Path:
    """Write the overlay at `target`, refusing to replace one that is there unless forced."""
    overlay = target or default_path()
    config, flags = overlay / DEPLOYED_CONFIG, overlay / FLAGS
    if not force and (config.exists() or flags.exists()):
        raise LocalOverlayError(f'{paths.under_home(overlay)} already holds a local overlay', advice='pass --force to replace it')
    config_text = shown(repo, commit, NONFLEET_CONFIG)
    rows = moved_rows(shown(repo, commit, str(FLAGS)))
    config.parent.mkdir(parents=True, exist_ok=True)
    flags.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(config_text, encoding='utf-8')
    flags.write_text(FLAGS_HEADER + yaml.safe_dump({'required_files': rows}, sort_keys=False, allow_unicode=True), encoding='utf-8')
    return overlay
