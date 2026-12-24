"""The whole offline build, driven through `dotfiles bundle create`.

**One seam, and it is the network.** `FakeUpstreams` answers every request where
the socket would be. `catalog.load`, `resolve.resolve`, `machines.load`, `tarfile`,
the download cache, the checksum check and every `add_*` adder are the real ones,
which is what makes a row in the manifest evidence that the real adder wrote it.

**The declaration is synthetic**, and `$DOTFILES_DIR` names the tree holding it. A
test that read this checkout's `install/packages.yml` would be a description of
today's package list, failing on the next unrelated addition. It declares one entry
for each shape an upstream publishes, so one full build crosses them all.

`tests/matrix/test_sparse_bundles.py` holds what the target decides from a sparse
bundle, and `tests/matrix/test_report_bundle_network.py` the usage errors a missing
`--profile` or an unknown `--arch` gets.
"""

from __future__ import annotations

import dataclasses as dc
import datetime as dt
import gzip
import hashlib
import io
import json
import os
import tarfile
import time
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from fake_upstreams import FakeUpstreams
from typer.testing import CliRunner

from dotfiles import catalog
from dotfiles import crates_io
from dotfiles import create_bundle
from dotfiles import offline_bundle
from dotfiles import paths
from dotfiles import profile as profiles
from dotfiles import status as status_document
from dotfiles.coordinates import Arch
from dotfiles.coordinates import OSFamily
from dotfiles.coordinates import Target
from dotfiles.main import app
from dotfiles.providers import bundle as bundle_format
from dotfiles.providers import cargo
from dotfiles.providers import ghrelease
from dotfiles.providers import gotool
from dotfiles.providers import releases
from dotfiles.providers import toolchain
from dotfiles.providers import winget
from dotfiles.vocabulary import ExitCode

MACHINE = 'box'
WINDOWS_MACHINE = 'winbox'

LINUX = Target(OSFamily.LINUX, Arch.X86_64)
LINUX_ARM = Target(OSFamily.LINUX, Arch.ARM64)
MACOS = Target(OSFamily.DARWIN, Arch.X86_64)
MACOS_ARM = Target(OSFamily.DARWIN, Arch.ARM64)
WINDOWS = Target(OSFamily.WINDOWS, Arch.X86_64)
WINDOWS_ARM = Target(OSFamily.WINDOWS, Arch.ARM64)

LAZYGIT, LAZYGIT_TAG = 'jesseduffield/lazygit', 'v0.45.0'
FZF, FZF_TAG = 'junegunn/fzf', 'v0.55.0'
KUSTOMIZE, KUSTOMIZE_TAG = 'kubernetes-sigs/kustomize', 'kustomize/v5.6.0'
TASK, TASK_TAG = 'go-task/task', 'v3.44.0'
GDU, GDU_TAG = 'dundee/gdu', 'v5.30.1'
CHEAT, CHEAT_TAG = 'cheat/cheat', '4.4.4'
GOFUMPT, GOFUMPT_TAG = 'mvdan/gofumpt', 'v0.7.0'
RIPGREP, RIPGREP_TAG = 'BurntSushi/ripgrep', '14.1.1'
FNM, FNM_TAG = 'Schniz/fnm', 'v1.38.1'
BROOT, BROOT_TAG = 'Canop/broot', 'v1.44.6'
JQ, JQ_TAG = 'jqlang/jq', 'jq-1.7.1'
FD, FD_TAG = 'sharkdp/fd', 'v10.2.0'
THEME, THEME_TAG = 'datapointchris/theme', 'v6.5.0'
MONOREPO, MONOREPO_TAG = 'owner/monorepo', 'cli/v0.9.0'
UV, UV_TAG = create_bundle.UV_REPO, '0.9.9'
EZA = 'eza-community/eza'

THEME_SCRIPT = 'https://raw.githubusercontent.com/datapointchris/theme/v1.0.0/install.sh'
MONOREPO_SCRIPT = 'https://raw.githubusercontent.com/owner/monorepo/main/install.sh'
VENDOR_SCRIPT = 'https://vendor.example.invalid/install.sh'

# A pattern here is a literal name upstream publishes, which the build has to arrive
# at. Expanding one is the naming tables' subject, at the end of this file.
PACKAGES: dict[str, Any] = {
    'github_releases': [
        {'name': 'lazygit', 'repo': LAZYGIT},
        # The one declared tool that owes a file its release does not carry.
        {'name': 'fzf', 'repo': FZF},
        {'name': 'kustomize', 'repo': KUSTOMIZE, 'release_tag_prefix': 'kustomize/'},
    ],
    # The four shapes a Go release ships: a tarball, one naming the binary after its
    # platform, a lone gzipped binary, and the bare executable. `go-task` installs
    # `task`, because a row is keyed on one of the two names and its file is the other.
    'go_tools': [
        {'name': 'go-task', 'command': 'task', 'package': 'x', 'github_repo': TASK, 'binary_pattern': 'task.tar.gz'},
        {'name': 'gdu', 'package': 'x', 'github_repo': GDU, 'binary_pattern': 'gdu.tar.gz'},
        {'name': 'cheat', 'package': 'x', 'github_repo': CHEAT, 'binary_pattern': 'cheat.gz'},
        {'name': 'gofumpt', 'package': 'x', 'github_repo': GOFUMPT, 'binary_pattern': 'gofumpt_linux'},
    ],
    # A tarball, a zip holding the binary, a zip holding one for every platform, and a
    # crate naming no release to stage from.
    'cargo_packages': [
        {'name': 'ripgrep', 'command': 'rg', 'github_repo': RIPGREP, 'binary_pattern': 'ripgrep.tar.gz'},
        {'name': 'fnm', 'github_repo': FNM, 'binary_pattern': 'fnm.zip'},
        {'name': 'broot', 'github_repo': BROOT, 'binary_pattern': 'broot.zip'},
        {'name': 'zoxide'},
    ],
    # A bare `.exe` under the publisher's name, one already under its own, and a zip.
    'winget_packages': [
        {'name': 'jq', 'winget': 'jqlang.jq', 'repo': JQ, 'asset': 'jq-windows-amd64.exe'},
        {'name': 'fd', 'winget': 'sharkdp.fd', 'repo': FD, 'asset': 'fd.exe'},
        {'name': 'ripgrep', 'command': 'rg', 'winget': 'BurntSushi.ripgrep', 'repo': RIPGREP, 'asset': 'rg.zip'},
    ],
    # A script pinned at one tag whose repo has moved to another, one from a repo that
    # releases several tools, one no repo is named for, and an entry that never opted in.
    'custom_installers': [
        {
            'name': 'theme',
            'repo': THEME,
            'install_url': THEME_SCRIPT,
            'bundle_install_script': True,
            'description': 'Unified theming',
        },
        {
            'name': 'monocli',
            'repo': MONOREPO,
            'release_tag_prefix': 'cli/',
            'install_url': MONOREPO_SCRIPT,
            'bundle_install_script': True,
            'description': 'One tool of several its repo releases',
        },
        {
            'name': 'vendor-cli',
            'command': 'vendor',
            'install_url': VENDOR_SCRIPT,
            'bundle_install_script': True,
            'description': 'A tool that ships itself',
        },
        {'name': 'awscli', 'command': 'aws', 'description': 'AWS CLI'},
    ],
}

