"""The download cache, which decides what bytes a bundle is built out of.

Every fault here is silent. A build whose cache serves the wrong bytes prints the same lines as
one that serves the right ones, and the box that finds out is the one with no network to check
against. So the files, digests, clocks and permissions are real, and only the host is `upstreams`.
"""

from __future__ import annotations

import datetime as dt
import os
from collections.abc import Callable
from pathlib import Path

import pytest
from fake_upstreams import API
from fake_upstreams import FakeUpstreams
from fake_upstreams import sha256

from dotfiles import create_bundle
from dotfiles import github_release
from dotfiles.create_bundle import VERDICT_UNPUBLISHED
from dotfiles.create_bundle import VERDICT_VERIFIED
from dotfiles.create_bundle import BundleAsset
from dotfiles.create_bundle import BundleError
from dotfiles.create_bundle import DownloadCache

REPO, TAG, NAME = 'sharkdp/fd', 'v10.2.0', 'fd-v10.2.0-x86_64-unknown-linux-gnu.tar.gz'
ASSET = create_bundle.github_asset(REPO, TAG, NAME)
CHECKSUMS_URL = f'https://github.com/{REPO}/releases/download/{TAG}/checksums.txt'

PAYLOAD = b'the bytes upstream serves now'
STALE = b'the bytes an earlier build wrote'
RECORDED = [f'{sha256(PAYLOAD)}  {NAME}']

permissions_apply = pytest.mark.skipif(os.geteuid() == 0, reason='root writes through every permission bit')

Build = Callable[[DownloadCache], list[str]]


@pytest.fixture
def staged(home: Path, tmp_path: Path) -> Path:
    return tmp_path / 'staging' / NAME


@pytest.fixture
def build(home: Path, tmp_path: Path) -> Build:
    """Stage and verify `ASSET` as a build does, and answer the lines its `checksums.txt` would hold."""

    def run(cache: DownloadCache) -> list[str]:
        bundle = create_bundle.Bundle(tmp_path / 'bundle', 'linux', 'x86_64', 'box', dt.datetime.now(dt.UTC))
        staged = bundle.binaries / NAME
        cache.fetch(ASSET, staged, 'fd')
        assert staged.read_bytes() == PAYLOAD
        create_bundle.verify_against_upstream(bundle, cache, staged, ASSET)
        return bundle.checksums

    return run


def hold(cache: DownloadCache, asset: BundleAsset = ASSET, *, describing: bytes | None = STALE, days: float = 0) -> Path:
    """Leave `STALE` in the cache with a verdict and the digest of `describing`, and answer where its bytes are."""
    stored, digest, verdict = cache.entry_files(asset)
    stored.parent.mkdir(parents=True)
    stored.write_bytes(STALE)
    if describing is not None:
        digest.write_text(f'{sha256(describing)}\n')
    verdict.write_text(f'{VERDICT_VERIFIED}\n')
    used = dt.datetime.now().timestamp() - days * 86400
    for path in stored.parent.iterdir():
        os.utime(path, (used, used))
    return stored


@pytest.mark.parametrize('describing', [None, PAYLOAD], ids=['no digest', 'a digest of other bytes'])
def test_an_entry_its_digest_does_not_vouch_for_is_replaced_whole(
    describing: bytes | None, upstreams: FakeUpstreams, staged: Path, tmp_path: Path
) -> None:
    """The staged copy is the build's to repackage and delete, so the entry is neither moved out nor linked to.

    The entry is replaced through a rename. An interrupted build would otherwise leave a cut file
    that a later one reads as complete. The verdict on replaced bytes says nothing about the new ones.
    """
    upstreams.serve(ASSET.url, PAYLOAD)
    cache = DownloadCache(enabled=True)
    stored = hold(cache, describing=describing)
    before = tmp_path / 'the-file-that-was-there'
    os.link(stored, before)

    cache.fetch(ASSET, staged, 'fd')

    assert staged.read_bytes() == PAYLOAD
    assert before.read_bytes() == STALE
    assert cache.status(ASSET) is None
    staged.write_bytes(b'repackaged')
    staged.unlink()
    cache.fetch(ASSET, staged, 'fd')
    assert staged.read_bytes() == PAYLOAD
    assert (cache.hits, cache.downloads, len(upstreams.asked)) == (1, 1, 1)
    assert set(stored.parent.iterdir()) == set(cache.entry_files(ASSET)[:2])


@permissions_apply
def test_an_entry_that_cannot_be_written_is_a_slow_build_rather_than_a_failed_one(
    upstreams: FakeUpstreams, staged: Path, caplog: pytest.LogCaptureFixture
) -> None:
    upstreams.serve(ASSET.url, PAYLOAD)
    cache = DownloadCache(enabled=True)
    stored = hold(cache, describing=PAYLOAD)
    cache.status_file(ASSET).chmod(0o444)
    stored.parent.chmod(0o555)
    try:
        cache.fetch(ASSET, staged, 'fd')
        cache.remember_status(ASSET, VERDICT_VERIFIED)
    finally:
        stored.parent.chmod(0o755)

    assert staged.read_bytes() == PAYLOAD
    for refused in ('evict', 'drop the stale checksum verdict', 'cache', 'record the checksum verdict'):
        assert f'could not {refused}' in caplog.text


