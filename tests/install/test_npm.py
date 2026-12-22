"""Installing an npm global, which is one command and one environment variable.

The variable is what these are about. `NPM_CONFIG_PREFIX` decides whether a global
install writes under `$HOME` or into `/usr`. Wrong, it is EACCES on a first install, or
eleven language servers that install correctly and then cannot be found.
"""

from __future__ import annotations

import dataclasses as dc
from pathlib import Path

import pytest
from spies import install_spy
from spies import recorded

from dotfiles import catalog
from dotfiles import evidence as ev
from dotfiles.plan import DesiredItem
from dotfiles.plan import Precondition
from dotfiles.plan import Reason
from dotfiles.plan import Stage
from dotfiles.providers import Kind
from dotfiles.providers import npm
from dotfiles.registry import BY_NAME
from dotfiles.resources import Verdict

TAPLO = catalog.NpmGlobal.from_mapping({'name': '@taplo/cli', 'command': 'taplo'})
PINNED = catalog.NpmGlobal.from_mapping({'name': '@taplo/cli', 'command': 'taplo', 'version': '0.10.0'})


@pytest.mark.parametrize('offline', [False, True], ids=['online', 'offline'])
@pytest.mark.parametrize(('entry', 'spec'), [(TAPLO, '@taplo/cli'), (PINNED, '@taplo/cli@0.10.0')], ids=['latest', 'pinned'])
def test_a_package_is_installed_by_its_declared_name_under_the_prefix_this_repo_owns(
    home: Path, fake_bin: Path, tmp_path: Path, entry: catalog.NpmGlobal, spec: str, offline: bool
) -> None:
    """The npmrc this repo deploys is a symlink a later phase creates, so a first install
    has none and npm falls back to `/usr`. The variable outranks every config file, and
    npm fails on a prefix that does not exist.

    An offline run tries the registry too. No bundle stages npm, and the machine that
    installs offline declares eight npm globals."""
    seen = tmp_path / 'prefix'
    does = f"""
    prefix = os.environ.get('NPM_CONFIG_PREFIX', '')
    open({str(seen)!r}, 'w').write(f'{{prefix}} {{os.path.isdir(prefix)}}')
    """
    install_spy(fake_bin, tmp_path / 'record', name='npm', does=does)

    result = npm.install(entry, offline=offline)

    assert (result.ok, result.kind) == (True, Kind.APPLIED)
    assert recorded(tmp_path / 'record') == [['install', '-g', spec]]
    assert seen.read_text() == f'{home / npm.PREFIX} True'


@pytest.mark.parametrize('offline', [False, True], ids=['online', 'offline'])
def test_a_failure_reports_what_npm_said_without_its_warnings(home: Path, fake_bin: Path, tmp_path: Path, offline: bool) -> None:
    """npm warns about a deprecated transitive dependency on nearly every install."""
    said = 'npm warn deprecated inflight@1.0.6\nnpm error 404 Not Found\n'
    install_spy(fake_bin, tmp_path / 'record', name='npm', code=1, said=said)

    result = npm.install(TAPLO, offline=offline)

    assert (result.ok, result.kind) == (False, Kind.COMMAND_FAILED)
    assert '404 Not Found' in result.detail
    assert 'deprecated' not in result.detail
    assert ('stages no npm packages' in result.detail) is offline


@pytest.fixture
def locked(tmp_path: Path) -> catalog.NpmGlobal:
    """An entry whose dependencies a lockfile in the repo holds."""
    lockfile_dir = tmp_path / 'npm-lockfiles' / 'mcp-excalidraw-server'
    lockfile_dir.mkdir(parents=True)
    (lockfile_dir / 'package.json').write_text('{}')
    (lockfile_dir / 'package-lock.json').write_text('{"lockfileVersion": 3}')
    declared = {'name': 'mcp-excalidraw-server', 'command': 'excalidraw-canvas', 'lockfile': 'npm-lockfiles/mcp-excalidraw-server'}
    return dc.replace(catalog.NpmGlobal.from_mapping(declared), lockfile_dir=lockfile_dir)


def measured(entry: catalog.NpmGlobal) -> Verdict:
    item = DesiredItem(
        section='npm_globals',
        provider='npm',
        resource='packages',
        stage=Stage.NODE_TOOLS,
        name=entry.name,
        executable=entry.executable,
        evidence_path='',
        precondition=Precondition.NONE,
        entry=entry,
        reason=Reason('npm_globals', 'test'),
    )
    return BY_NAME['npm'].evidence(item, ev.Inventories()).verdict


def test_a_locked_entry_is_installed_by_npm_ci_and_again_only_when_its_lock_changes(
    home: Path, fake_bin: Path, tmp_path: Path, locked: catalog.NpmGlobal
) -> None:
    """`npm ci` reads both files from the directory it is pointed at, so the fake refuses
    to install where either is missing. An npm that fails, or that exits 0 and leaves no
    command, records nothing as installed."""
    (home / '.local' / 'bin').rmdir()
    for code, kind in ((1, Kind.COMMAND_FAILED), (0, Kind.VERIFY_FAILED)):
        install_spy(fake_bin, tmp_path / 'installs-nothing', name='npm', code=code)
        assert npm.install(locked, offline=False).kind is kind
        assert measured(locked) is Verdict.MISSING

    does = """
    import pathlib
    tree = pathlib.Path(argv[-1])
    if not all((tree / name).is_file() for name in ('package.json', 'package-lock.json')):
        sys.exit(1)
    commands = tree / 'node_modules' / '.bin'
    commands.mkdir(parents=True, exist_ok=True)
    (commands / 'excalidraw-canvas').touch()
    """
    install_spy(fake_bin, tmp_path / 'record', name='npm', does=does)
    assert locked.lockfile_dir is not None
    assert npm.install(locked, offline=False).ok
    assert measured(locked) is Verdict.MATCHED

    (locked.lockfile_dir / 'package-lock.json').write_text('{"lockfileVersion": 4}')
    assert measured(locked) is not Verdict.MATCHED
    assert npm.install(locked, offline=False).ok
    assert measured(locked) is Verdict.MATCHED

    ci = ['ci', '--ignore-scripts', '--prefix', str(home / npm.LOCKED / 'mcp-excalidraw-server')]
    assert recorded(tmp_path / 'record') == [ci, ci]
