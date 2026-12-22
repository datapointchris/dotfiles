"""Installing a Python tool with uv, the pin that keeps its updater alive, and
the lock that holds its dependencies.

The PyPI half has one decision in it and the git half has all of them: what gets handed
to uv, what happens when the repo publishes nothing to pin to, and what its lock at
that revision holds the install to.

`git` and `uv` are spies on PATH, and the release API and the package index are answered
where the socket would be. The last test drives real git and real uv against a repo and
an index this file builds, because only uv can say what an argv installs.
"""

from __future__ import annotations

import base64
import dataclasses as dc
import hashlib
import json
import os
import subprocess
import zipfile
from pathlib import Path

import pytest
from fake_upstreams import FakeUpstreams
from spies import install_spy
from spies import recorded

from dotfiles import catalog
from dotfiles.providers import Kind
from dotfiles.providers import Result
from dotfiles.providers import uvtool

RUFF = catalog.UvTool.from_mapping({'name': 'ruff'})
PINNED_RUFF = catalog.UvTool.from_mapping({'name': 'ruff', 'version': '0.6.0'})

OWN_INDEX = 'https://packages.example.com/simple/'
INDEXED = dc.replace(catalog.UvTool.from_mapping({'name': 'refcheck', 'index': 'own', 'repo': 'owner/refcheck'}), index_url=OWN_INDEX)
PINNED_INDEXED = dc.replace(INDEXED, version='1.0.0')

SYNCER_REPO = 'https://github.com/datapointchris/syncer.git'
SYNCER = catalog.GitUvTool.from_mapping({'name': 'syncer', 'repo': SYNCER_REPO})
MEMBER = dc.replace(SYNCER, subdirectory='cli')

CONSTRAINT = 'typer==0.20.0\n'
OVERRIDE = 'toon-format @ git+https://github.com/toon-format/toon-python@8dfb593\n'


class Commands:
    """`git` and `uv`, as spies. A clone holds a `uv.lock`, and exporting it prints `exported`."""

    def __init__(self, fake_bin: Path, scratch: Path) -> None:
        self._fake_bin = fake_bin
        self._git = scratch / 'git-record'
        self._uv = scratch / 'uv-record'
        self._held = scratch / 'held'
        self.answer()

    def answer(
        self,
        *,
        locked: bool = True,
        exported: str = CONSTRAINT + OVERRIDE,
        clone: int = 0,
        export: int = 0,
        install: int = 0,
        said: str = '',
    ) -> None:
        """How each command goes: its exit status, and what a failing one says."""
        does = f"""
        os.mkdir(argv[-1])
        if {locked}:
            open(argv[-1] + '/uv.lock', 'w').close()
        """
        install_spy(self._fake_bin, self._git, name='git', code=clone, said=said, does=does)
        does = f"""
        if argv[0] == 'export':
            open('uv.lock').close()
            sys.stdout.write({said!r} if {export} else {exported!r})
            sys.exit({export})
        import json
        held = {{flag: open(argv[argv.index(flag) + 1]).read() for flag in ('--constraints', '--overrides') if flag in argv}}
        json.dump(held, open({str(self._held)!r}, 'w'))
        """
        install_spy(self._fake_bin, self._uv, name='uv', code=install, said=said, does=does)

    @property
    def clones(self) -> list[list[str]]:
        """Each clone's argv, without the scratch directory it ends on."""
        return [argv[:-1] for argv in recorded(self._git)]

    @property
    def exports(self) -> list[list[str]]:
        return [argv for argv in recorded(self._uv) if argv[0] == 'export']

    @property
    def installs(self) -> list[list[str]]:
        """Each `uv tool install`, with every file it was handed left out."""
        found = [argv[2:] for argv in recorded(self._uv) if argv[:2] == ['tool', 'install']]
        return [[part for part in argv if not part.endswith('.txt')] for argv in found]

    @property
    def held(self) -> dict[str, str]:
        """What each file the last install was handed holds, by its flag."""
        return json.loads(self._held.read_text())


def install(entry: catalog.UvTool | catalog.GitUvTool) -> Result:
    return uvtool.install_git(entry, offline=False) if isinstance(entry, catalog.GitUvTool) else uvtool.install(entry, offline=False)


