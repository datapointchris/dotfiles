"""The vendors that ship themselves: what each one decides, and when.

Each vendor's host is answered where the socket would be, and every command an installer
starts is an executable the test put on PATH. A vendor's own script runs in a real `bash`,
and leaves behind what the test reads.

Real `packages.yml` entries throughout, unlike `test_ghrelease.py`, which registers
synthetic assets. The function *is* the tool, keyed by the name it is declared under, so a
synthetic entry would test a function that does not exist.
"""

from __future__ import annotations

import dataclasses as dc
import hashlib
import io
import shutil
import tarfile
import zipfile
from pathlib import Path

import pytest
from fake_upstreams import FakeUpstreams
from resolved_profiles import resolved
from spies import executable
from spies import install_spy
from spies import recorded

from dotfiles import catalog
from dotfiles import paths
from dotfiles import plan as planning
from dotfiles import providers
from dotfiles import routing
from dotfiles.coordinates import Arch
from dotfiles.coordinates import OSFamily
from dotfiles.coordinates import Target
from dotfiles.providers import Kind
from dotfiles.providers import custom

LINUX = Target(OSFamily.LINUX, Arch.X86_64)
LINUX_ARM = Target(OSFamily.LINUX, Arch.ARM64)
DARWIN = Target(OSFamily.DARWIN, Arch.ARM64)

ONLINE = routing.Routes()
OFFLINE = routing.Routes(everything=True, offline=True)

BASH = shutil.which('bash') or '/bin/bash'

OLD = '#!/bin/sh\necho 1.0.0\n'
NEW = b'#!/bin/sh\necho 9.9.9\n'


@pytest.fixture(scope='module')
def declared() -> dict[str, catalog.CustomInstaller]:
    section = catalog.load().section('custom_installers')
    return {entry.name: entry for entry in section if isinstance(entry, catalog.CustomInstaller)}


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
def bash(fake_bin: Path) -> None:
    (fake_bin / 'bash').symlink_to(BASH)


