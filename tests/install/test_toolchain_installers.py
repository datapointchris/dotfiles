"""Putting a language runtime on a machine: what each version manager decides.

go.dev, astral's mirror and rustup's host are answered where the socket would be, and every
command is an executable the test put on PATH. `sudo` is one of them: it does what `rm` and
`cp` were asked to under the test's own directory, and records the `chown` that only root may do.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import tarfile
import zipfile
from pathlib import Path

import pytest
from fake_upstreams import FakeUpstreams
from spies import install_spy
from spies import recorded

from dotfiles import paths
from dotfiles import providers
from dotfiles.coordinates import Arch
from dotfiles.coordinates import OSFamily
from dotfiles.coordinates import Target
from dotfiles.privilege import Privilege
from dotfiles.providers import Kind
from dotfiles.providers import toolchain

LINUX = Target(OSFamily.LINUX, Arch.X86_64)
DARWIN = Target(OSFamily.DARWIN, Arch.ARM64)
WINDOWS = Target(OSFamily.WINDOWS, Arch.X86_64)

BASH = shutil.which('bash') or '/bin/bash'


@pytest.fixture
def bundle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An offline bundle with nothing in it yet."""
    root = tmp_path / 'staged'
    staged = root / 'dotfiles-offline-v20260814T190203Z-box-linux-x86_64'
    (staged / 'scripts').mkdir(parents=True)
    (staged / providers.MANIFEST).write_text('')
    monkeypatch.setenv('DOTFILES_BUNDLE', str(root))
    return staged


@pytest.fixture
def argv(tmp_path: Path) -> Path:
    """Where the runtime under test records what it was asked to do."""
    return tmp_path / 'argv'


def tarred(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode='w:gz') as archive:
        for name, body in members.items():
            member = tarfile.TarInfo(name)
            member.size, member.mode = len(body), 0o755
            archive.addfile(member, io.BytesIO(body))
    return buffer.getvalue()


# ─────────────────────────────────────────────────────────────────────────────
# go
# ─────────────────────────────────────────────────────────────────────────────

RELEASE = 'go1.26.5'
LINUX_TARBALL = f'{RELEASE}.linux-amd64.tar.gz'
MODULE_ENV = 'github.com/someone/*'


@pytest.fixture
def goroot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The Go this machine already has, in a tree of the test's own.

    `GO_ROOT` is an absolute path that no variable moves, and a desk has a real Go there.
    """
    root = tmp_path / 'usr-local-go'
    root.mkdir()
    (root / 'VERSION').write_text('go1.20\n')
    monkeypatch.setattr(toolchain, 'GO_ROOT', root)
    return root


@pytest.fixture
def go_tarball(tmp_path: Path, argv: Path) -> bytes:
    """A tarball shaped like go.dev's: everything under a top-level `go/`."""
    built = tmp_path / 'built'
    built.mkdir()
    return tarred({'go/bin/go': install_spy(built, argv, name='go', said=f'go version {RELEASE}\n').read_bytes()})


def sudo(fake_bin: Path, record: Path, *, refuses: str = '') -> None:
    does = f"""
        if argv[0] == {refuses!r}:
            sys.exit('sudo: refused')
        if argv[0] in ('rm', 'cp'):
            os.execv('/bin/' + argv[0], argv)
    """
    install_spy(fake_bin, record, name='sudo', does=does, said='sudo narrating\n')


def go_dev(upstreams: FakeUpstreams, name: str, body: bytes) -> None:
    """go.dev naming `RELEASE` current, listing `name` under it, and serving that file."""
    older = {'version': 'go1.25.0', 'files': [{'filename': 'go1.25.0.linux-amd64.tar.gz', 'sha256': '0' * 64}]}
    current = {'version': RELEASE, 'files': [{'filename': name, 'sha256': hashlib.sha256(body).hexdigest()}]}
    upstreams.serve(toolchain.GO_VERSION_URL, f'{RELEASE}\ntime 2026-07-30T00:00:00Z\n'.encode())
    upstreams.serve(toolchain.GO_RELEASES_URL, json.dumps([older, current]).encode())
    upstreams.serve(f'{toolchain.GO_DOWNLOAD_URL}/{name}', body)