@pytest.fixture
def commands(fake_bin: Path, tmp_path: Path) -> Commands:
    return Commands(fake_bin, tmp_path)


# ─────────────────────────────────────────────────────────────────────────────
# From PyPI
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ('entry', 'again', 'argv'),
    [
        pytest.param(RUFF, False, ['ruff'], id='by-name'),
        pytest.param(PINNED_RUFF, False, ['ruff==0.6.0'], id='pinned'),
        pytest.param(RUFF, True, ['--reinstall', 'ruff'], id='repair'),
    ],
)
def test_a_pypi_tool_is_installed_by_name_and_a_repair_forces_it(
    commands: Commands, entry: catalog.UvTool, again: bool, argv: list[str]
) -> None:
    """`uv tool install ruff` against an installed ruff prints "already installed" and
    exits 0, so a repair without the flag is recorded done having done nothing."""
    assert uvtool.install(entry, offline=False, again=again).ok
    assert commands.installs == [argv]


@pytest.mark.parametrize('offline', [False, True], ids=['online', 'offline'])
def test_a_failure_reports_what_uv_said(commands: Commands, offline: bool) -> None:
    """An offline run tries too, because a box behind a blocked network still reaches its
    package indexes. No bundle stages a Python tool, and only that run says so."""
    commands.answer(install=1, said='error: distribution not found for: ruff')

    result = uvtool.install(RUFF, offline=offline)

    assert (result.ok, result.kind) == (False, Kind.COMMAND_FAILED)
    assert 'distribution not found' in result.detail
    assert ('stages no Python tools' in result.detail) is offline


# ─────────────────────────────────────────────────────────────────────────────
# From an index of our own
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ('entry', 'published', 'tag', 'target'),
    [
        pytest.param(INDEXED, ('1.0.0', '2.0.0', '2.1.0rc1'), 'v2.0.0', 'refcheck', id='newest-final'),
        pytest.param(PINNED_INDEXED, ('1.0.0', '2.0.0'), 'v1.0.0', 'refcheck==1.0.0', id='pinned'),
        pytest.param(INDEXED, ('2.1.0rc1',), None, 'refcheck', id='no-final-release'),
    ],
)
def test_an_index_tool_is_held_to_the_lock_at_the_tag_of_the_version_it_installs(
    commands: Commands,
    upstreams: FakeUpstreams,
    capsys: pytest.CaptureFixture[str],
    entry: catalog.UvTool,
    published: tuple[str, ...],
    tag: str | None,
    target: str,
) -> None:
    """A wheel carries no lock, so an index install with none runs dependencies its CI never tested."""
    page = ''.join(f'<a href="#">refcheck-{version}-py3-none-any.whl</a>' for version in published)
    upstreams.serve(f'{OWN_INDEX}refcheck/', page.encode())

    assert uvtool.install(entry, offline=False).ok

    locked = [['clone', '--quiet', '--depth', '1', '--branch', tag, 'https://github.com/owner/refcheck.git']]
    assert commands.clones == (locked if tag else [])
    assert commands.installs == [['--index', f'own={OWN_INDEX}', *(['--constraints', '--overrides'] if tag else []), target]]
    assert ('lists no final release' in capsys.readouterr().err) is (tag is None)