@pytest.fixture
def git_under_home(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """git installs under `/usr/local`, and `put_in_place` puts every binary under the test's home."""
    monkeypatch.setattr(custom, 'GIT_PREFIX', home / '.local')


def put_in_place(home: Path, entry: catalog.CustomInstaller) -> Path:
    """This tool at an old version: its checkout where it has one, and its binary."""
    if entry.installed_path:
        Path(custom.installed_path(entry.installed_path, LINUX)).expanduser().mkdir(parents=True)
    (home / '.local' / 'share' / entry.name / '.git').mkdir(parents=True)
    return executable(home / '.local' / 'bin', entry.executable, OLD)


# ─────────────────────────────────────────────────────────────────────────────
# The registry itself
# ─────────────────────────────────────────────────────────────────────────────


def test_every_declared_installer_has_a_function_and_the_hosts_a_probe_tries(declared: dict[str, catalog.CustomInstaller]) -> None:
    """Both directions. A function nothing declares is dead code that reads as coverage,
    and a tool absent from `SOURCES` probes nothing and reports no block."""
    assert set(declared) == set(custom.INSTALLERS) == set(custom.SOURCES)


def test_an_undeclared_name_is_refused_rather_than_crashing() -> None:
    made_up = catalog.CustomInstaller(name='nosuchtool', description='invented')

    assert custom.install(made_up, LINUX).kind is Kind.DECLARATION_INVALID


def test_macos_never_plans_awscli_because_homebrew_has_the_formula(declared: dict[str, catalog.CustomInstaller]) -> None:
    """Returning success from the installer having done nothing is still a planned item, a
    measured row and a printed line on every run of a Mac with nothing wrong."""
    assert not planning.available(declared['awscli'], resolved('macos').coordinates)
    assert planning.available(declared['awscli'], resolved('archlinux').coordinates)


BATS_REPOS = ('bats-core/bats-core', 'bats-core/bats-support', 'bats-core/bats-assert')
MOUNT_S3 = 'https://s3.amazonaws.com/mountpoint-s3-release'


@pytest.mark.parametrize(
    ('tool', 'target', 'urls'),
    [
        pytest.param('bats', LINUX, tuple(f'https://github.com/{slug}.git' for slug in BATS_REPOS), id='bats'),
        pytest.param('awscli', LINUX, ('https://awscli.amazonaws.com/awscli-exe-linux-x86_64.zip',), id='awscli'),
        pytest.param('awscli', LINUX_ARM, ('https://awscli.amazonaws.com/awscli-exe-linux-aarch64.zip',), id='awscli-arm'),
        pytest.param('awscli', DARWIN, (), id='awscli-macos'),
        pytest.param('mount-s3', LINUX, (f'{MOUNT_S3}/latest/x86_64/mount-s3.tar.gz', f'{MOUNT_S3}/public_keys/KEYS'), id='mount-s3'),
        pytest.param('mount-s3', DARWIN, (), id='mount-s3-macos'),
        pytest.param('terraform-ls', LINUX, ('https://releases.hashicorp.com/terraform-ls/',), id='terraform-ls'),
        pytest.param(
            'claude-code',
            LINUX,
            ('https://claude.ai/install.sh', 'https://downloads.claude.ai/claude-code-releases/latest'),
            id='claude-code',
        ),
    ],
)
def test_a_probe_tries_a_url_that_answers_wherever_the_install_would_reach(
    declared: dict[str, catalog.CustomInstaller], tool: str, target: Target, urls: tuple[str, ...]
) -> None:
    """mount-s3's bucket root refuses a listing, and terraform-ls's asset name carries a
    version nothing has asked for yet. Probing either reports a block that does not exist.
    A platform that installs the tool elsewhere, or not at all, names nothing."""
    assert tuple(source.url for source in custom.sources(declared[tool], target)) == urls


def test_a_personal_cli_probes_its_script_host_and_clones_its_repo(declared: dict[str, catalog.CustomInstaller]) -> None:
    entry = declared['theme']

    assert custom.sources(entry, LINUX) == (
        custom.Source(entry.install_url),
        custom.Source('https://github.com/datapointchris/theme.git', custom.Reach.CLONE),
    )


# ─────────────────────────────────────────────────────────────────────────────
# Offline
# ─────────────────────────────────────────────────────────────────────────────

ONE_PER_FUNCTION = sorted({function: name for name, function in custom.INSTALLERS.items()}.values())


@pytest.mark.parametrize('tool', ONE_PER_FUNCTION)
@pytest.mark.usefixtures('git_under_home')
def test_an_installed_tool_is_left_alone_offline(
    declared: dict[str, catalog.CustomInstaller], home: Path, bundle: Path, upstreams: FakeUpstreams, tool: str
) -> None:
    """Every one of these updates over the network. Failing would report a machine as
    broken for being exactly what its bundle made it."""
    binary = put_in_place(home, declared[tool])

    result = custom.install(declared[tool], LINUX, routes=OFFLINE)

    assert (result.ok, result.kind) == (True, Kind.UNCHANGED)
    assert upstreams.asked == []
    assert binary.read_text() == OLD


@pytest.mark.parametrize('tool', ONE_PER_FUNCTION)
@pytest.mark.usefixtures('git_under_home')
def test_an_absent_tool_no_bundle_carries_is_refused_offline_and_names_what_it_needed(
    declared: dict[str, catalog.CustomInstaller], home: Path, bundle: Path, upstreams: FakeUpstreams, tool: str
) -> None:
    """Refused, because a machine missing a tool its bundle never carried is no failed
    install. A row reported ok would put a tick before a sentence saying nothing was
    installed."""
    result = custom.install(declared[tool], LINUX, routes=OFFLINE)

    assert (result.ok, result.refused, result.kind) == (False, True, Kind.NOT_IN_BUNDLE)
    assert 'https://' in result.detail
    assert str(paths.staging_dir()) in result.detail or 'no bundle stages it' in result.detail
    assert upstreams.asked == []


# ─────────────────────────────────────────────────────────────────────────────
# Vendors whose own script installs them
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ('tool', 'installed', 'routes', 'staged'),
    [
        pytest.param('theme', False, ONLINE, False, id='theme'),
        pytest.param('theme', False, OFFLINE, True, id='theme-offline'),
        pytest.param('bashselfupdate', True, ONLINE, False, id='bashselfupdate-installed'),
        pytest.param('claude-code', True, ONLINE, False, id='claude-code-behind'),
        pytest.param('claude-code', True, ONLINE, True, id='claude-code-behind-with-a-bundle'),
        pytest.param('claude-code', False, OFFLINE, True, id='claude-code-offline'),
    ],
)
def test_a_vendor_script_runs_from_the_bundle_wherever_one_carries_it(
    declared: dict[str, catalog.CustomInstaller],
    home: Path,
    bundle: Path,
    bash: None,
    upstreams: FakeUpstreams,
    tool: str,
    installed: bool,
    routes: routing.Routes,
    staged: bool,
) -> None:
    """A script is served from an unversioned URL, so a machine restoring from a bundle
    runs the one that bundle was built against.

    For bashselfupdate and claude-code the script is the update too. bashselfupdate is a
    sourced library, so nothing of it lands on PATH to confirm."""
    entry = declared[tool]
    if installed:
        put_in_place(home, entry)
    upstreams.serve(entry.install_url, b'echo network > "$HOME/ran"\n')
    if staged:
        (bundle / 'scripts' / f'{tool}-install.sh').write_text('echo bundle > "$HOME/ran"\n')

    result = custom.install(entry, LINUX, routes=routes)

    assert (result.ok, result.kind) == (True, Kind.APPLIED), result.detail
    assert (home / 'ran').read_text() == ('bundle\n' if staged else 'network\n')
    assert upstreams.asked == ([] if staged else [entry.install_url])


