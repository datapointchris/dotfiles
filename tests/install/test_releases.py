"""The cache that lets `check` ask about currency without asking upstream.

The cache path and the clock are both parameters, so nothing here patches `datetime` or
`$XDG_CACHE_HOME`. Every upstream answers from `upstreams`, which sends the `ETag` and the
304 that a refresh is built on. `test_github_release.py` holds what each lookup makes of
an answer.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest
import spies
from fake_upstreams import FakeUpstreams

from dotfiles import crates_io
from dotfiles import go_proxy
from dotfiles import releases

NOW = dt.datetime(2026, 8, 8, 12, 0, tzinfo=dt.UTC)
YESTERDAY = NOW - dt.timedelta(days=1)
LOCKING = releases.Wanted('owner/tool', asks_lock=True)


def test_a_saved_cache_reads_back_as_what_was_written(tmp_path: Path) -> None:
    """A key with no answer is left out, so an entry nobody asked about and one with no answer read the same."""
    path = tmp_path / 'absent' / 'releases.json'
    entries = {
        'owner/unlocked': releases.Cached('v1.2.3', NOW, etag='W/"kept"', locked=False),
        'owner/plain': releases.Cached('v2.0.0', NOW),
    }

    assert releases.save(entries, path) is True

    assert releases.load(path) == entries
    assert json.loads(path.read_text())['owner/plain'] == {'version': 'v2.0.0', 'checked': NOW.isoformat()}


@pytest.mark.parametrize(
    ('held', 'readable'),
    [
        pytest.param(None, {}, id='absent'),
        pytest.param('{not json at all', {}, id='corrupt'),
        pytest.param('["a list, not a mapping"]', {}, id='wrong shape'),
        pytest.param(
            json.dumps(
                {
                    'a/no-version': {'checked': NOW.isoformat()},
                    'b/no-date': {'version': 'v2', 'checked': 'last week'},
                    'c/a-number-for-a-date': {'version': 'v2', 'checked': 5},
                    'd/readable': {'version': 'v1', 'checked': NOW.isoformat()},
                }
            ),
            {'d/readable': releases.Cached('v1', NOW)},
            id='one readable record',
        ),
    ],
)
def test_what_a_cache_cannot_say_costs_a_request_and_not_the_run(tmp_path: Path, held: str | None, readable: dict) -> None:
    path = tmp_path / 'releases.json'
    if held is not None:
        path.write_text(held)

    assert releases.load(path) == readable


def test_a_cache_that_cannot_be_written_warns_and_does_not_fail_the_run(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Unsaid, every declared release reads as unknown until a refresh, and that refresh is the write that keeps failing."""
    blocked = tmp_path / 'a-file'
    blocked.write_text('not a directory')

    assert releases.save({'owner/repo': releases.Cached('v1', NOW)}, blocked / 'releases.json') is False

    assert 'could not cache upstream versions' in capsys.readouterr().err


@pytest.mark.parametrize(
    ('age', 'answers'),
    [
        pytest.param(dt.timedelta(hours=11), True, id='fresh'),
        pytest.param(dt.timedelta(hours=13), False, id='expired'),
        pytest.param(None, False, id='never asked'),
    ],
)
def test_only_an_answer_from_the_last_twelve_hours_is_current(age: dt.timedelta | None, answers: bool) -> None:
    """An older version would report a tool current on a measurement nobody took."""
    wanted = releases.Wanted('owner/repo')
    entries = {} if age is None else {wanted.key: releases.Cached('v1', NOW - age)}

    assert (releases.current(wanted, entries, NOW) is not None) is answers


CHANNEL = 'https://downloads.example/latest'
INDEX_PAGE = 'https://index.example/simple/tool/'
SOURCES = {
    'owner/repo': (releases.Wanted('owner/repo'), 'v2.0.0'),
    'owner/repo<=1.5': (releases.Wanted('owner/repo', ceiling='1.5'), 'v1.4.0'),
    'owner/repo#cli/': (releases.Wanted('owner/repo', 'cli/'), 'cli/0.10.0'),
    'owner/tagged#v': (releases.Wanted('owner/tagged', 'v', from_tags=True), 'v2.1.0'),
    CHANNEL: (releases.Wanted('', version_file=CHANNEL), '2.1.295'),
    crates_io.index_url('broot'): (releases.Wanted('', crate='broot'), '1.60.2'),
    INDEX_PAGE: (releases.Wanted('', python_project=INDEX_PAGE), '0.4.1'),
    f'{go_proxy.PROXY_URL}/example.org/tool': (releases.Wanted('', go_package='example.org/tool'), '1.9.3'),
}
"""Each place a newest version is read from, by the key its answer is cached under."""


