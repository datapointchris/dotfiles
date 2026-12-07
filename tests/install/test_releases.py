"""The cache that lets `check` ask about currency without asking GitHub.

Every seam is a real argument — the cache path and the clock are both parameters —
so nothing here patches `datetime` or `$XDG_CACHE_HOME`. The network is the one
exception, stubbed at `github_release.newest_version` and `newest_tag`, because the
module's whole purpose is to be the thing that does not call them.

Those two rather than `latest_version`: they carry the `ETag` a refresh offers and
the 304 it gets back, and revalidation is a fact about the cache rather than about
the lookup. `tests/install/test_github_release.py` holds the transport half.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest

from dotfiles import github_release
from dotfiles import releases

NOW = dt.datetime(2026, 8, 8, 12, 0, tzinfo=dt.UTC)


def cache(tmp_path: Path) -> Path:
    return tmp_path / 'releases.json'


# ─────────────────────────────────────────────────────────────────────────────
# Reading and writing
# ─────────────────────────────────────────────────────────────────────────────


def test_a_saved_cache_reads_back_as_what_was_written(tmp_path: Path) -> None:
    path = cache(tmp_path)
    releases.save({'owner/repo': releases.Cached('v1.2.3', NOW)}, path)

    assert releases.load(path) == {'owner/repo': releases.Cached('v1.2.3', NOW)}


def test_an_absent_cache_is_no_cache_rather_than_an_error(tmp_path: Path) -> None:
    assert releases.load(cache(tmp_path)) == {}


def test_a_corrupt_cache_is_no_cache_rather_than_an_error(tmp_path: Path) -> None:
    """Re-fetching costs one request. A traceback costs the whole check."""
    path = cache(tmp_path)
    path.write_text('{not json at all')

    assert releases.load(path) == {}


def test_a_cache_of_the_wrong_shape_is_no_cache(tmp_path: Path) -> None:
    path = cache(tmp_path)
    path.write_text('["a list, not a mapping"]')

    assert releases.load(path) == {}


def test_one_unreadable_record_does_not_discard_the_readable_ones(tmp_path: Path) -> None:
    path = cache(tmp_path)
    path.write_text(json.dumps({'good': {'version': 'v1', 'checked': NOW.isoformat()}, 'bad': {'version': 'v2'}}))

    assert set(releases.load(path)) == {'good'}


def test_an_unwritable_cache_does_not_fail_the_run(tmp_path: Path) -> None:
    """The answer is already produced by the time this is called; a full or
    read-only cache directory must not turn it into a failure."""
    blocked = tmp_path / 'a-file'
    blocked.write_text('not a directory')

    assert releases.save({'owner/repo': releases.Cached('v1', NOW)}, blocked / 'releases.json') is False


def test_an_unwritable_cache_is_reported_rather_than_swallowed(tmp_path: Path) -> None:
    """An unwritten cache reads back empty, so every declared release answers
    `UNKNOWN` advising a refresh — and the refresh it advises is this write. The
    machine reports nothing measurable forever with the reason unnamed, which is
    why the failure has to be an answer the caller can read."""
    blocked = tmp_path / 'a-file'
    blocked.write_text('not a directory')
    path = blocked / 'releases.json'

    assert releases.save({'owner/repo': releases.Cached('v1', NOW)}, path) is False
    assert releases.load(path) == {}


def test_a_written_cache_says_it_wrote(tmp_path: Path) -> None:
    assert releases.save({'owner/repo': releases.Cached('v1', NOW)}, cache(tmp_path)) is True


# ─────────────────────────────────────────────────────────────────────────────
# Freshness
# ─────────────────────────────────────────────────────────────────────────────


def test_an_entry_inside_the_ttl_is_fresh() -> None:
    assert releases.Cached('v1', NOW - releases.TTL + dt.timedelta(minutes=1)).fresh(NOW)


def test_an_entry_older_than_the_ttl_is_not() -> None:
    assert not releases.Cached('v1', NOW - releases.TTL - dt.timedelta(minutes=1)).fresh(NOW)


def test_an_expired_entry_answers_nothing_rather_than_its_stale_value(tmp_path: Path) -> None:
    """The rule the whole module exists for: unmeasured is never `ok`. Returning
    the old version would report a tool current on evidence a day out of date."""
    wanted = releases.Wanted('owner/repo')
    entries = {wanted.key: releases.Cached('v1', NOW - releases.TTL - dt.timedelta(hours=1))}

    assert releases.current(wanted, entries, NOW) is None


def test_a_repo_never_asked_about_answers_nothing() -> None:
    assert releases.current(releases.Wanted('owner/repo'), {}, NOW) is None


# ─────────────────────────────────────────────────────────────────────────────
# The cache key
# ─────────────────────────────────────────────────────────────────────────────


def test_two_clis_in_one_monorepo_do_not_share_a_cache_entry() -> None:
    """Four declared releases are CLIs in repos that also release other things.
    Keying on the repo alone would have them overwrite each other's answer."""
    assert releases.Wanted('datapointchris/life', 'cli/').key != releases.Wanted('datapointchris/life').key


