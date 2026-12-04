"""The overlay that a box which kept its own answers writes from the checkout's history.

A box that keeps its own answers holds its dotfiles `config.toml` and three
required files that base does not declare. An earlier commit holds both, as
`configs/trust/nonfleet/` and three `install/flags.yml` rows. `profile init
--local-overlay-from <commit>` reads them through the clone and writes them as
an overlay under the box's own config.
"""

from __future__ import annotations

import dataclasses as dc
import re
from pathlib import Path
from typing import Any

import yaml

from dotfiles import bundle_service
from dotfiles import checkout
from dotfiles import paths
from dotfiles.refusal import Refusal
from dotfiles.vocabulary import ExitCode

TRUST_VARIANT = 'configs/trust/nonfleet'
"""The variant directory that held a box's own answers, in the commits before overlays."""

NONFLEET_CONFIG = f'{TRUST_VARIANT}/.config/dotfiles/config.toml'
"""Where the commit holds the box's dotfiles config, `[remote]` table included, which the writer drops."""

DEPLOYED_CONFIG = Path('configs/common/.config/dotfiles/config.toml')
FLAGS = Path('install/flags.yml')

MOVED_ROWS = ('local.sh', 'remote-hook-secret', 'safekeep config')
"""The `required_files` rows that a box's local overlay declares and base does not, by their names in that commit."""


def renamed_rows() -> dict[str, dict[str, Any]]:
    """Each copied row whose file was replaced, with the fields the replacement changes."""
    return {
        'remote-hook-secret': {
            'name': bundle_service.SECRET_FILENAME,
            'path': paths.under_home(bundle_service.secret_path()),
            'description': "The secret that signs this box's every call to the bundle service",
            'consumers': ['src/dotfiles/bundle_service.py'],
        },
    }


RETIRED_KEYS = ('network_trust', 'capacity')

RENAMED_VERBS = (('dotfiles machines ', 'dotfiles profile '), ('dotfiles remote hook-secret set', bundle_service.SET_SECRET))
"""Each verb that a copied row's `restore` names and the CLI no longer has, beside the verb that replaced it."""

OWN_ROW_NAME = 'local overlay'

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


def moved_rows(flags_text: str, commit: str) -> list[dict[str, Any]]:
    """Each `MOVED_ROWS` row as the commit declared it, less its `RETIRED_KEYS`, refused where the commit lacks one."""
    declared = yaml.safe_load(flags_text) or {}
    rows = {row.get('name'): row for row in declared.get('required_files') or () if isinstance(row, dict)}
    if absent := [name for name in MOVED_ROWS if name not in rows]:
        raise LocalOverlayError(
            f'install/flags.yml at {commit} declares no {", ".join(absent)} row',
            advice='name the last commit that holds configs/trust/nonfleet/, which the refusal that printed this step names',
        )
    return [renamed({key: value for key, value in rows[name].items() if key not in RETIRED_KEYS}) for name in MOVED_ROWS]


def renamed(row: dict[str, Any]) -> dict[str, Any]:
    row = row | renamed_rows().get(str(row.get('name')), {})
    restore = row.get('restore')
    if isinstance(restore, str):
        for old, new in RENAMED_VERBS:
            restore = restore.replace(old, new)
        row['restore'] = restore
    return row


RETIRED_TABLE = re.compile(rf'^\[{re.escape(bundle_service.RETIRED_TABLE)}(\.[^\]]*)?\]\s*$')
TABLE_HEADER = re.compile(r'^\[')

SERVICE_NEEDED = f"""\
# This box asks a bundle service for what its network blocks. Name the service
# here, then place its secret with `{bundle_service.SET_SECRET}`:
#
# [{bundle_service.TABLE}]
# {bundle_service.URL_KEY} = "https://<service>/api/v1/bundle-requests"
# {bundle_service.REQUEST_FLAG} = true
"""


def without_retired_table(config_text: str) -> tuple[str, bool]:
    """The config without its `[remote]` and `[remote.*]` tables and the comments directly above them, and whether one went.

    Where one went, the text ends with the commented `[bundle_service]` lines the box needs.
    """
    kept: list[str] = []
    dropping = False
    dropped = False
    for line in config_text.splitlines(keepends=True):
        if RETIRED_TABLE.match(line):
            while kept and kept[-1].lstrip().startswith('#'):
                kept.pop()
            dropping = dropped = True
            continue
        if dropping and TABLE_HEADER.match(line):
            dropping = False
        if not dropping:
            kept.append(line)
    if not dropped:
        return config_text, False
    body = ''.join(kept).rstrip('\n')
    return f'{body}\n\n{SERVICE_NEEDED}', True


@dc.dataclass(frozen=True, slots=True)
class Written:
    overlay: Path
    dropped_remote: bool
    """Whether the commit's config carried a `[remote]` table, which the overlay leaves out, so the box needs `[bundle_service]`."""


def own_row(overlay: Path) -> dict[str, Any]:
    """The overlay's own row, so a backup carries the one copy of it that exists."""
    return {
        'name': OWN_ROW_NAME,
        'path': f'{paths.under_home(overlay)}/',
        'description': "This box's own dotfiles config and required-file rows, which no repo holds",
        'restore': 'restore it from the backup, because nothing else holds it',
        'consumers': ['dotfiles'],
    }


def write(repo: Path, commit: str, target: Path | None = None, *, force: bool = False) -> Written:
    """Write the overlay at `target`, refusing to replace one that is there unless forced."""
    overlay = target or default_path()
    config, flags = overlay / DEPLOYED_CONFIG, overlay / FLAGS
    if not force and (config.exists() or flags.exists()):
        raise LocalOverlayError(f'{paths.under_home(overlay)} already holds a local overlay', advice='pass --force to replace it')
    config_text, dropped = without_retired_table(shown(repo, commit, NONFLEET_CONFIG))
    rows = [*moved_rows(shown(repo, commit, str(FLAGS)), commit), own_row(overlay)]
    flags_text = FLAGS_HEADER + yaml.safe_dump({'required_files': rows}, sort_keys=False, allow_unicode=True)
    staged = []
    try:
        for path, text in ((config, config_text), (flags, flags_text)):
            path.parent.mkdir(parents=True, exist_ok=True)
            pending = path.with_name(f'.{path.name}.pending')
            pending.write_text(text, encoding='utf-8')
            staged.append((pending, path))
        for pending, path in staged:
            pending.replace(path)
    finally:
        for pending, _ in staged:
            pending.unlink(missing_ok=True)
    return Written(overlay, dropped)