def test_each_source_is_asked_for_its_own_newest_version_and_revalidated_with_its_own_etag(upstreams: FakeUpstreams) -> None:
    """A 304 costs nothing against GitHub's hourly limit, and only the right `ETag` earns one.

    The module proxy sends no `ETag` worth keeping, so a Go package is asked whole each time.
    """
    for tag in ('v1.4.0', 'cli/0.9.1', 'cli/0.10.0', 'v2.0.0'):
        upstreams.publish_release('owner/repo', tag)
    upstreams.publish_tags('owner/tagged', 'gui-3.0.0', 'v2.1.0')
    upstreams.serve(CHANNEL, b'2.1.295\n')
    upstreams.publish_crate('broot', '1.60.2')
    upstreams.serve(INDEX_PAGE, b'<a href="t">tool-0.4.1-py3-none-any.whl</a>')
    upstreams.serve(f'{go_proxy.PROXY_URL}/example.org/tool/@v/list', b'v1.9.3\n')
    wanted = tuple(one for one, _version in SOURCES.values())

    first = releases.refresh(wanted, {'owner/undeclared': releases.Cached('v1', YESTERDAY)}, YESTERDAY)
    upstreams.requests.clear()
    second = releases.refresh(wanted, first, NOW)

    assert first.pop('owner/undeclared') == second.pop('owner/undeclared') == releases.Cached('v1', YESTERDAY)
    assert {key: entry.version for key, entry in first.items()} == {key: version for key, (_wanted, version) in SOURCES.items()}
    assert {key: (entry.version, entry.etag) for key, entry in second.items()} == {k: (e.version, e.etag) for k, e in first.items()}
    assert {entry.checked for entry in second.values()} == {NOW}
    offered = sorted(request.headers.get('if-none-match', '') for request in upstreams.requests)
    assert offered == sorted(entry.etag for entry in first.values())
    assert offered.count('') == 1


def test_a_repo_that_did_not_answer_keeps_its_entry_and_says_why(upstreams: FakeUpstreams) -> None:
    """A failed request says nothing about whether the last answer was right."""
    upstreams.rate_limit_spent = True
    existing = {'owner/repo': releases.Cached('v1.0.0', YESTERDAY)}

    refreshed = releases.refreshed((releases.Wanted('owner/repo'),), existing, NOW)

    assert refreshed.entries == existing
    assert 'set GITHUB_TOKEN' in refreshed.unanswered['owner/repo']


def test_a_refresh_asks_gh_for_its_login_once_and_only_when_it_has_a_repo_to_ask_about(
    upstreams: FakeUpstreams, fake_bin: Path, tmp_path: Path
) -> None:
    """Every worker of the pool arrives before the first answer does, so a login read inside one is read by them all."""
    record = tmp_path / 'gh.jsonl'
    spies.install_spy(fake_bin, record, name='gh', code=1)

    releases.refresh((), {}, NOW)
    assert spies.recorded(record) == []

    releases.refresh(tuple(releases.Wanted(f'owner/{n}') for n in range(4)), {}, NOW)
    assert len(spies.recorded(record)) == 1


def test_a_tag_is_asked_for_its_uv_lock_once(upstreams: FakeUpstreams) -> None:
    """A tag's tree does not change, so its answer is kept until the version does, whether or not GitHub sent a 304."""
    upstreams.publish_release('owner/tool', 'v2.0.0')
    upstreams.publish_release('owner/other', 'v2.0.0')
    held = releases.refresh((LOCKING, releases.Wanted('owner/other')), {}, YESTERDAY)
    assert (held['owner/tool'].locked, held['owner/other'].locked) == (False, None)
    assert [url for url in upstreams.asked if '/contents/' in url] == [lock_at('owner/tool', 'v2.0.0')]

    upstreams.asked.clear()
    unchanged = releases.refresh((LOCKING,), held, NOW)['owner/tool']
    answered_whole = releases.refresh((LOCKING,), {'owner/tool': releases.Cached('v2.0.0', YESTERDAY, locked=False)}, NOW)['owner/tool']
    assert (unchanged.locked, answered_whole.locked) == (False, False)
    assert not [url for url in upstreams.asked if '/contents/' in url]

    upstreams.serve(lock_at('owner/tool', 'v2.0.0'), b'version = 1\n')
    never_asked = {'owner/tool': releases.Cached('v2.0.0', YESTERDAY, etag=held['owner/tool'].etag)}
    assert releases.refresh((LOCKING,), never_asked, NOW)['owner/tool'].locked is True

    upstreams.publish_release('owner/tool', 'v3.0.0')
    upstreams.serve(lock_at('owner/tool', 'v3.0.0'), b'version = 1\n')
    assert releases.refresh((LOCKING,), held, NOW)['owner/tool'].locked is True


def test_an_index_version_is_asked_for_its_lock_at_its_tag_in_the_lock_repo(upstreams: FakeUpstreams) -> None:
    """The index serves 0.4.1 from the tag v0.4.1, and asking at 0.4.1 would read every lock as absent."""
    upstreams.serve(INDEX_PAGE, b'<a href="t">tool-0.4.1-py3-none-any.whl</a>')
    upstreams.serve(lock_at('owner/tool', 'v0.4.1'), b'version = 1\n')
    wanted = releases.Wanted('', python_project=INDEX_PAGE, lock_repo='owner/tool')

    assert releases.refresh((wanted,), {}, NOW)[INDEX_PAGE].locked is True


def lock_at(repo: str, tag: str) -> str:
    return f'https://api.github.com/repos/{repo}/contents/uv.lock?ref={tag}'
