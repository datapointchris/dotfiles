"""Which source a Rust CLI comes from, and what happens when it cannot be reached.

`cargo-binstall` is a spy on PATH, so each test reads the command binstall was handed
and answers it as crates.io would. A box has a `cargo` only where a test puts one. The
bundle is a real directory with a real manifest and a real tarball in it, because
"does the bundle carry this" is a filesystem question.
"""

from __future__ import annotations

import io
import os
import shutil
import tarfile
from pathlib import Path

import pytest
from fake_upstreams import FakeUpstreams
from spies import install_spy
from spies import recorded

from dotfiles import catalog
from dotfiles import paths
from dotfiles import providers
from dotfiles.coordinates import Arch
from dotfiles.coordinates import OSFamily
from dotfiles.coordinates import Target
from dotfiles.providers import Kind
from dotfiles.providers import bundle
from dotfiles.providers import cargo

FD = catalog.CargoPackage.from_mapping({'name': 'fd-find', 'command': 'fd', 'github_repo': 'sharkdp/fd'})
PINNED = catalog.CargoPackage.from_mapping({'name': 'fd-find', 'command': 'fd', 'version': '10.2.0'})

LINUX = Target(OSFamily.LINUX, Arch.X86_64)
MACOS = Target(OSFamily.DARWIN, Arch.ARM64)

BINARY = b'#!/bin/sh\necho fd\n'
ARCHIVE = 'fd-v10.4.2-x86_64-unknown-linux-gnu.tar.gz'

UNCOMPILED = ['--disable-strategies', 'compile']
BINSTALL = ['-y', *UNCOMPILED, 'fd-find']
FORCED = ['-y', '--force', *UNCOMPILED, 'fd-find']

DOWNLOADED = 'WARN The package fd-find v10.4.2 has been downloaded from github.com\n'

RECEIPT = '[v1]\n"fd-find 10.4.2 (registry+https://x)" = ["fd"]\n'
ANOTHER_CRATES_RECEIPT = '[v1]\n"fd-extras 1.0.0 (registry+https://x)" = ["extras"]\n'

RELEASED_BINSTALL = 'https://github.com/cargo-bins/cargo-binstall/releases/latest/download/cargo-binstall-x86_64-unknown-linux-gnu.tgz'


@pytest.fixture
def installed(home: Path) -> Path:
    """Where the binary goes. The directory is absent until something installs there."""
    return home / '.local' / 'share' / 'cargo' / 'bin' / 'fd'


