"""Self-update: where the checkout thinks it is, and what a pull invalidates.

Nothing here stubs git. Each test builds a real repository and a real clone of it
under `tmp_path`, and hands the path to `checkout.read` — the seam that function
already has, because this package's own repo root is bound at import and a test
that reached in to move it would be testing the patch rather than the code.

The command itself is exercised through `DOTFILES_DIR`, which is the documented
way to point the whole package at another tree, in a subprocess so that the
import-time binding happens against it. `UV_TOOL_DIR` points at an empty
directory, so no case reads the receipt of the engine this box runs. That subprocess runs a copy of the package
stamped with the commit its engine was built from, because the suite's own
editable install names none, and an engine that names no commit is always
reinstalled. `dotfiles` and `uv` are shadowed by spies in every case, because
both repairs write to the machine running the suite. Each clone starts with a
repair recorded at the commit it was cloned at: a checkout with none relinks.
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
import typer
from matrix.harness import unwrapped
from spies import executable
from spies import install_spy
from spies import recorded

import dotfiles
from dotfiles import checkout
from dotfiles import installed_engine
from dotfiles import paths
from dotfiles import python_index
from dotfiles.commands import manage
from dotfiles.effects import Completed
from dotfiles.providers import Kind
from dotfiles.providers import Result
from dotfiles.providers import uvtool
from dotfiles.vocabulary import ExitCode

NOW = dt.datetime(2026, 8, 8, 12, 0, tzinfo=dt.UTC)


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ['git', '-C', str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env={**os.environ, 'GIT_AUTHOR_NAME': 'T', 'GIT_AUTHOR_EMAIL': 't@t', 'GIT_COMMITTER_NAME': 'T', 'GIT_COMMITTER_EMAIL': 't@t'},
    ).stdout.strip()


def commit(repo: Path, name: str, text: str) -> None:
    (repo / name).parent.mkdir(parents=True, exist_ok=True)
    (repo / name).write_text(text)
    git(repo, 'add', name)
    git(repo, 'commit', '-m', f'add {name}')


@pytest.fixture
def remote(tmp_path: Path) -> Path:
    """The upstream, with one commit on `main` holding the marker of a dotfiles clone and a package to stamp."""
    origin = tmp_path / 'origin'
    origin.mkdir()
    git(origin, 'init', '--quiet', '--initial-branch=main')
    (origin / 'src' / 'dotfiles').mkdir(parents=True)
    (origin / 'src' / 'dotfiles' / '__init__.py').write_text('')
    git(origin, 'add', 'src')
    commit(origin, str(paths.REPO_MARKER), 'first\n')
    return origin


@pytest.fixture
def clone(tmp_path: Path, remote: Path) -> Path:
    """A checkout of it, tracking `origin/main` and nothing fetched since."""
    working = tmp_path / 'clone'
    subprocess.run(['git', 'clone', '--quiet', str(remote), str(working)], check=True)
    repair_record(working).write_text(json.dumps({'checkout': str(working.resolve()), 'commit': git(working, 'rev-parse', 'HEAD')}))
    return working


def repair_record(repo: Path) -> Path:
    """Where `update` keeps the commit it last repaired `repo` at, under the state home `run_update` gives it."""
    record = repo.parent / 'state' / 'dotfiles' / paths.REPAIRED_FILE.name
    record.parent.mkdir(parents=True, exist_ok=True)
    return record


# ─────────────────────────────────────────────────────────────────────────────
# Reading the position
# ─────────────────────────────────────────────────────────────────────────────


def test_a_fresh_clone_reports_that_nothing_has_fetched(clone: Path) -> None:
    """`git clone` writes no FETCH_HEAD, so there is no measurement to date.

    Reported rather than smoothed into "up to date", and asked to fetch: this is
    the case where a converged-looking answer means nobody has asked.
    """
    position = checkout.read(clone)
    assert position is not None
    assert position.fetched is None
    assert position.describe(NOW) == ('level with origin/main (nothing has fetched since the clone) — run: dotfiles update')


def test_a_clone_behind_its_upstream_counts_what_it_is_missing(clone: Path, remote: Path) -> None:
    commit(remote, 'second.md', 'second\n')
    commit(remote, 'third.md', 'third\n')
    git(clone, 'fetch', '--quiet')

    position = checkout.read(clone)
    assert position is not None
    assert (position.ahead, position.behind) == (0, 2)
    assert position.upstream == 'origin/main'
    assert 'dotfiles update' in position.describe(NOW)


def test_a_local_commit_reads_as_ahead_rather_than_as_drift(clone: Path) -> None:
    """An unpushed commit is the normal state of a machine being worked on."""
    commit(clone, 'local.md', 'local\n')

    position = checkout.read(clone)
    assert position is not None
    assert (position.ahead, position.behind) == (1, 0)
    assert 'unpushed' in position.describe(NOW)


def test_a_diverged_checkout_reports_both_sides(clone: Path, remote: Path) -> None:
    """Counted from the merge base, so neither side hides the other."""
    commit(remote, 'theirs.md', 'theirs\n')
    commit(clone, 'mine.md', 'mine\n')
    git(clone, 'fetch', '--quiet')

    position = checkout.read(clone)
    assert position is not None
    assert (position.ahead, position.behind) == (1, 1)
    described = position.describe(NOW)
    assert 'ahead' in described and 'behind' in described


def test_a_detached_head_has_no_position_and_says_nothing(clone: Path) -> None:
    """Mid-bisect is somewhere someone meant to be, not a fault to report."""
    git(clone, 'checkout', '--quiet', '--detach', 'HEAD')
    assert checkout.read(clone) is None


def test_the_age_dates_the_last_look_not_the_last_change(clone: Path) -> None:
    """A fetch that brings nothing still counts as having asked.

    This is why the remote-tracking refs are not the measurement: they move only
    when something new arrives, so a machine that fetches hourly and is up to
    date would read as never having checked.
    """
    git(clone, 'fetch', '--quiet')
    marker = clone / '.git' / 'FETCH_HEAD'
    os.utime(marker, (0, 0))

    stale = checkout.read(clone)
    git(clone, 'fetch', '--quiet')
    fresh = checkout.read(clone)

    assert stale is not None and fresh is not None
    assert stale.fetched is not None and fresh.fetched is not None
    assert fresh.fetched > stale.fetched


# ─────────────────────────────────────────────────────────────────────────────
# What the line says
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ('ahead', 'behind', 'minutes', 'expected'),
    [
        (0, 0, 0, 'level with origin/main (fetched moments ago)'),
        (0, 1, 5, '1 commit behind origin/main (fetched 5 minutes ago) — run: dotfiles update'),
        (0, 3, 90, '3 commits behind origin/main (fetched 1 hour ago) — run: dotfiles update'),
        (2, 0, 60, '2 commits ahead of origin/main, unpushed (fetched 1 hour ago)'),
        (
            2,
            0,
            60 * 24 * 3,
            '2 commits ahead of origin/main, unpushed (fetched 3 days ago) — run: dotfiles update',
        ),
        (1, 1, 60, '1 commit ahead of and 1 commit behind origin/main (fetched 1 hour ago) — run: dotfiles update'),
    ],
)
def test_the_line_names_the_counts_and_its_own_age(ahead: int, behind: int, minutes: int, expected: str) -> None:
    """Singular and plural both, because "1 commits behind" is what makes a
    generated line read as generated and stop being trusted.

    The two unpushed rows differ only in the age of the reading. Ahead-and-not-
    behind is a claim about where the upstream was when someone last looked, so
    at three days it asks for a fetch and at one hour it does not.
    """
    fetched = NOW - dt.timedelta(minutes=minutes)
    assert checkout.Position('origin/main', ahead, behind, fetched).describe(NOW) == expected


# ─────────────────────────────────────────────────────────────────────────────
# What a pull invalidates
# ─────────────────────────────────────────────────────────────────────────────


def test_the_deployed_prefixes_are_directories_this_repo_actually_has() -> None:
    for prefix in manage.DEPLOYED_PREFIXES:
        assert (paths.REPO_ROOT / prefix).is_dir(), f'{prefix} no longer exists — a pull would never relink'


def engine_built_from(repo: Path, built_from: str) -> Path:
    """A copy of this package stamped with `built_from`, as `uv tool install` leaves an engine built from that commit."""
    engine = repo.parent / 'engine'
    shutil.rmtree(engine, ignore_errors=True)
    shutil.copytree(Path(dotfiles.__file__).parent, engine / 'dotfiles', ignore=shutil.ignore_patterns('__pycache__', '_typing_probe_*'))
    (engine / 'dotfiles' / installed_engine.STAMP).write_text(f'{built_from}\n')
    return engine


def run_update(repo: Path, *args: str, built_from: str = '') -> subprocess.CompletedProcess[str]:
    """The command in a subprocess, pointed at `repo` by the one variable that
    can move the repo root — it is read at import, so an in-process test cannot.

    `built_from` names the commit the running engine was built from. Left empty, the
    engine names none, as an editable install does.
    """
    scratch = repo.parent
    env = {**os.environ, 'DOTFILES_DIR': str(repo), 'XDG_STATE_HOME': str(scratch / 'state'), 'UV_TOOL_DIR': str(scratch / 'uv-tools')}
    if built_from:
        env['PYTHONPATH'] = str(engine_built_from(repo, built_from))
    return subprocess.run([sys.executable, '-m', 'dotfiles.main', 'update', *args], check=False, capture_output=True, text=True, env=env)


def head(repo: Path) -> str:
    return git(repo, 'rev-parse', 'HEAD')


def test_update_pulls_and_names_what_came_in(clone: Path, remote: Path) -> None:
    commit(remote, 'second.md', 'second\n')

    result = run_update(clone, built_from=head(remote))

    assert result.returncode == ExitCode.CONVERGED, result.stderr
    assert 'add second.md' in result.stdout
    assert (clone / 'second.md').exists()


def test_update_on_a_current_checkout_says_so_and_pulls_nothing(clone: Path) -> None:
    result = run_update(clone, built_from=head(clone))

    assert result.returncode == ExitCode.CONVERGED, result.stderr
    assert 'dotfiles is up to date' in result.stderr
    assert result.stdout == ''


def test_update_refuses_to_merge_a_diverged_checkout(clone: Path, remote: Path) -> None:
    """`--ff-only` is what stops a self-update inventing a merge commit, and the
    local work has to still be there afterwards — this never reaches for `reset`."""
    commit(remote, 'theirs.md', 'theirs\n')
    commit(clone, 'mine.md', 'mine\n')
    head = git(clone, 'rev-parse', 'HEAD')

    result = run_update(clone)

    assert result.returncode != ExitCode.CONVERGED
    assert 'pull refused' in result.stderr
    assert git(clone, 'rev-parse', 'HEAD') == head
    assert (clone / 'mine.md').exists()


def test_update_check_reports_the_position_without_pulling(clone: Path, remote: Path) -> None:
    """The explicit fetch: `check` reads the cache, this is how it gets refreshed."""
    commit(remote, 'second.md', 'second\n')

    result = run_update(clone, '--check')

    assert result.returncode == ExitCode.DRIFT
    assert '1 commit behind origin/main' in result.stdout
    assert not (clone / 'second.md').exists()


# ─────────────────────────────────────────────────────────────────────────────
# The two repairs, which is the half of `update` that changes the machine
#
# Both shell out. A spy first on PATH is what lets them run — and `uv tool
# install --reinstall` replaces the tool this suite may be running from, so the
# assertion that the spy recorded the call is also the proof the real one did
# not. `tests/conftest.py`'s `INSTALLING` guard cannot reach here: it patches
# `subprocess` in this process, and the command under test is a child.
# ─────────────────────────────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def repairs(fake_bin: Path, tmp_path: Path) -> Path:
    """`dotfiles` and `uv` shadowed by recording spies, and the file they write to.

    Autouse, because a case that forgot it would run the real reinstall. A case
    with a spy of its own writes it over this one.
    """
    record = tmp_path / 'repairs.jsonl'
    install_spy(fake_bin, record, name='dotfiles')
    install_spy(fake_bin, record, name='uv')
    return record


def deployed_commit(repo: Path, name: str = 'configs/common/.config/x.conf') -> None:
    (repo / name).parent.mkdir(parents=True, exist_ok=True)
    (repo / name).write_text('changed\n')
    git(repo, 'add', name)
    git(repo, 'commit', '-m', f'change {name}')


def test_a_pull_touching_a_deployed_file_rebuilds_the_symlinks(clone: Path, remote: Path, repairs: Path) -> None:
    """A moved file under `configs/` leaves the machine linked to a path that no
    longer exists, and nothing else notices until the program that reads it fails."""
    deployed_commit(remote)

    result = run_update(clone, built_from=head(remote))

    assert result.returncode == ExitCode.CONVERGED, result.stderr
    assert recorded(repairs) == [['symlinks', 'apply']]


def test_a_pull_touching_nothing_deployed_leaves_the_symlinks_alone(clone: Path, remote: Path, repairs: Path) -> None:
    """The negative half, because a repair that always runs is indistinguishable
    from one that runs when it should."""
    commit(remote, 'notes.md', 'prose\n')

    result = run_update(clone, built_from=head(remote))

    assert result.returncode == ExitCode.CONVERGED, result.stderr
    assert recorded(repairs) == []


def test_a_pull_past_the_engine_s_commit_reinstalls_it_from_a_copy_of_the_new_one(clone: Path, remote: Path, repairs: Path) -> None:
    """The engine is a copy rather than editable, so every commit it was not built
    from needs a rebuild. It installs from a scratch clone of the commit, so an
    uncommitted edit never reaches the engine. The relink follows, because the
    new engine carries the base that `~` links from."""
    built_from = head(clone)
    commit(remote, 'notes.md', 'prose\n')

    result = run_update(clone, built_from=built_from)

    assert result.returncode == ExitCode.CONVERGED, result.stderr
    install, relink = recorded(repairs)
    assert install[:3] == ['tool', 'install', '--reinstall']
    assert Path(install[-1]) != clone
    assert relink == ['symlinks', 'apply']


def test_an_engine_that_names_no_commit_is_reinstalled_as_a_copy(clone: Path, repairs: Path) -> None:
    """An editable install names no commit, and this is how a box leaves one."""
    result = run_update(clone)

    assert result.returncode == ExitCode.CONVERGED, result.stderr
    assert [call[:3] for call in recorded(repairs)] == [['tool', 'install', '--reinstall'], ['symlinks', 'apply']]


def test_both_repairs_run_in_the_order_the_venv_rebuild_demands(clone: Path, remote: Path, repairs: Path) -> None:
    """The relink runs the pulled source, which can import a dependency only the
    rebuilt venv has. Relinked first, a pull adding one fails every first update."""
    (remote / 'configs' / 'common' / '.config').mkdir(parents=True)
    (remote / 'configs' / 'common' / '.config' / 'x.conf').write_text('changed\n')
    (remote / 'uv.lock').write_text('version = 1\n')
    git(remote, 'add', 'configs', 'uv.lock')
    git(remote, 'commit', '-m', 'change both')

    result = run_update(clone, built_from=head(clone))

    assert result.returncode == ExitCode.CONVERGED, result.stderr
    assert [call[0] for call in recorded(repairs)] == ['export', 'tool', 'symlinks']


def test_a_failed_venv_rebuild_exits_issue_rather_than_reporting_success(clone: Path, remote: Path, fake_bin: Path, tmp_path: Path) -> None:
    """`os._exit` skips every handler, so the code it carries is the only answer a
    caller gets — and it is chosen from the reinstall rather than from the pull."""
    record = tmp_path / 'failed.jsonl'
    install_spy(fake_bin, record, name='uv', code=1)
    commit(remote, 'notes.md', 'prose\n')

    result = run_update(clone, built_from=head(clone))

    assert result.returncode == ExitCode.ISSUE
    assert [call[:3] for call in recorded(record)] == [['tool', 'install', '--reinstall']]


LOCKING_UV = """#!{python}
import json, pathlib, sys
argv = sys.argv[1:]
held = {{argv[at]: pathlib.Path(argv[at + 1]).read_text() for at in range(len(argv) - 1) if argv[at] in ('--constraints', '--overrides')}}
pathlib.Path({record!r}).open("a").write(json.dumps({{'argv': argv, 'held': held}}) + "\\n")
if argv[:1] == ['export']:
    sys.stdout.write({exported!r})
