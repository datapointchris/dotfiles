"""Self-update: where the clone stands, what a pull invalidates, and what an index serves.

Each clone is a real clone of a real repository under `tmp_path`, and `$DOTFILES_DIR`
names it. `update` runs in a child, on a copy of the package stamped with the commit its
engine was built from. The suite's own editable install names no commit, and an engine
that names none is always reinstalled. `dotfiles` and `uv` are spies in every case,
because both repairs write to the machine running the suite.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from fake_upstreams import FakeUpstreams
from matrix.harness import unwrapped
from spies import install_spy
from spies import recorded
from typer.testing import CliRunner

import dotfiles
from dotfiles import checkout
from dotfiles import installed_engine
from dotfiles import paths
from dotfiles.commands import manage
from dotfiles.main import app
from dotfiles.vocabulary import ExitCode

NOW = dt.datetime(2026, 8, 8, 12, 0, tzinfo=dt.UTC)

LOCKED = 'typer==0.20.0\nhelper @ git+https://example.invalid/helper@abc123\n'

RELINK = ['symlinks', 'apply']


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ['git', '-C', str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env={**os.environ, 'GIT_AUTHOR_NAME': 'T', 'GIT_AUTHOR_EMAIL': 't@t', 'GIT_COMMITTER_NAME': 'T', 'GIT_COMMITTER_EMAIL': 't@t'},
    ).stdout.strip()


def head(repo: Path) -> str:
    return git(repo, 'rev-parse', 'HEAD')


def commit(repo: Path, *names: str) -> None:
    for name in names:
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text('version = 1\n')
    git(repo, 'add', *names)
    git(repo, 'commit', '-m', f'add {names[0]}')


@pytest.fixture
def remote(tmp_path: Path) -> Path:
    """The upstream, with one commit on `main` holding the marker of a dotfiles clone and a package to stamp."""
    origin = tmp_path / 'origin'
    origin.mkdir()
    git(origin, 'init', '--quiet', '--initial-branch=main')
    commit(origin, 'src/dotfiles/__init__.py', str(paths.REPO_MARKER))
    return origin


@pytest.fixture
def clone(tmp_path: Path, remote: Path) -> Path:
    """A checkout of it, whose last update repaired the commit it was cloned at."""
    working = tmp_path / 'clone'
    subprocess.run(['git', 'clone', '--quiet', str(remote), str(working)], check=True)
    record(working).parent.mkdir(parents=True)
    record(working).write_text(json.dumps(repaired_at_head(working)))
    return working


def record(repo: Path) -> Path:
    """Where `update` keeps the commit it last repaired `repo` at, under the state home `update` gives it."""
    return repo.parent / 'state' / 'dotfiles' / paths.repaired_file().name


def repaired_at_head(repo: Path) -> dict[str, str]:
    return {'checkout': str(repo.resolve()), 'commit': head(repo)}


@pytest.fixture(autouse=True)
def repairs(fake_bin: Path, tmp_path: Path) -> Path:
    """`dotfiles` and `uv` shadowed by recording spies, and the file they write to.

    Autouse, because a case that forgot it would run the real reinstall. The guard on
    installing commands patches this process alone, and `update` runs in a child.
    """
    calls = tmp_path / 'repairs'
    install_spy(fake_bin, calls, name='dotfiles')
    install_spy(fake_bin, calls, name='uv')
    return calls


@pytest.fixture(scope='module')
def engine(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A copy of this package for each case to stamp, so the children share one set of compiled modules."""
    copied = tmp_path_factory.mktemp('engine')
    shutil.copytree(
        Path(dotfiles.__file__).parent,
        copied / 'dotfiles',
        ignore=shutil.ignore_patterns('__pycache__', '_typing_probe_*', installed_engine.STAMP),
    )
    return copied