@pytest.mark.parametrize(
    ('in_the_way', 'says'),
    [
        pytest.param('.', 'could not open the download cache', id='the root'),
        pytest.param('github', 'could not cache', id='the directory of the entry'),
    ],
)
def test_a_cache_with_nowhere_to_write_warns_once(
    in_the_way: str, says: str, upstreams: FakeUpstreams, staged: Path, caplog: pytest.LogCaptureFixture
) -> None:
    upstreams.serve(ASSET.url, PAYLOAD)
    blocked = create_bundle.cache_root() / in_the_way
    blocked.parent.mkdir(parents=True)
    blocked.write_text('a file where a directory goes')

    DownloadCache(enabled=True).fetch(ASSET, staged, 'fd')

    assert staged.read_bytes() == PAYLOAD
    [warning] = [record.message for record in caplog.records if record.levelname == 'WARNING']
    assert says in warning


@permissions_apply
def test_a_hit_that_cannot_restamp_its_entry_serves_the_bytes_and_says_so(
    upstreams: FakeUpstreams, staged: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A file's owner may always restamp it, so the refusal comes from a file that root owns."""
    cache = DownloadCache(enabled=True)
    hold(cache)
    cache.status_file(ASSET).unlink()
    cache.status_file(ASSET).symlink_to('/')

    cache.fetch(ASSET, staged, 'fd')

    assert staged.read_bytes() == STALE
    assert 'could not refresh the cache entry' in caplog.text


@permissions_apply
def test_the_sweep_drops_what_no_build_used_for_ninety_days_and_passes_over_what_it_cannot(
    upstreams: FakeUpstreams, staged: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A hit counts as use for the whole entry, or a tool that never changes ages out because the cache kept working."""
    cache = DownloadCache(enabled=True)
    used_today = create_bundle.github_asset('kept/used-today', TAG, NAME)
    hold(cache, used_today, days=91)
    cache.fetch(used_today, staged, 'fd')
    recent = hold(cache, create_bundle.github_asset('kept/recent', TAG, NAME), days=89)
    superseded = hold(cache, create_bundle.github_asset('superseded/tool', TAG, NAME), days=91)
    swept_first = hold(cache, create_bundle.github_asset('unwritable/tool', TAG, NAME), days=91)
    swept_first.parent.chmod(0o555)
    try:
        cache.prune()
    finally:
        swept_first.parent.chmod(0o755)

    assert cache.status(used_today) == VERDICT_VERIFIED
    assert len(list(recent.parent.iterdir())) == 3
    assert not superseded.parents[1].exists()
    assert swept_first.exists()
    assert 'could not sweep' in caplog.text


@pytest.mark.parametrize('lost', ['bytes', 'digest'])
def test_a_verdict_is_trusted_only_beside_the_bytes_and_the_digest_it_describes(lost: str, home: Path) -> None:
    """The next fetch writes a new digest, and a surviving verdict would call it checked."""
    cache = DownloadCache(enabled=True)
    stored = hold(cache)
    assert (cache.status(ASSET), cache.recorded_digest(ASSET)) == (VERDICT_VERIFIED, sha256(STALE))

    (stored if lost == 'bytes' else cache.digest_file(ASSET)).unlink()

    assert cache.status(ASSET) is None
    assert cache.recorded_digest(ASSET) == (None if lost == 'digest' else sha256(STALE))


def test_a_disabled_cache_reads_nothing_and_writes_nothing(upstreams: FakeUpstreams, staged: Path) -> None:
    upstreams.serve(ASSET.url, PAYLOAD)
    disabled = DownloadCache(enabled=False)
    disabled.fetch(ASSET, staged, 'fd')
    assert not create_bundle.cache_root().exists()

    enabled = DownloadCache(enabled=True)
    stored = hold(enabled)
    disabled.fetch(ASSET, staged, 'fd')
    disabled.remember_status(ASSET, VERDICT_UNPUBLISHED)

    assert (staged.read_bytes(), disabled.status(ASSET)) == (PAYLOAD, None)
    assert (stored.read_bytes(), enabled.status(ASSET)) == (STALE, VERDICT_VERIFIED)


def test_a_checked_asset_is_recorded_and_asked_about_again_only_once_its_bytes_are_new(upstreams: FakeUpstreams, build: Build) -> None:
    upstreams.publish_release(REPO, TAG, checksums=False, **{NAME: PAYLOAD})
    cache = DownloadCache(enabled=True)
    assert build(cache) == RECORDED

    upstreams.asked.clear()
    assert build(cache) == RECORDED
    assert upstreams.asked == []

    cache.entry_files(ASSET)[0].unlink()
    assert build(cache) == RECORDED
    assert any(API in url for url in upstreams.asked)


@pytest.mark.parametrize('published', [{}, {'checksums.txt': b'0000  another\n'}], ids=['no checksums file', 'a file that omits it'])
def test_an_asset_with_no_published_checksum_is_never_recorded_and_said_on_every_build(
    published: dict[str, bytes], upstreams: FakeUpstreams, build: Build, caplog: pytest.LogCaptureFixture
) -> None:
    """The answer is about the release rather than the bytes, so a new download does not ask for it again."""
    upstreams.publish_release(REPO, TAG, checksums=False, digests=False, **published, **{NAME: PAYLOAD})
    cache = DownloadCache(enabled=True)
    assert build(cache) == []
    assert 'none recorded' in caplog.text

    for lost in (None, cache.entry_files(ASSET)[0]):
        if lost:
            lost.unlink()
        upstreams.asked.clear()
        caplog.clear()
        assert build(cache) == []
        assert 'staged unverified' in caplog.text
        assert not any(API in url for url in upstreams.asked)


@pytest.mark.parametrize(
    ('broken', 'says'),
    [
        pytest.param('tampered', 'Checksum mismatch', id='a digest that does not match'),
        pytest.param('not text', 'Failed to download checksums.txt', id='a checksums file that is not text'),
    ],
)
def test_bytes_nothing_vouches_for_are_refused_and_carry_no_verdict_into_the_next_build(
    broken: str, says: str, upstreams: FakeUpstreams, build: Build
) -> None:
    """Only a mismatch evicts the bytes. A checksums file nobody can read says nothing about them."""
    if broken == 'tampered':
        upstreams.tampered.add(NAME)
    upstreams.publish_release(REPO, TAG, digests=False, **{NAME: PAYLOAD})
    if broken == 'not text':
        upstreams.serve(CHECKSUMS_URL, b'\xff')
    cache = DownloadCache(enabled=True)

    with pytest.raises(BundleError, match=says):
        build(cache)

    kept = [path for path in cache.entry_files(ASSET) if path.exists()]
    assert kept == ([] if broken == 'tampered' else [*cache.entry_files(ASSET)[:2]])


def test_a_private_release_is_bundled_and_verified_through_the_asset_api(
    upstreams: FakeUpstreams, build: Build, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A private repo's browser URL is a 404 whatever credential it is sent."""
    upstreams.private.add(REPO)
    upstreams.publish_release(REPO, TAG, digests=False, **{NAME: PAYLOAD})
    cache = DownloadCache(enabled=True)
    with pytest.raises(BundleError, match='no GitHub token is available'):
        build(cache)

    monkeypatch.setenv('GITHUB_TOKEN', 'a-token')
    github_release.github_token.cache_clear()
    assert build(cache) == RECORDED

    endpoint = next(url for url in upstreams.asked if '/releases/assets/' in url)
    upstreams.flaky[endpoint] = 1
    cache.entry_files(ASSET)[0].unlink()
    with pytest.raises(BundleError, match='the asset API said .*reset'):
        build(cache)


URL = 'https://files.example/pool/fd'


@pytest.mark.parametrize(
    ('refusal', 'arrives'),
    [
        pytest.param('two resets', True, id='two resets'),
        pytest.param('502', False, id='502'),
        pytest.param('unwritable', False, id='a destination that cannot be written'),
    ],
)
def test_a_download_another_try_can_pass_is_asked_for_three_times(
    refusal: str, arrives: bool, upstreams: FakeUpstreams, staged: Path
) -> None:
    upstreams.serve(URL, PAYLOAD)
    if refusal == 'two resets':
        upstreams.flaky[URL] = 2
    elif refusal == '502':
        upstreams.failing.add('files.example')
    elif refusal == 'unwritable':
        staged.mkdir(parents=True)

    if arrives:
        create_bundle.download(URL, staged)
        assert staged.read_bytes() == PAYLOAD
    else:
        with pytest.raises(BundleError, match=f'Failed to download {URL}'):
            create_bundle.download(URL, staged)
        assert not staged.is_file()
    assert upstreams.asked.count(URL) == 3


def test_a_version_the_build_cannot_read_ends_the_build(upstreams: FakeUpstreams) -> None:
    with pytest.raises(BundleError, match=f'Could not fetch version for {REPO}'):
        create_bundle.fetch_latest_version(REPO)
    upstreams.publish_release(REPO, TAG)
    assert create_bundle.fetch_latest_version(REPO) == TAG
    upstreams.failing.add(API)
    with pytest.raises(BundleError):
        create_bundle.fetch_latest_version(REPO)
