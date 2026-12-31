"""machine-cleanup holds each cache to its policy, clears past the caps cheapest first, and spares what is in use.

Run with: pytest tests/apps/test_machine_cleanup.py
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / 'apps' / 'common' / 'machine-cleanup'
MIB = 1024 * 1024
DAY = 86400


def policy(home: Path, text: str, fragment: str = '') -> None:
    directory = home / 'config' / 'machine-cleanup'
    (directory / 'policy.d').mkdir(parents=True, exist_ok=True)
    (directory / 'policy.toml').write_text('[watermarks]\nstart_below_free = "1GiB"\nstop_at_free = "2GiB"\n' + text)
    if fragment:
        (directory / 'policy.d' / 'overlay.toml').write_text(fragment)


def cleanup(home: Path, *flags: str) -> tuple[int, dict, str]:
    env = {**os.environ, 'XDG_CONFIG_HOME': str(home / 'config'), 'XDG_STATE_HOME': str(home / 'state')}
    done = subprocess.run([SCRIPT, *flags], capture_output=True, text=True, env=env, timeout=120, check=False)
    return done.returncode, json.loads(done.stdout) if done.stdout.strip() else {}, done.stderr


def entry(path: Path, *, age: float, mib: int = 1) -> Path:
    """A file or a directory holding one file, last changed `age` seconds ago."""
    when = time.time() - age
    target = path if path.name.endswith('-a') else path / 'data'
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(os.urandom(mib * MIB))
    os.utime(target, (when, when))
    if target != path:
        os.utime(path, (when, when))
    return path


def named(report: dict, name: str) -> dict:
    return next(cleaner for cleaner in report['cleaners'] if cleaner['name'] == name)


def test_a_fragment_and_the_host_table_replace_base_keys_one_at_a_time(tmp_path: Path) -> None:
    scratch = tmp_path / 'scratch'
    entry(scratch / 'a', age=10)
    policy(
        tmp_path,
        f'[cleaner.scratch]\nkind = "paths"\npath = "{scratch}/*"\nolder = "3d"\nmax = "8GiB"\n',
        '[cleaner.scratch]\nmax = "4GiB"\n[host.desk-a.cleaner.scratch]\nmax = "2GiB"\n',
    )

    _, elsewhere, _ = cleanup(tmp_path, '--dry-run', '--host', 'desk-b')
    _, desk, _ = cleanup(tmp_path, '--dry-run', '--host', 'desk-a')

    assert (elsewhere['host_table'], named(elsewhere, 'scratch')['max_bytes']) == (False, 4 * 1024 * MIB)
    assert (desk['host_table'], named(desk, 'scratch')['max_bytes']) == (True, 2 * 1024 * MIB)


@pytest.mark.parametrize(
    ('table', 'named_in_error'),
    [
        ('[cleaner.scratch]\nkind = "paths"\npath = "/x/*"\nmax = "8GB"\n', "max is '8GB'"),
        ('[cleaner.scratch]\nkind = "paths"\npath = "/x/*"\nunused_for = "1d"\n', 'reads no unused_for'),
        ('[cleaner.scratch]\nkind = "files"\n', "kind 'files'"),
        ('[cleaner.scratch]\nkind = "paths"\n', 'needs path'),
    ],
    ids=['a decimal unit', 'a key its kind does not read', 'an unknown kind', 'a missing path'],
)
def test_a_policy_that_does_not_read_fails_the_run_and_names_its_table(tmp_path: Path, table: str, named_in_error: str) -> None:
    policy(tmp_path, table)

    code, _, stderr = cleanup(tmp_path, '--dry-run')

    assert code == 2
    assert 'cleaner.scratch' in stderr or 'scratch' in stderr
    assert named_in_error in stderr


def test_a_go_cache_loses_entries_unused_for_a_day_then_the_oldest_past_its_cap(tmp_path: Path) -> None:
    cache = tmp_path / 'go-build'
    (cache / 'ab').mkdir(parents=True)
    (cache / 'README').write_text('This directory holds cached build artifacts from the Go build system.\n')
    stale = entry(cache / 'ab' / 'stale-a', age=2 * DAY)
    oldest = entry(cache / 'ab' / 'oldest-a', age=6 * 3600)
    older = entry(cache / 'ab' / 'older-a', age=5 * 3600)
    recent = entry(cache / 'ab' / 'recent-a', age=1800)
    policy(tmp_path, f'[cleaner.go-build]\nkind = "go-build"\npath = "{cache}"\nunused_for = "1d"\nmax = "3MiB"\nspare_newer = "2h"\n')

    code, report, _ = cleanup(tmp_path)

    assert code == 0, report
    assert [path.exists() for path in (stale, oldest, older, recent)] == [False, False, True, True]
    assert named(report, 'go-build')['removed_count'] == 2


def test_the_module_cap_takes_the_version_read_longest_ago_rather_than_the_oldest_download(tmp_path: Path) -> None:
    cache = tmp_path / 'mod'
    now = time.time()
    for module, downloaded, read in (('pinned', 30 * DAY, 3600), ('bumped', 10 * DAY, 10 * DAY)):
        mod = cache / 'cache' / 'download' / 'example.com' / module / '@v' / 'v1.0.0.mod'
        mod.parent.mkdir(parents=True)
        mod.write_text(f'module example.com/{module}\n')
        os.utime(mod, (now - downloaded, now - downloaded))
        source = cache / 'example.com' / f'{module}@v1.0.0' / f'{module}.go'
        source.parent.mkdir(parents=True)
        source.write_bytes(os.urandom(MIB))
        os.utime(source, (now - read, now - downloaded))
        os.utime(source.parent, (now - downloaded, now - downloaded))
    policy(tmp_path, f'[cleaner.go-modules]\nkind = "go-mod"\npath = "{cache}"\nmax = "1MiB"\nspare_newer = "2d"\n')

    code, report, _ = cleanup(tmp_path)

    assert code == 0, report
    assert named(report, 'go-modules')['removed'] == ['example.com/bumped@v1.0.0']
    assert (cache / 'example.com' / 'pinned@v1.0.0' / 'pinned.go').exists()


@pytest.mark.skipif(not Path('/proc/self/maps').exists(), reason='reads held paths from /proc')
def test_paths_past_their_age_go_unless_a_process_holds_one_and_their_empty_parent_goes_too(tmp_path: Path) -> None:
    root = tmp_path / 'worker'
    old = entry(root / 'chain-a' / 'slug', age=4 * DAY)
    held = entry(root / 'chain-b' / 'slug', age=4 * DAY)
    fresh = entry(root / 'chain-c' / 'slug', age=DAY)
    policy(tmp_path, f'[cleaner.scratch]\nkind = "paths"\npath = "{root}/*/*"\nolder = "3d"\n')
    holder = subprocess.Popen(['sleep', '30'], cwd=held)
    try:
        code, report, _ = cleanup(tmp_path)
    finally:
        holder.kill()
        holder.wait()

    assert code == 0, report
    assert (old.exists(), old.parent.exists(), held.exists(), fresh.exists()) == (False, False, True, True)
    assert named(report, 'scratch')['kept_in_use'] == ['chain-b/slug']


def test_clearing_past_the_caps_takes_the_cheapest_cleaner_first_and_stops_at_the_mark(tmp_path: Path) -> None:
    cheap, dear = tmp_path / 'cheap', tmp_path / 'dear'
    for n in range(4):
        entry(cheap / f'c{n}', age=(10 - n) * 3600, mib=4)
        entry(dear / f'd{n}', age=(10 - n) * 3600, mib=4)
    recent = entry(dear / 'recent', age=60, mib=4)
    policy(
        tmp_path,
        f'[cleaner.dear]\nkind = "paths"\npath = "{dear}/*"\nspare_newer = "1h"\ncost = 4\n'
        f'[cleaner.cheap]\nkind = "paths"\npath = "{cheap}/*"\nspare_newer = "1h"\ncost = 1\n',
    )
    stat = os.statvfs(tmp_path)
    mark = stat.f_bavail * stat.f_frsize + 8 * MIB

    _, marked, _ = cleanup(tmp_path, '--dry-run', '--until-free', f'{mark}B')
    _, everything, _ = cleanup(tmp_path, '--dry-run', '--all')

    # Other tests write to the same disk, so the need comes from the free space the run itself read.
    need = mark - marked['filesystems'][0]['free_before_bytes']
    cheap_freed, dear_freed = named(marked, 'cheap')['removed_past_caps_bytes'], named(marked, 'dear')['removed_past_caps_bytes']
    assert cheap_freed >= min(need, 16 * MIB)
    assert dear_freed == 0 or named(marked, 'cheap')['removed_count'] == 4, 'the dear cleaner waits until the cheap one has nothing left'
    assert dear_freed == 0 or cheap_freed < need, 'the run stops once free reaches the mark'
    assert named(everything, 'dear')['removed'] == ['d0', 'd1', 'd2', 'd3']
    assert named(everything, 'cheap')['removed_count'] == 4
    assert recent.exists() and all((dear / f'd{n}').exists() for n in range(4)), 'a dry run removes nothing'