sys.exit({code} if argv[:1] == ['export'] else 0)
"""
"""uv, answering `export` with a lock's lines and recording what each install's files held.

The files are read while uv runs, because `update` deletes them once it returns.
"""


def locking_uv(fake_bin: Path, record: Path, exported: str, *, export_exits: int = 0) -> None:
    executable(fake_bin, 'uv', LOCKING_UV.format(python=sys.executable, record=str(record), exported=exported, code=export_exits))


def test_a_rebuilt_venv_is_held_to_the_lock_the_pull_brought(clone: Path, remote: Path, fake_bin: Path, tmp_path: Path) -> None:
    record = tmp_path / 'locked.jsonl'
    locking_uv(fake_bin, record, 'typer==0.20.0\nhelper @ git+https://example.invalid/helper@abc123\n')
    commit(remote, 'uv.lock', 'version = 1\n')

    result = run_update(clone, built_from=head(clone))
    export, install = recorded(record)

    assert result.returncode == ExitCode.CONVERGED, result.stderr
    assert export['argv'][0] == 'export'
    assert install['argv'][:3] == ['tool', 'install', '--reinstall']
    assert '--editable' not in install['argv']
    assert install['held'] == {'--constraints': 'typer==0.20.0\n', '--overrides': 'helper @ git+https://example.invalid/helper@abc123\n'}


def test_a_lock_uv_will_not_export_leaves_the_venv_alone(clone: Path, remote: Path, fake_bin: Path, tmp_path: Path) -> None:
    """The venv already there is the one the previous lock built."""
    record = tmp_path / 'refused.jsonl'
    locking_uv(fake_bin, record, '', export_exits=2)
    commit(remote, 'uv.lock', 'version = 99\n')

    result = run_update(clone, built_from=head(clone))

    assert result.returncode == ExitCode.ISSUE
    assert [call['argv'][0] for call in recorded(record)] == ['export']
    assert 'was not rebuilt' in unwrapped(result.stderr)


def test_a_commit_pulled_by_something_else_is_repaired_by_the_next_update(clone: Path, remote: Path, repairs: Path) -> None:
    """A second job pulling the checkout first leaves this pull with nothing to bring."""
    deployed_commit(remote)
    git(clone, 'pull', '--quiet', '--ff-only')

    first = run_update(clone, built_from=head(clone))
    second = run_update(clone, built_from=head(clone))

    assert first.returncode == ExitCode.CONVERGED, first.stderr
    assert 'change configs/common/.config/x.conf' in first.stdout
    assert recorded(repairs) == [['symlinks', 'apply']]
    assert second.stdout == ''


@pytest.mark.parametrize(
    'record',
    [
        None,
        {'checkout': '/another/checkout', 'commit': 'HEAD'},
        {'checkout': 'CLONE', 'commit': '0' * 40},
        ['not', 'a', 'record'],
    ],
    ids=['absent', 'another-checkout', 'unknown-commit', 'malformed'],
)
def test_a_checkout_with_no_usable_record_relinks_and_records_it(
    clone: Path, repairs: Path, record: dict[str, str] | list[str] | None
) -> None:
    head = git(clone, 'rev-parse', 'HEAD')
    if record is None:
        repair_record(clone).unlink()
    else:
        if isinstance(record, dict):
            record = {
                key: str(clone.resolve()) if value == 'CLONE' else head if value == 'HEAD' else value for key, value in record.items()
            }
        repair_record(clone).write_text(json.dumps(record))

    result = run_update(clone, built_from=head)

    assert result.returncode == ExitCode.CONVERGED, result.stderr
    assert [call[0] for call in recorded(repairs)] == ['symlinks']
    assert json.loads(repair_record(clone).read_text()) == {'checkout': str(clone.resolve()), 'commit': head}


def test_a_failed_relink_is_not_recorded_so_the_next_update_retries_it(clone: Path, remote: Path, fake_bin: Path, tmp_path: Path) -> None:
    failing, passing = tmp_path / 'failing.jsonl', tmp_path / 'passing.jsonl'
    install_spy(fake_bin, failing, name='dotfiles', code=1)
    deployed_commit(remote)

    failed = run_update(clone, built_from=head(remote))
    install_spy(fake_bin, passing, name='dotfiles')
    retried = run_update(clone, built_from=head(remote))

    assert failed.returncode == ExitCode.ISSUE
    assert 'not recorded' in failed.stderr
    assert retried.returncode == ExitCode.CONVERGED, retried.stderr
    assert recorded(passing) == [['symlinks', 'apply']]


# ─────────────────────────────────────────────────────────────────────────────
# The three refusals
# ─────────────────────────────────────────────────────────────────────────────


def test_update_with_no_clone_and_no_index_in_the_receipt_refuses(tmp_path: Path, repairs: Path) -> None:
    """`DOTFILES_DIR` naming a tree that is not a checkout, on an engine no index installed.

    Neither source can name a newer engine, so the refusal says how to install from an index once.
    """
    bare = tmp_path / 'not-a-repo'
    bare.mkdir()

    result = run_update(bare)

    assert result.returncode != ExitCode.CONVERGED
    assert 'holds no clone' in unwrapped(result.stderr)
    assert 'uv tool install --force dotfiles --index' in unwrapped(result.stderr)
    assert recorded(repairs) == [], 'nothing may be repaired with no source to repair from'


def test_check_reports_an_unreachable_remote_rather_than_a_position(clone: Path) -> None:
    """The fetch is the network call, and a machine that cannot reach the remote
    knows nothing about where it stands — reporting `converged` would be a guess."""
    git(clone, 'remote', 'set-url', 'origin', str(clone / 'nowhere'))

    result = run_update(clone, '--check')

    assert result.returncode == ExitCode.ISSUE
    assert 'could not reach the remote' in result.stderr


def test_check_on_a_checkout_tracking_nothing_says_so_and_converges(clone: Path) -> None:
    """A branch with no upstream is a legitimate state, not a fault: there is
    nothing to be behind."""
    git(clone, 'checkout', '--quiet', '-b', 'local-only')

    result = run_update(clone, '--check', built_from=head(clone))

    assert result.returncode == ExitCode.CONVERGED
    assert 'tracks no upstream branch' in result.stderr


def test_check_reads_an_engine_built_from_another_commit_as_drift(clone: Path) -> None:
    """The base rides inside the engine, so a HEAD the engine was not built from has not reached the machine."""
    built_from = head(clone)
    commit(clone, 'mine.md', 'mine\n')

    result = run_update(clone, '--check', built_from=built_from)

    assert result.returncode == ExitCode.DRIFT


# ─────────────────────────────────────────────────────────────────────────────
# Updating from the package index, on a box that holds no clone
#
# In-process, because neither the index nor the reinstall can run here. The
# receipt is real, so the index is read from where uv records it.
# ─────────────────────────────────────────────────────────────────────────────

INDEX = ('datapointchris', 'https://pypi.example.invalid/simple/')


@pytest.fixture
def installed_from_the_index(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An engine at 0.1.0 whose receipt names the index, which lists a newer release and a newer prerelease."""
    receipt = tmp_path / 'uv-tools' / installed_engine.NAME / 'uv-receipt.toml'
    receipt.parent.mkdir(parents=True)
    receipt.write_text(
        f'[tool]\nrequirements = [{{ name = "dotfiles" }}]\n\n[tool.options]\nindex = [{{ name = "{INDEX[0]}", url = "{INDEX[1]}" }}]\n'
    )
    monkeypatch.setenv('UV_TOOL_DIR', str(tmp_path / 'uv-tools'))
    monkeypatch.setattr(installed_engine, 'version', lambda: '0.1.0')
    monkeypatch.setattr(python_index, 'listed', lambda _page: ['0.1.0', '0.3.0', '0.4.0rc1'])