PROFILES: dict[str, dict[str, Any]] = {
    MACHINE: {
        'schema_version': 1,
        'machine': MACHINE,
        'platform': 'linux',
        **{
            section: [entry['name'] for entry in PACKAGES[section]]
            for section in ('github_releases', 'go_tools', 'cargo_packages', 'custom_installers')
        },
    },
    WINDOWS_MACHINE: {
        'schema_version': 1,
        'machine': WINDOWS_MACHINE,
        'platform': {'package_manager': 'winget', 'os_family': 'windows', 'display_stack': 'none', 'virtualization': 'none'},
        'winget_packages': [entry['name'] for entry in PACKAGES['winget_packages']],
    },
}


def digest(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def tarball(member: str, body: bytes) -> bytes:
    """A real `.tar.gz` holding one executable."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode='w:gz') as archive:
        info = tarfile.TarInfo(member)
        info.size, info.mode = len(body), 0o755
        archive.addfile(info, io.BytesIO(body))
    return buffer.getvalue()


def zipped(**members: bytes) -> bytes:
    """A real `.zip`, whose members carry no mode, as the publishers' own do not."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        for member, body in members.items():
            archive.writestr(member, body)
    return buffer.getvalue()


def asset_named(tool: str, tag: str, target: Target = LINUX) -> str:
    """What a release binary's asset is called, asked of the table that names it."""
    return releases.ASSETS[tool](tag, target).name


LAZYGIT_ASSET = asset_named('lazygit', LAZYGIT_TAG)
FZF_ASSET = asset_named('fzf', FZF_TAG)
KUSTOMIZE_ASSET = asset_named('kustomize', KUSTOMIZE_TAG)

UV_ARCHIVE = 'uv-x86_64-unknown-linux-gnu.tar.gz'
UV_ARCHIVE_ARM = 'uv-aarch64-unknown-linux-gnu.tar.gz'
UV_ARCHIVE_WINDOWS = 'uv-x86_64-pc-windows-msvc.zip'

RG_SCRIPT = b'#!/bin/sh\necho "ripgrep 14.1.1"\n'
"""A binary that prints its version as a cargo-built one does, because installing it runs it."""


def stock(upstream: FakeUpstreams) -> FakeUpstreams:
    """Everything the declaration above resolves to, published as upstream has it.

    A release offers a digest per asset, a checksums file, both, or neither, and a
    checksums file can omit an asset. Each of the five is here once.
    """
    upstream.publish_release(LAZYGIT, LAZYGIT_TAG, **{LAZYGIT_ASSET: tarball('lazygit', b'LAZYGIT')})
    upstream.publish_release(FZF, FZF_TAG, **{FZF_ASSET: tarball('fzf', b'FZF')})
    upstream.publish_release(KUSTOMIZE, KUSTOMIZE_TAG, **{KUSTOMIZE_ASSET: tarball('kustomize', b'KUSTOMIZE')})
    upstream.serve(releases.COMPANIONS['fzf'][0].url(FZF_TAG), b'#!/bin/sh\n# fzf-tmux\n')

    upstream.publish_release(TASK, TASK_TAG, checksums=False, **{'task.tar.gz': tarball('task', b'TASK')})
    upstream.publish_release(GDU, GDU_TAG, **{'gdu.tar.gz': tarball('gdu_linux_amd64', b'GDU')})
    upstream.publish_release(CHEAT, CHEAT_TAG, checksums=False, digests=False, **{'cheat.gz': gzip.compress(b'CHEAT')})
    upstream.publish_release(GOFUMPT, GOFUMPT_TAG, gofumpt_linux=b'GOFUMPT')

    upstream.publish_release(
        RIPGREP,
        RIPGREP_TAG,
        digests=False,
        **{'ripgrep.tar.gz': tarball('rg', RG_SCRIPT), 'rg.zip': zipped(**{'ripgrep-14.1.1/rg.exe': b'RG.EXE'})},
    )
    omitting = f'{digest(b"ANOTHER ASSET")}  source.tar.gz\n'.encode()
    upstream.publish_release(FNM, FNM_TAG, checksums=False, digests=False, **{'fnm.zip': zipped(fnm=b'FNM'), 'checksums.txt': omitting})
    # The repo tags a release ahead of the crate, and what currency measures is the crate.
    upstream.publish_release(FNM, 'v1.39.0', **{'fnm.zip': zipped(fnm=b'FNM AHEAD OF ITS CRATE')})
    upstream.publish_release(
        BROOT,
        BROOT_TAG,
        **{
            'broot.zip': zipped(
                **{
                    'aarch64-apple-darwin/broot': b'ANOTHER PLATFORM',
                    'x86_64-unknown-linux-gnu/broot': b'BROOT',
                    'x86_64-unknown-linux-musl/broot': b'ANOTHER PLATFORM',
                }
            )
        },
    )
    for crate, tag in (('ripgrep', RIPGREP_TAG), ('fnm', FNM_TAG), ('broot', BROOT_TAG)):
        upstream.publish_crate(crate, tag.lstrip('v'))

    upstream.publish_release(JQ, JQ_TAG, **{'jq-windows-amd64.exe': b'JQ.EXE'})
    upstream.publish_release(FD, FD_TAG, **{'fd.exe': b'FD.EXE'})
    upstream.publish_release(THEME, THEME_TAG)
    upstream.publish_release(MONOREPO, MONOREPO_TAG)
    for name, url in (('theme', THEME_SCRIPT), ('monocli', MONOREPO_SCRIPT), ('vendor', VENDOR_SCRIPT)):
        upstream.serve(url, f'#!/bin/sh\n# {name}\n'.encode())
    upstream.publish_release(
        UV,
        UV_TAG,
        **{UV_ARCHIVE: tarball('uv', b'UV'), UV_ARCHIVE_ARM: tarball('uv', b'UV'), UV_ARCHIVE_WINDOWS: zipped(**{'uv.exe': b'UV.EXE'})},
    )
    return upstream


def downloads_from(repo: str, tag: str) -> str:
    """The prefix every asset of one release is served under."""
    return f'https://github.com/{repo}/releases/download/{tag}/'


@pytest.fixture
def upstream(upstreams: FakeUpstreams) -> FakeUpstreams:
    """The shared fake, holding everything this file's declaration resolves to."""
    return stock(upstreams)


@pytest.fixture(autouse=True)
def declaration(tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A synthetic `install/` tree that `$DOTFILES_DIR` names, and each box's profile in the working directory.

    Autouse because every test in this file builds from a declaration, and without it
    a run reads this checkout's real catalog.
    """
    install = tmp_path / 'repo' / 'install'
    install.mkdir(parents=True)
    (install / 'packages.yml').write_text(yaml.safe_dump(PACKAGES, sort_keys=False))
    (install / 'flags.yml').write_text('')
    # uv's pin is read from the hook rev, so it must name the release `stock` publishes.
    (install.parent / '.pre-commit-config.yaml').write_text(f'repos:\n  - repo: {toolchain.UV_HOOK_REPO}\n    rev: "{UV_TAG}"\n')
    monkeypatch.setenv('DOTFILES_DIR', str(install.parent))
    for name, declared in PROFILES.items():
        (tmp_path / f'{name}.yml').write_text(yaml.safe_dump(declared, sort_keys=False))
    monkeypatch.chdir(tmp_path)
    return install


@dc.dataclass(frozen=True)
class Built:
    """One `bundle create` run: its status, what it printed, and what it packed."""

    exit_code: int
    stdout: str
    stderr: str
    archive: Path | None

    @property
    def rows(self) -> list[str]:
        """The rows of `manifest.txt`, each `category|name|version|filename`, sorted."""
        lines = self._read(bundle_format.MANIFEST).decode().splitlines()
        return sorted(line for line in lines if line and not line.startswith('#'))

    @property
    def carried(self) -> set[str]:
        """Every tool's name that has a row, uv's own left out because every bundle carries it."""
        return {row.split('|')[1] for row in self.rows} - {toolchain.UV_BUNDLED}

    @property
    def described(self) -> dict[str, Any]:
        """`bundle.json`, which says what this bundle *is*."""
        return json.loads(self._read(bundle_format.DOCUMENT))

    @property
    def checksums(self) -> dict[str, str]:
        lines = self._read('checksums.txt').decode().splitlines()
        return {line.split()[1]: line.split()[0] for line in lines}

    @property
    def names(self) -> set[str]:
        """Every file in the archive, by its whole path."""
        with self._opened() as archive:
            return {member.name for member in archive.getmembers() if member.isfile()}

    @property
    def payloads(self) -> dict[str, tuple[bytes, bool]]:
        """What each staged file installs and whether it is executable, by its path in the bundle.

        A tarball is read through to the one binary inside it, because that is what the target gets out of it.
        """
        held = {}
        with self._opened() as archive:
            for member in (one for one in archive.getmembers() if one.isfile() and one.name.count('/') > 1):
                body, mode = archive.extractfile(member).read(), member.mode  # type: ignore[union-attr]
                if member.name.endswith('.tar.gz'):
                    with tarfile.open(fileobj=io.BytesIO(body)) as packed:
                        (binary,) = packed.getmembers()
                        body, mode = packed.extractfile(binary).read(), binary.mode  # type: ignore[union-attr]
                held[member.name.partition('/')[2]] = (body, bool(mode & 0o111))
        return held

    def _read(self, relative: str) -> bytes:
        with self._opened() as archive:
            return archive.extractfile(f'{create_bundle.ARCHIVE_MEMBER}/{relative}').read()  # type: ignore[union-attr]

    def _opened(self) -> tarfile.TarFile:
        assert self.archive is not None, self.stderr
        return tarfile.open(self.archive)


def run(machine: str, *argv: str) -> Built:
    """`dotfiles bundle create` for one box, in process, and whatever it left behind.

    In process rather than in a subprocess for the reason `tests/matrix` gives: the
    fixtures above guard this interpreter, and a CLI run outside it could download
    for real with nothing able to say it did.
    """
    asked = ['bundle', 'create', '--no-input', '--print-path', '--profile', f'{machine}.yml', '--arch', 'x86_64', *argv]
    result = CliRunner().invoke(app, asked)
    printed = result.stdout.strip()
    return Built(result.exit_code, result.stdout, ' '.join(result.stderr.split()), Path(printed) if printed else None)


def redeclare(install: Path, **sections: list[dict[str, Any]]) -> None:
    """Replace entries by name in each section, adding the ones it does not hold."""
    replaced = {
        section: list({entry['name']: entry for entry in (*entries, *sections.get(section, ()))}.values())
        for section, entries in PACKAGES.items()
    }
    (install / 'packages.yml').write_text(yaml.safe_dump(replaced, sort_keys=False))


# ─────────────────────────────────────────────────────────────────────────────
# A full build
# ─────────────────────────────────────────────────────────────────────────────


@dc.dataclass(frozen=True)
class Whole:
    """Everything a full build for one box holds, beside the four files at its root."""

    machine: str
    rows: list[str]
    payloads: dict[str, tuple[bytes, bool]]
    checked: list[tuple[str, str, str]]
    """The repo, tag and name of each asset whose digest upstream published."""


WHOLE = (
    Whole(
        MACHINE,
        rows=[
            f'binary|fzf|{FZF_TAG}|{FZF_ASSET}',
            f'binary|kustomize|v5.6.0|{KUSTOMIZE_ASSET}',
            f'binary|lazygit|{LAZYGIT_TAG}|{LAZYGIT_ASSET}',
            f'cargo|broot|{BROOT_TAG}|broot_1.44.6_x86_64-unknown-linux-gnu.tar.gz',
            f'cargo|fnm|{FNM_TAG}|fnm_1.38.1_x86_64-unknown-linux-gnu.tar.gz',
            f'cargo|ripgrep|{RIPGREP_TAG}|ripgrep.tar.gz',
            f'extra|fzf-tmux|{FZF_TAG}|fzf-tmux',
            f'go-binary|cheat|{CHEAT_TAG}|cheat',
            f'go-binary|gdu|{GDU_TAG}|gdu',
            f'go-binary|go-task|{TASK_TAG}|task',
            f'go-binary|gofumpt|{GOFUMPT_TAG}|gofumpt',
            'script|monocli|v0.9.0|monocli-install.sh',
            f'script|theme|{THEME_TAG}|theme-install.sh',
            'script|vendor-cli||vendor-cli-install.sh',
            f'uv|uv|{UV_TAG}|uv',
        ],
        payloads={
            'bin/uv': (b'UV', True),
            f'binaries/{FZF_ASSET}': (b'FZF', True),
            f'binaries/{KUSTOMIZE_ASSET}': (b'KUSTOMIZE', True),
            f'binaries/{LAZYGIT_ASSET}': (b'LAZYGIT', True),
            'binaries/broot_1.44.6_x86_64-unknown-linux-gnu.tar.gz': (b'BROOT', True),
            'binaries/fnm_1.38.1_x86_64-unknown-linux-gnu.tar.gz': (b'FNM', True),
            'binaries/fzf-tmux': (b'#!/bin/sh\n# fzf-tmux\n', False),
            'binaries/ripgrep.tar.gz': (RG_SCRIPT, True),
            'go-binaries/cheat': (b'CHEAT', True),
            'go-binaries/gdu': (b'GDU', True),
            'go-binaries/gofumpt': (b'GOFUMPT', True),
            'go-binaries/task': (b'TASK', True),
            'scripts/monocli-install.sh': (b'#!/bin/sh\n# monocli\n', False),
            'scripts/theme-install.sh': (b'#!/bin/sh\n# theme\n', False),
            'scripts/vendor-cli-install.sh': (b'#!/bin/sh\n# vendor\n', False),
        },
        checked=[
            (UV, UV_TAG, UV_ARCHIVE),
            (LAZYGIT, LAZYGIT_TAG, LAZYGIT_ASSET),
            (FZF, FZF_TAG, FZF_ASSET),
            (KUSTOMIZE, KUSTOMIZE_TAG, KUSTOMIZE_ASSET),
            (TASK, TASK_TAG, 'task.tar.gz'),
            (GDU, GDU_TAG, 'gdu.tar.gz'),
            (GOFUMPT, GOFUMPT_TAG, 'gofumpt_linux'),
            (RIPGREP, RIPGREP_TAG, 'ripgrep.tar.gz'),
            (BROOT, BROOT_TAG, 'broot.zip'),
        ],
    ),
    Whole(
        WINDOWS_MACHINE,
        rows=[
            f'uv|uv|{UV_TAG}|uv.exe',
            f'winget|fd|{FD_TAG}|fd.exe',
            f'winget|jq|{JQ_TAG}|jq.exe',
            f'winget|ripgrep|{RIPGREP_TAG}|rg.exe',
        ],
        payloads={
            'bin/uv.exe': (b'UV.EXE', True),
            f'{winget.BUNDLE_BINARIES}/fd.exe': (b'FD.EXE', False),
            f'{winget.BUNDLE_BINARIES}/jq.exe': (b'JQ.EXE', False),
            f'{winget.BUNDLE_BINARIES}/rg.exe': (b'RG.EXE', False),
        },
        checked=[
            (UV, UV_TAG, UV_ARCHIVE_WINDOWS),
            (JQ, JQ_TAG, 'jq-windows-amd64.exe'),
            (FD, FD_TAG, 'fd.exe'),
            (RIPGREP, RIPGREP_TAG, 'rg.zip'),
        ],
    ),
)


@pytest.mark.parametrize('whole', WHOLE, ids=lambda one: one.machine)
def test_a_full_build_carries_every_declared_entry_unpacked_and_checked(upstream: FakeUpstreams, tmp_path: Path, whole: Whole) -> None:
    """A digest is recorded for each asset that was compared with one its release published, and for no other.

    The offline machine cannot ask upstream for a checksum, so a row missing here is a
    tool installing unverified, and a row for an asset nobody checked makes the
    installer log `verified` for it. `cheat.gz`, `fnm.zip` and `fzf-tmux` have none.
    """
    built = run(whole.machine)

    assert built.exit_code == ExitCode.CONVERGED, built.stderr
    assert built.rows == whole.rows
    assert built.payloads == whole.payloads
    assert built.checksums == {name: digest(upstream.releases[repo][tag].assets[name]) for repo, tag, name in whole.checked}
    assert {name for name in built.names if name.count('/') < 2} == {
        f'{create_bundle.ARCHIVE_MEMBER}/{name}' for name in (bundle_format.MANIFEST, bundle_format.DOCUMENT, 'checksums.txt', 'README.txt')
    }
    described = built.described
    assert {key: described[key] for key in ('machine', 'completeness', 'built_from', 'current', 'unstaged')} == {
        'machine': whole.machine,
        'completeness': 'full',
        'built_from': '',
        'current': {},
        'unstaged': {},
    }
    assert list(paths.archive_dir().glob('*.tar.gz')) == [built.archive]
    assert not list(tmp_path.glob('*.tar.gz')), 'the sweep reads the bundle cache alone, so an archive left here is never swept'


def test_a_bundle_is_named_for_its_machine_its_platform_and_the_utc_second_it_was_built(upstream: FakeUpstreams) -> None:
    """Archives from several boxes are ranked by name, and a local stamp would order them wrongly for half the year."""
    evening = dt.datetime(2026, 8, 7, 20, 0, tzinfo=dt.timezone(dt.timedelta(hours=-4)))

    archive = create_bundle.build(profiles.load(Path(f'{MACHINE}.yml').resolve()), 'arm64', use_cache=False, when=evening)

    described = Built(ExitCode.CONVERGED, '', '', archive).described
    assert archive.name == 'dotfiles-offline-v20260808T000000Z-box-linux-arm64.tar.gz'
    assert (described['created'], described['platform']) == ('2026-08-08T00:00:00Z', 'linux/arm64')


def test_what_a_build_stages_is_installed_offline_by_each_kind_s_own_provider(
    upstream: FakeUpstreams, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The bundler and the installer each read a row's name and a file's, and two that disagree are silent.

    The tool then installs from the network, which on the machine a bundle exists for
    means it does not install at all.
    """
    monkeypatch.setenv('DOTFILES_BUNDLE', str(home / 'staged'))
    for machine in (MACHINE, WINDOWS_MACHINE):
        archive = run(machine).archive
        assert archive is not None
        offline_bundle.stage(archive, machine, '')
    declared = catalog.load()

    def entry(section: str, name: str) -> Any:
        return next(one for one in declared.section(section) if one.name == name)

    installed = (
        cargo.install(entry('cargo_packages', 'ripgrep'), LINUX, offline=True, floor='', reinstall=False),
        gotool.install(entry('go_tools', 'go-task'), offline=True, floor=''),
        winget.install(entry('winget_packages', 'ripgrep'), home / 'winget', offline=True),
    )

    assert [result.detail for result in installed if not result.ok] == []
    assert (home / '.local' / 'share' / 'cargo' / 'bin' / 'rg').read_bytes() == RG_SCRIPT
    assert (home / '.local' / 'share' / 'go' / 'bin' / 'task').read_bytes() == b'TASK'
    assert (home / 'winget' / 'rg.exe').read_bytes() == b'RG.EXE'
    assert ghrelease.resolve_tag(entry('github_releases', 'kustomize'), offline=True) == KUSTOMIZE_TAG
    assert ghrelease.bundle_version('monocli', ('script',)) == 'v0.9.0'
    assert ghrelease.bundle_version('vendor-cli', ('script',)) is None, 'nothing says what version a vendor script installs'


# ─────────────────────────────────────────────────────────────────────────────
# What a build leaves out, and what it refuses
# ─────────────────────────────────────────────────────────────────────────────


@dc.dataclass(frozen=True)
class Broken:
    """Every way one box's entries can be unstageable, all at once."""

    machine: str
    arrange: Callable[[FakeUpstreams, Path], None]
    named: dict[str, str]
    """Each entry left out, and what its reason has to name."""
    carried: set[str]
    files: set[str]
    checked: set[str]


def break_the_linux_box(upstream: FakeUpstreams, install: Path) -> None:
    redeclare(
        install,
        github_releases=[{'name': 'lazygit', 'repo': LAZYGIT, 'version': '9.9.9'}, {'name': 'nosuchtool', 'repo': 'owner/nosuchtool'}],
        go_tools=[
            {'name': 'cheat', 'package': 'x', 'github_repo': CHEAT, 'binary_pattern': 'cheat.zip'},
            {'name': 'gofumpt', 'package': 'x', 'github_repo': GOFUMPT, 'binary_pattern': 'gofumpt.tar.gz'},
        ],
        cargo_packages=[{'name': 'eza', 'github_repo': EZA, 'binary_pattern': 'eza.tar.gz'}],
        custom_installers=[{'name': 'theme', 'repo': THEME, 'bundle_install_script': True, 'description': 'Theming'}],
    )
    profile = {
        **PROFILES[MACHINE],
        'github_releases': [*PROFILES[MACHINE]['github_releases'], 'nosuchtool'],
        'cargo_packages': [*PROFILES[MACHINE]['cargo_packages'], 'eza'],
    }
    Path(f'{MACHINE}.yml').write_text(yaml.safe_dump(profile, sort_keys=False))

    upstream.flaky[downloads_from(KUSTOMIZE, KUSTOMIZE_TAG) + 'checksums.txt'] = 1
    del upstream.plain[releases.COMPANIONS['fzf'][0].url(FZF_TAG)]
    del upstream.releases[TASK]
    upstream.flaky[downloads_from(GDU, GDU_TAG) + 'gdu.tar.gz'] = create_bundle.DOWNLOAD_ATTEMPTS + 1
    upstream.publish_release(CHEAT, CHEAT_TAG, **{'cheat.zip': zipped(cheat=b'CHEAT')})
    upstream.publish_release(GOFUMPT, GOFUMPT_TAG, **{'gofumpt.tar.gz': tarball('LICENSE', b'the wrong file')})
    del upstream.plain[crates_io.index_url('ripgrep')]
    upstream.publish_crate('eza', '0.20.0')
    upstream.publish_release(FNM, FNM_TAG, **{'fnm.zip': zipped(LICENSE=b'the wrong file')})
    del upstream.releases[MONOREPO]


def break_the_windows_box(upstream: FakeUpstreams, install: Path) -> None:
    redeclare(install, winget_packages=[{'name': 'jq', 'winget': 'jqlang.jq', 'repo': JQ, 'asset': 'jq.tar.gz'}])
    upstream.publish_release(JQ, JQ_TAG, **{'jq.tar.gz': tarball('jq.exe', b'JQ.EXE')})
    upstream.publish_release(RIPGREP, RIPGREP_TAG, **{'rg.zip': zipped(LICENSE=b'the wrong file')})


BROKEN = (
    Broken(
        MACHINE,
        break_the_linux_box,
        named={
            'nosuchtool': 'providers/releases.py',
            'lazygit': LAZYGIT,
            'kustomize': 'checksums.txt',
            'fzf': 'fzf-tmux',
            'go-task': TASK,
            'gdu': 'gdu.tar.gz',
            'cheat': 'cheat.zip',
            'gofumpt': 'gofumpt.tar.gz',
            'ripgrep': 'crates.io',
            'eza': EZA,
            'fnm': 'fnm.zip',
            'theme': 'install_url',
            'monocli': MONOREPO,
        },
        carried={'broot', 'vendor-cli'},
        files={'bin/uv', 'binaries/broot_1.44.6_x86_64-unknown-linux-gnu.tar.gz', 'scripts/vendor-cli-install.sh'},
        checked={UV_ARCHIVE, 'broot.zip'},
    ),
    Broken(
        WINDOWS_MACHINE,
        break_the_windows_box,
        named={'jq': 'jq.tar.gz', 'ripgrep': 'rg.exe'},
        carried={'fd'},
        files={'bin/uv.exe', f'{winget.BUNDLE_BINARIES}/fd.exe'},
        checked={UV_ARCHIVE_WINDOWS, 'fd.exe'},
    ),
)


@pytest.mark.parametrize('broken', BROKEN, ids=lambda one: one.machine)
def test_an_entry_upstream_broke_costs_that_entry_alone_and_says_what_is_wrong(
    upstream: FakeUpstreams, declaration: Path, broken: Broken
) -> None:
    """It has no row, no file and no checksum, whatever it had written before it failed.

    `unstaged` names the reason, so the box installing from the bundle can say why it is behind.
    """
    broken.arrange(upstream, declaration)

    built = run(broken.machine)

    assert built.exit_code == ExitCode.CONVERGED, built.stderr
    unstaged = built.described['unstaged']
    assert set(unstaged) == set(broken.named)
    assert {entry: reason for entry, reason in unstaged.items() if broken.named[entry] not in reason} == {}
    assert built.carried == broken.carried
    assert set(built.payloads) == broken.files
    assert set(built.checksums) == broken.checked


def test_bytes_that_fail_against_the_published_checksum_are_neither_shipped_nor_cached(upstream: FakeUpstreams) -> None:
    """Cached, they would be served to the next build with nothing left to compare them with."""
    upstream.tampered.add(LAZYGIT_ASSET)
    stock(upstream)

    built = run(MACHINE)

    assert LAZYGIT_ASSET in built.described['unstaged']['lazygit']
    assert 'lazygit' not in built.carried
    assert f'binaries/{LAZYGIT_ASSET}' not in built.payloads
    assert not list(create_bundle.cache_root().rglob(LAZYGIT_ASSET))


def test_a_download_is_asked_again_only_where_a_second_try_can_pass(upstream: FakeUpstreams) -> None:
    cut, missing = downloads_from(TASK, TASK_TAG) + 'task.tar.gz', downloads_from(LAZYGIT, LAZYGIT_TAG) + LAZYGIT_ASSET
    upstream.flaky[cut] = create_bundle.DOWNLOAD_ATTEMPTS - 1
    upstream.publish_release(LAZYGIT, LAZYGIT_TAG, **{'lazygit_plan9.tar.gz': b'ANOTHER PLATFORM'})

    built = run(MACHINE)

    assert (upstream.asked.count(cut), upstream.asked.count(missing)) == (create_bundle.DOWNLOAD_ATTEMPTS, 1)
    assert built.payloads['go-binaries/task'] == (b'TASK', True)
    assert set(built.described['unstaged']) == {'lazygit'}


def status_reporting(machine: str = MACHINE, **installed: str) -> str:
    """The path of a status document shaped the way a bundle request carries one.

    Each `item` is the whole `provider/name` plan address, because that string is the
    key the build looks the target up by.
    """
    document = {
        'version': status_document.VERSION,
        'verb': 'plan',
        'machine': machine,
        'written_by': 'a1b2c3d4',
        'checked': '2026-08-14T12:00:00+00:00',
        'scope': ['packages', 'toolchains'],
        'resources': [
            {'address': 'packages', 'examined': [{'item': item, 'detail': version} for item, version in installed.items()]},
        ],
    }
    Path('box.json').write_text(json.dumps(document))
    return 'box.json'


def a_tool_set_no_tree_declares(_upstream: FakeUpstreams) -> tuple[str, ...]:
    Path(f'{MACHINE}.yml').write_text(yaml.safe_dump({**PROFILES[MACHINE], 'tool_sets': ['atlantis']}, sort_keys=False))
    return ()


def another_machine_s_report(_upstream: FakeUpstreams) -> tuple[str, ...]:
    return ('--against', status_reporting('someone-elses-box', **{'ghrelease/lazygit': '0.45.0'}))


def a_report_that_is_not_there(_upstream: FakeUpstreams) -> tuple[str, ...]:
    return ('--against', 'absent.json')


def a_uv_archive_without_uv(upstream: FakeUpstreams) -> tuple[str, ...]:
    upstream.publish_release(UV, UV_TAG, **{UV_ARCHIVE: tarball('uvx', b'THE OTHER BINARY')})
    return ()


def an_api_that_answers_nothing(upstream: FakeUpstreams) -> tuple[str, ...]:
    upstream.rate_limit_spent = True
    return ()


def nothing_asked_for_can_be_staged(upstream: FakeUpstreams) -> tuple[str, ...]:
    del upstream.releases[TASK]
    return ('--entry', 'go-task')


@pytest.mark.parametrize(
    ('arrange', 'exit_code', 'named', 'asks_upstream'),
    [
        (a_tool_set_no_tree_declares, ExitCode.ISSUE, 'atlantis', False),
        (another_machine_s_report, ExitCode.ISSUE, 'someone-elses-box', False),
        (a_report_that_is_not_there, ExitCode.USAGE, 'absent.json', False),
        (a_uv_archive_without_uv, ExitCode.ISSUE, UV_ARCHIVE, True),
        (an_api_that_answers_nothing, ExitCode.ISSUE, UV, True),
        (nothing_asked_for_can_be_staged, ExitCode.ISSUE, 'go-task', True),
    ],
    ids=[
        'a tool set no tree declares',
        'another machine s report',
        'a report that is not there',
        'a uv archive without uv',
        'an api that answers nothing',
        'nothing asked for can be staged',
    ],
)
def test_a_state_no_bundle_can_be_built_from_is_named_and_prints_no_path(
    upstream: FakeUpstreams, arrange: Callable[[FakeUpstreams], tuple[str, ...]], exit_code: ExitCode, named: str, asks_upstream: bool
) -> None:
    """`--print-path` is what a pipeline reads, so a refused build leaves stdout empty.

    A spent rate limit leaves uv's checksum unread, and every bundle carries uv. Another machine's report is
    refused rather than diffed: the archive would omit whatever the two boxes share and record it as measured,
    which nothing downstream can detect.
    """
    refused = run(MACHINE, *arrange(upstream))

    assert (refused.exit_code, refused.stdout) == (exit_code, '')
    assert named in refused.stderr
    assert not list(paths.archive_dir().glob('*'))
    assert bool(upstream.asked) is asks_upstream


# ─────────────────────────────────────────────────────────────────────────────
# A sparse build
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ('machine', 'installed', 'measured', 'left_out'),
    [
        (
            MACHINE,
            {'ghrelease/lazygit': '0.45.0', 'go/go-task': '3.44.0', 'cargo/ripgrep': '14.1.1', 'ghrelease/fzf': '0.55.0'},
            {'binary/lazygit': LAZYGIT_TAG, 'go-binary/go-task': TASK_TAG, 'cargo/ripgrep': RIPGREP_TAG},
            [downloads_from(LAZYGIT, LAZYGIT_TAG), downloads_from(TASK, TASK_TAG), downloads_from(RIPGREP, RIPGREP_TAG)],
        ),
        (
            WINDOWS_MACHINE,
            {'winget/jq': '1.7.1', 'cargo/ripgrep': '14.1.1'},
            {'winget/jq': JQ_TAG},
            [downloads_from(JQ, JQ_TAG)],
        ),
        (MACHINE, {'ghrelease/lazygit': '0.1.0'}, {}, []),
    ],
    ids=['every kind but one owing a companion', 'one provider never answers for another', 'nothing left out is still sparse'],
)
def test_a_sparse_build_leaves_out_what_the_target_reported_and_says_so(
    upstream: FakeUpstreams, machine: str, installed: dict[str, str], measured: dict[str, str], left_out: list[str]
) -> None:
    """`fzf` is carried whatever the target has, because `fzf-tmux` can be missing there while `fzf` is current.

    `installed` is keyed on the plan address the target reported and `current` on the
    category a bundle row uses, so `go/go-task` is recorded under `go-binary`.
    """
    built = run(machine, '--against', status_reporting(machine, **installed))

    everything = next({row.split('|')[1] for row in whole.rows} for whole in WHOLE if whole.machine == machine) - {'uv'}
    described = built.described
    assert built.archive is not None
    assert built.archive.name.endswith('-x86_64-sparse.tar.gz')
    assert {key: described[key] for key in ('completeness', 'built_from', 'built_for', 'current')} == {
        'completeness': 'sparse',
        'built_from': 'box.json',
        'built_for': 'a1b2c3d4',
        'current': measured,
    }
    assert built.carried == everything - {key.partition('/')[2] for key in measured}
    assert [url for url in upstream.asked if url.startswith(tuple(left_out))] == []


# ─────────────────────────────────────────────────────────────────────────────
# The download cache
# ─────────────────────────────────────────────────────────────────────────────

TASK_ASSET = downloads_from(TASK, TASK_TAG) + 'task.tar.gz'


def cached(repo: str, tag: str, name: str) -> Path:
    return create_bundle.cache_path_for(create_bundle.github_asset(repo, tag, name).key)


def test_a_second_build_downloads_only_what_the_cache_cannot_vouch_for(upstream: FakeUpstreams) -> None:
    """A truncated copy fails its own digest. An install script is served from one
    unversioned URL, so a copy kept by URL would never move.

    What a release published for a tag does not change, so neither a digest nor the
    lack of one is looked up again. The lack is said on every build, because
    `checksums.txt` holds what was checked and cannot name what was not.
    """
    scripts = [THEME_SCRIPT, MONOREPO_SCRIPT, VENDOR_SCRIPT]
    assets = {downloads_from(repo, tag) + name for repo, tag, name in WHOLE[0].checked}

    def downloaded() -> list[str]:
        return sorted(url for url in upstream.asked if '/releases/download/' in url or url in scripts)

    built = run(MACHINE)
    first = (built.payloads, built.checksums)
    assert assets <= set(downloaded())
    cached(TASK, TASK_TAG, 'task.tar.gz').write_bytes(b'TRUNCATED')
    upstream.asked.clear()

    second = run(MACHINE)

    assert downloaded() == sorted([TASK_ASSET, *scripts])
    assert [url for url in upstream.asked if '/releases/tags/' in url] == [f'https://api.github.com/repos/{TASK}/releases/tags/{TASK_TAG}']
    assert (second.payloads, second.checksums) == first
    assert 'cheat.gz, staged unverified' in second.stderr

    upstream.asked.clear()
    run(MACHINE, '--no-cache')
    assert assets <= set(downloaded())


def test_the_retention_sweep_runs_after_the_archive_rather_than_before_it(upstream: FakeUpstreams) -> None:
    """A sweep that ran first would delete the aged entry the build is about to want.

    It runs last, so the entry is a hit, the hit touches it, and it survives its own
    sweep. An aged entry nothing asked for is gone by the time the build returns.
    """
    run(MACHINE)
    superseded = cached(TASK, 'v3.0.0', 'task.tar.gz')
    superseded.parent.mkdir(parents=True)
    superseded.write_bytes(b'SUPERSEDED')
    aged = time.time() - (create_bundle.CACHE_RETENTION_DAYS + 1) * 86400
    for path in create_bundle.cache_root().rglob('*'):
        os.utime(path, (aged, aged))
    upstream.asked.clear()

    run(MACHINE)

    assert TASK_ASSET not in upstream.asked
    assert cached(TASK, TASK_TAG, 'task.tar.gz').is_file(), 'a hit counts as use, or a tool that never changes ages out'
    assert not superseded.exists()


# ─────────────────────────────────────────────────────────────────────────────
# What each provider calls an asset, which is what the bundler downloads
# ─────────────────────────────────────────────────────────────────────────────


def crate(pattern: str, **declared: str) -> catalog.CargoPackage:
    return catalog.CargoPackage.from_mapping({'name': 'tool', 'binary_pattern': pattern, **declared})


def test_a_crate_s_asset_is_named_for_its_platform_s_rust_target() -> None:
    """A wrong triple builds cleanly and installs nothing that runs. `cargo.triple` names uv's archive too.

    fnm names its assets after neither triple, and an override for one platform stays out of the others.
    """
    plain, overridden = crate('{target}'), crate('{target}', linux_target='linux', darwin_target='macos')
    platforms = {'linux': LINUX, 'linux arm': LINUX_ARM, 'mac': MACOS, 'mac arm': MACOS_ARM, 'windows': WINDOWS, 'windows arm': WINDOWS_ARM}

    assert {name: cargo.stage(plain, 'v1', target) for name, target in platforms.items()} == {
        'linux': 'x86_64-unknown-linux-gnu',
        'linux arm': 'aarch64-unknown-linux-gnu',
        'mac': 'x86_64-apple-darwin',
        'mac arm': 'aarch64-apple-darwin',
        'windows': 'x86_64-pc-windows-msvc',
        'windows arm': 'aarch64-pc-windows-msvc',
    }
    assert {cargo.stage(overridden, 'v1', target) for target in (LINUX, LINUX_ARM)} == {'linux'}
    assert {cargo.stage(overridden, 'v1', target) for target in (MACOS, MACOS_ARM)} == {'macos'}
    assert cargo.stage(crate('{target}', linux_target='linux'), 'v1', MACOS) == 'x86_64-apple-darwin'


def test_a_declared_pattern_is_filled_in_with_each_spelling_publishers_use() -> None:
    """A cargo tool's assets say aarch64 and a Go tool's say arm64, for the same CPU."""
    pattern = '{version} {version_num} {os} {Os} {os_mac} {Os_mac} {platform} {go_arch} {Arch} {arch}'
    go = catalog.GoTool.from_mapping({'name': 'tool', 'package': 'x', 'binary_pattern': pattern})
    windows = catalog.WingetPackage.from_mapping({'name': 'tool', 'winget': 'x', 'repo': 'o/r', 'asset': '{version} {version_num}'})

    assert {
        'go on linux': gotool.stage(go, 'v1.2.3', LINUX),
        'go on an arm mac': gotool.stage(go, 'v1.2.3', MACOS_ARM),
        'cargo on an arm mac': cargo.stage(crate(pattern), 'v1.2.3', MACOS_ARM),
        'winget': winget.stage(windows, 'v1.2.3'),
    } == {
        'go on linux': 'v1.2.3 1.2.3 linux Linux linux Linux linux amd64 x86_64 x86_64',
        'go on an arm mac': 'v1.2.3 1.2.3 darwin Darwin macOS macOS apple_darwin arm64 arm64 arm64',
        'cargo on an arm mac': 'v1.2.3 1.2.3 darwin Darwin macOS macOS apple_darwin arm64 arm64 aarch64',
        'winget': 'v1.2.3 1.2.3',
    }