def update(engine: Path, repo: Path, *args: str, built_from: str = '') -> subprocess.CompletedProcess[str]:
    """`dotfiles update` on the clone `repo`, by an engine built from the commit `built_from`, or from none."""
    stamp = engine / 'dotfiles' / installed_engine.STAMP
    stamp.write_text(f'{built_from}\n')
    if not built_from:
        stamp.unlink()
    env = {
        **os.environ,
        'DOTFILES_DIR': str(repo),
        'XDG_STATE_HOME': str(repo.parent / 'state'),
        'PYTHONPATH': str(engine),
        'PYTHONDONTWRITEBYTECODE': '',
    }
    return subprocess.run([sys.executable, '-m', 'dotfiles.main', 'update', *args], check=False, capture_output=True, text=True, env=env)


def test_a_clones_position_is_read_from_its_own_git_directory(clone: Path, remote: Path) -> None:
    """The age dates the last fetch, even one that brought nothing. A detached HEAD has no position to give."""

    def stands() -> tuple[str, int, int]:
        position = checkout.read(clone)
        assert position is not None
        return position.upstream, position.ahead, position.behind

    never = checkout.read(clone)
    assert never == checkout.Position('origin/main', 0, 0, None)
    assert never.describe(NOW) == 'level with origin/main (nothing has fetched since the clone) — run: dotfiles update'

    commit(remote, 'second.md')
    commit(remote, 'third.md')
    git(clone, 'fetch', '--quiet')
    assert stands() == ('origin/main', 0, 2)
    commit(clone, 'mine.md')
    assert stands() == ('origin/main', 1, 2)

    os.utime(clone / '.git' / 'FETCH_HEAD', (0, 0))
    stale = checkout.read(clone)
    git(clone, 'fetch', '--quiet')
    fresh = checkout.read(clone)
    assert stale is not None and stale.fetched == dt.datetime.fromtimestamp(0, dt.UTC)
    assert fresh is not None and fresh.fetched is not None and fresh.fetched > stale.fetched

    git(clone, 'checkout', '--quiet', '--detach', 'HEAD')
    assert checkout.read(clone) is None
    assert checkout.stray_branch(clone) is None


@pytest.mark.parametrize(
    ('ahead', 'behind', 'minutes', 'expected'),
    [
        (0, 0, 0, 'level with origin/main (fetched moments ago)'),
        (0, 1, 5, '1 commit behind origin/main (fetched 5 minutes ago) — run: dotfiles update'),
        (0, 3, 90, '3 commits behind origin/main (fetched 1 hour ago) — run: dotfiles update'),
        (2, 0, 60, '2 commits ahead of origin/main, unpushed (fetched 1 hour ago)'),
        (2, 0, 60 * 24 * 3, '2 commits ahead of origin/main, unpushed (fetched 3 days ago) — run: dotfiles update'),
        (1, 1, 60, '1 commit ahead of and 1 commit behind origin/main (fetched 1 hour ago) — run: dotfiles update'),
    ],
)
def test_the_line_names_the_counts_and_its_own_age(ahead: int, behind: int, minutes: int, expected: str) -> None:
    """The two unpushed rows differ only in the age of the reading, and a reading three days old asks for a fetch."""
    fetched = NOW - dt.timedelta(minutes=minutes)
    assert checkout.Position('origin/main', ahead, behind, fetched).describe(NOW) == expected


def test_an_update_applies_only_what_changed_since_the_last_one(clone: Path, remote: Path, repairs: Path, engine: Path) -> None:
    """Measured from the last repair rather than from this pull, because a commit also arrives by a pull made by hand."""

    def updated() -> subprocess.CompletedProcess[str]:
        ran = update(engine, clone, built_from=head(remote))
        assert ran.returncode == ExitCode.CONVERGED, ran.stderr
        assert json.loads(record(clone).read_text()) == {'checkout': str(clone.resolve()), 'commit': head(remote)}
        return ran

    current = updated()
    assert 'dotfiles is up to date' in current.stderr
    assert 'deploying from branch' not in current.stderr
    assert current.stdout == ''

    commit(remote, 'notes.md')
    assert 'add notes.md' in updated().stdout
    assert (clone / 'notes.md').exists()
    assert recorded(repairs) == []

    commit(remote, 'configs/common/.config/x.conf', 'apps/common/tool', 'shell/common/x.sh', 'docs/x.md')
    git(clone, 'pull', '--quiet', '--ff-only')
    pulled_by_hand = updated()
    assert 'add configs/common/.config/x.conf' in pulled_by_hand.stdout
    assert '3 config file(s) changed' in unwrapped(pulled_by_hand.stderr)
    assert recorded(repairs) == [RELINK]

    record(clone).unlink()
    updated()
    assert recorded(repairs) == [RELINK, RELINK]