@pytest.mark.parametrize(
    ('tool', 'script', 'kind', 'said'),
    [
        pytest.param('claude-code', 'echo disk full; exit 1', Kind.COMMAND_FAILED, 'disk full', id='script-fails'),
        pytest.param('claude-code', 'echo another process is currently installing; exit 1', Kind.UNCHANGED, '', id='lock-held'),
        pytest.param('claude-code', '', Kind.DOWNLOAD_FAILED, 'no route to host', id='claude-code-unreachable'),
        pytest.param('theme', '', Kind.DOWNLOAD_FAILED, 'no route to host', id='theme-unreachable'),
    ],
)
def test_a_vendor_script_that_installs_nothing_says_why_unless_another_process_is_installing(
    declared: dict[str, catalog.CustomInstaller],
    home: Path,
    bundle: Path,
    bash: None,
    upstreams: FakeUpstreams,
    tool: str,
    script: str,
    kind: Kind,
    said: str,
) -> None:
    """Claude Code's background updater takes the same lock, so whoever holds it is
    installing, and the binary already there keeps working meanwhile."""
    if script:
        upstreams.serve(declared[tool].install_url, script.encode())
    else:
        upstreams.down |= {'claude.ai', 'raw.githubusercontent.com'}

    result = custom.install(declared[tool], LINUX)

    assert (result.ok, result.kind) == (kind is Kind.UNCHANGED, kind)
    assert said in result.detail


@pytest.mark.parametrize(
    ('code', 'kind', 'said'),
    [
        pytest.param(0, Kind.APPLIED, '', id='updates'),
        pytest.param(1, Kind.COMMAND_FAILED, 'font update exited 1', id='update-fails'),
        pytest.param(None, Kind.NOT_ON_PATH, 'not on PATH', id='binary-vanished'),
    ],
)
def test_a_live_checkout_is_updated_by_the_tool_itself(
    declared: dict[str, catalog.CustomInstaller],
    home: Path,
    bundle: Path,
    upstreams: FakeUpstreams,
    tmp_path: Path,
    code: int | None,
    kind: Kind,
    said: str,
) -> None:
    """Re-running the install script over a live checkout would be a worse copy of the
    `update` the tool ships. The tool prints its own verdict, so success adds none:
    `font updated` under `font already at latest` is redundant and false."""
    put_in_place(home, declared['font']).unlink()
    if code is not None:
        install_spy(home / '.local' / 'bin', tmp_path / 'record', name='font', code=code)

    result = custom.install(declared['font'], LINUX)

    assert (result.ok, result.kind) == (code == 0, kind)
    assert said in result.detail
    assert bool(result.detail) is bool(said)
    assert recorded(tmp_path / 'record') == ([['update']] if code is not None else [])
    assert upstreams.asked == []


