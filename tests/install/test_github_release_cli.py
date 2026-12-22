"""What a version pin resolves to, and the by-hand door to the checksum rules.

`python -m dotfiles.github_release` is how the checksum rules are exercised without
running an install, and its exit codes are the interface, as `Verification` says at
the enum. Nothing in the package calls it, so only a test that comes in the way a
person does executes the dispatch.
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
from pathlib import Path

import pytest
from fake_upstreams import FakeUpstreams

from dotfiles import github_release
from dotfiles.github_release import Verification

REPO = 'owner/repo'
ASSET = 'demo-linux-x86_64.tar.gz'
PAYLOAD = b'#!/bin/sh\necho installed\n'
DIGEST = hashlib.sha256(PAYLOAD).hexdigest()
"""Computed here rather than through `sha256_of`, which is what these assert."""

HASHICORP = 'https://releases.hashicorp.com/demo/1.0/demo_SHA256SUMS'


def test_a_bare_pin_names_whichever_spelling_the_repo_published_and_nothing_else(upstreams: FakeUpstreams) -> None:
    """A pin is a version and never a tag. One release is spelled `v0.56.0` by
    lazygit, `0.8.30` by terraformer and `cli/v0.9.0` by the personal CLIs.

    A pin nothing published answers None. Naming the newest release instead would
    install something the machine did not ask for and report it as the pinned version.
    """
    for tag in ('v0.55.0', 'v0.56.0', '0.8.30', 'api/v2.0.0', 'cli/v0.9.0'):
        upstreams.publish_release(REPO, tag)
    upstreams.publish_release(REPO, 'v0.57.0', draft=True)

    resolved = {
        ('0.56.0', ''): 'v0.56.0',
        ('v0.56.0', ''): 'v0.56.0',
        ('0.8.30', ''): '0.8.30',
        ('0.9.0', 'cli/'): 'cli/v0.9.0',
        # The prefix is part of the question, in both directions.
        ('0.9.0', ''): None,
        ('0.56.0', 'cli/'): None,
        # Exact, never a start of: 0.8.30 must not answer for 0.8.3.
        ('0.8.3', ''): None,
        # Nobody outside the repo can download a draft.
        ('0.57.0', ''): None,
    }
    assert {pin: github_release.tag_for_version(REPO, *pin) for pin in resolved} == resolved


@pytest.fixture
def released(upstreams: FakeUpstreams, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """One release per state that verification tells apart, tagged for it, and the asset downloaded to the working directory."""
    asset = {ASSET: PAYLOAD}
    elsewhere = {'checksums.txt': b'aaaa  some-other-tool.tar.gz\n'}
    # ripgrep's Windows sidecars are CertUtil output, whose digest names no asset.
    certutil = {f'{ASSET}.sha256': f'SHA256 hash of {ASSET}:\r\n{DIGEST}\r\nCertUtil: completed successfully.\r\n'.encode()}
    upstreams.publish_release(REPO, 'cli/listed', digests=False, **asset)
    upstreams.publish_release(REPO, 'sidecar', digests=False, **asset, **certutil)
    upstreams.publish_release(REPO, 'other-bytes', **{ASSET: b'rebuilt since'})
    upstreams.publish_release(REPO, 'digest-only', checksums=False, **asset)
    upstreams.publish_release(REPO, 'omitted', **asset, **elsewhere)
    upstreams.publish_release(REPO, 'omitted-without-digest', digests=False, **asset, **elsewhere)
    upstreams.publish_release(REPO, 'nothing-to-check', checksums=False, digests=False, **asset)
    upstreams.publish_release(REPO, 'checksums-refused', **asset)
    upstreams.flaky[f'https://github.com/{REPO}/releases/download/checksums-refused/checksums.txt'] = 1
    upstreams.serve(f'https://api.github.com/repos/{REPO}/releases/tags/captive-portal', b'<html>Sign in</html>')
    upstreams.flaky[f'https://api.github.com/repos/{REPO}/releases/tags/no-route'] = 1
    upstreams.serve(HASHICORP, f'{DIGEST}  {ASSET}\n'.encode())
    upstreams.flaky[f'{HASHICORP}.no-route'] = 1
    upstreams.serve(f'{HASHICORP}.not-text', b'\xff')

    monkeypatch.chdir(tmp_path)
    Path(ASSET).write_bytes(PAYLOAD)
    Path('bundled.txt').write_text(f'{DIGEST}  {ASSET}\n')
    Path('stale.txt').write_text(f'{"0" * 64}  {ASSET}\n')
    Path('elsewhere.txt').write_bytes(elsewhere['checksums.txt'])


@pytest.mark.parametrize(
    ('source', 'outcome', 'kept'),
    [
        ([REPO, 'sidecar'], Verification.VERIFIED, True),
        # GitHub's own digest of the stored asset answers where the release's file cannot.
        ([REPO, 'digest-only'], Verification.VERIFIED, True),
        ([REPO, 'omitted'], Verification.VERIFIED, True),
        # Deleted, so a retry cannot extract bytes that already failed.
        ([REPO, 'other-bytes'], Verification.FAILED, False),
        ([REPO, 'nothing-to-check'], Verification.UNPUBLISHED, True),
        # Something is published, so this tool is one upstream fix from verifiable.
        ([REPO, 'omitted-without-digest'], Verification.UNLISTED, True),
        # An online install that GitHub refuses, or that has no route to it, learned nothing.
        # UNPUBLISHED is a fact that a declaration can accept, so it would install unverified.
        ([REPO, 'captive-portal'], Verification.UNREADABLE, True),
        ([REPO, 'never-released'], Verification.UNREADABLE, True),
        ([REPO, 'no-route'], Verification.UNREADABLE, True),
        # The release lists a checksums file that never arrived, so nothing was compared.
        ([REPO, 'checksums-refused'], Verification.FAILED, True),
        ([REPO], Verification.UNPUBLISHED, True),
        (['--bundle-checksums', 'bundled.txt'], Verification.VERIFIED, True),
        (['--bundle-checksums', 'stale.txt'], Verification.FAILED, False),
        # A bundle recording nothing for the asset falls through to its release.
        ([REPO, 'cli/listed', '--bundle-checksums', 'elsewhere.txt'], Verification.VERIFIED, True),
        (['--checksum-url', HASHICORP], Verification.VERIFIED, True),
        # The declaration named a file, so its absence is a broken declaration.
        (['--checksum-url', f'{HASHICORP}.gone'], Verification.FAILED, True),
        (['--checksum-url', f'{HASHICORP}.no-route'], Verification.FAILED, True),
        (['--checksum-url', f'{HASHICORP}.not-text'], Verification.FAILED, True),
    ],
    ids=lambda value: ' '.join(value).rpartition('/')[2] if isinstance(value, list) else '',
)
def test_verify_exits_with_what_it_established_and_prints_nothing(
    released: None, upstreams: FakeUpstreams, capsys: pytest.CaptureFixture[str], source: list[str], outcome: Verification, kept: bool
) -> None:
    code = github_release.main(['verify', ASSET, ASSET, *source])

    assert (code, Path(ASSET).exists()) == (outcome, kept)
    assert capsys.readouterr().out == '', 'the status is the whole answer, so a shell can `case` on it'
    api_calls = [request for request in upstreams.requests if request.url.host == 'api.github.com']
    assert len(api_calls) <= 1, 'GitHub limits these for a logged-out box, so downloading the checksums file spends none'


@pytest.mark.parametrize(
    ('argv', 'printed'),
    [
        # A nested module's tag keeps its slashes, so the tag is the rest of the path.
        (['parse-url', f'https://github.com/{REPO}/releases/download/cli/v0.9.0/life.tar.gz'], f'{REPO}|cli/v0.9.0\n'),
        # Not a GitHub release, so recording a checksum would claim a check that never happened.
        (['parse-url', 'https://releases.hashicorp.com/terraform/1.0/terraform.zip'], ''),
        (['checksum-for', 'bundled.txt', ASSET], f'{DIGEST}\n'),
        (['checksum-for', 'bundled.txt', 'some-other-tool.tar.gz'], ''),
        (['sha256', ASSET], f'{DIGEST}\n'),
    ],
    ids=['release-url', 'other-url', 'listed', 'unlisted', 'sha256'],
)
def test_a_lookup_prints_its_answer_or_nothing_and_succeeds_either_way(
    released: None, capsys: pytest.CaptureFixture[str], argv: list[str], printed: str
) -> None:
    """A shell reads each through `$(...)`, so a miss is an empty string and never a status."""
    assert github_release.main(argv) == 0
    assert capsys.readouterr().out == printed


def test_a_call_naming_no_verb_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    """`sha256` is the fallthrough of the dispatch, so a missing verb would reach it."""
    with pytest.raises(SystemExit) as refused:
        github_release.main([])

    assert refused.value.code == 2


def test_the_module_run_by_hand_leaves_the_shell_the_outcome_as_its_status(released: None) -> None:
    """In a subprocess, because `sys.exit(main())` is the line that reaches a shell's `$?`."""
    argv = ['verify', ASSET, ASSET, '--bundle-checksums', 'stale.txt']

    answered = subprocess.run([sys.executable, '-m', 'dotfiles.github_release', *argv], capture_output=True, text=True, check=False)

    assert answered.returncode == Verification.FAILED
