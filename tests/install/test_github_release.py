"""What a GitHub release says, read through `github_release.py`: its versions, its checksums, and who is asking.

The checksum rules are shared by the offline bundler and the live install, so a
divergence would mean a bundle verifying differently from the machine it lands on.
`test_github_release_cli.py` holds the pins and the verification built on them.
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fake_upstreams import FakeUpstreams
from spies import executable

from dotfiles import github_release
from dotfiles.github_release import Newest

REPO = 'owner/repo'
API = f'https://api.github.com/repos/{REPO}'
CHANNEL = 'https://downloads.claude.ai/claude-code-releases/latest'


@pytest.mark.parametrize(
    ('published', 'chosen'),
    [
        pytest.param(['checksums.txt', 'tool.tar.gz.sha256sum.txt'], 'tool.tar.gz.sha256sum.txt', id='sidecar'),
        pytest.param(['tool.tar.gz', 'SHA256SUMS'], 'SHA256SUMS', id='coreutils-name'),
        # tflint publishes the first two beside its checksums file, and either would
        # compare the asset against a signature.
        pytest.param(
            ['checksums.txt.keyless.sig', 'checksums.txt.pem', 'checksums.txt', 'checksums.txt.asc'],
            'checksums.txt',
            id='signed-beside-plain',
        ),
        pytest.param(['checksums.json', 'checksums.txt-bsd'], None, id='nothing-readable'),
        # syncthing publishes only the clearsigned form, whose digests are readable.
        pytest.param(['tool.tar.gz.asc', 'sha1sum.txt.asc', 'sha256sum.txt.asc'], 'sha256sum.txt.asc', id='clearsigned-only'),
        # A detached signature over one tarball, whose stem is an asset's name.
        pytest.param(['tool.tar.gz', 'tool.tar.gz.asc'], None, id='detached-signature'),
    ],
)
def test_the_checksums_file_is_the_one_that_can_vouch_for_the_asset(published: list[str], chosen: str | None) -> None:
    assert github_release.select_checksum_asset(published, 'tool.tar.gz') == chosen


@pytest.mark.parametrize(
    ('text', 'digest'),
    [
        pytest.param('abc123  other.tar.gz\ndef456 *Tool.tar.gz\n', 'def456', id='binary-marker'),
        # `sha256sum ./*.tar.gz` in CI records a path for an asset published without one.
        pytest.param('abc123  ./other.tar.gz\ndef456  ./Tool.tar.gz\n', 'def456', id='leading-path'),
        pytest.param('abc123  ./Tool.tar.gz\ndef456  Tool.tar.gz\n', 'def456', id='exact-over-path'),
        # GitHub resolves an asset's case, so lazygit's `Linux` downloaded against a recorded `linux`.
        pytest.param('def456  tool.tar.gz\n', 'def456', id='case'),
        pytest.param(f'{"a" * 64}\n', 'a' * 64, id='bare-and-alone'),
        # In a combined file a bare digest names no asset, so it could belong to any.
        pytest.param(f'{"a" * 64}\nabc123  other.tar.gz\n', None, id='bare-in-a-combined-file'),
    ],
)
def test_a_digest_is_read_only_off_a_line_that_names_the_asset(text: str, digest: str | None) -> None:
    assert github_release.checksum_for_asset(text, 'Tool.tar.gz') == digest


def test_two_runs_stage_the_checksums_file_at_different_paths_and_leave_neither(
    upstreams: FakeUpstreams, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A path that every run shares can be planted with a symlink for the write to follow.

    A stale file another user owns is the quieter half. The write raises, and every
    install of that tool then fails with a message blaming the network.

    The repo is private, so the file arrives only through the REST asset endpoint.
    """
    monkeypatch.setenv('GITHUB_TOKEN', 'ghp_synthetic')
    upstreams.private.add(REPO)
    upstreams.publish_release(REPO, 'v1.0.0', digests=False, **{'tool.tar.gz': b'payload'})
    payload = tmp_path / 'tool.tar.gz'
    payload.write_bytes(b'payload')
    staged: list[Path] = []
    write_bytes = Path.write_bytes

    def recording(path: Path, body: bytes) -> int:
        staged.append(path)
        return write_bytes(path, body)

    monkeypatch.setattr(Path, 'write_bytes', recording)

    outcomes = [github_release.verify_release_checksum(payload, payload.name, REPO, 'v1.0.0') for _ in range(2)]

    assert outcomes == [github_release.Verification.VERIFIED] * 2
    assert len(set(staged)) == 2
    assert not [path for path in staged if path.parent.exists()]