@pytest.mark.parametrize(
    ('target', 'name', 'left_in_home'),
    [
        pytest.param(LINUX, LINUX_TARBALL, False, id='linux'),
        pytest.param(DARWIN, f'{RELEASE}.darwin-arm64.tar.gz', False, id='mac'),
        pytest.param(LINUX, LINUX_TARBALL, True, id='left-in-home'),
    ],
)
def test_go_replaces_the_whole_tree_and_is_ready_for_the_tools_built_with_it(
    home: Path,
    fake_bin: Path,
    upstreams: FakeUpstreams,
    goroot: Path,
    go_tarball: bytes,
    argv: Path,
    tmp_path: Path,
    capfd: pytest.CaptureFixture[str],
    target: Target,
    name: str,
    left_in_home: bool,
) -> None:
    """Unpacked as this user and only then copied in as root, which owns the result.

    A tarball fetched by hand and dropped in `$HOME` installs where a firewall stops the
    download. `GONOSUMDB` is written because a cold lookup of a version published minutes
    ago stalls for a minute and then fails. What root says while it moves files stays off the
    screen, where a package transaction asks to be streamed.
    """
    escalated = tmp_path / 'escalated'
    sudo(fake_bin, escalated)
    go_dev(upstreams, name, go_tarball)
    if left_in_home:
        del upstreams.plain[f'{toolchain.GO_DOWNLOAD_URL}/{name}']
        (home / name).write_bytes(go_tarball)

    result = toolchain.install_go(target, Privilege(), offline=False, module_env=MODULE_ENV)

    assert (result.kind, result.detail) == (Kind.APPLIED, f'go version {RELEASE}')
    assert [path.relative_to(goroot) for path in goroot.rglob('*') if path.is_file()] == [Path('bin/go')]
    assert recorded(escalated)[-1] == ['chown', '-R', '0:0', str(goroot)]
    assert 'narrating' not in capfd.readouterr().err
    assert recorded(argv) == [['version'], ['env', '-w', f'GONOSUMDB={MODULE_ENV}', f'GOPATH={home}/.local/share/go']]
    assert os.environ['PATH'].split(os.pathsep)[0] == str(goroot / 'bin')


@pytest.mark.parametrize(
    ('fault', 'kind'),
    [
        ('go.dev is unreachable', Kind.VERSION_UNRESOLVED),
        ('go.dev names no release', Kind.VERSION_UNRESOLVED),
        ('the release list cannot be read', Kind.UNVERIFIED),
        ('the release list leaves the file out', Kind.UNVERIFIED),
        ('the tarball is served nowhere', Kind.DOWNLOAD_FAILED),
        ('the copy in home is another file', Kind.UNVERIFIED),
        ('the tarball is no archive', Kind.ARCHIVE_UNREADABLE),
        ('the tarball holds no go', Kind.ARCHIVE_INCOMPLETE),
        ('the machine has no sudo', Kind.PRIVILEGE_UNAVAILABLE),
        ('the bundle is all there is', Kind.NOT_IN_BUNDLE),
    ],
)
def test_a_go_that_cannot_be_fetched_and_trusted_leaves_the_one_in_place(
    home: Path,
    fake_bin: Path,
    upstreams: FakeUpstreams,
    goroot: Path,
    go_tarball: bytes,
    tmp_path: Path,
    fault: str,
    kind: Kind,
) -> None:
    """The whole tree is replaced, so a bad archive would take the working Go with it. Offline
    is a refusal: the tools Go would build come out of the bundle already built."""
    escalated = tmp_path / 'escalated'
    if kind is not Kind.PRIVILEGE_UNAVAILABLE:
        sudo(fake_bin, escalated)
    served = {'the tarball is no archive': b'<html>', 'the tarball holds no go': tarred({'go/README': b''})}
    go_dev(upstreams, LINUX_TARBALL, served.get(fault, go_tarball))
    if fault == 'go.dev is unreachable':
        upstreams.down.add('go.dev')
    elif fault == 'go.dev names no release':
        upstreams.serve(toolchain.GO_VERSION_URL, b'')
    elif fault == 'the release list cannot be read':
        upstreams.serve(toolchain.GO_RELEASES_URL, b'<html>')
    elif fault == 'the release list leaves the file out':
        upstreams.serve(toolchain.GO_RELEASES_URL, b'[]')
    elif fault in ('the tarball is served nowhere', 'the copy in home is another file'):
        del upstreams.plain[f'{toolchain.GO_DOWNLOAD_URL}/{LINUX_TARBALL}']
    if fault == 'the copy in home is another file':
        (home / LINUX_TARBALL).write_bytes(b'another file')

    result = toolchain.install_go(LINUX, Privilege(), offline=kind is Kind.NOT_IN_BUNDLE, module_env=MODULE_ENV)

    assert (result.ok, result.kind) == (False, kind), result.detail
    assert result.refused is (kind is Kind.NOT_IN_BUNDLE)
    assert (str(paths.staging_dir()) in result.detail) is result.refused
    assert recorded(escalated) == []
    assert (goroot / 'VERSION').read_text() == 'go1.20\n'


