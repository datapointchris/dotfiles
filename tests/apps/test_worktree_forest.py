"""`worktree forest` against real git, sealed off from the machine running it.

Each member repo is a bare origin and a clone in a temp dir, as `test_worktree_land.py`
builds them. Go modules resolve with no proxy: git's `insteadOf` maps the module host
onto the directory holding the origins, so `go get <module>@<sha>` fetches a branch
someone just pushed there. Every footprint a test writes is checked against
`worktree-forest-footprint.schema.json` first, so the schema and the tool's own check
answer the same files. Every --json record a test reads is validated against its verb's
`schemas/worktree-forest-<verb>.schema.json`, so a shape and its schema cannot drift.

Run with: pytest tests/apps/test_worktree_forest.py
"""

from __future__ import annotations

import json
import os
import runpy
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
SCHEMA_FILE = REPO / 'apps' / 'common' / 'worktree-forest-footprint.schema.json'
SCHEMA = json.loads(SCHEMA_FILE.read_text())
RECORD_SCHEMAS = {
    verb: json.loads((REPO / 'schemas' / f'worktree-forest-{verb}.schema.json').read_text()) for verb in ('order', 'pins', 'push', 'land')
}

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

    def record(self, cwd: Path, verb: str, *args: str, exit_code: int = 0) -> dict[str, Any]:
        """`worktree forest <verb> --json`'s record, validated against the verb's schema, from a run that exited `exit_code`."""
        done = self.tool(cwd, 'forest', verb, *args, '--json')
        assert done.returncode == exit_code, f'worktree forest {verb} {shlex.join(args)}: {done.stdout}\n{done.stderr}'
        printed = json.loads(done.stdout)
        jsonschema.validate(printed, RECORD_SCHEMAS[verb])
        return printed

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
            assert rows[str((root / member.name).resolve())]['repo'] == member.name
            assert rows[str((root / member.name).resolve())]['forest'] == str(root.resolve())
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
        # No member owns the module app requires, so app builds from its own go.mod and the root holds no workspace.
        assert not (root / 'go.work').exists()

        # The second footprint names only lib, and app stays a member, because a footprint only grows.
        assert rig.new(lib) == root

        assert rig.git(root / 'app', 'rev-parse', 'HEAD') == made
        assert rig.git(root / 'lib', 'symbolic-ref', '--short', 'HEAD') == SLUG
        assert [member['name'] for member in json.loads((root / '.footprint.json').read_text())['members']] == ['lib', 'app']
        assert '\t./lib/client\n' in (root / 'go.work').read_text()
        assert '\t./app\n' in (root / 'go.work').read_text()
        assert '@app/CLAUDE.md' in (root / 'CLAUDE.md').read_text()

    def test_a_held_worker_forest_placed_with_at_in_its_home_is_listed_and_dropped_like_one_under_forests(self, rig):
        app, lib = rig.go_repos()
        home = rig.root / 'worker-home'
        home.mkdir()
        (home / 'notes.txt').write_text('the worker keeps this\n')

        made = rig.ok(rig.root, 'forest', 'new', SLUG, '--footprint', str(rig.footprint(app, lib)), '--at', str(home))

        assert Path(made.stdout.strip()) == home.resolve()
        assert (rig.forests / SLUG).resolve() == home.resolve()
        rows = {row['path']: row for row in listed(rig)}
        assert [rows[str(home.resolve() / name)]['forest'] for name in ('app', 'lib')] == [str(home.resolve())] * 2

        rig.ok(home, 'forest', 'drop')

        assert [path.name for path in home.iterdir()] == ['notes.txt']
        assert not rig.forests.exists()


def test_the_committed_schema_is_the_document_worktree_checks_footprints_against():
    written = runpy.run_path(str(WORKTREE), run_name='worktree')['footprint_schema_text']()
    assert SCHEMA_FILE.read_text() == written, 'worktree-forest-footprint.schema.json is stale: run `task schemas:write`'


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


