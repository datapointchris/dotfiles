"""Where things live. The one module that knows the repo's shape.

Everything else asks here rather than walking up from `__file__`. That habit is
what let the symlink manager read `DOTFILES` — an environment variable nothing in
this repo sets — while every shell script exported `DOTFILES_DIR`, so the two
agreed only by the accident of the checkout being at ~/dotfiles.

**A path that the environment, the home or the hostname decides is a function,**
so it is read when it is asked for and setting the variable is all that moves it.
`PACKAGED_BASE` is a constant because it follows this file instead.
"""

import os
import socket
from pathlib import Path

REPO_MARKER = Path('install') / 'packages.yml'
"""What distinguishes the checkout from any other directory the search may land in."""


def looks_like_repo(candidate: Path) -> bool:
    return (candidate / REPO_MARKER).is_file()


def xdg_home(variable: str, fallback: str) -> Path:
    declared = os.environ.get(variable)
    return Path(declared).expanduser().resolve() if declared else (Path.home() / fallback).resolve()


PACKAGED_BASE = Path(__file__).resolve().parent / 'base'
"""Where a tool install keeps its base: inside the package, as the wheel's `dotfiles/base/`."""


def repo_root() -> Path:
    """Which base to deploy: a declared directory, the checkout around this module, else the packaged base.

    `DOTFILES_DIR` wins wherever it names a directory, including an incomplete
    synthetic tree a test points it at. Nothing on a box exports it, so it is set
    by whoever wants a tree other than the packaged base. One naming no directory
    is passed over.

    **Otherwise walk up, then check the marker.** `uv run` in a checkout finds it
    that way. A tool install puts this file under `site-packages`, where the same
    walk lands in the venv's `lib/pythonX.Y`. That directory exists, so the marker
    is what refuses it.

    **A tool install reads the base packaged beside this module.** The engine and
    the base it deploys are then always one build, on every box.
    """
    declared = os.environ.get('DOTFILES_DIR')
    if declared and Path(declared).expanduser().is_dir():
        return Path(declared).expanduser().resolve()

    walked = Path(__file__).resolve().parents[2]
    return walked if looks_like_repo(walked) else PACKAGED_BASE


def clone() -> Path | None:
    """The git checkout that `dotfiles update` builds from, or None on a box that holds none.

    A tree that `DOTFILES_DIR` or `uv run` chose is the clone only where it is a
    checkout. Falling through from it to `~/dotfiles` would update a different
    tree from the one that apply deploys. A tool install, which deploys its
    packaged base, builds from `~/dotfiles` where a box that develops dotfiles keeps it.
    """
    root = repo_root()
    candidate = Path.home() / 'dotfiles' if root == PACKAGED_BASE else root
    if (candidate / '.git').exists() and looks_like_repo(candidate):
        return candidate.resolve()
    return None


def under_home(path: Path, home: Path | None = None) -> str:
    """A path written the way a person would type it, `~`-rooted where it can be.

    For a screen, never for a filesystem call.

    Left absolute when it is not under this home: a path outside it is a finding on
    its own, and rewriting it would hide that.
    """
    root = home or Path.home()
    try:
        return f'~/{path.relative_to(root)}'
    except ValueError:
        return str(path)


def pyproject_file() -> Path:
    return repo_root() / 'pyproject.toml'


def pre_commit_config() -> Path:
    return repo_root() / '.pre-commit-config.yaml'


def install_dir() -> Path:
    return repo_root() / 'install'


def packages_file() -> Path:
    return install_dir() / 'packages.yml'


def flags_file() -> Path:
    return install_dir() / 'flags.yml'


def state_home() -> Path:
    """State rather than cache or data: it survives runs, nobody authored it, and
    deleting it changes what the tool can answer rather than costing a recompute.
    Each machine keeps its own, and nothing else writes into it.

    Every name still carries the host. A log shipper reading the directory takes
    the box from the name, and a file handed elsewhere still says where it came from.
    """
    return xdg_home('XDG_STATE_HOME', '.local/state') / 'dotfiles'


def runs_dir() -> Path:
    return state_home() / 'runs'


def machine_id() -> str:
    """Which *box* wrote a file, for the ones named after the box that wrote them.

    The bare lowercased hostname, which is what machine identity is everywhere
    in this tool.

    **Never the profile's `machine:`.** Two machines legitimately share one
    name, so keying on it gives their status files one name, and wherever the
    two meet the second overwrites the first.
    """
    return socket.gethostname().split('.')[0].lower()


def status_file() -> Path:
    return state_home() / f'status-{machine_id()}.json'


def repaired_file() -> Path:
    return state_home() / f'repaired-{machine_id()}.json'


def uv_tool_dir() -> Path:
    """Where `uv tool install` puts a tool's own environment.

    From the environment, because that is the knob uv itself honors — which is
    also what lets a test point it somewhere without patching anything.

    Empty is unset, which is how uv reads it too. Taken as an answer it names the
    relative path `.`, so every tool under it would resolve against whatever
    directory the process happens to be standing in.
    """
    return Path(os.environ.get('UV_TOOL_DIR') or Path.home() / '.local/share/uv/tools')


def cache_home() -> Path:
    """Where this tool's caches live."""
    return xdg_home('XDG_CACHE_HOME', '.cache') / 'dotfiles'


def archive_dir() -> Path:
    """Bundle archives, whether `bundle create` built one or `bundle request` received it.

    A received archive has its `.json` record beside it, the one the bundle service
    answered with and the archive was verified against. A built one has none.
    """
    return cache_home() / 'bundles'


def status_cache() -> Path:
    """Status documents fetched from the remote, which a sparse build is planned from.

    A cache and unambiguously so: each is a few kilobytes, the machine that wrote
    it still has it, and losing one costs a second download.
    """
    return cache_home() / 'status'


def staging_dir() -> Path:
    """One directory per unpacked bundle, named after the archive it came from.

    A directory *of* bundles, so a sparse one lands on top of a full one without
    merging: `providers.locate` reads across them newest-first, and an entry the
    sparse bundle omits falls through to the older full bundle carrying it.

    **Cache rather than state, whatever the recovery cost.** `state_home` holds what
    only this box can answer about its own past, and a bundle can be fetched or
    built again.
    """
    return Path(os.environ.get('DOTFILES_BUNDLE') or cache_home() / 'staged')