def test_the_newest_version_is_the_highest_release_one_component_can_install(upstreams: FakeUpstreams) -> None:
    """A repo can release several components, and `releases/latest` there names whichever
    shipped last, so `tag_prefix` picks one.

    The listing also carries what that endpoint leaves out: drafts and pre-releases.
    Its order is not reliably newest first, so `cli/v0.9.1` can arrive ahead of `cli/v0.10.0`.
    """
    for tag in ('cli/v0.9.1', 'cli/v0.10.0', 'api/v2.0.0'):
        upstreams.publish_release(REPO, tag)
    upstreams.publish_release(REPO, 'cli/v0.10.1-rc1', prerelease=True)
    upstreams.publish_release(REPO, 'cli/v0.11.0', draft=True)
    for tag in ('v0.49.2', 'v0.50.0', 'v0.51.0'):
        upstreams.publish_release('owner/held-back', tag)

    newest = {
        (REPO, '', ''): 'api/v2.0.0',
        (REPO, 'cli/', ''): 'cli/v0.10.0',
        (REPO, 'tui/', ''): None,
        ('owner/held-back', '', '0.50'): 'v0.50.0',
        ('owner/never-released', '', ''): None,
    }
    assert {question: github_release.latest_version(*question) for question in newest} == newest


def test_the_newest_tag_is_the_greatest_final_version_on_the_page(upstreams: FakeUpstreams) -> None:
    """`git/git` and `aws/aws-cli` tag every build and publish no release.

    git tags `v2.57.0-rc0` weeks ahead of `v2.57.0`, and both parse as 2.57.0.
    """
    upstreams.publish_tags('git/git', 'nightly', 'v2.57.0-rc0', 'v2.56.0', 'v2.10.0', 'v2.9.5')
    upstreams.publish_tags(REPO, 'api/9.0.0', 'cli/1.10.0', 'cli/1.2.0')

    assert github_release.latest_tag('git/git') == 'v2.56.0'
    assert github_release.latest_tag(REPO, 'cli/') == 'cli/1.10.0'


def no_route(upstreams: FakeUpstreams) -> None:
    upstreams.down.add('api.github.com')


def a_renamed_repo(_upstreams: FakeUpstreams) -> None:
    """Nothing is published, so every endpoint answers 404."""


def a_captive_portal(upstreams: FakeUpstreams) -> None:
    for page in ('releases?per_page=100', 'tags?per_page=100'):
        upstreams.serve(f'{API}/{page}', b'<html><title>Sign in to continue</title></html>')


@pytest.mark.parametrize(
    ('arrange', 'reached', 'cause'),
    [(no_route, False, 'no route to host'), (a_renamed_repo, True, '404'), (a_captive_portal, True, 'Expecting value')],
)
def test_a_listing_that_could_not_be_read_is_never_a_repo_that_published_nothing(
    upstreams: FakeUpstreams, arrange: Callable[[FakeUpstreams], None], reached: bool, cause: str
) -> None:
    """Read as nothing published, a refused minute installs a git tool from the bare
    repo, and sends whoever reads a pin's refusal to correct a version that was right.

    `reached` picks the remedy: a service that refused is waited out or signed in to,
    and bytes that never arrived are a proxy, a firewall or no route.
    """
    arrange(upstreams)

    for read in (github_release.latest_version, github_release.tag_for_version):
        with pytest.raises(github_release.Unreadable, match=REPO) as refused:
            read(REPO, 'cli/')
        assert refused.value.reached is reached
        assert cause in str(refused.value)
    for revalidate in (github_release.newest_version, github_release.newest_tag):
        answer = revalidate(REPO, 'cli/')
        assert (answer.version, answer.unchanged) == (None, False)
        assert answer.failure
    assert github_release.latest_tag(REPO) is None


def test_a_spent_rate_limit_is_answered_by_whether_the_box_is_logged_in(upstreams: FakeUpstreams, monkeypatch: pytest.MonkeyPatch) -> None:
    """One full run can spend the anonymous limit, and logging in lifts it. A box that
    is logged in already can only wait, so the two are told different things.

    `releases/latest` says a repo published nothing with a 404, so its 403 is not that.
    """
    upstreams.rate_limit_spent = True

    with pytest.raises(github_release.Unreadable):
        github_release.latest_version(REPO)
    logged_out = github_release.newest_version(REPO).failure
    monkeypatch.setenv('GITHUB_TOKEN', 'ghp_synthetic')
    github_release.github_token.cache_clear()
    logged_in = github_release.newest_version(REPO).failure

    assert logged_out and logged_in
    assert logged_out != logged_in


