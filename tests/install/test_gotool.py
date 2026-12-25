"""Which source a Go tool comes from, and what happens when it cannot be reached.

`go` is a spy where this repo unpacks the toolchain, so each test reads the command go
was handed and answers it as the module proxy would. The bundle is a real directory,
because "does the bundle carry this" is a filesystem question.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from spies import install_spy
from spies import recorded

from dotfiles import catalog
from dotfiles import paths
from dotfiles import providers
from dotfiles.providers import Kind
from dotfiles.providers import gotool
from dotfiles.providers import toolchain

GDU = catalog.GoTool.from_mapping({'name': 'gdu-go', 'command': 'gdu', 'package': 'github.com/dundee/gdu/v5/cmd/gdu'})
PINNED = catalog.GoTool.from_mapping(
    {'name': 'gdu-go', 'command': 'gdu', 'package': 'github.com/dundee/gdu/v5/cmd/gdu', 'version': '5.30.0'}
)

BINARY = b'from the proxy'
STAGED = b'from the bundle'

WRITES_THE_BINARY = f"""
if argv[0] == 'install':
    name = argv[1].split('@')[0].rsplit('/', 1)[-1]
    open(os.path.join(os.environ['GOBIN'], name), 'wb').write({BINARY!r})
"""


@pytest.fixture
def go(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The record of a `go` that installs, at the one path the provider asks for it by.

    `GO_ROOT` is patched because it is absolute, and no variable moves it."""
    monkeypatch.setattr(toolchain, 'GO_ROOT', tmp_path / 'go-root')
    (tmp_path / 'go-root' / 'bin').mkdir(parents=True)
    install_spy(tmp_path / 'go-root' / 'bin', tmp_path / 'go-record', name='go', does=WRITES_THE_BINARY)
    return tmp_path / 'go-record'


@pytest.fixture
def unreachable_proxy(go: Path) -> Path:
    """The same record, of a `go` the module proxy does not answer."""
    said = 'go: downloading github.com/a/b\ngo: tls: handshake failure\n'
    install_spy(toolchain.GO_ROOT / 'bin', go, name='go', code=1, said=said)
    return go


@pytest.fixture
def installed(home: Path) -> Path:
    return home / '.local' / 'share' / 'go' / 'bin' / 'gdu'


