"""`worktree forest` against real git, sealed off from the machine running it.

Each member repo is a bare origin and a clone in a temp dir, as `test_worktree_land.py`
builds them. Go modules resolve with no proxy: git's `insteadOf` maps the module host
onto the directory holding the origins, so `go get <module>@<sha>` fetches a branch
someone just pushed there. Every footprint a test writes is checked against
`worktree-forest-footprint.schema.json` first, so the schema and the tool's own check
answer the same files.

Run with: pytest tests/apps/test_worktree_forest.py
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import jsonschema
import pytest

REPO = Path(__file__).resolve().parents[2]
WORKTREE = REPO / 'apps' / 'common' / 'worktree'
SCHEMA = json.loads((REPO / 'apps' / 'common' / 'worktree-forest-footprint.schema.json').read_text())

for variable in subprocess.run(['git', 'rev-parse', '--local-env-vars'], capture_output=True, text=True, check=True).stdout.split():
    os.environ.pop(variable, None)

# Read while HOME is still the machine's, because each test replaces it and uv keeps
# its cache and its Pythons under it.
UV_CACHE = os.environ.get('UV_CACHE_DIR') or str(Path(os.environ.get('XDG_CACHE_HOME') or Path.home() / '.cache') / 'uv')
UV_PYTHONS = os.environ.get('UV_PYTHON_INSTALL_DIR') or str(
    Path(os.environ.get('XDG_DATA_HOME') or Path.home() / '.local' / 'share') / 'uv' / 'python'
)
UTF8_LOCALE = 'en_US.UTF-8' if sys.platform == 'darwin' else 'C.UTF-8'

# A box that reaches the network only through a proxy needs it for `uv run --script` on a cold cache.
PASSED_THROUGH = ('TMPDIR', 'HTTPS_PROXY', 'HTTP_PROXY', 'NO_PROXY', 'https_proxy', 'http_proxy', 'no_proxy')

HOST = 'github.com/forestfixture'
SLUG = 'issue-1'


def write_executable(path: Path, text: str) -> None:
    path.write_text(text)
    path.chmod(0o755)


@dataclass
class Rig:
    root: Path
    env: dict[str, str]

    @property
    def forests(self) -> Path:
        return Path(self.env['WORKTREE_ROOT']) / 'forests'

    def git(self, cwd: Path, *args: str, **env: str) -> str:
        done = subprocess.run(['git', *args], cwd=cwd, env=self.env | env, capture_output=True, text=True)
        assert done.returncode == 0, f'git {shlex.join(args)} in {cwd}: {done.stderr}'
        return done.stdout.strip()

    def tool(self, cwd: Path, *args: str, stdin: str = '') -> subprocess.CompletedProcess[str]:
        done = subprocess.run([str(WORKTREE), *args], cwd=cwd, env=self.env, capture_output=True, text=True, input=stdin)
        assert 'Traceback' not in done.stderr, done.stderr
        return done

    def ok(self, cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
        done = self.tool(cwd, *args)
        assert done.returncode == 0, f'worktree {shlex.join(args)}: {done.stdout}\n{done.stderr}'
        return done

    def sessions(self, *cwds: Path) -> None:
        """What claude-sessions reports: one idle session standing in each directory."""
        rows = [
            {'name': f'session-{at}', 'status': 'idle', 'waiting': None, 'cwd': str(cwd), 'tmux': None, 'pid': 1}
            for at, cwd in enumerate(cwds)
        ]
        write_executable(self.root / 'bin' / 'claude-sessions', f"#!/bin/sh\ncat <<'JSON'\n{json.dumps(rows)}\nJSON\n")

    def repo(self, name: str, files: dict[str, str]) -> Path:
        """A bare origin where the module host's URLs lead, and a clone of it on main."""
        origin = self.root / 'origins' / name
        checkout = self.root / 'checkouts' / name
        self.git(self.root, 'init', '-q', '--bare', '-b', 'main', str(origin))
        self.git(self.root, 'clone', '-q', str(origin), str(checkout))
        self.commit(checkout, files, 'chore: init')
        self.git(checkout, 'push', '-q', 'origin', 'main')
        self.git(checkout, 'remote', 'set-head', 'origin', '-a')
        return checkout

    def commit(self, cwd: Path, files: dict[str, str], subject: str) -> str:
        for name, text in files.items():
            (cwd / name).parent.mkdir(parents=True, exist_ok=True)
            (cwd / name).write_text(text)
        self.git(cwd, 'add', '--', *files)
        self.git(cwd, 'commit', '-q', '-m', subject)
        return self.git(cwd, 'rev-parse', 'HEAD')

    def go_repos(self) -> tuple[Path, Path]:
        """A library with a root module and a `client/` one, and an app requiring the client at a real commit."""
        lib = self.repo(
            'lib',
            {
                'go.mod': f'module {HOST}/lib\n\ngo 1.22\n',
                'lib.go': 'package lib\n',
                'client/go.mod': f'module {HOST}/lib/client\n\ngo 1.23\n',
                'client/client.go': 'package client\n\nfunc Hello() string { return "hi" }\n',
            },
        )
        stamp = self.git(lib, 'show', '-s', '--format=%cd', '--date=format-local:%Y%m%d%H%M%S', 'HEAD', TZ='UTC')
        version = f'v0.0.0-{stamp}-{self.git(lib, "rev-parse", "HEAD")[:12]}'
        app = self.repo(
            'app',
            {
                'go.mod': f'module {HOST}/app\n\ngo 1.22\n\nrequire {HOST}/lib/client {version}\n',
                'main.go': f'package main\n\nimport "{HOST}/lib/client"\n\nfunc main() {{ println(client.Hello()) }}\n',
                'CLAUDE.md': '# app\n',
            },
        )
        return app, lib

    def footprint(self, *members: Path, label: str = '1') -> Path:
        """A footprint naming each checkout as a member of its own name, checked against the schema first."""
        written = {
            'schema': 1,
            'label': label,
            'members': [{'name': checkout.name, 'checkout': str(checkout), 'paths': []} for checkout in members],
        }
        jsonschema.validate(written, SCHEMA)
        path = self.root / f'footprint-{"-".join(checkout.name for checkout in members)}.json'
        path.write_text(json.dumps(written))
        return path

    def new(self, *members: Path) -> Path:
        made = self.ok(self.root, 'forest', 'new', SLUG, '--footprint', str(self.footprint(*members)))
        return Path(made.stdout.strip())

    def branches(self, checkout: Path) -> str:
        return self.git(checkout, 'branch', '--list', SLUG)