def test_a_record_that_names_no_commit_of_this_clone_reads_as_no_earlier_update(
    clone: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A record that cannot be written costs the next update a repeat, so it is a warning."""
    monkeypatch.setenv('XDG_STATE_HOME', str(clone.parent / 'state'))
    here, at_head = clone.resolve(), head(clone)
    assert manage.last_repaired(here) == at_head

    for unusable in (
        {'checkout': '/another/checkout', 'commit': at_head},
        {'checkout': str(here), 'commit': '0' * 40},
        {'checkout': str(here), 'commit': 7},
        {'checkout': str(here)},
        ['not', 'a', 'record'],
    ):
        record(clone).write_text(json.dumps(unusable))
        assert manage.last_repaired(here) is None, unusable
    record(clone).write_text('{')
    assert manage.last_repaired(here) is None

    record(clone).unlink()
    record(clone).mkdir()
    manage.record_repair(here, at_head)
    assert 'could not record the repair' in unwrapped(capsys.readouterr().err)


def test_an_engine_not_built_from_head_is_rebuilt_from_a_copy_held_to_its_lock_before_the_relink(
    clone: Path, remote: Path, repairs: Path, engine: Path, fake_bin: Path
) -> None:
    """The relink runs the new engine, which can import a dependency only the rebuilt environment has.

    The build reads a scratch clone, so an uncommitted edit never reaches the engine. The
    spy copies the files each flag names, because `update` deletes them once uv returns.
    """
    held = repairs.with_name('held')
    install_spy(
        fake_bin,
        repairs,
        name='uv',
        does=f"""
        import json, pathlib
        if argv[0] == 'export':
            sys.stdout.write({LOCKED!r})
        else:
            pinned = {{flag: argv[argv.index(flag) + 1] for flag in ('--constraints', '--overrides')}}
            read = {{flag: pathlib.Path(path).read_text() for flag, path in pinned.items()}}
            stamp = pathlib.Path(argv[-1]) / 'src/dotfiles' / {installed_engine.STAMP!r}
            pathlib.Path({str(held)!r}).write_text(json.dumps([read, stamp.read_text()]))
        """,
    )
    built_from = head(clone)
    commit(remote, 'uv.lock')

    ran = update(engine, clone, built_from=built_from)

    assert ran.returncode == ExitCode.CONVERGED, ran.stderr
    export, install, relink = recorded(repairs)
    assert (export[0], install[:3], relink) == ('export', ['tool', 'install', '--reinstall'], RELINK)
    assert '--editable' not in install
    assert Path(install[-1]) != clone
    constraint, override = LOCKED.splitlines(keepends=True)
    assert json.loads(held.read_text()) == [{'--constraints': constraint, '--overrides': override}, f'{head(remote)}\n']
    assert json.loads(record(clone).read_text()) == repaired_at_head(clone)


@pytest.mark.parametrize(
    ('failing', 'said', 'ran'),
    [
        ('relink', 'this update is not recorded', ['symlinks']),
        ('install', 'the engine is not a build of this checkout', ['export', 'tool', 'symlinks']),
        ('export', 'the engine was not rebuilt', ['export', 'symlinks']),
    ],
)
def test_a_repair_that_failed_is_an_issue_left_for_the_next_update_to_retry(
    clone: Path, remote: Path, repairs: Path, engine: Path, fake_bin: Path, failing: str, said: str, ran: list[str]
) -> None:
    """An engine that names no commit, as an editable install does, is rebuilt even with nothing to pull."""
    built_from = head(clone)
    commit(remote, 'configs/common/.config/x.conf', 'uv.lock')
    if failing == 'relink':
        built_from = head(remote)
        install_spy(fake_bin, repairs, name='dotfiles', code=1)
    elif failing == 'export':
        install_spy(fake_bin, repairs, name='uv', code=1)
    else:
        built_from = ''
        install_spy(fake_bin, repairs, name='uv', does='sys.exit(argv[0] == "tool")')
        git(clone, 'pull', '--quiet', '--ff-only')
        record(clone).write_text(json.dumps(repaired_at_head(clone)))
    was = record(clone).read_text()

    failed = update(engine, clone, built_from=built_from)

    assert failed.returncode == ExitCode.ISSUE
    assert said in unwrapped(failed.stderr)
    assert [call[0] for call in recorded(repairs)] == ran
    assert record(clone).read_text() == was


def test_a_diverged_clone_is_refused_and_keeps_its_own_work(clone: Path, remote: Path, repairs: Path, engine: Path) -> None:
    commit(remote, 'theirs.md')
    git(clone, 'checkout', '--quiet', '-b', 'side', '--track', 'origin/main')
    commit(clone, 'mine.md')
    mine = head(clone)

    ran = update(engine, clone)

    assert ran.returncode == ExitCode.ISSUE
    assert 'deploying from branch side' in unwrapped(ran.stderr)
    assert 'pull refused' in ran.stderr
    assert head(clone) == mine
    assert recorded(repairs) == []


def test_check_fetches_and_says_what_an_update_would_bring_without_bringing_it(
    clone: Path, remote: Path, repairs: Path, engine: Path
) -> None:
    built_from = head(clone)
    commit(remote, 'second.md')
    behind = update(engine, clone, '--check', built_from=built_from)
    assert behind.returncode == ExitCode.DRIFT
    assert '1 commit behind origin/main' in behind.stdout
    assert head(clone) == built_from

    git(clone, 'pull', '--quiet', '--ff-only')
    old_engine = update(engine, clone, '--check', built_from=built_from)
    assert old_engine.returncode == ExitCode.DRIFT
    assert built_from[:12] in old_engine.stdout

    git(clone, 'checkout', '--quiet', '-b', 'local-only')
    untracked = update(engine, clone, '--check', built_from=head(clone))
    assert untracked.returncode == ExitCode.CONVERGED
    assert 'deploying from branch local-only' in unwrapped(untracked.stderr)
    assert 'tracks no upstream branch' in untracked.stderr

    git(clone, 'remote', 'set-url', 'origin', str(clone / 'nowhere'))
    unreachable = update(engine, clone, '--check', built_from=head(clone))
    assert unreachable.returncode == ExitCode.ISSUE
    assert 'could not reach the remote' in unreachable.stderr
    assert recorded(repairs) == []


INDEX = 'https://pypi.example.invalid/simple/'


@pytest.fixture
def no_clone(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, repairs: Path) -> Path:
    """The receipt of an engine installed from `INDEX`, on a box whose declaration names that index and that holds no clone.

    `git` answers the clone of the release's tag with a tree that holds no lock. An update
    that installs ends in `os._exit`, which would end the test run as a success, so it raises here.
    """
    monkeypatch.setattr(os, '_exit', sys.exit)
    declaration = tmp_path / 'base' / 'install' / 'packages.yml'
    declaration.parent.mkdir(parents=True)
    declaration.write_text(f'uv_indexes:\n  datapointchris: {INDEX}\n')
    monkeypatch.setenv('DOTFILES_DIR', str(tmp_path / 'base'))
    monkeypatch.setenv('UV_TOOL_DIR', str(tmp_path / 'uv-tools'))
    install_spy(tmp_path / 'bin', repairs, name='git', does='os.mkdir(argv[-1])')
    receipt = tmp_path / 'uv-tools' / installed_engine.NAME / 'uv-receipt.toml'
    receipt.parent.mkdir(parents=True)
    receipt.write_text(
        f'[tool]\nrequirements = [{{ name = "dotfiles" }}]\n\n[tool.options]\nindex = [{{ name = "datapointchris", url = "{INDEX}" }}]\n'
    )
    return receipt


def serve(upstreams: FakeUpstreams, *versions: str) -> None:
    """The index's page. A checkout that holds no tags installs the suite's own engine as 0.0.0, the oldest version there is."""
    upstreams.serve(f'{INDEX}dotfiles/', ''.join(f'<a>dotfiles-{version}-py3-none-any.whl</a>' for version in versions).encode())


def test_a_box_with_no_clone_reinstalls_the_newest_release_its_index_serves_then_relinks(
    no_clone: Path, upstreams: FakeUpstreams, repairs: Path, fake_bin: Path
) -> None:
    """The release's own tag is cloned for its lock."""
    serve(upstreams, '0.0.1', '999.0.0', '1000.0.0rc1')

    checked = CliRunner().invoke(app, ['update', '--check'])
    assert checked.exit_code == ExitCode.DRIFT
    assert 'serves 999.0.0' in unwrapped(checked.stdout)
    assert recorded(repairs) == []

    assert CliRunner().invoke(app, ['update']).exit_code == ExitCode.CONVERGED
    tagged, install, relink = recorded(repairs)
    assert tagged[-4:-1] == ['--branch', 'v999.0.0', 'https://github.com/datapointchris/dotfiles.git']
    assert install == ['tool', 'install', '--reinstall', '--index', f'datapointchris={INDEX}', 'dotfiles==999.0.0']
    assert relink == RELINK

    install_spy(fake_bin, repairs, name='dotfiles', code=1)
    assert CliRunner().invoke(app, ['update']).exit_code == ExitCode.ISSUE
    install_spy(fake_bin, repairs, name='uv', code=1, said='no space left on device')
    refused = CliRunner().invoke(app, ['update'])
    assert refused.exit_code == ExitCode.ISSUE
    assert 'no space left on device' in unwrapped(refused.stderr)
    assert recorded(repairs)[-1] == install


@pytest.mark.parametrize(
    ('served', 'exits', 'said'),
    [
        ('0.0.0', ExitCode.CONVERGED, 'is the newest release on the datapointchris index'),
        ('1000.0.0rc1', ExitCode.ISSUE, 'lists no release of dotfiles'),
        ('', ExitCode.ISSUE, 'could not ask the datapointchris index for dotfiles'),
    ],
    ids=['nothing-newer', 'prerelease-alone', 'unreachable'],
)
def test_an_index_with_nothing_to_install_repairs_nothing(
    no_clone: Path, upstreams: FakeUpstreams, repairs: Path, served: str, exits: ExitCode, said: str
) -> None:
    serve(upstreams, served)
    if not served:
        upstreams.down.add('pypi.example.invalid')

    for argv in (['update'], ['update', '--check']):
        ran = CliRunner().invoke(app, argv)
        assert ran.exit_code == exits
    assert said in unwrapped(CliRunner().invoke(app, ['update']).stderr)
    assert recorded(repairs) == []


FROM_A_PATH = """[tool]
requirements = [{ name = "dotfiles", editable = "/a/checkout" }]
[tool.options]
index = [{ url = "https://pypi.example.invalid/other/" }]
"""


@pytest.mark.parametrize('installed_from', ['', FROM_A_PATH], ids=['nothing', 'a-path'])
def test_a_box_with_neither_a_clone_nor_an_index_is_told_the_install_that_records_one(
    no_clone: Path, repairs: Path, installed_from: str
) -> None:
    no_clone.write_text(installed_from)

    ran = CliRunner().invoke(app, ['update'])

    assert ran.exit_code == ExitCode.ISSUE
    assert ('/a/checkout' if installed_from else 'nowhere uv recorded') in unwrapped(ran.stderr)
    assert f'uv tool install --force dotfiles --index datapointchris={INDEX}' in unwrapped(ran.stderr)
    assert recorded(repairs) == []