# ─────────────────────────────────────────────────────────────────────────────
# From a git repo, pinned
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ('entry', 'tag', 'again', 'argv'),
    [
        pytest.param(SYNCER, 'v6.0.0', False, [f'syncer @ git+{SYNCER_REPO}@v6.0.0'], id='released'),
        pytest.param(SYNCER, 'v6.0.0', True, ['--reinstall', f'syncer @ git+{SYNCER_REPO}@v6.0.0'], id='repair'),
        pytest.param(MEMBER, 'v6.0.0', False, [f'syncer @ git+{SYNCER_REPO}@v6.0.0#subdirectory=cli'], id='workspace-member'),
        pytest.param(SYNCER, None, False, [SYNCER_REPO], id='no-release'),
        pytest.param(MEMBER, None, False, [f'syncer @ git+{SYNCER_REPO}#subdirectory=cli'], id='member-with-no-release'),
    ],
)
def test_a_git_tool_is_pinned_to_its_newest_release_and_held_to_the_lock_there(
    commands: Commands, upstreams: FakeUpstreams, entry: catalog.GitUvTool, tag: str | None, again: bool, argv: list[str]
) -> None:
    """An unpinned install has a dead `update`: pyselfupdate reads uv's receipt and
    refuses to reinstall over a requirement with no `rev=`. A repo with no release still
    installs, from its default branch.

    A lock read from the branch head would hold a tagged install to versions its tag never
    tested, and a workspace root exports no closure of its own."""
    if tag:
        upstreams.publish_release('datapointchris/syncer', tag)

    assert uvtool.install_git(entry, offline=False, again=again).ok

    assert commands.clones == [['clone', '--quiet', '--depth', '1', *(['--branch', tag] if tag else []), SYNCER_REPO]]
    assert [argv[argv.index('--package') :] if '--package' in argv else [] for argv in commands.exports] == [
        ['--package', 'syncer'] if entry is MEMBER else []
    ]
    *flags, target = argv
    assert commands.installs == [[*flags, '--constraints', '--overrides', target]]
    assert commands.held == {'--constraints': CONSTRAINT, '--overrides': OVERRIDE}


@pytest.mark.parametrize('entry', [SYNCER, INDEXED], ids=['git', 'index'])
@pytest.mark.parametrize(
    ('locked', 'held', 'warning'),
    [
        pytest.param(True, {'--constraints': CONSTRAINT}, '', id='no-git-pin'),
        pytest.param(False, {}, 'v6.0.0 has no uv.lock', id='no-lock'),
    ],
)
def test_uv_is_handed_only_the_files_the_lock_fills(
    commands: Commands,
    upstreams: FakeUpstreams,
    capsys: pytest.CaptureFixture[str],
    entry: catalog.UvTool | catalog.GitUvTool,
    locked: bool,
    held: dict[str, str],
    warning: str,
) -> None:
    """uv warns on an empty requirements file, on every install that passes one."""
    upstreams.publish_release('datapointchris/syncer', 'v6.0.0')
    upstreams.serve(f'{OWN_INDEX}refcheck/', b'<a href="#">refcheck-6.0.0-py3-none-any.whl</a>')
    commands.answer(locked=locked, exported=CONSTRAINT)

    assert install(entry).ok
    assert commands.held == held
    assert warning in capsys.readouterr().err


@pytest.mark.parametrize(
    ('entry', 'answer', 'kind'),
    [
        pytest.param(SYNCER, 'rate-limited', Kind.VERSION_UNRESOLVED, id='release-api-refuses'),
        pytest.param(SYNCER, 'down', Kind.DOWNLOAD_FAILED, id='release-api-unreachable'),
        pytest.param(INDEXED, 'failing', Kind.VERSION_UNRESOLVED, id='index-refuses'),
        pytest.param(INDEXED, 'down', Kind.DOWNLOAD_FAILED, id='index-unreachable'),
        pytest.param(INDEXED, 'unlisted', Kind.DECLARATION_INVALID, id='index-lists-no-such-project'),
    ],
)
def test_an_upstream_that_names_no_version_refuses_before_anything_is_handed_to_uv(
    commands: Commands, upstreams: FakeUpstreams, entry: catalog.UvTool | catalog.GitUvTool, answer: str, kind: Kind
) -> None:
    """Unpinned, the git tool would be left with a dead `update`. uv asks the named index
    first and quietly takes PyPI's project of that name where the index has none.

    A rate limit is waited out and a refused connection is a CA, a proxy or a firewall, so
    the two keep apart in `kind`, which `--json` carries."""
    if answer == 'down':
        upstreams.down |= {'api.github.com', 'packages.example.com'}
    upstreams.rate_limit_spent = answer == 'rate-limited'
    if answer == 'failing':
        upstreams.failing.add('packages.example.com')

    result = install(entry)

    assert (result.ok, result.kind) == (False, kind)
    assert (commands.clones, commands.installs) == ([], [])