@pytest.fixture
def rig(tmp_path: Path) -> Rig:
    home = tmp_path / 'home'
    bin_dir = tmp_path / 'bin'
    for directory in (home, bin_dir):
        directory.mkdir()
    # No repo here declares `task setup`, and a stub says so without asking the machine's `task`.
    write_executable(bin_dir / 'task', '#!/bin/sh\nexit 1\n')
    config = tmp_path / 'gitconfig'
    config.write_text(
        f'[url "file://{tmp_path / "origins"}/"]\n\tinsteadOf = https://{HOST}/\n'
        '[init]\n\tdefaultBranch = main\n[advice]\n\tdetachedHead = false\n'
    )
    identity = {
        f'GIT_{who}_{what}': value for who in ('AUTHOR', 'COMMITTER') for what, value in (('NAME', 'test'), ('EMAIL', 'test@example.com'))
    }
    env = identity | {
        'PATH': f'{bin_dir}{os.pathsep}{os.environ["PATH"]}',
        'HOME': str(home),
        'XDG_CONFIG_HOME': str(home / '.config'),
        'XDG_STATE_HOME': str(home / '.local' / 'state'),
        'GIT_CONFIG_GLOBAL': str(config),
        'GIT_CONFIG_NOSYSTEM': '1',
        'GIT_EDITOR': 'true',
        'LC_ALL': UTF8_LOCALE,
        'UV_CACHE_DIR': UV_CACHE,
        'UV_PYTHON_INSTALL_DIR': UV_PYTHONS,
        'WORKTREE_ROOT': str(tmp_path / 'worktrees'),
        'GOPROXY': 'direct',
        'GOSUMDB': 'off',
        'GOPRIVATE': HOST,
        'GOFLAGS': '-modcacherw',
        'GOMODCACHE': str(tmp_path / 'gomodcache'),
        'GOTOOLCHAIN': 'local',
    }
    env |= {variable: os.environ[variable] for variable in PASSED_THROUGH if variable in os.environ}
    rig = Rig(root=tmp_path, env=env)
    rig.sessions()
    return rig