@pytest.fixture
def staged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An offline bundle with nothing in it yet."""
    root = tmp_path / 'staged'
    monkeypatch.setenv('DOTFILES_BUNDLE', str(root))
    return bundle_named(root, 'dotfiles-offline-v20260814T190203Z-box-linux-x86_64')


@pytest.fixture
def asked_of_binstall(tmp_path: Path, fake_bin: Path) -> Path:
    """The record of a `cargo-binstall` that succeeds, on a box with no `cargo`."""
    install_spy(fake_bin, tmp_path / 'binstall-record', name='cargo-binstall', said=DOWNLOADED)
    return tmp_path / 'binstall-record'


@pytest.fixture
def unreachable_crates(asked_of_binstall: Path, fake_bin: Path) -> Path:
    """The same record, of a `cargo-binstall` that cannot reach crates.io."""
    install_spy(fake_bin, asked_of_binstall, name='cargo-binstall', code=1, said='line one\nerror: dns error\n')
    return asked_of_binstall


def bundle_named(root: Path, name: str) -> Path:
    staging = root / name
    (staging / cargo.BUNDLE_BINARIES).mkdir(parents=True)
    (staging / providers.MANIFEST).write_text('')
    return staging


def tarball(member: str, content: bytes = BINARY) -> bytes:
    body = io.BytesIO()
    with tarfile.open(fileobj=body, mode='w:gz') as tar:
        info = tarfile.TarInfo(member)
        info.size, info.mode = len(content), 0o755
        tar.addfile(info, io.BytesIO(content))
    return body.getvalue()


def stage(staging: Path, *, version: str = 'v10.4.2', archive: bytes | None = None) -> None:
    """The archive and the manifest row that names it, as the bundler writes them."""
    (staging / cargo.BUNDLE_BINARIES / ARCHIVE).write_bytes(tarball(f'fd-{version}/fd') if archive is None else archive)
    (staging / bundle.MANIFEST).write_text(f'cargo|fd-find|{version}|{ARCHIVE}\n')


# ─────────────────────────────────────────────────────────────────────────────
# Online
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ('entry', 'left_behind', 'receipt', 'reinstall', 'argv'),
    [
        pytest.param(FD, False, None, False, BINSTALL, id='first-install'),
        pytest.param(FD, True, None, False, FORCED, id='a-bundle-left-it'),
        pytest.param(FD, True, RECEIPT, False, BINSTALL, id='cargo-owns-it'),
        pytest.param(FD, True, ANOTHER_CRATES_RECEIPT, False, FORCED, id='cargo-owns-another'),
        pytest.param(FD, True, 'not toml {{{', False, FORCED, id='unreadable-receipt'),
        pytest.param(FD, True, RECEIPT, True, FORCED, id='reinstall'),
        pytest.param(PINNED, False, None, False, ['-y', *UNCOMPILED, 'fd-find@10.2.0'], id='pinned'),
    ],
)
def test_an_online_run_asks_binstall_and_forces_only_past_a_binary_cargo_does_not_own(
    installed: Path,
    staged: Path,
    asked_of_binstall: Path,
    upstreams: FakeUpstreams,
    capfd: pytest.CaptureFixture[str],
    entry: catalog.CargoPackage,
    left_behind: bool,
    receipt: str | None,
    reinstall: bool,
    argv: list[str],
) -> None:
    """binstall's last strategy is `cargo install`, which refuses to overwrite a binary
    it does not own. `--force` clears that, and it also defeats binstall's
    already-installed short-circuit, so passed always it would download every crate on
    every apply.

    The bundle is staged throughout, because an online run that preferred it would
    repair a stale tool with the same stale bytes forever. The output is streamed,
    because a source build held quiet reads as a deadlock."""
    stage(staged)
    installed.parent.mkdir(parents=True)
    if left_behind:
        installed.write_bytes(b'left behind')
    if receipt is not None:
        (installed.parents[1] / '.crates.toml').write_text(receipt)

    result = cargo.install(entry, LINUX, offline=False, floor='', reinstall=reinstall)

    assert (result.ok, result.kind) == (True, Kind.APPLIED)
    assert recorded(asked_of_binstall) == [argv]
    assert upstreams.asked == [], 'an entry that declares no pattern has no release to ask about'
    assert not installed.exists() or installed.read_bytes() == b'left behind'
    assert DOWNLOADED.strip() in capfd.readouterr().err


@pytest.mark.parametrize('cargo_present', [True, False], ids=['cargo-compiles', 'no-cargo'])
def test_binstall_compiles_a_crate_only_on_a_box_with_a_cargo(
    home: Path, asked_of_binstall: Path, fake_bin: Path, tmp_path: Path, upstreams: FakeUpstreams, cargo_present: bool
) -> None:
    """binstall's compile strategy is `cargo install`. On a box that only runs Rust CLIs
    it is off, so a crate with no binary for the box fails with binstall's own reason."""
    if cargo_present:
        install_spy(fake_bin, tmp_path / 'cargo-record', name='cargo')

    assert cargo.install(FD, LINUX, offline=False, floor='', reinstall=False).ok

    assert recorded(asked_of_binstall) == [['-y', 'fd-find'] if cargo_present else BINSTALL]


STYLUA = catalog.CargoPackage.from_mapping(
    {
        'name': 'stylua',
        'github_repo': 'JohnnyMorganz/StyLua',
        'binary_pattern': 'stylua-{target}-{arch}.zip',
        'linux_target': 'linux',
        'darwin_target': 'macos',
    }
)

RIPGREP = catalog.CargoPackage.from_mapping(
    {
        'name': 'ripgrep',
        'command': 'rg',
        'github_repo': 'BurntSushi/ripgrep',
        'binary_pattern': 'ripgrep-{version}-{target}.tar.gz',
    }
)