@pytest.mark.parametrize(
    ('refuses', 'kind', 'said'),
    [
        ('rm', Kind.WRITE_FAILED, 'could not remove'),
        ('cp', Kind.WRITE_FAILED, 'could not write'),
        ('chown', Kind.WRITE_FAILED, 'could not write'),
        ('', Kind.VERIFY_FAILED, 'does not run'),
    ],
    ids=['rm', 'cp', 'chown', 'a-go-that-does-not-run'],
)
def test_a_go_that_did_not_land_whole_is_a_failure(
    home: Path, fake_bin: Path, upstreams: FakeUpstreams, goroot: Path, tmp_path: Path, refuses: str, kind: Kind, said: str
) -> None:
    sudo(fake_bin, tmp_path / 'escalated', refuses=refuses)
    go_dev(upstreams, LINUX_TARBALL, tarred({'go/bin/go': b'#!/bin/sh\nexit 1\n'}))

    result = toolchain.install_go(LINUX, Privilege(), offline=False, module_env=MODULE_ENV)

    assert (result.ok, result.kind) == (False, kind)
    assert said in result.detail
    assert not refuses or 'sudo: refused' in result.detail


# ─────────────────────────────────────────────────────────────────────────────
# rust
# ─────────────────────────────────────────────────────────────────────────────

RUSTUP = """
printf '%s\\n' "$@" > "$HOME/rustup-argv"
/bin/mkdir -p "$CARGO_HOME/bin"
printf '#!/bin/sh\\necho rustc 1.90.0\\n' > "$CARGO_HOME/bin/rustc"
"""


@pytest.mark.parametrize(
    ('script', 'offline', 'kind'),
    [
        pytest.param(RUSTUP + '/bin/chmod +x "$CARGO_HOME/bin/rustc"\n', False, Kind.APPLIED, id='installed'),
        pytest.param(RUSTUP, False, Kind.VERIFY_FAILED, id='no-rustc-that-runs'),
        pytest.param(RUSTUP, True, Kind.NOT_IN_BUNDLE, id='offline'),
    ],
)
def test_rustup_leaves_the_shell_config_alone_and_its_rustc_has_to_run(
    home: Path, bundle: Path, fake_bin: Path, upstreams: FakeUpstreams, script: str, offline: bool, kind: Kind
) -> None:
    """PATH belongs to this repo, so rustup appending its own line would be a second writer
    on a file the symlink pass owns."""
    (fake_bin / 'bash').symlink_to(BASH)
    upstreams.serve(toolchain.RUSTUP_URL, script.encode())

    result = toolchain.install_rust(offline=offline)

    assert (result.ok, result.kind, result.refused) == (kind is Kind.APPLIED, kind, offline), result.detail
    if not offline:
        assert (home / 'rustup-argv').read_text().split() == ['-y', '--no-modify-path']
    if result.ok:
        assert result.detail == 'rustc 1.90.0'


# ─────────────────────────────────────────────────────────────────────────────
# uv
# ─────────────────────────────────────────────────────────────────────────────

PIN = '0.12.24'
RUFF_HOOK = '  - repo: https://github.com/astral-sh/ruff-pre-commit\n    rev: v0.12.5\n'


def uv_hook(rev: str) -> str:
    return f'repos:\n{RUFF_HOOK}  - repo: {toolchain.UV_HOOK_REPO}\n    rev: {rev}\n'