def listed(rig: Rig) -> list[dict[str, Any]]:
    return json.loads(rig.ok(rig.root, 'list', '--json').stdout)


class TestForestNew:
    def test_it_cuts_each_member_writes_the_root_files_and_list_reads_each_member(self, rig):
        app, lib = rig.go_repos()
        notes = rig.repo('notes', {'.claude/CLAUDE.md': '# notes\n', 'README.md': 'notes\n'})

        root = rig.new(app, lib, notes)

        assert root == rig.forests / SLUG
        for member in (app, lib, notes):
            assert rig.git(root / member.name, 'symbolic-ref', '--short', 'HEAD') == SLUG
        imports = [line for line in (root / 'CLAUDE.md').read_text().splitlines() if line.startswith('@')]
        assert imports == ['@app/CLAUDE.md', '@notes/.claude/CLAUDE.md']
        work = (root / 'go.work').read_text()
        assert 'go 1.23\n' in work
        assert [line.strip() for line in work.split('use (', 1)[1].split(')', 1)[0].splitlines() if line.strip()] == [
            './app',
            './lib',
            './lib/client',
        ]
        written = json.loads((root / '.footprint.json').read_text())
        jsonschema.validate(written, SCHEMA)
        assert [member['name'] for member in written['members']] == ['app', 'lib', 'notes']

        rows = {row['path']: row for row in listed(rig)}
        for member in (app, lib, notes):
            assert rows[str(root / member.name)]['repo'] == member.name
            assert rows[str(root / member.name)]['forest'] == str(root)
            assert rows[str(member)]['forest'] == ''

        shown = rig.ok(root, 'forest', 'show').stdout
        assert [line.split()[0] for line in shown.splitlines()[2:5]] == ['app', 'lib', 'notes']
        assert shown.count('never pushed') == 3

        rig.ok(root / 'lib', 'forest', 'drop')
        assert not rig.forests.exists()
        assert [rig.branches(member) for member in (app, lib, notes)] == ['', '', '']

    def test_on_a_standing_root_it_adds_the_missing_member_keeps_the_rest_and_rewrites_the_root_files(self, rig):
        app, lib = rig.go_repos()
        root = rig.new(app)
        made = rig.commit(root / 'app', {'app.txt': 'work\n'}, 'feat: work in the forest')
        assert 'lib' not in (root / 'go.work').read_text()

        # The second footprint names only lib, and app stays a member, because a footprint only grows.
        assert rig.new(lib) == root

        assert rig.git(root / 'app', 'rev-parse', 'HEAD') == made
        assert rig.git(root / 'lib', 'symbolic-ref', '--short', 'HEAD') == SLUG
        assert [member['name'] for member in json.loads((root / '.footprint.json').read_text())['members']] == ['lib', 'app']
        assert '\t./lib/client\n' in (root / 'go.work').read_text()
        assert '\t./app\n' in (root / 'go.work').read_text()
        assert '@app/CLAUDE.md' in (root / 'CLAUDE.md').read_text()


@pytest.mark.parametrize(
    'footprint',
    [
        {'schema': 1, 'members': [{'name': 'app', 'checkout': '/x'}], 'repo': 'app'},
        {'schema': 2, 'members': [{'name': 'app', 'checkout': '/x'}]},
        {'schema': 1, 'members': [{'name': 'app', 'checkout': 'relative/app'}]},
        {'schema': 1, 'members': [{'name': 'a/b', 'checkout': '/x'}]},
        {'schema': 1, 'members': []},
    ],
    ids=['unknown key', 'another schema', 'relative checkout', 'separator in a name', 'no member'],
)
def test_the_tool_refuses_each_footprint_the_schema_refuses(rig, footprint):
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(footprint, SCHEMA)

    refused = rig.tool(rig.root, 'forest', 'new', SLUG, '--footprint', '-', stdin=json.dumps(footprint))

    assert refused.returncode == 2, refused.stderr
    assert 'is not a footprint this worktree reads' in refused.stderr
    assert not (rig.forests / SLUG).exists()