# ─────────────────────────────────────────────────────────────────────────────
# Vendors with their own distribution
# ─────────────────────────────────────────────────────────────────────────────


def tarball(members: dict[str, bytes]) -> bytes:
    body = io.BytesIO()
    with tarfile.open(fileobj=body, mode='w:gz') as archive:
        for name, payload in members.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(payload), 0o755
            archive.addfile(info, io.BytesIO(payload))
    return body.getvalue()


def zipped(members: dict[str, bytes]) -> bytes:
    body = io.BytesIO()
    with zipfile.ZipFile(body, 'w') as archive:
        for name, payload in members.items():
            archive.writestr(name, payload)
    return body.getvalue()


@dc.dataclass(frozen=True)
class Signed:
    """One vendor's archive, its detached signature and the key that signs it."""

    archive: str
    body: bytes
    signature: str
    pinned: str
    keys: str = ''
    """Where the vendor serves its keys, or '' where dotfiles ships them."""


AWS_INSTALL = b"""#!/bin/sh
printf '%s\\n' "$@" > "$HOME/aws-install-arguments"
printf '#!/bin/sh\\necho 9.9.9\\n' > "$HOME/.local/bin/aws"
"""

SIGNED = {
    'awscli': Signed(
        'https://awscli.amazonaws.com/awscli-exe-linux-x86_64.zip', zipped({'aws/install': AWS_INSTALL}), '.sig', custom.AWSCLI_KEYS[0]
    ),
    'mount-s3': Signed(
        f'{MOUNT_S3}/latest/x86_64/mount-s3.tar.gz',
        tarball({'bin/mount-s3': NEW}),
        '.asc',
        custom.MOUNT_S3_KEYS[0],
        f'{MOUNT_S3}/public_keys/KEYS',
    ),
    'telegraf': Signed(
        'https://dl.influxdata.com/telegraf/releases/telegraf-1.40.4_linux_amd64.tar.gz',
        tarball({'telegraf-1.40.4/usr/bin/telegraf': NEW}),
        '.asc',
        custom.TELEGRAF_KEYS[0],
        custom.TELEGRAF_KEY_URL,
    ),
}


def serve(upstreams: FakeUpstreams, vendor: Signed) -> None:
    upstreams.publish_release('influxdata/telegraf', 'v1.40.4')
    upstreams.serve(vendor.archive, vendor.body)
    upstreams.serve(f'{vendor.archive}{vendor.signature}', b'signature')
    if vendor.keys:
        upstreams.serve(vendor.keys, b'keys')


def gpg(fake_bin: Path, record: Path, *keys: str, verify: int = 0, delete: int = 0) -> None:
    """A `gpg` holding `keys` once it has imported. The last carries a subkey of its own."""
    listing = ''.join(f'pub:::::::::\nfpr:::::::::{key}:\n' for key in keys) + 'sub:::::::::\nfpr:::::::::SUBKEY:\n'
    does = f"""
    if not os.path.isdir(os.environ['GNUPGHOME']):
        sys.exit(2)
    if '--list-keys' in argv:
        sys.stdout.write({listing!r})
    sys.exit({verify} if '--verify' in argv else {delete} if '--delete-keys' in argv else 0)
    """
    install_spy(fake_bin, record, name='gpg', does=does)