@pytest.fixture
def hooks(tmp_path: Path) -> Path:
    """A checkout's `.pre-commit-config.yaml`, pinning uv at `PIN`."""
    config = tmp_path / '.pre-commit-config.yaml'
    config.write_text(uv_hook(PIN))
    return config


@pytest.mark.parametrize(
    ('rev', 'release'),
    [('v0.12.24', '0.12.24'), ('0.10', '0.10'), (f'{"ab" * 20}  # frozen: 0.12.24', '0.12.24')],
    ids=['v-prefixed', 'a rev yaml would read as a float', 'frozen to a commit'],
)
def test_the_pin_is_the_uv_hook_rev(hooks: Path, rev: str, release: str) -> None:
    hooks.write_text(uv_hook(rev))

    assert toolchain.pinned_uv(hooks) == release


@pytest.mark.parametrize(
    'text', [f'repos:\n{RUFF_HOOK}', uv_hook('main'), 'repos: [\n', None], ids=['no uv hook', 'a branch for a rev', 'not yaml', 'no file']
)
def test_a_repo_naming_no_uv_release_is_a_fault_in_the_repo(hooks: Path, upstreams: FakeUpstreams, text: str | None) -> None:
    hooks.unlink() if text is None else hooks.write_text(text)

    result = toolchain.install_uv(hooks, LINUX, offline=False)

    assert (result.ok, result.kind) == (False, Kind.DECLARATION_INVALID)
    assert upstreams.asked == []


def uv(directory: Path, record: Path, release: str, *, refuses: str = '') -> Path:
    """A uv that reports `release`, and exits 1 from the subcommand named in `refuses`."""
    does = f"""
        if argv == ['--version']:
            print('uv {release} (x86_64-unknown-linux-gnu)')
            sys.exit()
        if argv[1] == {refuses!r}:
            sys.exit(1)
    """
    directory.mkdir(parents=True, exist_ok=True)
    return install_spy(directory, record, name='uv', does=does)


def stage_uv(bundle: Path, record: Path, release: str) -> None:
    """`bin/uv` in the staged bundle, under the row `create_bundle.add_uv` writes."""
    (bundle / providers.MANIFEST).write_text(f'uv|uv|{release}|uv\n')
    uv(bundle / 'bin', record, release)


def astral(upstreams: FakeUpstreams, archive: bytes, target: Target = LINUX, *, digest: str | None = None) -> str:
    """astral's mirror serving `archive` as `target`'s release at the pin, with the `.sha256` beside it."""
    url = toolchain.uv_archive_url(PIN, target)
    upstreams.serve(url, archive)
    published = hashlib.sha256(archive).hexdigest() if digest is None else digest
    upstreams.serve(f'{url}.sha256', f'{published}  {toolchain.uv_archive(target)}\n'.encode())
    return url


def uv_archive(tmp_path: Path, record: Path, release: str = PIN, *, uvx: bool = True) -> bytes:
    top = toolchain.uv_archive(LINUX).removesuffix('.tar.gz')
    members = {f'{top}/uv': uv(tmp_path / 'built', record, release).read_bytes()}
    return tarred(members | ({f'{top}/uvx': b'#!/bin/sh\n'} if uvx else {}))


DEFAULT_PYTHON = [
    ['python', 'install', '--preview-features', 'python-install-default', '--default', toolchain.DEFAULT_PYTHON],
    ['python', 'pin', '--global', toolchain.DEFAULT_PYTHON],
]