@pytest.fixture
def staged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An offline bundle with nothing in it yet."""
    monkeypatch.setenv('DOTFILES_BUNDLE', str(tmp_path / 'staged'))
    return bundle_named(tmp_path / 'staged', 'dotfiles-offline-v20260814T190203Z-box-linux-x86_64')


def bundle_named(root: Path, name: str, *, version: str = '') -> Path:
    """A bundle, and the manifest row for gdu where `version` names one."""
    directory = root / name
    (directory / gotool.BUNDLE_BINARIES).mkdir(parents=True)
    (directory / providers.MANIFEST).write_text(f'{gotool.BUNDLE_CATEGORY}|gdu-go|{version}|gdu\n' if version else '')
    return directory


def stage(bundle: Path, version: str = '') -> None:
    (bundle / gotool.BUNDLE_BINARIES / 'gdu').write_bytes(STAGED)
    if version:
        (bundle / providers.MANIFEST).write_text(f'{gotool.BUNDLE_CATEGORY}|gdu-go|{version}|gdu\n')


@pytest.mark.parametrize(('entry', 'version'), [(GDU, 'latest'), (PINNED, 'v5.30.0')], ids=['latest', 'pinned-first-install'])
def test_an_online_run_installs_from_the_proxy_with_the_toolchain_this_repo_unpacked(
    installed: Path, staged: Path, go: Path, fake_bin: Path, tmp_path: Path, entry: catalog.GoTool, version: str
) -> None:
    """The bundle is staged and another `go` is on PATH, and neither is used. PATH finds
    no `go` on a Mac, and the distribution's on an Arch box reached over ssh. The
    toolchain joins PATH even on a run that did not install it, because `go install`
    reaches git by name.

    The old binary is held open, because Go writes through its target and an exec racing
    that write fails with `text file busy`."""
    stage(staged)
    install_spy(fake_bin, tmp_path / 'other-go', name='go')
    running = None
    if entry is GDU:
        installed.parent.mkdir(parents=True)
        installed.write_bytes(b'old')
        running = installed.open('rb')

    result = gotool.install(entry, offline=False, floor='')

    if running:
        with running:
            assert running.read() == b'old'
    assert (result.ok, result.kind) == (True, Kind.APPLIED)
    assert installed.read_bytes() == BINARY
    assert recorded(go) == [['install', f'{GDU.package}@{version}']]
    assert recorded(tmp_path / 'other-go') == []
    assert str(toolchain.GO_ROOT / 'bin') in os.environ['PATH'].split(os.pathsep)


@pytest.mark.parametrize(
    ('version', 'floor'),
    [
        pytest.param('v5.36.0', '5.35.0', id='ahead'),
        pytest.param('v5.35.0', '5.36.0', id='below'),
        pytest.param('', '5.36.0', id='no-manifest-row'),
    ],
)
def test_an_unreachable_proxy_installs_a_bundle_that_differs_from_what_is_there(
    installed: Path, staged: Path, unreachable_proxy: Path, version: str, floor: str
) -> None:
    """On a firewalled machine the proxy is never reachable, so without this every Go tool
    stays at the version the machine was built with. A row that says nothing is not one
    that says the same."""
    stage(staged, version)
    installed.parent.mkdir(parents=True)
    installed.write_bytes(b'old')

    with installed.open('rb') as running:
        assert gotool.install(GDU, offline=False, floor=floor).ok

        assert running.read() == b'old'
    assert installed.read_bytes() == STAGED


def test_a_bundle_carrying_what_is_installed_is_refused_with_what_go_said(installed: Path, staged: Path, unreachable_proxy: Path) -> None:
    """The newer bundle records a version whose binary never arrived. Ranked by that row,
    the older binary would be written at the version already installed."""
    bundle_named(staged.parent, 'dotfiles-offline-v20260901T000000Z-box-linux-x86_64', version='v5.36.0')
    stage(staged, 'v5.35.0')

    result = gotool.install(GDU, offline=False, floor='5.35.0')

    assert (result.ok, result.kind) == (False, Kind.BUNDLE_BEHIND)
    assert '5.35.0' in result.detail
    assert 'handshake failure' in result.detail, 'the TLS error is the half a person acts on'
    assert not installed.exists()


def test_an_offline_run_installs_the_bundle_and_never_runs_go(installed: Path, staged: Path, go: Path) -> None:
    """Behind the work firewall `go install` hangs on a TLS handshake per tool. The floor
    is the staged version, which an online run would refuse."""
    stage(staged, 'v5.36.0')

    assert gotool.install(GDU, offline=True, floor='5.36.0').ok
    assert installed.read_bytes() == STAGED
    assert recorded(go) == []


@pytest.mark.parametrize(
    ('writable', 'kind', 'said'),
    [
        pytest.param(True, Kind.NOT_IN_BUNDLE, '{staging}', id='nothing-staged'),
        pytest.param(False, Kind.WRITE_FAILED, 'could not install gdu', id='unwritable-destination'),
    ],
)
def test_an_offline_run_that_installs_nothing_says_which_directory_stopped_it(
    home: Path, staged: Path, writable: bool, kind: Kind, said: str
) -> None:
    if not writable:
        stage(staged)
        (home / '.local' / 'share').mkdir(parents=True, exist_ok=True)
        (home / '.local' / 'share' / 'go').write_text('a file where the directory goes')

    result = gotool.install(GDU, offline=True, floor='')

    assert (result.ok, result.kind) == (False, kind)
    assert said.format(staging=paths.staging_dir()) in result.detail, 'a stack has no one bundle directory to name'


@pytest.mark.parametrize(
    ('code', 'kind', 'said'),
    [
        pytest.param(1, Kind.COMMAND_FAILED, 'handshake failure', id='go-fails'),
        pytest.param(0, Kind.VERIFY_FAILED, 'wrote no binary', id='go-writes-nothing'),
    ],
)
def test_a_failed_install_reports_what_go_said_without_its_progress(
    home: Path, staged: Path, go: Path, code: int, kind: Kind, said: str
) -> None:
    """`go: downloading` is most of the transcript for a tool with a large dependency tree."""
    transcript = 'go: downloading github.com/a/b\ngo: tls: handshake failure\n'
    install_spy(toolchain.GO_ROOT / 'bin', go, name='go', code=code, said=transcript)

    result = gotool.install(GDU, offline=False, floor='')

    assert (result.ok, result.kind) == (False, kind)
    assert said in result.detail
    assert 'downloading' not in result.detail


# ─────────────────────────────────────────────────────────────────────────────
# Reading the version back from the binary
# ─────────────────────────────────────────────────────────────────────────────

MOD_INFO = (
    '/home/chris/go/bin/gdu: go1.26.5\n'
    '\tpath\tgithub.com/dundee/gdu/v5/cmd/gdu\n'
    '\tmod\tgithub.com/dundee/gdu/v5\tv5.36.1\th1:4O9hn+qOiVL2ltDTqLOUszTx/ov78nMeBgyZ6c7Wh0g=\n'
    '\tdep\tgithub.com/spf13/cobra\tv1.10.2\th1:DMTTonx5m65Ic0GOoRY2c16WCbHxOOw6xxezuLaBpcU=\n'
)


@pytest.mark.parametrize(
    ('said', 'code', 'version'),
    [
        pytest.param(MOD_INFO, 0, 'v5.36.1', id='mod-line'),
        pytest.param('/home/chris/go/bin/oldtool: go1.12\n\tpath\tsome/old/tool\n', 0, None, id='no-mod-line'),
        pytest.param(MOD_INFO, 1, None, id='go-does-not-recognize-it'),
    ],
)
def test_module_version_reads_the_mod_line_go_prints(go: Path, said: str, code: int, version: str | None) -> None:
    """`path` carries the same `/v5` gdu's module lives under, and reading the version off
    that line would answer `v5` forever."""
    install_spy(toolchain.GO_ROOT / 'bin', go, name='go', said=said, code=code)

    assert gotool.module_version(Path('/home/chris/go/bin/gdu')) == version
    assert recorded(go) == [['version', '-m', '/home/chris/go/bin/gdu']]


def test_a_machine_with_no_go_has_no_module_version_and_nothing_to_install_with(home: Path, go: Path, staged: Path) -> None:
    (toolchain.GO_ROOT / 'bin' / 'go').unlink()

    assert gotool.module_version(Path('/home/chris/go/bin/gdu')) is None
    assert gotool.install(GDU, offline=False, floor='').kind is Kind.PREREQUISITE_MISSING