@pytest.mark.parametrize('tool', sorted(SIGNED))
def test_a_signed_archive_is_verified_against_the_pinned_key_alone_and_then_installed(
    declared: dict[str, catalog.CustomInstaller], home: Path, fake_bin: Path, tmp_path: Path, upstreams: FakeUpstreams, tool: str
) -> None:
    """The tool is installed already, because presence is not currency. Reaching here means
    the machine is behind.

    `gpg --verify` accepts a signature from any key it holds, so a rogue key served beside
    the pinned one would sign a tampered archive if it stayed."""
    vendor = SIGNED[tool]
    binary = put_in_place(home, declared[tool])
    serve(upstreams, vendor)
    gpg(fake_bin, tmp_path / 'gpg-record', vendor.pinned, 'ROGUE')

    result = custom.install(declared[tool], LINUX)

    assert (result.ok, result.kind) == (True, Kind.APPLIED), result.detail
    assert binary.read_bytes() == NEW
    imported, listed, deleted, verified = recorded(tmp_path / 'gpg-record')
    assert ('--import' in imported, '--list-keys' in listed, '--verify' in verified) == (True, True, True)
    assert deleted[deleted.index('--delete-keys') + 1 :] == ['ROGUE']
    if tool == 'awscli':
        directories = ['--install-dir', str(home / '.local' / 'aws-cli'), '--bin-dir', str(home / '.local' / 'bin')]
        assert (home / 'aws-install-arguments').read_text().splitlines() == [*directories, '--update']


@pytest.mark.parametrize(
    ('tool', 'broken'),
    [
        *((tool, 'bad-signature') for tool in sorted(SIGNED)),
        *(('mount-s3', broken) for broken in ('no-gpg', 'unpinned-key', 'rogue-key-stays', 'no-signature', 'no-keys')),
    ],
)
def test_an_archive_whose_signature_cannot_be_trusted_is_not_installed(
    declared: dict[str, catalog.CustomInstaller],
    home: Path,
    fake_bin: Path,
    tmp_path: Path,
    upstreams: FakeUpstreams,
    tool: str,
    broken: str,
) -> None:
    """The keys come from the bucket that serves the archive, so importing whatever they
    hold proves only that the bucket agrees with itself. `gnupg` is a core package, so a
    machine without it is broken rather than one that may skip the check."""
    vendor = SIGNED[tool]
    serve(upstreams, vendor)
    withheld = {'no-signature': f'{vendor.archive}{vendor.signature}', 'no-keys': vendor.keys}.get(broken)
    if withheld:
        del upstreams.plain[withheld]
    if broken != 'no-gpg':
        keys = ('DEADBEEF',) if broken == 'unpinned-key' else (vendor.pinned, 'ROGUE')
        gpg(fake_bin, tmp_path / 'record', *keys, verify=broken == 'bad-signature', delete=broken == 'rogue-key-stays')

    result = custom.install(declared[tool], LINUX)

    assert (result.ok, result.kind) == (False, Kind.UNVERIFIED)
    assert not (home / '.local' / 'bin' / declared[tool].executable).exists()
    assert not (home / 'aws-install-arguments').exists()


TERRAFORM_LS = 'https://releases.hashicorp.com/terraform-ls/0.39.0'
TERRAFORM_LS_ZIP = 'terraform-ls_0.39.0_linux_amd64.zip'


@pytest.mark.parametrize(
    ('checksums', 'said'),
    [
        pytest.param('{digest}  {asset}\n', '', id='match'),
        pytest.param('0000  {asset}\n', 'checksum mismatch', id='mismatch'),
        pytest.param('{digest}  another.zip\n', 'does not name', id='unlisted'),
        pytest.param('', 'could not be verified', id='unserved'),
    ],
)
def test_terraform_ls_is_replaced_only_by_a_zip_its_published_checksums_name(
    declared: dict[str, catalog.CustomInstaller], home: Path, upstreams: FakeUpstreams, checksums: str, said: str
) -> None:
    """HashiCorp publishes a checksums file for every release, so one that will not arrive
    means something is wrong with the download path."""
    binary = put_in_place(home, declared['terraform-ls'])
    archive = zipped({'terraform-ls': NEW})
    upstreams.publish_release('hashicorp/terraform-ls', 'v0.39.0')
    upstreams.serve(f'{TERRAFORM_LS}/{TERRAFORM_LS_ZIP}', archive)
    if checksums:
        listing = checksums.format(digest=hashlib.sha256(archive).hexdigest(), asset=TERRAFORM_LS_ZIP)
        upstreams.serve(f'{TERRAFORM_LS}/terraform-ls_0.39.0_SHA256SUMS', listing.encode())

    result = custom.install(declared['terraform-ls'], LINUX)

    assert (result.ok, result.kind) == (not said, Kind.UNVERIFIED if said else Kind.APPLIED), result.detail
    assert said in result.detail
    assert binary.read_bytes() == (OLD.encode() if said else NEW)