@pytest.mark.parametrize(
    ('entry', 'tag', 'target', 'asset', 'fmt'),
    [
        pytest.param(STYLUA, 'v2.6.0', LINUX, 'v{ version }/stylua-linux-x86_64.zip', 'zip', id='v-tag-linux'),
        pytest.param(STYLUA, 'v2.6.0', MACOS, 'v{ version }/stylua-macos-aarch64.zip', 'zip', id='v-tag-macos'),
        pytest.param(
            RIPGREP, '15.2.0', LINUX, '{ version }/ripgrep-{ version }-x86_64-unknown-linux-gnu.tar.gz', 'tgz', id='bare-tag-tarball'
        ),
        pytest.param(STYLUA, '', LINUX, '', '', id='unreadable-release-api'),
    ],
)
def test_a_declared_pattern_points_binstall_at_the_asset_a_bundle_stages(
    home: Path,
    asked_of_binstall: Path,
    upstreams: FakeUpstreams,
    entry: catalog.CargoPackage,
    tag: str,
    target: Target,
    asset: str,
    fmt: str,
) -> None:
    """binstall's own guesses miss an asset not named after the crate, and StyLua's
    then compiles without the LuaJIT syntax. The version is left as binstall's
    `{ version }`, so the binary and the version cargo records cannot differ. Only the
    tag's `v` comes from the newest release, and binstall still installs without it."""
    if tag:
        upstreams.publish_release(entry.github_repo, tag)
    else:
        upstreams.down.add('api.github.com')

    cargo.install(entry, target, offline=False, floor='', reinstall=False)

    url = f'https://github.com/{entry.github_repo}/releases/download/{asset}'
    override = ['--pkg-url', url, '--pkg-fmt', fmt] if tag else []
    assert recorded(asked_of_binstall) == [['-y', *UNCOMPILED, *override, entry.name]]


# ─────────────────────────────────────────────────────────────────────────────
# The bundle
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ('version', 'floor'),
    [
        pytest.param('v10.4.2', '', id='nothing-installed'),
        pytest.param('v10.4.2', '10.3.0', id='ahead'),
        pytest.param('v10.3.0', '10.4.2', id='below'),
        pytest.param('nightly', '10.4.2', id='unrankable'),
    ],
)
def test_an_unreachable_crates_io_installs_a_bundle_that_differs_from_what_is_there(
    installed: Path, staged: Path, unreachable_crates: Path, version: str, floor: str
) -> None:
    """On a firewalled machine crates.io is never reachable, so without this every Rust
    tool stays at the version the machine was built with. A staged version below the
    installed one is a real write too: a tool ahead of the newest release is stale.

    The old binary is held open, because a copy written through a running one fails
    with `text file busy`."""
    stage(staged, version=version)
    installed.parent.mkdir(parents=True)
    installed.write_bytes(b'old')

    with installed.open('rb') as running:
        result = cargo.install(FD, LINUX, offline=False, floor=floor, reinstall=False)

        assert running.read() == b'old'
    assert result.ok
    assert installed.read_bytes() == BINARY


def test_a_bundle_carrying_what_is_installed_is_refused_with_the_transport_error_and_the_remedy(
    installed: Path, staged: Path, unreachable_crates: Path
) -> None:
    """Written again it would leave the tool as stale as it was, on every apply.

    The newer bundle records a row whose archive never arrived. The version ranked has
    to come from the bundle that holds the bytes, or the older archive is written and
    reported at a version the machine does not have."""
    newer = bundle_named(staged.parent, 'dotfiles-offline-v20260901T000000Z-box-linux-x86_64')
    (newer / bundle.MANIFEST).write_text(f'cargo|fd-find|v10.4.2|{ARCHIVE}\n')
    stage(staged, version='v10.3.0')

    result = cargo.install(FD, LINUX, offline=False, floor='10.3.0', reinstall=False)

    assert (result.ok, result.kind, result.advice) == (False, Kind.BUNDLE_BEHIND, bundle.REBUILD)
    assert result.detail.index('10.3.0') < result.detail.index('dns error'), 'the transcript runs to dozens of lines'
    assert not installed.exists()