@pytest.mark.parametrize('entry', [SYNCER, INDEXED], ids=['git', 'index'])
@pytest.mark.parametrize(
    ('broken', 'kind'), [('clone', Kind.DOWNLOAD_FAILED), ('export', Kind.COMMAND_FAILED)], ids=['clone-fails', 'export-fails']
)
def test_a_lock_that_cannot_be_read_refuses_rather_than_installing_unlocked(
    commands: Commands, upstreams: FakeUpstreams, entry: catalog.UvTool | catalog.GitUvTool, broken: str, kind: Kind
) -> None:
    upstreams.publish_release('datapointchris/syncer', 'v6.0.0')
    upstreams.serve(f'{OWN_INDEX}refcheck/', b'<a href="#">refcheck-6.0.0-py3-none-any.whl</a>')
    commands.answer(said='error: it would not', clone=int(broken == 'clone'), export=int(broken == 'export'))

    result = install(entry)

    assert (result.ok, result.kind) == (False, kind)
    assert 'uv.lock at v6.0.0' in result.detail or 'v6.0.0 to read its uv.lock' in result.detail
    assert 'it would not' in result.detail
    assert commands.installs == []


@pytest.mark.parametrize(
    ('repo', 'tag'),
    [
        ('https://github.com/datapointchris/syncer.git', 'v6.0.0'),
        ('https://github.com/datapointchris/syncer', 'v6.0.0'),
        ('https://github.com/datapointchris/syncer/', 'v6.0.0'),
        ('git@github.com:datapointchris/syncer.git', 'v6.0.0'),
        ('https://gitlab.com/datapointchris/syncer.git', None),
        ('https://github.com/datapointchris/syncer/deep/path', None),
        ('not-a-url', None),
    ],
)
def test_every_clone_url_shape_names_one_repo_and_any_other_url_none(upstreams: FakeUpstreams, repo: str, tag: str | None) -> None:
    """A trailing slash kept in the slug asks for `/repos/owner/name//releases/latest`."""
    upstreams.publish_release('datapointchris/syncer', 'v6.0.0')

    assert uvtool.latest_release(repo) == tag
    assert bool(upstreams.asked) is (tag is not None)


# ─────────────────────────────────────────────────────────────────────────────
# Against real git and real uv
#
# Offline, against a find-links directory this file writes, so nothing reaches
# an index and nothing lands in the machine's own tool directory.
# `would_change_this_machine` in tests/conftest.py lets this one `uv tool
# install` through, and only while the three `UV_TOOL_SCRATCH` directories are
# under tmp and `UV_OFFLINE` is 1.
# ─────────────────────────────────────────────────────────────────────────────


def git(repo: Path, *args: str) -> None:
    identity = {'GIT_AUTHOR_NAME': 'T', 'GIT_AUTHOR_EMAIL': 't@t', 'GIT_COMMITTER_NAME': 'T', 'GIT_COMMITTER_EMAIL': 't@t'}
    subprocess.run(['git', '-C', str(repo), *args], check=True, capture_output=True, env={**os.environ, **identity})


def wheel(index: Path, name: str, version: str) -> None:
    """A pure-Python wheel written by hand, so the index needs no build backend."""
    info = f'{name}-{version}.dist-info'
    files = {
        f'{name}/__init__.py': '',
        f'{info}/METADATA': f'Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n',
        f'{info}/WHEEL': 'Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n',
    }
    record = [f'{path},sha256={digest(body)},{len(body.encode())}' for path, body in files.items()]
    files[f'{info}/RECORD'] = '\n'.join([*record, f'{info}/RECORD,,', ''])
    with zipfile.ZipFile(index / f'{name}-{version}-py3-none-any.whl', 'w') as packed:
        for path, body in files.items():
            packed.writestr(path, body)


def digest(body: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(body.encode()).digest()).rstrip(b'=').decode()


def project(
    repo: Path,
    name: str,
    version: str,
    dependencies: tuple[str, ...] = (),
    script: bool = False,
    optional: dict[str, list[str]] | None = None,
) -> None:
    """A uv_build project in its own git repo, which uv builds with no backend to fetch."""
    (repo / 'src' / name).mkdir(parents=True)
    (repo / 'src' / name / '__init__.py').write_text('def main():\n    pass\n')
    scripts = f'\n[project.scripts]\n{name} = "{name}:main"\n' if script else ''
    extras = ''.join(f'{extra} = {wanted!r}\n' for extra, wanted in (optional or {}).items())
    table = f'[project.optional-dependencies]\n{extras}\n' if extras else ''
    (repo / 'pyproject.toml').write_text(
        f'[project]\nname = "{name}"\nversion = "{version}"\nrequires-python = ">=3.11"\n'
        f'dependencies = {list(dependencies)!r}\n{scripts}\n{table}'
        '[build-system]\nrequires = ["uv_build"]\nbuild-backend = "uv_build"\n'
    )
    git(repo, 'init', '--quiet', '--initial-branch=main')
    git(repo, 'add', '-A')
    git(repo, 'commit', '--quiet', '-m', version)