BATS_CLONES = """
if {refused!r} and {refused!r} in argv[-2]:
    sys.exit(128)
os.mkdir(argv[-1])
open(argv[-1] + '/install.sh', 'w').write('echo "$@" > "$HOME/bats-prefix"\\n')
"""


@pytest.mark.parametrize('refused', ['', 'bats-assert'], ids=['all-three', 'a-helper-will-not-clone'])
def test_bats_is_installed_from_its_release_tag_beside_the_helpers_its_suites_load(
    declared: dict[str, catalog.CustomInstaller],
    home: Path,
    fake_bin: Path,
    bash: None,
    tmp_path: Path,
    upstreams: FakeUpstreams,
    capsys: pytest.CaptureFixture[str],
    refused: str,
) -> None:
    """bats runs without a helper, and a suite that needs one fails at its `load` line, so
    failing here would take the runner away too. The missing one is measured instead,
    which is what lets `check` name it."""
    entry = declared['bats']
    put_in_place(home, entry)
    upstreams.publish_release('bats-core/bats-core', 'v1.14.0')
    install_spy(fake_bin, tmp_path / 'record', name='git', does=BATS_CLONES.format(refused=refused))
    assert custom.missing_parts(entry) == ('bats-support', 'bats-assert')

    result = custom.install(entry, LINUX)

    assert result.ok, result.detail
    core, support, asserts = (f'https://github.com/{slug}.git' for slug in BATS_REPOS)
    shallow = ['clone', '--quiet', '--depth', '1']
    assert [argv[:-1] for argv in recorded(tmp_path / 'record')] == [
        [*shallow, '--branch', 'v1.14.0', core],
        [*shallow, support],
        [*shallow, asserts],
    ]
    assert (home / 'bats-prefix').read_text().strip() == str(home / '.local')
    assert custom.missing_parts(entry) == ((refused,) if refused else ())
    assert ('could not clone bats-assert' in capsys.readouterr().err) is bool(refused)
    assert custom.missing_parts(declared['awscli']) == (), 'every other installer leaves one binary and nothing beside it'


@pytest.mark.parametrize('tool', ['terraform-ls', 'telegraf', 'bats'])
def test_a_version_that_cannot_be_read_is_told_apart_from_a_network_that_delivers_nothing(
    declared: dict[str, catalog.CustomInstaller], home: Path, upstreams: FakeUpstreams, tool: str
) -> None:
    """A repo publishing nothing is `packages.yml`'s to correct. A service that refused is a
    rate limit or a credential. Bytes that never arrived are a CA, a proxy or a firewall.
    `--json` carries only the kind, so the kinds have to separate them."""
    empty = custom.install(declared[tool], LINUX)
    upstreams.rate_limit_spent = True
    refused = custom.install(declared[tool], LINUX)
    upstreams.down.add('api.github.com')
    unreachable = custom.install(declared[tool], LINUX)

    assert [result.ok for result in (empty, refused, unreachable)] == [False] * 3
    assert [result.kind for result in (empty, refused)] == [Kind.VERSION_UNRESOLVED] * 2
    assert unreachable.kind is Kind.DOWNLOAD_FAILED
    assert 'publishes no release' in empty.detail
    assert 'could not read the releases of' in unreachable.detail