# ─────────────────────────────────────────────────────────────────────────────
# Refreshing
# ─────────────────────────────────────────────────────────────────────────────


@pytest.fixture
def answers(monkeypatch: pytest.MonkeyPatch) -> dict[tuple[str, str], str | tuple[str, str]]:
    """What each (repo, prefix) upstream says, keyed as `Wanted` keys it.

    A bare string is a repo offering no `ETag`. A `(version, etag)` pair is one that
    does, and it answers 304 whenever that same etag is offered back — which is the
    only way to write a test about revalidation without a socket.

    Both shapes are wanted rather than one: an entry written before etags were
    stored carries none, and a refresh has to keep working for it.
    """
    replies: dict[tuple[str, str], str | tuple[str, str]] = {}

    def newest(repo: str, prefix: str = '', etag: str = '', ceiling: str = '') -> github_release.Newest:
        reply = replies.get((repo, prefix))
        if reply is None:
            return github_release.Newest()
        version, published = reply if isinstance(reply, tuple) else (reply, '')
        if etag and etag == published:
            return github_release.Newest(etag=etag, unchanged=True)
        return github_release.Newest(version=version, etag=published)

    monkeypatch.setattr(releases.github_release, 'newest_version', newest)
    monkeypatch.setattr(releases.github_release, 'newest_tag', newest)
    return replies


def test_a_refresh_records_what_upstream_said_and_when(answers: dict) -> None:
    answers[('owner/repo', '')] = 'v2.0.0'

    entries = releases.refresh((releases.Wanted('owner/repo'),), {}, NOW)

    assert entries['owner/repo'] == releases.Cached('v2.0.0', NOW)


def test_a_refresh_passes_the_prefix_through(answers: dict) -> None:
    answers[('datapointchris/life', 'cli/')] = 'cli/1.4.0'

    entries = releases.refresh((releases.Wanted('datapointchris/life', 'cli/'),), {}, NOW)

    assert entries['datapointchris/life#cli/'].version == 'cli/1.4.0'


def test_a_repo_that_did_not_answer_keeps_its_previous_entry(answers: dict) -> None:
    """A failed request says nothing about whether the last answer was right.
    Dropping it turns one rate-limited refresh into "nothing is measurable"."""
    yesterday = NOW - dt.timedelta(days=1)
    existing = {'owner/repo': releases.Cached('v1.0.0', yesterday)}

    refreshed = releases.refreshed((releases.Wanted('owner/repo'),), existing, NOW)

    assert refreshed.entries['owner/repo'] == releases.Cached('v1.0.0', yesterday)
    assert refreshed.unanswered['owner/repo']


def test_refreshing_nothing_asks_nothing(answers: dict) -> None:
    answers[('owner/repo', '')] = 'v2.0.0'

    assert releases.refresh((), {'owner/repo': releases.Cached('v1', NOW)}, NOW) == {'owner/repo': releases.Cached('v1', NOW)}