@pytest.mark.parametrize(
    ('held', 'staged', 'offline', 'source'),
    [
        pytest.param(PIN, None, False, None, id='at-the-pin'),
        pytest.param('0.12.2', None, False, 'astral', id='below-the-pin'),
        pytest.param('0.13.0', None, False, 'astral', id='above-the-pin'),
        pytest.param(None, None, False, 'astral', id='no-uv'),
        pytest.param('0.12.2', PIN, False, 'bundle', id='bundled-online'),
        pytest.param('0.12.2', PIN, True, 'bundle', id='bundled-offline'),
        pytest.param('0.12.2', '0.12.3', False, 'astral', id='another-release-bundled'),
    ],
)
def test_uv_is_held_at_the_release_the_lock_hook_pins(
    home: Path,
    bundle: Path,
    fake_bin: Path,
    upstreams: FakeUpstreams,
    hooks: Path,
    argv: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    held: str | None,
    staged: str | None,
    offline: bool,
    source: str | None,
) -> None:
    """A uv above the pin is converged like one below it, because either writes `uv.lock` in
    a format revision the pinned release does not. Which Python is the default is asked even
    where uv needs nothing."""
    local = home / '.local' / 'bin'
    if held:
        uv(local, argv, held)
    else:
        monkeypatch.setenv('PATH', str(fake_bin))
    if staged:
        stage_uv(bundle, argv, staged)
    url = astral(upstreams, uv_archive(tmp_path, argv))

    result = toolchain.install_uv(hooks, LINUX, offline=offline)

    assert (result.ok, result.kind) == (True, Kind.APPLIED), result.detail
    assert upstreams.asked == ([url, f'{url}.sha256'] if source == 'astral' else [])
    assert (local / 'uvx').exists() is (source == 'astral')
    assert [call for call in recorded(argv) if call != ['--version']] == DEFAULT_PYTHON
    assert toolchain.uv_version() == PIN


@pytest.mark.parametrize('release', [PIN, '0.12.2'])
def test_a_uv_installed_by_something_else_is_left_where_it_is(
    home: Path, fake_bin: Path, upstreams: FakeUpstreams, hooks: Path, argv: Path, release: str
) -> None:
    """PATH would still run the packaged one, so installing beside it would report the
    machine converged while every `uv` it runs is the wrong release."""
    packaged = uv(fake_bin, argv, release)

    result = toolchain.install_uv(hooks, LINUX, offline=False)

    if release == PIN:
        assert result.ok, result.detail
    else:
        assert (result.kind, result.refused) == (Kind.TARGET_UNUSABLE, True)
        assert str(packaged) in result.detail
    assert upstreams.asked == []


def test_a_uv_that_cannot_be_trusted_is_not_placed(
    home: Path, bundle: Path, upstreams: FakeUpstreams, hooks: Path, argv: Path, tmp_path: Path
) -> None:
    held = uv(home / '.local' / 'bin', argv, '0.12.2')
    before = held.read_bytes()
    stage_uv(bundle, argv, '0.12.3')

    def installing(*, offline: bool = False) -> providers.Result:
        return toolchain.install_uv(hooks, LINUX, offline=offline)

    offline = installing(offline=True)
    assert (offline.kind, offline.refused) == (Kind.NOT_IN_BUNDLE, True)
    assert PIN in offline.detail and '0.12.3' in offline.detail

    assert installing().kind is Kind.DOWNLOAD_FAILED
    for digest in ('0' * 64, ''):
        astral(upstreams, uv_archive(tmp_path, argv), digest=digest)
        assert installing().kind is Kind.UNVERIFIED
    astral(upstreams, b'<html>')
    assert installing().kind is Kind.ARCHIVE_UNREADABLE
    assert held.read_bytes() == before

    astral(upstreams, uv_archive(tmp_path, argv, uvx=False))
    assert installing().kind is Kind.ARCHIVE_INCOMPLETE


@pytest.mark.parametrize(
    ('release', 'refuses', 'kind', 'said'),
    [
        ('0.12.3', '', Kind.VERIFY_FAILED, 'holds uv 0.12.3 after installing'),
        ('', '', Kind.VERIFY_FAILED, 'will not report a version'),
        (PIN, 'install', Kind.COMMAND_FAILED, 'the default exited 1'),
        (PIN, 'pin', Kind.COMMAND_FAILED, 'for uv exited 1'),
    ],
    ids=['another-release', 'no-release', 'python-install', 'python-pin'],
)
def test_a_uv_that_arrived_still_has_to_answer(
    home: Path,
    bundle: Path,
    upstreams: FakeUpstreams,
    hooks: Path,
    argv: Path,
    release: str,
    refuses: str,
    kind: Kind,
    said: str,
) -> None:
    """The bundle's row vouches for a binary that says otherwise."""
    uv(home / '.local' / 'bin', argv, '0.12.2')
    stage_uv(bundle, argv, PIN)
    uv(bundle / 'bin', argv, release, refuses=refuses)

    result = toolchain.install_uv(hooks, LINUX, offline=False)

    assert (result.ok, result.kind) == (False, kind)
    assert said in result.detail