def test_check_from_the_index_names_the_newest_release_as_drift(installed_from_the_index: None, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(typer.Exit) as exited:
        manage.update_from_index(check_only=True)

    assert exited.value.exit_code == ExitCode.DRIFT
    assert 'the datapointchris index serves 0.3.0' in unwrapped(capsys.readouterr().out)


def test_update_from_the_index_installs_the_newest_release_then_relinks(
    installed_from_the_index: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The install names the repo, because `uvtool.install` reads the release's lock at its tag there."""
    installs: list[object] = []
    ran: list[list[str]] = []

    def install(entry: object, *, offline: bool, again: bool = False) -> Result:
        installs.append(entry)
        return Result(True, 'dotfiles installed', kind=Kind.APPLIED)

    def run(command: list[str], output: object) -> Completed:
        ran.append(list(command))
        return Completed(tuple(command), 0, '')

    def leave(code: int) -> None:
        raise SystemExit(code)

    monkeypatch.setattr(uvtool, 'install', install)
    monkeypatch.setattr(manage, 'run', run)
    monkeypatch.setattr(manage.os, '_exit', leave)

    with pytest.raises(SystemExit) as exited:
        manage.update_from_index(check_only=False)

    assert exited.value.code == ExitCode.CONVERGED
    [entry] = installs
    assert (entry.index, entry.index_url, entry.version, entry.repo) == (*INDEX, '0.3.0', 'datapointchris/dotfiles')  # type: ignore[attr-defined]
    assert ran == [['dotfiles', 'symlinks', 'apply']]