def test_a_refusal_handed_in_stays_a_refusal() -> None:
    """`Result.refused` is what keeps an offline machine from reporting itself
    unconverged for working as designed. Asked of `bundle.behind_refusal` directly,
    because no provider produces a refused failure on this path."""
    row = bundle.Staged('cargo', 'fd-find', 'v10.4.2', 'fd.tar.gz')
    waiting = providers.Result(False, 'brew is not on this machine yet', kind=Kind.PREREQUISITE_MISSING, refused=True)

    refusal = bundle.behind_refusal(row, '10.4.2', waiting)

    assert refusal is not None
    assert (refusal.refused, refusal.kind) == (True, Kind.PREREQUISITE_MISSING)


def test_an_unreachable_crates_io_with_half_a_bundle_reports_what_binstall_said(home: Path, staged: Path, unreachable_crates: Path) -> None:
    """A row whose archive is missing reads as no bundle rather than as a broken one."""
    (staged / bundle.MANIFEST).write_text(f'cargo|fd-find|v10.4.2|{ARCHIVE}\n')

    result = cargo.install(FD, LINUX, offline=False, floor='', reinstall=False)

    assert (result.ok, result.kind) == (False, Kind.COMMAND_FAILED)
    assert 'dns error' in result.detail


def test_an_offline_run_installs_the_bundle_and_asks_no_upstream(
    installed: Path, staged: Path, asked_of_binstall: Path, upstreams: FakeUpstreams
) -> None:
    """The floor is the staged version, which an online run would refuse. Offline the
    bundle is the one source there is, and currency was read from its own manifest."""
    stage(staged)

    result = cargo.install(FD, LINUX, offline=True, floor='10.4.2', reinstall=False)

    assert result.ok
    assert installed.read_bytes() == BINARY
    assert (recorded(asked_of_binstall), upstreams.asked) == ([], [])


def test_offline_with_nothing_staged_says_where_it_looked(home: Path, staged: Path) -> None:
    result = cargo.install(FD, LINUX, offline=True, floor='', reinstall=False)

    assert (result.ok, result.kind) == (False, Kind.NOT_IN_BUNDLE)
    assert str(paths.staging_dir()) in result.detail, 'a stack has no one bundle directory to name'


@pytest.mark.parametrize(
    ('archive', 'kind'),
    [
        pytest.param(b'neither a tar nor a zip', Kind.ARCHIVE_UNREADABLE, id='unreadable'),
        pytest.param(tarball('something-else'), Kind.ARCHIVE_INCOMPLETE, id='no-binary'),
        pytest.param(tarball('fd'), Kind.WRITE_FAILED, id='unwritable-destination'),
    ],
)
def test_a_staged_archive_that_yields_no_binary_is_broken_rather_than_absent(home: Path, staged: Path, archive: bytes, kind: Kind) -> None:
    stage(staged, archive=archive)
    if kind is Kind.WRITE_FAILED:
        (home / '.local' / 'share').mkdir(parents=True, exist_ok=True)
        (home / '.local' / 'share' / 'cargo').write_text('a file where the directory goes')

    result = cargo.install(FD, LINUX, offline=True, floor='', reinstall=False)

    assert (result.ok, result.kind) == (False, kind)


# ─────────────────────────────────────────────────────────────────────────────
# The precondition
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize('placed', [True, False], ids=['already-placed', 'released'])
def test_cargo_binstall_is_downloaded_once_and_its_directory_put_on_path(
    home: Path, tmp_path: Path, upstreams: FakeUpstreams, placed: bool
) -> None:
    """A systemd unit's PATH has no `~/.local/share/cargo/bin`. Asked of PATH alone, every upgrade
    downloads an unverified cargo-binstall over the one already there."""
    released = install_spy(tmp_path, tmp_path / 'record', name='cargo-binstall').read_bytes()
    upstreams.serve(RELEASED_BINSTALL, tarball('cargo-binstall', released))
    cargo_bin = home / '.local' / 'share' / 'cargo' / 'bin'
    if placed:
        cargo_bin.mkdir(parents=True)
        shutil.copy(tmp_path / 'cargo-binstall', cargo_bin)

    assert cargo.install(FD, LINUX, offline=False, floor='', reinstall=False).ok

    assert upstreams.asked == ([] if placed else [RELEASED_BINSTALL])
    assert recorded(tmp_path / 'record') == [BINSTALL]
    assert (cargo_bin / 'cargo-binstall').read_bytes() == released
    assert str(cargo_bin) in os.environ['PATH'].split(os.pathsep), 'the install runs the cargo-binstall placed there'