@pytest.fixture
def offline_index(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """uv pointed at a directory of wheels and nothing else, writing only under tmp."""
    index = tmp_path / 'index'
    index.mkdir()
    for name, value in {
        'UV_TOOL_DIR': tmp_path / 'tools',
        'UV_TOOL_BIN_DIR': tmp_path / 'bin',
        'UV_CACHE_DIR': tmp_path / 'cache',
        'UV_FIND_LINKS': index,
        'UV_NO_INDEX': '1',
        'UV_OFFLINE': '1',
        'UV_PYTHON_DOWNLOADS': 'never',
    }.items():
        monkeypatch.setenv(name, str(value))
    return index


def distributions(tools: Path, tool: str) -> dict[str, str]:
    probe = 'import importlib.metadata as m; print("\\n".join(f"{d.name}={d.version}" for d in m.distributions()))'
    listed = subprocess.run([str(tools / tool / 'bin' / 'python'), '-c', probe], check=True, capture_output=True, text=True)
    return dict(line.split('=', 1) for line in listed.stdout.split())


def test_an_installed_git_tool_runs_on_its_locks_versions_not_the_newest(tmp_path: Path, offline_index: Path) -> None:
    """The lock holds 1.0.0 of a registry package, of a git one and of the extra that git
    one brings, and 2.0.0 of each exists by the time the tool is installed.

    A registry pin reaches uv as a constraint and a git pin as an override. Exported whole
    as constraints, the lock fails on the git pin with `Requirements contain conflicting
    URLs`. Without the extra on the override line, gitdep installs and extrademo never does.

    The second install is the control. The tag handed to uv with no lock takes 2.0.0 of all
    three, so 1.0.0 above is the lock's doing rather than the only version on offer.
    """
    wheel(offline_index, 'pindemo', '1.0.0')
    wheel(offline_index, 'extrademo', '1.0.0')
    gitdep = tmp_path / 'gitdep'
    project(gitdep, 'gitdep', '1.0.0', optional={'x': ['extrademo']})

    tool = tmp_path / 'locktool'
    project(tool, 'locktool', '1.0.0', dependencies=('pindemo>=1', f'gitdep[x] @ git+file://{gitdep}'), script=True)
    subprocess.run(['uv', 'lock', '--quiet'], cwd=tool, check=True, capture_output=True)
    git(tool, 'add', 'uv.lock')
    git(tool, 'commit', '--quiet', '-m', 'lock')
    git(tool, 'tag', 'v1.0.0')

    wheel(offline_index, 'pindemo', '2.0.0')
    wheel(offline_index, 'extrademo', '2.0.0')
    (gitdep / 'pyproject.toml').write_text((gitdep / 'pyproject.toml').read_text().replace('1.0.0', '2.0.0'))
    git(gitdep, 'commit', '--quiet', '-am', '2.0.0')

    entry = catalog.GitUvTool.from_mapping({'name': 'locktool', 'repo': f'file://{tool}'})
    result = uvtool.install_git(entry, offline=False)

    assert result.ok, result.detail
    assert distributions(tmp_path / 'tools', 'locktool') == dict.fromkeys(('locktool', 'pindemo', 'gitdep', 'extrademo'), '1.0.0')

    subprocess.run(
        ['uv', 'tool', 'install', '--quiet', '--reinstall', uvtool.requirement(entry, 'v1.0.0')], check=True, capture_output=True
    )
    unlocked = dict.fromkeys(('pindemo', 'gitdep', 'extrademo'), '2.0.0')
    assert distributions(tmp_path / 'tools', 'locktool') == {'locktool': '1.0.0', **unlocked}
