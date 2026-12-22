"""The engine as a box runs it: which build it is, and replacing it with a newer one.

A box runs dotfiles as a uv tool, never editable, and the base it deploys rides
inside the package as `dotfiles/base/`. The engine and its base are therefore
one build, and replacing the engine replaces the base with it.

`update` builds from the clone where the box holds one, and otherwise reinstalls
from the package index that uv's receipt records. A build from the clone runs in
a shared clone of HEAD. So it carries exactly the committed tree and never an
uncommitted edit, and uv-dynamic-versioning still finds the tags it versions from.

The commit rides inside the package as `built_from.txt`. The build carries that
gitignored file as a hatch artifact where it exists. A release from the index
carries none, and its version names its tag. A desk's HEAD often sits exactly on
a release tag, where the version names no commit, so the stamp is what `update`
compares against HEAD.
"""

from __future__ import annotations

import contextlib
import importlib.metadata
import tempfile
import tomllib
import urllib.parse
from collections.abc import Iterator
from importlib import resources
from pathlib import Path

import yaml

from dotfiles import catalog
from dotfiles import checkout
from dotfiles import evidence
from dotfiles import paths
from dotfiles import uv_lock
from dotfiles.processes import Output
from dotfiles.processes import run
from dotfiles.refusal import Refusal
from dotfiles.vocabulary import ExitCode

STAMP = 'built_from.txt'
"""The file inside the package that names the commit a build from a clone was made at."""

NAME = 'dotfiles'
"""The distribution's name, which is also the uv tool's."""


class EngineError(Refusal):
    code = ExitCode.ISSUE


def commit() -> str:
    """Which commit built this engine, or '' for a release from the index or an editable install."""
    try:
        return resources.files('dotfiles').joinpath(STAMP).read_text(encoding='utf-8').strip()
    except (OSError, ValueError):
        return ''


def version() -> str:
    try:
        return importlib.metadata.version(NAME)
    except importlib.metadata.PackageNotFoundError:
        return ''


def head(clone: Path) -> str:
    """The commit the clone's HEAD names, or '' where git cannot say."""
    found = checkout.git(clone, 'rev-parse', 'HEAD')
    return found.stdout.strip() if found.returncode == 0 else ''


def rebuild_reason(clone: Path) -> str | None:
    """Why this engine is no build of the clone's HEAD, or None where it is.

    The base rides inside the engine, so a HEAD the engine was not built from has
    not reached the machine. `update` rebuilds on it, and `update --check` and the
    summary's `repo` row read it as drift.
    """
    built_from = commit()
    if built_from == head(clone):
        return None
    return f'the engine was built from {built_from[:12]}' if built_from else 'the engine is not a build of this checkout'


@contextlib.contextmanager
def stamped_clone(clone: Path) -> Iterator[Path]:
    """The clone's HEAD in a scratch directory, with its tags and the stamp, for one build."""
    built_from = head(clone)
    if not built_from:
        raise EngineError(f'{paths.under_home(clone)} names no commit, so an engine built from it could not say which one it is')
    with tempfile.TemporaryDirectory(prefix='dotfiles-engine-') as scratch:
        tree = Path(scratch) / NAME
        cloned = run(['git', 'clone', '--quiet', '--shared', '--no-checkout', str(clone), str(tree)], output=Output.QUIET)
        if not cloned.ok:
            raise EngineError(f'git would not clone {paths.under_home(clone)} to build from', advice=cloned.transcript.strip())
        placed = checkout.git(tree, 'checkout', '--quiet', '--detach', built_from)
        if not placed.ok:
            raise EngineError(f'git would not check out {built_from[:12]} to build from', advice=placed.transcript.strip())
        try:
            (tree / 'src' / NAME / STAMP).write_text(f'{built_from}\n', encoding='utf-8')
        except OSError as unwritable:
            raise EngineError(f'{built_from[:12]} holds no src/{NAME} to stamp and build', advice=str(unwritable)) from unwritable
        yield tree


def held_to_lock(base: Path, scratch: Path) -> list[str]:
    """The constraint and override flags that hold an install to the base's lock, as install.sh passes them."""
    try:
        pins = uv_lock.read(base)
    except uv_lock.Unexportable as unexportable:
        raise EngineError(f'uv export would not read {base / uv_lock.LOCK_FILE}', advice=str(unexportable)) from unexportable
    return pins.arguments(scratch) if pins is not None else []


def install_from(clone: Path) -> bool:
    """Reinstall the engine from the clone's HEAD, held to its lock, as a tool rather than editable."""
    with stamped_clone(clone) as tree:
        held = held_to_lock(tree, tree.parent)
        return run(['uv', 'tool', 'install', '--reinstall', *held, str(tree)], output=Output.STREAM).ok


def index_source() -> tuple[str, str] | None:
    """The package index uv's receipt says this engine came from, as its name and URL, or None for any other source."""
    source = evidence.uv_tool_source(NAME)
    if source is None or source.direct:
        return None
    try:
        recorded = tomllib.loads((paths.uv_tool_dir() / NAME / 'uv-receipt.toml').read_text())
    except (OSError, tomllib.TOMLDecodeError):
        return None
    for index in recorded.get('tool', {}).get('options', {}).get('index', ()):
        if url := str(index.get('url', '')):
            return str(index.get('name') or urllib.parse.urlsplit(url).hostname or 'index'), url
    return None


def source_named() -> str:
    """Where uv's receipt says this engine came from, for a sentence."""
    source = evidence.uv_tool_source(NAME)
    return source.named if source is not None else 'nowhere uv recorded'


def declared_indexes() -> dict[str, str]:
    """The package indexes the base declares, by name, for the line that tells a box to install from one."""
    try:
        declared = yaml.safe_load(paths.packages_file().read_text()).get(catalog.UV_INDEXES)
    except (OSError, yaml.YAMLError, AttributeError):
        return {}
    return catalog.uv_indexes(declared)[0]


def repo_slug() -> str:
    """`owner/name` of the repo this distribution names as its Repository, where a release's lock is read."""
    try:
        urls = importlib.metadata.metadata(NAME).get_all('Project-URL') or []
    except importlib.metadata.PackageNotFoundError:
        return ''
    for row in urls:
        label, _, url = row.partition(',')
        if label.strip() == 'Repository':
            return urllib.parse.urlsplit(url.strip()).path.strip('/').removesuffix('.git')
    return ''


def index_entry(index: tuple[str, str], wanted: str) -> catalog.UvTool:
    """The engine as a `uv_tools` row, so `uvtool.install` reinstalls it as it installs every index tool."""
    name, url = index
    return catalog.UvTool(name=NAME, index=name, index_url=url, repo=repo_slug(), version=wanted)
