"""The install engine: a declared GitHub release, from its tag to a supervised binary on PATH.

One made-up release named `demo` goes in the real tables, because every real entry there is
held to what its own release publishes. GitHub answers from `upstreams`, so a download, its
redirect and its checksum are real ones. A staged bundle answers the offline half.
"""

from __future__ import annotations

import dataclasses as dc
import gzip
import io
import plistlib
import random
import stat
import tarfile
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import spies
from fake_upstreams import API
from fake_upstreams import CHECKSUMS
from fake_upstreams import FakeUpstreams
from fake_upstreams import sha256

from dotfiles import archives
from dotfiles import catalog
from dotfiles import downloads
from dotfiles import github_release
from dotfiles import providers
from dotfiles.coordinates import Arch
from dotfiles.coordinates import OSFamily
from dotfiles.coordinates import Target
from dotfiles.providers import Kind
from dotfiles.providers import ghrelease
from dotfiles.providers import releases
from dotfiles.providers.releases import Archive
from dotfiles.providers.releases import Companion
from dotfiles.providers.releases import LaunchAgent
from dotfiles.providers.releases import ReleaseArtifact
from dotfiles.providers.releases import UserUnit

LINUX = Target(OSFamily.LINUX, Arch.X86_64)
DARWIN = Target(OSFamily.DARWIN, Arch.ARM64)
REPO = 'someone/demo'
TAG = 'v1.2.3'
URL = f'https://github.com/{REPO}/releases/download/{TAG}/demo'
PAYLOAD = b'#!/bin/sh\necho installed\n'
RAW = ReleaseArtifact('demo', Archive.RAW)
UNIT = 'etc/linux-systemd/user/demo.service'
WITH_UNIT = ReleaseArtifact('demo.tar.gz', Archive.TARBALL, path='demo', unit=UNIT)
TREE = ReleaseArtifact('demo.tar.gz', Archive.TARBALL, path='demo-linux/bin/demo', tree=True)
COMPANION = Companion('demo-tmux', 'https://raw.example/{tag}/demo-tmux')
AGENT = LaunchAgent('com.example.demo', ('serve', f'--home={releases.HOME}/demo'))
AUTHORED = UserUnit('demo.service', 'demo', ('run', f'--state={releases.HOME}/.local/state/demo'))

Declare = Callable[..., catalog.GithubRelease]


@pytest.fixture
def declare(monkeypatch: pytest.MonkeyPatch) -> Declare:
    """Put `demo` in the tables for one test, and answer the `packages.yml` row that names it."""

    def declared(asset: ReleaseArtifact = RAW, **row: Any) -> catalog.GithubRelease:
        tables: dict[str, dict[str, Any]] = {'companions': releases.COMPANIONS, 'agent': releases.AGENTS, 'authored': releases.UNITS}
        monkeypatch.setitem(releases.ASSETS, 'demo', lambda _tag, _target: asset)
        for name in tables.keys() & row.keys():
            monkeypatch.setitem(tables[name], 'demo', row.pop(name))
        return catalog.GithubRelease(name='demo', repo=REPO, **row)

    return declared