@pytest.mark.parametrize('body', [None, b'neither a tar nor a zip', tarball('README')], ids=['refused', 'unreadable', 'no-binary'])
def test_cargo_binstall_is_built_from_source_when_its_release_cannot_be_had(
    home: Path, fake_bin: Path, tmp_path: Path, upstreams: FakeUpstreams, body: bytes | None
) -> None:
    """The source build is the only path that works on a network where release asset
    downloads are blocked and crates.io is reachable. The `cargo` it needs compiles the
    crates too."""
    built = install_spy(tmp_path, tmp_path / 'record', name='cargo-binstall')
    places_it = f"""
        bin = os.path.join(os.environ['CARGO_HOME'], 'bin')
        os.makedirs(bin, exist_ok=True)
        os.link({str(built)!r}, os.path.join(bin, 'cargo-binstall'))
    """
    install_spy(fake_bin, tmp_path / 'record', name='cargo', does=places_it)
    if body is not None:
        upstreams.serve(RELEASED_BINSTALL, body)

    assert cargo.install(FD, LINUX, offline=False, floor='', reinstall=False).ok

    assert recorded(tmp_path / 'record') == [['install', 'cargo-binstall'], ['-y', 'fd-find']]
    assert str(home / '.local' / 'share' / 'cargo' / 'bin') in os.environ['PATH'].split(os.pathsep)


@pytest.mark.parametrize('cargo_present', [True, False], ids=['build-fails', 'no-cargo'])
def test_a_machine_with_no_cargo_binstall_takes_the_bundle_and_otherwise_names_the_precondition(
    installed: Path, staged: Path, fake_bin: Path, tmp_path: Path, upstreams: FakeUpstreams, cargo_present: bool
) -> None:
    """The precondition failing is no reason to skip a tool the bundle carries. Where
    the bundle repairs nothing, the machine needs a toolchain rather than a rebuilt
    bundle, so the refusal keeps the precondition's own kind."""
    upstreams.down.add('github.com')
    stage(staged)
    if cargo_present:
        install_spy(fake_bin, tmp_path / 'record', name='cargo', code=1)

    refused = cargo.install(FD, LINUX, offline=False, floor='10.4.2', reinstall=False)

    assert (refused.ok, refused.kind) == (False, Kind.PREREQUISITE_MISSING)
    assert 'no route to host' in refused.detail, 'a bare "could not download" sends a TLS block to the wrong diagnosis'
    assert not installed.exists()

    assert cargo.install(FD, LINUX, offline=False, floor='', reinstall=False).ok
    assert installed.read_bytes() == BINARY


def test_the_triple_names_the_platform_a_release_asset_is_built_for() -> None:
    assert cargo.triple(LINUX) == 'x86_64-unknown-linux-gnu'
    assert cargo.triple(MACOS) == 'aarch64-apple-darwin'
    assert cargo.triple(Target(OSFamily.DARWIN, Arch.X86_64)) == 'x86_64-apple-darwin'
    assert cargo.triple(Target(OSFamily.LINUX, Arch.ARM64)) == 'aarch64-unknown-linux-gnu'


def test_each_crate_that_names_its_asset_fetches_its_own_build_on_each_linux_cpu() -> None:
    """A Linux target fixed to x86_64 hands an arm64 box a binary that fails with an exec format error.

    broot publishes one zip holding every platform's binary.
    """
    arm, intel = Target(OSFamily.LINUX, Arch.ARM64), LINUX
    entries = [
        entry for entry in catalog.load().section('cargo_packages') if isinstance(entry, catalog.CargoPackage) and entry.names_its_asset
    ]

    assert [
        entry.name
        for entry in entries
        if (cargo.stage(entry, 'v1.2.3', arm) == cargo.stage(entry, 'v1.2.3', intel)) is not (entry.name == 'broot')
    ] == []