def test_the_token_is_resolved_before_the_pool_opens(answers: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    """`functools.cache` releases its lock across the call it is filling, so every
    worker arriving before the first returns spawns its own `gh auth token`.

    Priming on this thread is the only place that can be one call, and it has to
    happen here rather than in the memo — which is why the assertion is about
    `refresh` and not about `github_token`. `tests/install/test_github_release.py`
    holds the measurement of what the memo does without it.
    """
    asked: list[str] = []

    def note() -> str:
        asked.append('gh')
        return ''

    monkeypatch.setattr(releases.github_release, 'github_token', note)
    answers[('owner/repo', '')] = 'v2.0.0'

    releases.refresh((releases.Wanted('owner/repo'),), {}, NOW)

    assert asked == ['gh']


def test_nothing_to_refresh_resolves_no_token(answers: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    """The priming sits below the empty guard, so a run with nothing declared
    spawns nothing — which is what `--entry` narrowing to an absent tool does."""
    asked: list[str] = []

    def note() -> str:
        asked.append('gh')
        return ''

    monkeypatch.setattr(releases.github_release, 'github_token', note)

    releases.refresh((), {}, NOW)

    assert asked == []


# ─────────────────────────────────────────────────────────────────────────────
# Revalidating with an ETag
# ─────────────────────────────────────────────────────────────────────────────


def test_a_new_answer_stores_the_etag_it_came_with(answers: dict) -> None:
    """Nothing revalidates on the first refresh. Storing the etag is what makes the
    second one cheap, so an entry that dropped it would never get there."""
    answers[('owner/repo', '')] = ('v2.0.0', 'W/"first"')

    entries = releases.refresh((releases.Wanted('owner/repo'),), {}, NOW)

    assert entries['owner/repo'] == releases.Cached('v2.0.0', NOW, etag='W/"first"')


def test_an_unchanged_answer_keeps_the_version_and_restamps_it(answers: dict) -> None:
    """A 304 sends no body, so the version can only come from what is already held —
    and that is exactly what the 304 asserted is still correct.

    `checked` moves because the answer was confirmed just now. Leaving it would have
    the entry expire against a TTL while being revalidated on every run, which is
    the cache paying for a request and getting no credit for it.
    """
    yesterday = NOW - dt.timedelta(days=1)
    answers[('owner/repo', '')] = ('v2.0.0', 'W/"same"')
    existing = {'owner/repo': releases.Cached('v1.0.0', yesterday, etag='W/"same"')}

    entries = releases.refresh((releases.Wanted('owner/repo'),), existing, NOW)

    assert entries['owner/repo'] == releases.Cached('v1.0.0', NOW, etag='W/"same"')


def test_a_changed_repo_answers_with_the_new_version_despite_the_offer(answers: dict) -> None:
    """The other half of the pair above, and the one the whole branch exists for. An
    etag that no longer matches is a release published since the last refresh."""
    answers[('owner/repo', '')] = ('v3.0.0', 'W/"second"')
    existing = {'owner/repo': releases.Cached('v1.0.0', NOW, etag='W/"first"')}

    entries = releases.refresh((releases.Wanted('owner/repo'),), existing, NOW)

    assert entries['owner/repo'] == releases.Cached('v3.0.0', NOW, etag='W/"second"')


def test_each_repo_is_asked_with_its_own_etag(monkeypatch: pytest.MonkeyPatch) -> None:
    """Offered per entry, never one etag for the run. Sending another repo's tag
    would have GitHub compare against a body from a different project, which cannot
    match and quietly costs the full response every time."""
    asked: dict[str, str] = {}

    def newest(repo: str, prefix: str = '', etag: str = '', ceiling: str = '') -> github_release.Newest:
        asked[repo] = etag
        return github_release.Newest(version='v9', etag='W/"x"')

    monkeypatch.setattr(releases.github_release, 'newest_version', newest)
    existing = {'owner/has': releases.Cached('v1', NOW, etag='W/"held"'), 'owner/none': releases.Cached('v1', NOW)}

    releases.refresh((releases.Wanted('owner/has'), releases.Wanted('owner/none')), existing, NOW)

    assert asked == {'owner/has': 'W/"held"', 'owner/none': ''}


def test_a_version_file_is_asked_in_place_of_any_repo_and_keyed_by_its_url(answers: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    channel = 'https://downloads.claude.ai/claude-code-releases/latest'
    asked: list[tuple[str, str]] = []

    def read(url: str, etag: str = '') -> github_release.Newest:
        asked.append((url, etag))
        return github_release.Newest(version='2.1.295', etag='"g"')

    monkeypatch.setattr(releases.github_release, 'newest_in_version_file', read)
    existing = {channel: releases.Cached('2.1.278', NOW, etag='"f"')}

    entries = releases.refresh((releases.Wanted('', version_file=channel),), existing, NOW)

    assert asked == [(channel, '"f"')]
    assert entries[channel] == releases.Cached('2.1.295', NOW, etag='"g"')


def test_a_crate_is_asked_in_place_of_any_repo_and_keyed_by_its_index_file(monkeypatch: pytest.MonkeyPatch) -> None:
    index = 'https://index.crates.io/br/oo/broot'
    asked: list[tuple[str, str]] = []

    def read(crate: str, etag: str = '') -> github_release.Newest:
        asked.append((crate, etag))
        return github_release.Newest(version='1.60.2', etag='"b"')

    monkeypatch.setattr(releases.crates_io, 'newest_version', read)
    existing = {index: releases.Cached('1.59.0', NOW, etag='"a"')}

    entries = releases.refresh((releases.Wanted('', crate='broot'),), existing, NOW)

    assert asked == [('broot', '"a"')]
    assert entries[index] == releases.Cached('1.60.2', NOW, etag='"b"')


def test_an_unmatched_repo_is_asked_unconditionally(monkeypatch: pytest.MonkeyPatch) -> None:
    """A repo with no entry has nothing to revalidate against, so it costs what it
    always did rather than being skipped."""
    asked: dict[str, str] = {}

    def newest(repo: str, prefix: str = '', etag: str = '', ceiling: str = '') -> github_release.Newest:
        asked[repo] = etag
        return github_release.Newest(version='v1', etag='W/"new"')

    monkeypatch.setattr(releases.github_release, 'newest_version', newest)

    entries = releases.refresh((releases.Wanted('owner/fresh'),), {}, NOW)

    assert asked == {'owner/fresh': ''}
    assert entries['owner/fresh'].version == 'v1'


def test_an_etag_survives_a_save_and_load(tmp_path: Path) -> None:
    path = cache(tmp_path)
    releases.save({'owner/repo': releases.Cached('v1.2.3', NOW, etag='W/"kept"')}, path)

    assert releases.load(path) == {'owner/repo': releases.Cached('v1.2.3', NOW, etag='W/"kept"')}


def test_a_cache_written_before_etags_reads_back_without_one(tmp_path: Path) -> None:
    """Every entry on every machine predates this field, and a cache that would not
    load is a cache that answers UNKNOWN for every declared release at once."""
    path = cache(tmp_path)
    path.write_text(json.dumps({'owner/repo': {'version': 'v1.2.3', 'checked': NOW.isoformat()}}))

    assert releases.load(path) == {'owner/repo': releases.Cached('v1.2.3', NOW, etag='')}


def test_an_entry_with_no_etag_is_written_without_the_key(tmp_path: Path) -> None:
    """A repo offering no `ETag` reads the same on disk as one nobody has asked."""
    path = cache(tmp_path)
    releases.save({'owner/repo': releases.Cached('v1.2.3', NOW)}, path)
    written = json.loads(path.read_text())['owner/repo']

    assert written['version'] == 'v1.2.3'
    assert 'etag' not in written


# ─────────────────────────────────────────────────────────────────────────────
# Whether the tag carries a uv.lock
# ─────────────────────────────────────────────────────────────────────────────

LOCKING = releases.Wanted('owner/tool', asks_lock=True)


@pytest.fixture
def lock_files(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, str]]:
    """Every tag carries a lock unless the test says otherwise, and every ask is recorded."""
    asked: list[tuple[str, str, str]] = []

    def carries(repo: str, ref: str, path: str) -> bool | None:
        asked.append((repo, ref, path))
        return True

    monkeypatch.setattr(releases.github_release, 'carries', carries)
    return asked


def test_a_new_release_records_whether_its_tag_carries_a_lock(answers: dict, lock_files: list) -> None:
    answers[('owner/tool', '')] = 'v2.0.0'

    entries = releases.refresh((LOCKING,), {}, NOW)

    assert entries['owner/tool'].locked is True
    assert lock_files == [('owner/tool', 'v2.0.0', 'uv.lock')]


def test_an_index_version_is_asked_for_its_lock_at_its_tag_in_the_lock_repo(monkeypatch: pytest.MonkeyPatch, lock_files: list) -> None:
    """The index serves 0.4.1 from the tag v0.4.1, and asking at 0.4.1 would read every lock as absent."""
    monkeypatch.setattr(releases.python_index, 'newest_version', lambda page, etag='': github_release.Newest(version='0.4.1'))
    wanted = releases.Wanted('', python_project='https://index.example/simple/tool/', lock_repo='owner/tool')

    entries = releases.refresh((wanted,), {}, NOW)

    assert entries[wanted.key].locked is True
    assert lock_files == [('owner/tool', 'v0.4.1', 'uv.lock')]


def test_an_unchanged_release_keeps_its_answer_without_asking_again(answers: dict, lock_files: list) -> None:
    """A tag's tree does not change, so asking on every refresh would spend the rate
    limit on an answer already held."""
    answers[('owner/tool', '')] = ('v2.0.0', 'W/"same"')
    existing = {'owner/tool': releases.Cached('v2.0.0', NOW - dt.timedelta(days=1), etag='W/"same"', locked=False)}

    entries = releases.refresh((LOCKING,), existing, NOW)

    assert entries['owner/tool'].locked is False
    assert lock_files == []


def test_the_same_version_without_an_etag_keeps_its_answer_too(answers: dict, lock_files: list) -> None:
    """A repo offering no `ETag` answers 200 every time. The version is what the
    answer is for, so the same version keeps it."""
    answers[('owner/tool', '')] = 'v2.0.0'
    existing = {'owner/tool': releases.Cached('v2.0.0', NOW - dt.timedelta(days=1), locked=False)}

    entries = releases.refresh((LOCKING,), existing, NOW)

    assert entries['owner/tool'].locked is False
    assert lock_files == []


def test_a_newer_release_asks_again(answers: dict, lock_files: list) -> None:
    answers[('owner/tool', '')] = 'v3.0.0'
    existing = {'owner/tool': releases.Cached('v2.0.0', NOW - dt.timedelta(days=1), locked=False)}

    entries = releases.refresh((LOCKING,), existing, NOW)

    assert entries['owner/tool'] == releases.Cached('v3.0.0', NOW, locked=True)


def test_an_entry_from_before_the_field_is_asked_on_its_next_refresh(answers: dict, lock_files: list) -> None:
    """An entry with no `locked` keeps its version until the tool's next release.
    Asking only on a new version would leave it unasked until then."""
    answers[('owner/tool', '')] = ('v2.0.0', 'W/"same"')
    existing = {'owner/tool': releases.Cached('v2.0.0', NOW, etag='W/"same"')}

    entries = releases.refresh((LOCKING,), existing, NOW)

    assert entries['owner/tool'].locked is True


def test_a_repo_that_does_not_ask_is_never_asked(answers: dict, lock_files: list) -> None:
    answers[('owner/repo', '')] = 'v2.0.0'

    entries = releases.refresh((releases.Wanted('owner/repo'),), {}, NOW)

    assert entries['owner/repo'].locked is None
    assert lock_files == []


def test_a_lock_answer_survives_a_save_and_load_and_an_unasked_one_writes_no_key(tmp_path: Path) -> None:
    path = cache(tmp_path)
    releases.save({'owner/a': releases.Cached('v1', NOW, locked=False), 'owner/b': releases.Cached('v1', NOW)}, path)

    assert releases.load(path) == {'owner/a': releases.Cached('v1', NOW, locked=False), 'owner/b': releases.Cached('v1', NOW)}
    assert 'locked' not in json.loads(path.read_text())['owner/b']