@pytest.fixture
def staging(home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The directory an offline box unpacks its bundles into."""
    root = home / 'staged'
    monkeypatch.setenv('DOTFILES_BUNDLE', str(root))
    return root


def staged_bundle(staging: Path, files: dict[str, bytes], *, digested: bytes | None = None, day: str = '20260814') -> Path:
    """One unpacked bundle holding `files`, with `demo` at `TAG` where it holds that and a digest where one is given."""
    root = staging / f'dotfiles-offline-v{day}T190203Z-box-linux-x86_64'
    (root / 'binaries').mkdir(parents=True)
    for name, body in files.items():
        (root / 'binaries' / name).write_bytes(body)
    (root / providers.MANIFEST).write_text(f'binary|demo|{TAG}|demo\n' if 'demo' in files else '')
    if digested is not None:
        (root / ghrelease.BUNDLE_CHECKSUMS).write_text(f'{sha256(digested)}  demo\n')
    return root


def tarball(**members: bytes) -> bytes:
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode='w:gz') as archive:
        for name, body in members.items():
            described = tarfile.TarInfo(name)
            described.size = len(body)
            archive.addfile(described, io.BytesIO(body))
    return packed.getvalue()


def zipped(modes: dict[str, int], body: bytes = PAYLOAD) -> bytes:
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, 'w') as archive:
        for name, mode in modes.items():
            described = zipfile.ZipInfo(name)
            # A member with no attributes at all is one `zipfile` gives 0600 as it writes.
            described.external_attr = mode << 16 | stat.FILE_ATTRIBUTE_ARCHIVE
            archive.writestr(described, body)
    return packed.getvalue()


def in_bin(home: Path) -> list[str]:
    return sorted(path.name for path in (home / '.local' / 'bin').iterdir())


# ── What lands ──


@pytest.mark.parametrize(
    ('asset', 'body'),
    [
        pytest.param(ReleaseArtifact('demo.gz', Archive.GZIP), gzip.compress(PAYLOAD), id='gzip'),
        pytest.param(ReleaseArtifact('demo.zip', Archive.ZIP, path='demo-1/demo'), zipped({'demo-1/demo': 0}), id='zip'),
    ],
)
def test_a_compressed_binary_lands_as_the_one_executable_it_holds(
    asset: ReleaseArtifact, body: bytes, upstreams: FakeUpstreams, home: Path, declare: Declare
) -> None:
    upstreams.publish_release(REPO, TAG, {asset.name: body})

    result = ghrelease.install(declare(asset), LINUX)

    assert (result.ok, result.kind, result.detail) == (True, Kind.APPLIED, f'demo {TAG}')
    placed = home / '.local' / 'bin' / 'demo'
    assert placed.read_bytes() == PAYLOAD
    assert placed.stat().st_mode & 0o111 == 0o111
    assert in_bin(home) == ['demo']


def test_an_archive_places_its_extras_and_a_running_unit_that_starts_the_placed_binary(
    upstreams: FakeUpstreams, home: Path, fake_bin: Path, declare: Declare
) -> None:
    """A published unit names the path its distro package uses, and only that path is corrected.

    The install passes over an extra that upstream has not added yet, because tenv's set grows
    release by release. systemd reads a unit at boot, so it is reloaded, and a running daemon keeps the
    old binary until it is restarted.
    """
    record = fake_bin / 'systemctl.jsonl'
    spies.install_spy(fake_bin, record, name='systemctl')
    unit = '[Service]\nExecStartPre=/usr/bin/install -d /srv/demo\nExecStart={}/demo serve --no-browser\n'
    body = tarball(**{'demo': PAYLOAD, 'proxy': b'proxy', 'nested/other': b'other', UNIT: unit.format('/usr/bin').encode()})
    upstreams.publish_release(REPO, TAG, {'demo.tar.gz': body})
    asset = ReleaseArtifact('demo.tar.gz', Archive.TARBALL, path='demo', extras=('proxy', 'nested/other', 'absent'), unit=UNIT)

    result = ghrelease.install(declare(asset), LINUX)

    assert result.ok, result.detail
    assert in_bin(home) == ['demo', 'other', 'proxy']
    placed = home / '.config' / 'systemd' / 'user' / 'demo.service'
    assert placed.read_text() == unit.format(home / '.local' / 'bin')
    assert not placed.stat().st_mode & 0o111
    assert spies.recorded(record) == [
        ['--user', 'daemon-reload'],
        ['--user', 'enable', '--now', 'demo.service'],
        ['--user', 'restart', 'demo.service'],
    ]


def test_a_tree_replaces_the_one_before_it_and_links_its_binary(upstreams: FakeUpstreams, home: Path, declare: Declare) -> None:
    """neovim's runtime is locked to its binary's version, so two releases never share a directory.

    xcodegen's presets are reached through `~/.local/share` as well as from inside the tree.
    """
    entry = declare(dc.replace(TREE, share_links=('demo-linux/share/demo',)))
    for tag, runtime in (('v1.2.2', 'old'), (TAG, 'new')):
        upstreams.publish_release(REPO, tag, {TREE.name: tarball(**{TREE.path: PAYLOAD, f'demo-linux/share/demo/{runtime}': b''})})
        result = ghrelease.install(entry, LINUX)
        assert result.ok, result.detail

    link = home / '.local' / 'bin' / 'demo'
    assert link.is_symlink()
    assert link.resolve() == home / '.local' / TREE.path
    assert [path.name for path in (home / '.local' / 'share' / 'demo').iterdir()] == ['new']


def test_a_zip_restores_each_mode_on_the_file_it_wrote_and_changes_no_file_outside(tmp_path: Path) -> None:
    """`zipfile` drops the mode, and awscli then answers `Permission denied`.

    A member's name is whatever the archive's author wrote. `into / '/absolute'` is `/absolute`, so
    restoring the mode by name would change a file the extractor never touched. A zip made on
    Windows records no mode, which is no answer rather than 0000.
    """
    archive, into, outside = tmp_path / 'hostile.zip', tmp_path / 'out', tmp_path / 'escaped'
    outside.write_text('untouched')
    outside.chmod(0o600)
    landed = {'../escaped': 'escaped', '/absolute': 'absolute', './relative': 'relative', 'a/../../climbed': 'a/climbed'}
    archive.write_bytes(zipped({**dict.fromkeys(landed, 0o100755), 'README.md': 0o644, 'from-windows': 0}))

    assert archives.unpack(archive, into)

    modes = {str(path.relative_to(into)): path.stat().st_mode & 0o777 for path in into.rglob('*') if path.is_file()}
    assert {name: modes[name] for name in landed.values()} == dict.fromkeys(landed.values(), 0o755)
    assert modes['README.md'] == 0o644
    assert modes['from-windows'] & stat.S_IRUSR
    assert outside.stat().st_mode & 0o777 == 0o600


# ── What stops an install ──


CUT_SHORT = tarball(demo=random.Random(0).randbytes(50_000))[:30_000]
CORRUPT = CUT_SHORT + b'\xff' * 30_000


@pytest.mark.parametrize(
    ('asset', 'body', 'kind'),
    [
        pytest.param(RAW, None, Kind.DOWNLOAD_FAILED, id='the release lacks the asset'),
        pytest.param(ReleaseArtifact('demo.gz', Archive.GZIP), b'<html>', Kind.ARCHIVE_UNREADABLE, id='not a gzip'),
        pytest.param(ReleaseArtifact('demo.gz', Archive.GZIP), CUT_SHORT, Kind.ARCHIVE_UNREADABLE, id='a gzip cut short'),
        pytest.param(ReleaseArtifact('demo.gz', Archive.GZIP), CORRUPT, Kind.ARCHIVE_UNREADABLE, id='a corrupt gzip'),
        pytest.param(WITH_UNIT, CUT_SHORT, Kind.ARCHIVE_UNREADABLE, id='a tarball cut short'),
        pytest.param(WITH_UNIT, CORRUPT, Kind.ARCHIVE_UNREADABLE, id='a corrupt tarball'),
        pytest.param(WITH_UNIT, tarball(**{'../demo': PAYLOAD}), Kind.ARCHIVE_UNREADABLE, id='a tarball that climbs out'),
        pytest.param(WITH_UNIT, zipped({'demo': 0}).replace(PAYLOAD, PAYLOAD.upper()), Kind.ARCHIVE_UNREADABLE, id='a damaged zip'),
        pytest.param(WITH_UNIT, tarball(other=PAYLOAD), Kind.ARCHIVE_INCOMPLETE, id='no binary in the archive'),
        pytest.param(WITH_UNIT, tarball(demo=PAYLOAD), Kind.ARCHIVE_INCOMPLETE, id='no unit in the archive'),
        pytest.param(TREE, b'<html>', Kind.ARCHIVE_UNREADABLE, id='a tree that is not an archive'),
        pytest.param(TREE, tarball(other=PAYLOAD), Kind.ARCHIVE_INCOMPLETE, id='no binary in the tree'),
    ],
)
def test_a_download_that_does_not_hold_what_was_declared_is_refused(
    asset: ReleaseArtifact, body: bytes | None, kind: Kind, upstreams: FakeUpstreams, home: Path, declare: Declare
) -> None:
    """A missing unit is a refusal where a missing extra is not. The tool would install and never run."""
    upstreams.publish_release(REPO, TAG, {asset.name if body is not None else 'another': body or b''})

    result = ghrelease.install(declare(asset), LINUX)

    assert (result.ok, result.kind) == (False, kind), result.detail


EVERYTHING = ReleaseArtifact('demo.tar.gz', Archive.TARBALL, path='demo', extras=('proxy',), unit=UNIT)


@pytest.mark.parametrize(
    ('asset', 'body', 'blocked'),
    [
        pytest.param(RAW, PAYLOAD, '.local/bin/demo', id='raw'),
        pytest.param(ReleaseArtifact('demo.gz', Archive.GZIP), gzip.compress(PAYLOAD), '.local/bin/demo', id='gzip'),
        *(
            pytest.param(EVERYTHING, tarball(**{'demo': PAYLOAD, 'proxy': b'', UNIT: b''}), blocked, id=blocked)
            for blocked in ('.local/bin/demo', '.local/bin/proxy', '.config/systemd/user/demo.service')
        ),
    ],
)
def test_a_file_that_cannot_be_placed_fails_the_install(
    asset: ReleaseArtifact, body: bytes, blocked: str, upstreams: FakeUpstreams, home: Path, declare: Declare
) -> None:
    upstreams.publish_release(REPO, TAG, {asset.name: body})
    (home / blocked / 'in-the-way').mkdir(parents=True)

    result = ghrelease.install(declare(asset), LINUX)

    assert (result.ok, result.kind) == (False, Kind.WRITE_FAILED), result.detail


def test_a_release_this_repo_cannot_name_or_reach_on_path_is_refused(
    upstreams: FakeUpstreams, home: Path, declare: Declare, monkeypatch: pytest.MonkeyPatch
) -> None:
    unnamed = ghrelease.install(catalog.GithubRelease(name='never-heard-of-it', repo=REPO), LINUX)
    upstreams.publish_release(REPO, TAG, {'demo': PAYLOAD})
    monkeypatch.setenv('PATH', str(home))
    unreachable = ghrelease.install(declare(), LINUX)

    assert (unnamed.kind, unreachable.kind) == (Kind.DECLARATION_INVALID, Kind.NOT_ON_PATH)
    assert (unnamed.ok, unreachable.ok) == (False, False)


@pytest.mark.parametrize(
    ('found', 'says', 'excused_by'),
    [
        pytest.param('tampered', 'checksum mismatch', None, id='a digest that does not match'),
        pytest.param('unreadable', 'could not be read', None, id='a release GitHub will not describe'),
        pytest.param('unpublished', 'publishes no checksum file', catalog.CHECKSUM_UNPUBLISHED, id='no checksums file'),
        pytest.param('unlisted', 'does not name demo', catalog.CHECKSUM_UNLISTED, id='a checksums file that omits it'),
    ],
)
def test_an_unverified_download_is_placed_only_where_its_entry_declares_that_very_reason(
    found: str,
    says: str,
    excused_by: str | None,
    upstreams: FakeUpstreams,
    home: Path,
    declare: Declare,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Each exception claims something about what upstream publishes, so it excuses nothing else."""
    if found == 'tampered':
        upstreams.tampered.add('demo')
    listed = {CHECKSUMS: b'0000  another\n'} if found == 'unlisted' else {}
    upstreams.publish_release(REPO, TAG, {**listed, 'demo': PAYLOAD}, checksums=found == 'tampered', digests=False)
    if found == 'unreadable':
        upstreams.failing.add(API)

    for declared in catalog.CHECKSUM_STATES - {excused_by}:
        refused = ghrelease.install(declare(checksum=declared), LINUX, tag=TAG)
        assert (refused.ok, refused.kind, in_bin(home)) == (False, Kind.UNVERIFIED, []), declared
        assert says in refused.detail

    if excused_by:
        assert ghrelease.install(declare(checksum=excused_by), LINUX, tag=TAG).ok
        assert 'installs unverified' in capsys.readouterr().err


# ── Which release ──


def test_a_component_of_a_shared_repo_resolves_among_its_own_tags(upstreams: FakeUpstreams, declare: Declare) -> None:
    for published in ('cli/v0.9.0', 'cli/v0.10.0', 'v2.0.0', 'v0.9.0'):
        upstreams.publish_release(REPO, published)

    assert ghrelease.resolve_tag(declare(release_tag_prefix='cli/')) == 'cli/v0.10.0'
    assert ghrelease.resolve_tag(declare(release_tag_prefix='cli/', version='0.9.0')) == 'cli/v0.9.0'


@pytest.mark.parametrize(
    ('row', 'offline', 'says'),
    [
        pytest.param({'version': '0.56.0'}, False, 'pinned to 0.56.0', id='a pin nothing published'),
        pytest.param({'max_version': '0.5'}, False, 'at or below max_version 0.5', id='a ceiling under every release'),
        pytest.param({'repo': 'someone/empty'}, False, 'someone/empty publishes no release', id='no release'),
        pytest.param({}, True, 'no bundle staged', id='nothing staged'),
    ],
)
def test_an_install_with_no_tag_says_why_and_never_falls_back_to_the_newest(
    row: dict, offline: bool, says: str, upstreams: FakeUpstreams, home: Path, staging: Path, declare: Declare
) -> None:
    upstreams.publish_release(REPO, TAG, {'demo': PAYLOAD})
    entry = declare()

    result = ghrelease.install(catalog.GithubRelease(**{'name': entry.name, 'repo': entry.repo, **row}), LINUX, offline=offline)

    assert (result.ok, result.kind) == (False, Kind.VERSION_UNRESOLVED)
    assert says in result.detail


def test_resolve_tag_lets_an_unreadable_api_reach_the_caller_that_refuses_on_it(
    upstreams: FakeUpstreams, home: Path, declare: Declare
) -> None:
    """`-> str | None` cannot say that it raises, and `create_bundle` calls it too.

    A GitHub that refused is a version nobody could read. A GitHub nobody reached is this box's
    network, and `--json` tells the two apart by kind alone.
    """
    entry = declare()
    upstreams.rate_limit_spent = True
    with pytest.raises(github_release.Unreadable):
        ghrelease.resolve_tag(entry)
    refused = ghrelease.install(entry, LINUX)
    upstreams.down.add(API)
    unreachable = ghrelease.install(entry, LINUX)

    assert (refused.kind, unreachable.kind) == (Kind.VERSION_UNRESOLVED, Kind.DOWNLOAD_FAILED)
    assert 'could not' in refused.detail


# ── From a bundle ──


def test_a_staged_copy_is_installed_only_as_its_own_release(upstreams: FakeUpstreams, home: Path, staging: Path, declare: Declare) -> None:
    """Many asset names carry no version, so the file alone cannot say which release it is."""
    staged_bundle(staging, {'demo': b'staged'}, digested=b'staged')
    entry = declare(release_tag_prefix='cli/')
    assert ghrelease.resolve_tag(entry, offline=True) == f'cli/{TAG}'

    assert ghrelease.install(entry, LINUX, tag=f'cli/{TAG}').ok
    assert (home / '.local' / 'bin' / 'demo').read_bytes() == b'staged'
    assert upstreams.asked == []

    upstreams.publish_release(REPO, 'cli/v1.3.0', {'demo': PAYLOAD})
    upstreams.publish_release(REPO, 'cli/v1.4.0', {'demo': b'newer than the caller asked for'})
    assert not ghrelease.install(entry, LINUX, tag='cli/v1.3.0', offline=True).ok
    assert upstreams.asked == []
    assert ghrelease.install(entry, LINUX, tag='cli/v1.3.0').ok
    assert (home / '.local' / 'bin' / 'demo').read_bytes() == PAYLOAD


@pytest.mark.parametrize(
    ('digested', 'refused', 'says'),
    [
        pytest.param(b'other bytes', catalog.CHECKSUM_STATES, 'mismatch against the offline bundle', id='another digest'),
        pytest.param(None, {catalog.CHECKSUM_REQUIRED}, 'records no digest', id='no digest'),
    ],
)
def test_an_offline_install_answers_from_the_bundle_alone(
    digested: bytes | None, refused: set[str], says: str, upstreams: FakeUpstreams, home: Path, staging: Path, declare: Declare
) -> None:
    """The bundler records only the digests it checked, so an entry whose release publishes none is rightly absent."""
    staged_bundle(staging, {'demo': PAYLOAD}, digested=digested)

    results = {declared: ghrelease.install(declare(checksum=declared), LINUX, offline=True) for declared in catalog.CHECKSUM_STATES}

    assert {declared for declared, result in results.items() if not result.ok} == set(refused)
    assert {result.kind for result in results.values() if not result.ok} == {Kind.UNVERIFIED}
    assert all(says in result.detail for result in results.values() if not result.ok)
    assert upstreams.asked == []


def test_a_companion_comes_from_the_bundle_that_held_the_binary(
    upstreams: FakeUpstreams, home: Path, staging: Path, declare: Declare
) -> None:
    """A companion's name carries no version, so the newest bundle holding one may pair it with another release."""
    entry = declare(companions=(COMPANION,))
    staged_bundle(staging, {'demo': PAYLOAD, 'demo-tmux': b'its own'}, digested=PAYLOAD)
    staged_bundle(staging, {'demo-tmux': b'from a newer release'}, day='20260901')
    assert ghrelease.missing_companions('demo') == ('demo-tmux',)

    result = ghrelease.install(entry, LINUX, offline=True)

    assert result.ok, result.detail
    placed = home / '.local' / 'bin' / 'demo-tmux'
    assert placed.read_bytes() == b'its own'
    assert placed.stat().st_mode & 0o111
    assert ghrelease.missing_companions('demo') == ()
    assert ghrelease.missing_companions('owes-none') == ()


def test_a_companion_is_fetched_at_the_binarys_tag_and_its_absence_fails_the_install(
    upstreams: FakeUpstreams, home: Path, staging: Path, declare: Declare
) -> None:
    """Without `fzf-tmux`, fzf installs and its tmux binding does nothing."""
    entry = declare(companions=(COMPANION,))
    upstreams.publish_release(REPO, TAG, {'demo': PAYLOAD})
    unpublished = ghrelease.install(entry, LINUX)
    upstreams.serve(COMPANION.url(TAG), b'companion')
    staged_bundle(staging, {'demo': PAYLOAD}, digested=PAYLOAD)
    unstaged = ghrelease.install(entry, LINUX, offline=True)
    fetched = ghrelease.install(entry, LINUX)

    assert (unpublished.ok, unpublished.kind) == (False, Kind.DOWNLOAD_FAILED)
    assert '404' in unpublished.detail
    assert (unstaged.ok, unstaged.kind) == (False, Kind.NOT_IN_BUNDLE)
    assert fetched.ok, fetched.detail


# ── The download ──


def test_a_private_release_installs_through_the_asset_api(
    upstreams: FakeUpstreams, home: Path, declare: Declare, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A private repo's browser URL is a 404 whatever credential it is sent."""
    monkeypatch.setenv('GITHUB_TOKEN', 'a-token')
    upstreams.private.add(REPO)
    upstreams.publish_release(REPO, TAG, {'demo': PAYLOAD}, checksums=False)

    result = ghrelease.install(declare(), LINUX)

    assert result.ok, result.detail
    assert URL not in upstreams.asked


@pytest.mark.parametrize(
    ('broken', 'reasons'),
    [
        pytest.param('the asset endpoint resets', None, id='the asset endpoint resets'),
        pytest.param('the release is unreadable', None, id='the release is unreadable'),
        pytest.param('the store refuses both', ('502', 'asset API first said', '502'), id='the store refuses both'),
        pytest.param('a directory is in the way', ('directory', 'asset API first said', 'directory'), id='a directory is in the way'),
    ],
)
def test_a_download_the_asset_api_cannot_give_falls_back_to_the_public_url_and_reports_both(
    broken: str, reasons: tuple[str, ...] | None, upstreams: FakeUpstreams, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv('GITHUB_TOKEN', 'a-token')
    upstreams.publish_release(REPO, TAG, {'demo': PAYLOAD}, checksums=False)
    destination = tmp_path / 'demo'
    if broken == 'the asset endpoint resets':
        upstreams.flaky[f'https://{API}/repos/{REPO}/releases/assets/0'] = 1
    elif broken == 'the release is unreadable':
        upstreams.failing.add(API)
    elif broken == 'the store refuses both':
        upstreams.failing.add('objects.githubusercontent.com')
    else:
        destination.mkdir()

    fetched = downloads.fetch(URL, destination, repo=REPO, tag=TAG, asset_name='demo')

    assert URL in upstreams.asked
    if reasons is None:
        assert (fetched.ok, destination.read_bytes()) == (True, PAYLOAD)
    else:
        said = fetched.reason.lower()
        assert not fetched.ok
        for reason in reasons:
            before, found, said = said.partition(reason.lower())
            assert found, f'{reason!r} is missing after {before!r}'


# ── Supervision ──


def spied(fake_bin: Path, program: str, *, refuses: str = '') -> Path:
    """`program`, recording its arguments a line at a time and refusing the one verb named."""
    record = fake_bin / f'{program}.argv'
    refusal = f'case " $* " in *" {refuses} "*) exit 1 ;; esac\n' if refuses else ''
    spies.executable(fake_bin, program, f'#!/bin/sh\necho "$*" >> {record}\n{refusal}')
    return record


def test_a_declared_agent_is_a_loaded_daemon_running_the_placed_binary(
    upstreams: FakeUpstreams, home: Path, fake_bin: Path, declare: Declare, capsys: pytest.CaptureFixture[str]
) -> None:
    """`bootstrap` refuses a label launchd still holds, so the old definition is booted out and waited out first.

    launchd loads the file at the next login whatever `launchctl` says, so its refusal only
    warns. A Linux box is supervised by its unit, and a Mac owes nothing for a release that
    declares no agent.
    """
    upstreams.publish_release(REPO, TAG, {'demo': PAYLOAD})
    agents = home / 'Library' / 'LaunchAgents'
    assert ghrelease.install(declare(), DARWIN).ok
    entry = declare(agent=AGENT)
    assert ghrelease.install(entry, LINUX).ok
    assert not agents.exists()

    record = spies.launchd(fake_bin)
    assert ghrelease.install(entry, DARWIN).ok

    placed = plistlib.loads((agents / 'com.example.demo.plist').read_bytes())
    assert placed['Label'] == 'com.example.demo'
    assert placed['ProgramArguments'] == [str(home / '.local' / 'bin' / 'demo'), 'serve', f'--home={home}/demo']
    assert (placed['KeepAlive'], placed['RunAtLoad']) == (True, True)
    assert placed['StandardErrorPath'].endswith('demo-errors.log')
    assert [call[0] for call in spies.recorded(record)] == ['bootout', 'print', 'bootstrap']

    assert 'next login' not in capsys.readouterr().err
    spies.launchd(fake_bin, refuses='bootstrap')
    assert ghrelease.install(entry, DARWIN).ok
    assert 'next login' in capsys.readouterr().err


def test_an_authored_unit_starts_the_placed_binary_and_is_compared_whole(
    upstreams: FakeUpstreams, home: Path, fake_bin: Path, declare: Declare, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Alloy's archive ships no user unit, so this repo writes one. `%h` is systemd's own word for the home directory."""
    upstreams.publish_release(REPO, TAG, {'demo': PAYLOAD})
    spied(fake_bin, 'systemctl')

    assert ghrelease.install(declare(authored=AUTHORED), LINUX).ok

    placed = home / '.config' / 'systemd' / 'user' / 'demo.service'
    assert f'ExecStart={home}/.local/bin/demo run --state=%h/.local/state/demo\n' in placed.read_text()
    assert ghrelease.unsupervised('demo', 'demo') == ''
    monkeypatch.setitem(releases.UNITS, 'demo', UserUnit(AUTHORED.name, AUTHORED.description, ('run',)))
    assert 'differs from what this repo declares' in ghrelease.unsupervised('demo', 'demo')


@pytest.mark.parametrize(
    ('refuses', 'kind'),
    [
        pytest.param('enable', Kind.COMMAND_FAILED, id='enable refused'),
        pytest.param('restart', Kind.COMMAND_FAILED, id='restart refused'),
        pytest.param(None, Kind.APPLIED, id='no systemd'),
    ],
)
def test_a_unit_systemd_will_not_run_fails_the_install_and_a_box_without_systemd_owes_none(
    refuses: str | None, kind: Kind, upstreams: FakeUpstreams, home: Path, fake_bin: Path, declare: Declare
) -> None:
    """A user unit nothing enabled never starts, where a plist starts at the next login."""
    upstreams.publish_release(REPO, TAG, {WITH_UNIT.name: tarball(**{'demo': PAYLOAD, UNIT: b'[Service]\nExecStart=/usr/bin/demo\n'})})
    if refuses:
        spied(fake_bin, 'systemctl', refuses=refuses)

    assert ghrelease.install(declare(WITH_UNIT), LINUX).kind is kind


@pytest.mark.parametrize('how', ['agent', 'authored'])
def test_a_supervision_file_that_cannot_be_written_fails_the_install(
    how: str, upstreams: FakeUpstreams, home: Path, fake_bin: Path, declare: Declare
) -> None:
    upstreams.publish_release(REPO, TAG, {'demo': PAYLOAD})
    spied(fake_bin, 'systemctl')
    (home / 'Library').write_text('not a directory')
    (home / '.config').write_text('not a directory')

    result = ghrelease.install(declare(**{how: AGENT if how == 'agent' else AUTHORED}), DARWIN if how == 'agent' else LINUX)

    assert (result.ok, result.kind) == (False, Kind.WRITE_FAILED)


def test_a_check_names_each_way_an_agent_is_not_running_what_was_declared(
    upstreams: FakeUpstreams, home: Path, fake_bin: Path, declare: Declare, monkeypatch: pytest.MonkeyPatch
) -> None:
    """launchd goes on running the definition it loaded, so a changed one is invisible on the box."""
    upstreams.publish_release(REPO, TAG, {'demo': PAYLOAD})
    entry = declare(agent=AGENT)
    assert ghrelease.unsupervised('demo', 'demo') == '', 'no launchd to ask'

    spies.launchd(fake_bin)
    assert 'does not exist' in ghrelease.unsupervised('demo', 'demo')
    ghrelease.install(entry, DARWIN)
    assert ghrelease.unsupervised('demo', 'demo') == ''
    assert ghrelease.unsupervised('owes-none', 'demo') == ''

    spies.launchd(fake_bin, refuses='print')
    assert 'has not loaded it' in ghrelease.unsupervised('demo', 'demo')
    monkeypatch.setitem(releases.AGENTS, 'demo', LaunchAgent(AGENT.label, ('serve',)))
    assert 'differs from what this repo declares' in ghrelease.unsupervised('demo', 'demo')


def test_a_check_names_each_way_a_shipped_unit_is_not_running_the_placed_binary(home: Path, fake_bin: Path, declare: Declare) -> None:
    """The unit's body is upstream's, so the one line compared is the path this repo wrote.

    A unit left naming `/usr/bin` after that package was removed fails on every start.
    """
    declare(WITH_UNIT)
    placed = home / '.config' / 'systemd' / 'user' / 'demo.service'
    assert ghrelease.unsupervised('demo', 'demo') == '', 'no systemd to ask'

    spied(fake_bin, 'systemctl')
    assert 'does not exist' in ghrelease.unsupervised('demo', 'demo')
    placed.parent.mkdir(parents=True)
    placed.write_text('[Service]\nExecStart=/usr/bin/demo serve\n')
    assert 'does not start' in ghrelease.unsupervised('demo', 'demo')
    placed.write_text(f'[Service]\nExecStart={home}/.local/bin/demo serve\n')
    assert ghrelease.unsupervised('demo', 'demo') == ''

    spied(fake_bin, 'systemctl', refuses='is-enabled')
    assert 'has not enabled it' in ghrelease.unsupervised('demo', 'demo')