@pytest.mark.parametrize(
    ('read', 'newest'),
    [
        pytest.param(lambda etag: github_release.newest_version(REPO, 'cli/', etag), 'cli/v1.2.3', id='release'),
        pytest.param(lambda etag: github_release.newest_tag(REPO, 'cli/', etag), 'cli/v1.2.3', id='tag'),
        pytest.param(lambda etag: github_release.newest_in_version_file(CHANNEL, etag), '1.2.3', id='version-file'),
    ],
)
def test_a_version_read_again_is_unchanged_until_it_cannot_be_reached(
    upstreams: FakeUpstreams, read: Callable[[str], Newest], newest: str
) -> None:
    """GitHub does not bill a 304, which is what fits a refresh inside an anonymous hour.

    Only an unchanged answer may restamp the cached entry. A failure read as one would
    keep the entry fresh forever with nothing having confirmed it.
    """
    upstreams.publish_release(REPO, 'cli/v1.2.3')
    upstreams.publish_release(REPO, 'api/v9.0.0')
    upstreams.serve(CHANNEL, b'1.2.3\n')

    first = read('')
    again = read(first.etag)
    host = upstreams.requests[0].url.host
    upstreams.down.add(host)
    unreachable = read(first.etag)

    assert first.version == newest
    assert 'if-none-match' not in upstreams.requests[0].headers
    assert again == Newest(etag=first.etag, unchanged=True)
    assert (unreachable.version, unreachable.unchanged) == (None, False)
    assert host in unreachable.failure


def test_a_page_that_mentions_a_version_is_not_a_version_file(upstreams: FakeUpstreams) -> None:
    """What downloads.claude.ai serves in a region it does not support."""
    upstreams.serve(CHANNEL, b'<html><p>Claude Code 2.1.295 is unavailable</p></html>')

    answer = github_release.newest_in_version_file(CHANNEL)

    assert answer.version is None
    assert answer.failure


def test_a_file_is_present_absent_or_unknown_at_a_ref(upstreams: FakeUpstreams) -> None:
    """The answer is kept per tag, so a rate limit read as "no lock" would hide an
    unlocked install until the tool's next release."""
    upstreams.serve(f'{API}/contents/uv.lock?ref=cli%2Fv1.0.0', b'a megabyte of pins')

    assert github_release.carries(REPO, 'cli/v1.0.0', 'uv.lock') is True
    assert github_release.carries(REPO, 'cli/v0.9.0', 'uv.lock') is False
    assert {request.method for request in upstreams.requests} == {'HEAD'}
    upstreams.rate_limit_spent = True
    assert github_release.carries(REPO, 'cli/v1.0.0', 'uv.lock') is None
    upstreams.failing.add('api.github.com')
    assert github_release.carries(REPO, 'cli/v1.0.0', 'uv.lock') is None
    upstreams.down.add('api.github.com')
    assert github_release.carries(REPO, 'cli/v1.0.0', 'uv.lock') is None


def gh_logged_in(fake_bin: Path, spawned: Path) -> None:
    """A `gh` slow enough that threads asking at once would each start one."""
    executable(fake_bin, 'gh', f'#!/bin/sh\necho "$*" >> {spawned}\nsleep 0.02\necho ghp_from_gh\n')


def test_concurrent_requests_ask_gh_once_between_them(fake_bin: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`functools.cache` releases its lock across the call it is filling, so threads
    that arrive together each start a `gh`. The first call here is the priming that
    `releases.refresh` does before it opens its pool.
    """
    monkeypatch.delenv('GITHUB_TOKEN', raising=False)
    gh_logged_in(fake_bin, tmp_path / 'spawned')

    github_release.github_token()
    with ThreadPoolExecutor(max_workers=16) as pool:
        answers = set(pool.map(lambda _: github_release.github_token(), range(73)))

    assert answers == {'ghp_from_gh'}
    assert (tmp_path / 'spawned').read_text().splitlines() == ['auth token']


def test_the_variable_outranks_gh_and_a_logged_out_gh_is_no_token(fake_bin: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    gh_logged_in(fake_bin, tmp_path / 'spawned')
    monkeypatch.setenv('GITHUB_TOKEN', 'ghp_from_the_environment')

    assert github_release.github_token() == 'ghp_from_the_environment'
    assert not (tmp_path / 'spawned').exists()

    monkeypatch.delenv('GITHUB_TOKEN')
    github_release.github_token.cache_clear()
    executable(fake_bin, 'gh', '#!/bin/sh\nexit 1\n')

    assert github_release.github_token() is None


def test_a_token_goes_to_github_and_to_no_other_host(upstreams: FakeUpstreams, monkeypatch: pytest.MonkeyPatch) -> None:
    """S3 answers a bearer token it does not know with a 400, and a host whose name
    only resembles GitHub's would keep it.

    The browser URL redirects to the asset CDN, which is S3 behind a signed URL.
    """
    monkeypatch.setenv('GITHUB_TOKEN', 'ghp_synthetic')
    upstreams.publish_release(REPO, 'v1.0.0', **{'tool.tar.gz': b'payload'})
    ours = [f'{API}/releases/latest', f'https://github.com/{REPO}/releases/download/v1.0.0/tool.tar.gz']
    others = [
        'https://objects.githubusercontent.com/signed',
        'https://s3.amazonaws.com/mountpoint-s3-release/latest/x86_64/mount-s3.tar.gz',
        'https://github.com.evil.test/tool',
        'https://notgithub.com/tool',
    ]
    for url in others:
        upstreams.serve(url, b'')

    for url in (*ours, *others):
        github_release.request(url)

    assert [str(request.url) for request in upstreams.requests if 'authorization' in request.headers] == ours