def test_order_puts_each_library_first_and_pins_says_whether_each_go_requirement_trails_its_library(rig):
    app, lib = rig.go_repos()
    pyapp = rig.repo('pyapp', {'pyproject.toml': '[project]\nname = "pyapp"\nversion = "1"\ndependencies = ["Py_Lib>=1"]\n'})
    pylib = rig.repo('pylib', {'pyproject.toml': '[project]\nname = "py.lib"\nversion = "1"\n'})
    root = rig.new(app, pyapp, lib, pylib)
    version = (root / 'app' / 'go.mod').read_text().split()[-1]

    assert rig.ok(root, 'forest', 'order').stdout.split() == ['lib', 'app', 'pylib', 'pyapp']
    ordered = rig.record(root, 'order')

    assert ordered['members'] == ['lib', 'app', 'pylib', 'pyapp']
    assert ordered['requirements'] == [
        {
            'member': 'app',
            'manifest': 'go.mod',
            'sibling': 'lib',
            'module': f'{HOST}/lib/client',
            'language': 'go',
            'version': version,
            'declared_in': 'client/go.mod',
            'nested': [],
        },
        {
            'member': 'pyapp',
            'manifest': 'pyproject.toml',
            'sibling': 'pylib',
            'module': 'py-lib',
            'language': 'python',
            'version': '',
            'declared_in': 'pyproject.toml',
            'nested': [],
        },
    ]

    # The app requires the commit lib's branch was cut from, so nothing differs until lib's client moves.
    cut = rig.git(root / 'lib', 'rev-parse', 'HEAD')
    [pin] = rig.record(root, 'pins')['pins']
    assert (pin['member'], pin['sibling'], pin['required_commit'], pin['compared_with'], pin['differs']) == ('app', 'lib', cut, cut, False)

    moved = rig.commit(root / 'lib', {'client/client.go': 'package client\n\nfunc Hello() string { return "hello" }\n'}, 'feat: say hello')
    [pin] = rig.record(root, 'pins')['pins']
    assert (pin['compared_with'], pin['differs']) == (moved, True)

    [pin] = rig.record(root, 'pins', '--against', f'lib={cut[:12]}')['pins']
    assert (pin['compared_with'], pin['differs']) == (cut, False)


def test_a_member_holding_a_copy_of_a_sibling_module_draws_no_edge_and_gets_a_go_work_go_accepts(rig):
    client, zero = f'{HOST}/lib/client', 'v0.0.0-00010101000000-000000000000'
    main = f'package main\n\nimport "{client}"\n\nfunc main() {{ println(client.Hello()) }}\n'
    lib = rig.repo(
        'lib',
        {
            'client/go.mod': f'module {client}\n\ngo 1.22\n',
            'client/client.go': 'package client\n\nfunc Hello() string { return "lib" }\n',
            'cli/go.mod': f'module {HOST}/lib/cli\n\ngo 1.22\n\nrequire {client} {zero}\n\nreplace {client} => ../client\n',
            'cli/main.go': main,
        },
    )
    # The app commits a copy of lib's client and builds against it through a local replace.
    app = rig.repo(
        'app',
        {
            'cli/lib-client/go.mod': f'module {client}\n\ngo 1.22\n',
            'cli/lib-client/client.go': 'package client\n\nfunc Hello() string { return "copy" }\n',
            'cli/go.mod': f'module {HOST}/app/cli\n\ngo 1.22\n\nrequire {client} {zero}\n\nreplace {client} => ./lib-client\n',
            'cli/main.go': main,
        },
    )

    root = rig.new(lib, app)

    work = (root / 'go.work').read_text()
    assert [line.strip() for line in work.split('use (', 1)[1].split(')', 1)[0].splitlines() if line.strip()] == [
        './lib/cli',
        './lib/client',
        './app/cli',
    ]
    assert f'replace {client} {zero} => ./lib/client\n' in work
    assert rig.record(root, 'order')['requirements'] == []
    if shutil.which('go'):
        ran = subprocess.run(['go', 'run', '.'], cwd=root / 'app' / 'cli', env=rig.env, capture_output=True, text=True)
        assert (ran.returncode, ran.stderr.strip()) == (0, 'lib'), ran.stderr