def test_order_puts_each_library_before_every_member_requiring_it(rig):
    app, lib = rig.go_repos()
    pyapp = rig.repo('pyapp', {'pyproject.toml': '[project]\nname = "pyapp"\nversion = "1"\ndependencies = ["Py_Lib>=1"]\n'})
    pylib = rig.repo('pylib', {'pyproject.toml': '[project]\nname = "py.lib"\nversion = "1"\n'})
    root = rig.new(app, pyapp, lib, pylib)

    ordered = rig.ok(root, 'forest', 'order')

    assert ordered.stdout.split() == ['lib', 'app', 'pylib', 'pyapp']
    assert f'app requires lib: app/go.mod names {HOST}/lib/client' in ordered.stderr
    assert 'pyapp requires pylib: pyapp/pyproject.toml names py-lib' in ordered.stderr


@pytest.mark.skipif(shutil.which('go') is None, reason='forest push pins a Go member with go get')
def test_push_pins_each_go_member_to_its_siblings_head_and_pushes_every_branch(rig):
    app, lib = rig.go_repos()
    root = rig.new(app, lib)
    head = rig.commit(root / 'lib', {'client/client.go': 'package client\n\nfunc Hello() string { return "hello" }\n'}, 'feat: say hello')

    pushed = rig.ok(root, 'forest', 'push')

    assert rig.git(rig.root / 'origins' / 'lib', 'rev-parse', SLUG) == head
    assert rig.git(root / 'app', 'log', '-1', '--format=%s') == f'build(deps): pin {HOST}/lib/client to {head[:12]}'
    assert f'{HOST}/lib/client v0.0.0-' in (root / 'app' / 'go.mod').read_text()
    assert head[:12] in (root / 'app' / 'go.mod').read_text()
    assert rig.git(rig.root / 'origins' / 'app', 'rev-parse', SLUG) == rig.git(root / 'app', 'rev-parse', 'HEAD')
    assert pushed.stderr.index('lib: pushed') < pushed.stderr.index('app: pinned')
    assert rig.ok(root, 'forest', 'show').stdout.count(' pushed') == 2


def test_land_waits_for_each_library_and_removes_the_forest_once_the_last_member_lands(rig):
    app, lib = rig.go_repos()
    root = rig.new(app, lib)
    in_lib = rig.commit(root / 'lib', {'lib.go': 'package lib\n\nconst Name = "lib"\n'}, 'feat: name the library')
    in_app = rig.commit(root / 'app', {'app.txt': 'app\n'}, 'feat: app work')
    app_main = rig.git(rig.root / 'origins' / 'app', 'rev-parse', 'main')

    refused = rig.tool(root, 'forest', 'land', 'app')
    assert refused.returncode == 1
    assert 'app requires lib' in refused.stderr
    assert rig.git(rig.root / 'origins' / 'app', 'rev-parse', 'main') == app_main

    rig.ok(root, 'forest', 'land', 'lib')
    assert rig.git(rig.root / 'origins' / 'lib', 'rev-parse', 'main') == in_lib
    assert (root / 'lib').is_dir()
    assert (root / 'app').is_dir()

    # Another landing moves app's main first, so app lands as a merge.
    rig.commit(app, {'elsewhere.txt': 'elsewhere\n'}, 'feat: land elsewhere')
    rig.git(app, 'push', '-q', 'origin', 'main')
    rig.ok(root, 'forest', 'land')

    assert not rig.forests.exists()
    origin = rig.root / 'origins' / 'app'
    assert rig.git(origin, 'merge-base', '--is-ancestor', in_app, 'main') == ''
    assert rig.git(origin, 'log', '-1', '--format=%s', 'main') == f'chore: merge {SLUG} into main'
    assert [rig.branches(member) for member in (app, lib)] == ['', '']


def test_sweep_keeps_every_member_while_a_session_stands_at_the_forest_root(rig):
    app, lib = rig.go_repos()
    root = rig.new(app, lib)
    for member in (app, lib):
        rig.git(root / member.name, 'push', '-q', '-u', 'origin', SLUG)
        rig.git(rig.root / 'origins' / member.name, 'update-ref', '-d', f'refs/heads/{SLUG}')
    rig.sessions(root)

    kept = rig.ok(rig.root, 'sweep', '--yes')

    assert kept.stderr.count('kept, a session is standing in it') == 2
    assert (root / 'app').is_dir()
    assert (root / 'lib').is_dir()

    rig.sessions()
    rig.ok(rig.root, 'sweep', '--yes')

    assert not rig.forests.exists()
    assert [rig.branches(member) for member in (app, lib)] == ['', '']