def test_windows_places_uv_and_uvx_from_the_zip(home: Path, upstreams: FakeUpstreams) -> None:
    """astral publishes no tarball for Windows, and a PE without `.exe` is a file Windows will not run."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        for name in ('uv.exe', 'uvx.exe'):
            archive.writestr(name, name)
    astral(upstreams, buffer.getvalue(), WINDOWS)

    result = toolchain.uv_from_vendor(PIN, WINDOWS, offline=False)

    assert result.ok, result.detail
    assert [(home / '.local' / 'bin' / name).read_text() for name in ('uv.exe', 'uvx.exe')] == ['uv.exe', 'uvx.exe']


# ─────────────────────────────────────────────────────────────────────────────
# node
# ─────────────────────────────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def no_fnm_home_from_the_desk(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv('FNM_DIR', raising=False)


LINKS_NODE = """
    import pathlib
    alias = pathlib.Path(os.environ['FNM_DIR'], 'aliases/default/bin')
    if argv[0] == 'default':
        alias.mkdir(parents=True)
        (alias / 'node').write_text('#!/bin/sh\\necho v24.1.0\\n')
        (alias / 'node').chmod(0o755)
"""


@pytest.mark.parametrize('fnm_dir', [None, 'elsewhere'])
def test_node_is_installed_and_aliased_where_zshenv_looks_for_it(
    home: Path, fake_bin: Path, argv: Path, monkeypatch: pytest.MonkeyPatch, fnm_dir: str | None
) -> None:
    """The `default` alias is what a bare `node` resolves to in every non-interactive shell."""
    if fnm_dir:
        monkeypatch.setenv('FNM_DIR', str(home / fnm_dir))
    install_spy(fake_bin, argv, name='fnm', does=LINKS_NODE)

    result = toolchain.install_node(home, offline=False)

    assert (result.ok, result.kind) == (True, Kind.APPLIED), result.detail
    assert 'v24.1.0' in result.detail
    assert recorded(argv) == [['install', toolchain.NODE_DEFAULT_VERSION], ['default', toolchain.NODE_DEFAULT_VERSION]]
    alias = home / (fnm_dir or '.local/share/fnm') / 'aliases/default/bin'
    assert os.environ['PATH'].split(os.pathsep)[0] == str(alias)


@pytest.mark.parametrize(
    ('fnm', 'offline', 'kind', 'said'),
    [
        (None, False, Kind.PREREQUISITE_MISSING, 'cargo_packages'),
        (0, True, Kind.NOT_IN_BUNDLE, 'nodejs.org'),
        (1, False, Kind.COMMAND_FAILED, '`fnm install 24` exited 1'),
        (0, False, Kind.VERIFY_FAILED, 'there is no node'),
    ],
    ids=['no-fnm', 'offline', 'fnm-failed', 'no-node'],
)
def test_a_node_that_cannot_be_installed_says_what_stopped_it(
    home: Path, fake_bin: Path, argv: Path, fnm: int | None, offline: bool, kind: Kind, said: str
) -> None:
    """fnm ships as a cargo package, and offline is a refusal because no bundle stages nodejs.org."""
    if fnm is not None:
        install_spy(fake_bin, argv, name='fnm', code=fnm)

    result = toolchain.install_node(home, offline=offline)

    assert (result.ok, result.kind, result.refused) == (False, kind, offline)
    assert said in result.detail
    assert (recorded(argv) == []) is (offline or fnm is None)


# ─────────────────────────────────────────────────────────────────────────────
# What a run learns from an install
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ('before', 'after'),
    [('/usr/bin', '/new:/usr/bin'), ('/usr/bin:/new', '/usr/bin:/new'), ('', '/new')],
    ids=['leads', 'already-there', 'no-path'],
)
def test_an_installed_runtime_is_on_path_once_for_the_rest_of_the_run(monkeypatch: pytest.MonkeyPatch, before: str, after: str) -> None:
    """The providers share one process, so a runtime installed at one stage is invisible to
    the tools of the next without this."""
    monkeypatch.setenv('PATH', before)

    toolchain.put_on_path(Path('/new'))

    assert os.environ['PATH'] == after