@pytest.mark.skipif(shutil.which('go') is None, reason='forest push and land pin a Go member with go get')
def test_push_pins_the_app_to_the_library_head_and_land_repins_it_to_the_library_main_once_the_library_moved_again(rig):
    app, lib = rig.go_repos()
    root = rig.new(app, lib)
    head = rig.commit(root / 'lib', {'client/client.go': 'package client\n\nfunc Hello() string { return "hello" }\n'}, 'feat: say hello')
    # The pin's commit hook sees the app's module alone, as CI's vet does, and none of the forest's go.work.
    (rig.root / 'app-hooks').mkdir()
    write_executable(rig.root / 'app-hooks' / 'pre-commit', '#!/bin/sh\ntest "$(go list -m)" = "' + HOST + '/app"\n')
    rig.git(root / 'app', 'config', 'core.hooksPath', str(rig.root / 'app-hooks'))

    pushed = rig.record(root, 'push')

    client = f'{HOST}/lib/client'
    assert [(member['member'], member['pinned']) for member in pushed['members']] == [
        ('lib', []),
        ('app', [{'module': client, 'commit': head}]),
    ]
    assert pushed['refused'] is None
    assert rig.git(rig.root / 'origins' / 'lib', 'rev-parse', SLUG) == head
    assert rig.git(root / 'app', 'log', '-1', '--format=%s') == f'build(deps): pin {client} to {head[:12]}'
    assert head[:12] in (root / 'app' / 'go.mod').read_text()
    assert rig.git(rig.root / 'origins' / 'app', 'rev-parse', SLUG) == pushed['members'][1]['head']

    # The library takes another commit after the push, which leaves the app pinned behind it.
    rig.commit(root / 'lib', {'client/client.go': 'package client\n\nfunc Hello() string { return "bye" }\n'}, 'feat: say bye')
    landed = rig.record(root, 'land')

    lib_main = rig.git(rig.root / 'origins' / 'lib', 'rev-parse', 'main')
    assert [(member['member'], member['outcome'], member['commit']) for member in landed['members']][0] == ('lib', 'landed', lib_main)
    assert landed['members'][1]['pinned'] == [{'module': client, 'commit': lib_main}]
    assert landed['removed'] is True
    assert lib_main[:12] in rig.git(rig.root / 'origins' / 'app', 'show', 'main:go.mod')


def test_land_waits_for_each_library_keeps_a_requirement_the_forest_never_moved_and_removes_the_forest_once_the_last_member_lands(rig):
    app, lib = rig.go_repos()
    # The library's main moves the client module past the app's requirement before the forest is cut.
    rig.commit(lib, {'client/client.go': 'package client\n\nfunc Hello() string { return "hello" }\n'}, 'feat: say hello')
    rig.git(lib, 'push', '-q', 'origin', 'main')
    root = rig.new(app, lib)
    # The forest's work changes the library's root module, and the app requires only its client module.
    in_lib = rig.commit(root / 'lib', {'lib.go': 'package lib\n\nconst Name = "lib"\n'}, 'feat: name the library')
    in_app = rig.commit(root / 'app', {'app.txt': 'app\n'}, 'feat: app work')
    app_main = rig.git(rig.root / 'origins' / 'app', 'rev-parse', 'main')
    app_requires = (root / 'app' / 'go.mod').read_text()

    refused = rig.record(root, 'land', 'app', exit_code=1)
    assert (refused['members'], refused['refused']['member']) == ([], 'app')
    assert rig.git(rig.root / 'origins' / 'app', 'rev-parse', 'main') == app_main
    assert rig.tool(root / 'app', 'land').returncode == 1
    assert rig.git(rig.root / 'origins' / 'app', 'rev-parse', 'main') == app_main

    first = rig.record(root, 'land', 'lib')
    assert [(member['member'], member['outcome'], member['commit']) for member in first['members']] == [('lib', 'landed', in_lib)]
    assert (first['waiting'], first['removed']) == (['app'], False)
    assert rig.git(rig.root / 'origins' / 'lib', 'rev-parse', 'main') == in_lib
    assert (root / 'lib').is_dir()
    assert (root / 'app').is_dir()

    # Another landing moves app's main first, so app lands as a merge.
    rig.commit(app, {'elsewhere.txt': 'elsewhere\n'}, 'feat: land elsewhere')
    rig.git(app, 'push', '-q', 'origin', 'main')
    last = rig.record(root, 'land')

    assert [(member['member'], member['outcome'], member['merge']) for member in last['members']] == [
        ('lib', 'already_landed', None),
        ('app', 'landed', True),
    ]
    assert last['removed'] is True
    assert not rig.forests.exists()
    origin = rig.root / 'origins' / 'app'
    assert rig.git(origin, 'merge-base', '--is-ancestor', in_app, 'main') == ''
    assert rig.git(origin, 'log', '-1', '--format=%s', 'main') == f'chore: merge {SLUG} into main'
    assert rig.git(origin, 'show', 'main:go.mod') + '\n' == app_requires
    assert [rig.branches(member) for member in (app, lib)] == ['', '']


def test_land_of_a_named_member_keeps_the_forest_while_another_member_holds_no_work_yet(rig):
    api, web = rig.repo('api', {'README.md': 'api\n'}), rig.repo('web', {'README.md': 'web\n'})
    root = rig.new(api, web)
    rig.commit(root / 'api', {'api.txt': 'api work\n'}, 'feat: api work')

    kept = rig.record(root, 'land', 'api')
    assert (root / 'web').is_dir()
    assert (kept['unstarted'], kept['waiting'], kept['removed']) == (['web'], [], False)

    rig.ok(root, 'forest', 'land')
    assert not rig.forests.exists()


def test_land_of_a_named_member_keeps_every_tree_while_a_landed_member_holds_uncommitted_edits(rig):
    api, web = rig.repo('api', {'README.md': 'api\n'}), rig.repo('web', {'README.md': 'web\n'})
    root = rig.new(api, web)
    rig.commit(root / 'web', {'web.txt': 'web work\n'}, 'feat: web work')
    rig.ok(root, 'forest', 'land', 'web')
    (root / 'web' / 'later.txt').write_text('edits not committed yet\n')
    rig.commit(root / 'api', {'api.txt': 'api work\n'}, 'feat: api work')

    kept = rig.record(root, 'land', 'api')
    assert (kept['waiting'], kept['removed']) == (['web'], False)
    assert (root / 'api').is_dir()
    assert (root / 'web' / 'later.txt').is_file()


def test_sweep_keeps_every_member_while_a_session_stands_at_the_root_or_a_sibling_holds_unlanded_work(rig):
    app, lib = rig.go_repos()
    root = rig.new(app, lib)
    for member in (app, lib):
        rig.git(root / member.name, 'push', '-q', '-u', 'origin', SLUG)
        rig.git(rig.root / 'origins' / member.name, 'update-ref', '-d', f'refs/heads/{SLUG}')
    rig.sessions(root.resolve())

    rig.ok(rig.root, 'sweep', '--yes')

    assert (root / 'app').is_dir()
    assert (root / 'lib').is_dir()

    # The library's work is on main and its branch gone, as a merged pull request leaves it, while the app still holds work.
    rig.sessions()
    rig.commit(root / 'app', {'app.txt': 'app\n'}, 'feat: app work')
    rig.ok(rig.root, 'sweep', '--yes')

    assert (root / 'lib').is_dir()

    rig.git(root / 'app', 'push', '-q', 'origin', f'{SLUG}:main')
    rig.ok(rig.root, 'sweep', '--yes')

    assert not rig.forests.exists()
    assert [rig.branches(member) for member in (app, lib)] == ['', '']
