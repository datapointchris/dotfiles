"""Every declared release publishes the asset this repo asks it for, and verifies as its entry says.

GitHub resolves an asset path case-insensitively, so a wrong spelling downloads and then
misses the asset-id lookup a private repo needs and the checksum recorded under the real
name. Only the release can say what it published. So those cases ask it, behind `--e2e`,
one case per tool:

    pytest tests/install/test_release_urls.py --e2e -k lazygit

What the declaration alone can answer runs with no network. `test_release_assets.py` holds
the shape of every name.
"""

from __future__ import annotations

import dataclasses as dc
import datetime as dt
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fake_upstreams import FakeUpstreams

from dotfiles import catalog
from dotfiles import coordinates
from dotfiles import create_bundle
from dotfiles import github_release
from dotfiles import plan as planning
from dotfiles.coordinates import Arch
from dotfiles.coordinates import OSFamily
from dotfiles.coordinates import Target
from dotfiles.providers import cargo
from dotfiles.providers import ghrelease
from dotfiles.providers import gotool
from dotfiles.providers import releases as providers
from dotfiles.providers import toolchain
from dotfiles.providers import winget

LINUX = Target(OSFamily.LINUX, Arch.X86_64)

TARGETS = {
    OSFamily.DARWIN: {Target(OSFamily.DARWIN, Arch.ARM64), Target(OSFamily.DARWIN, Arch.X86_64)},
    OSFamily.LINUX: {LINUX, Target(OSFamily.LINUX, Arch.ARM64)},
}
"""The machines here, by system. No asset function names a file for Windows, so a release available there has no row."""

DECLARED = {entry.name: entry for entry in catalog.load().section('github_releases') if isinstance(entry, catalog.GithubRelease)}

ASKED_FOR = {
    name: set().union(*(TARGETS[point.os_family] for point in coordinates.PLATFORM_BUNDLES.values() if planning.available(entry, point)))
    for name, entry in DECLARED.items()
}

STATE_FOR_DECLARATION = {
    catalog.CHECKSUM_REQUIRED: 'verifiable',
    catalog.CHECKSUM_UNPUBLISHED: 'no checksums file',
    catalog.CHECKSUM_UNLISTED: 'a checksums file that does not name it',
}
"""What each declared value claims a live release will turn out to be."""


@dc.dataclass(frozen=True)
class Bundled:
    """How one section that declares its asset name is staged into a bundle.

    `named` is the provider's own function, which is what installs from the bundle.
    """

    repo: Callable[[Any], str]
    named: Callable[[Any, str], str]
    staged_by: Callable[..., None]


BUNDLED = {
    'cargo_packages': Bundled(lambda e: e.github_repo, lambda e, tag: cargo.stage(e, tag, LINUX), create_bundle.add_cargo_binaries),
    'go_tools': Bundled(lambda e: e.github_repo, lambda e, tag: gotool.stage(e, tag, LINUX), create_bundle.add_go_binaries),
    'winget_packages': Bundled(lambda e: e.repo, winget.stage, create_bundle.add_winget_binaries),
}

BUNDLED_ENTRIES = [(section, entry.name) for section in BUNDLED for entry in catalog.load().section(section) if entry.names_its_asset]


def found_upstream(repo: str, tag: str, asset_name: str, checksums: Path) -> str:
    """What verification would find, without downloading the asset to hash it."""
    published = github_release.release_assets(repo, tag)
    assert published is not None, f'could not read the release {tag} of {repo}'
    if asset_name not in published:
        return f'no such asset, among {sorted(published)}'
    listed_in = github_release.select_checksum_asset(sorted(published), asset_name)
    if listed_in is None:
        return 'no checksums file'
    url = f'https://github.com/{repo}/releases/download/{tag}/{listed_in}'
    arrived = github_release.download_asset(url, checksums, repo, tag, listed_in)
    assert arrived, f'could not read {listed_in} from {repo} {tag}'
    from_sidecar = listed_in.endswith(github_release.CHECKSUM_SIDECAR_SUFFIXES)
    listed = github_release.checksum_for_asset(checksums.read_text(), asset_name, from_sidecar)
    return 'verifiable' if listed else 'a checksums file that does not name it'


@pytest.mark.e2e
@pytest.mark.parametrize('tool', sorted(DECLARED))
def test_a_release_publishes_its_asset_and_verifies_as_its_entry_declares(tool: str, tmp_path: Path) -> None:
    """Fails in both directions. A project that starts publishing checksums stops being an exception in `packages.yml`."""
    entry = DECLARED[tool]
    tag = ghrelease.resolve_tag(entry)
    assert tag, ghrelease.unresolved(entry, offline=False)

    names = {providers.ASSETS[tool](tag, target).name for target in ASKED_FOR[tool]}
    found = {name: found_upstream(entry.repo, tag, name, tmp_path / 'checksums') for name in names}

    assert found == dict.fromkeys(names, STATE_FOR_DECLARATION[entry.checksum]), f'{entry.repo} {tag}, declared {entry.checksum}'


@pytest.mark.e2e
@pytest.mark.parametrize(('section', 'name'), BUNDLED_ENTRIES)
def test_a_bundled_asset_is_published_and_verifies_as_its_entry_declares(section: str, name: str, tmp_path: Path) -> None:
    """The newest release rather than the newest tag, as the bundler asks, or a Go tool's pinned one.

    ripgrep's newest tag is a subcrate's, with no assets.
    """
    entry: Any = catalog.load().find(section, name)
    repo = BUNDLED[section].repo(entry)
    tag = create_bundle.go_release_tag(entry) if section == 'go_tools' else github_release.latest_version(repo)
    if not tag:
        pytest.skip(f'{repo} publishes no release')

    found = found_upstream(repo, tag, BUNDLED[section].named(entry, tag), tmp_path / 'checksums')

    assert found == STATE_FOR_DECLARATION[entry.checksum], f'{repo} {tag}, declared {entry.checksum}'


@pytest.mark.e2e
@pytest.mark.parametrize('tool', sorted(providers.COMPANIONS))
def test_every_companion_resolves_at_its_own_tag(tool: str) -> None:
    """A companion comes from the repo's tree, so no release lists it."""
    tag = ghrelease.resolve_tag(DECLARED[tool])
    assert tag

    for companion in providers.COMPANIONS[tool]:
        assert github_release.request(companion.url(tag)).startswith(b'#!'), companion.name


def fleet_install_scripts() -> list[tuple[str, str]]:
    """Every install script fetched from a repo here. A vendor's URL carries no ref this repo could pin."""
    entries = [entry for entry in catalog.load().section('custom_installers') if isinstance(entry, catalog.CustomInstaller)]
    return [(entry.name, entry.install_url) for entry in entries if '//raw.githubusercontent.com/datapointchris/' in entry.install_url]


@pytest.mark.e2e
@pytest.mark.parametrize(('name', 'url'), fleet_install_scripts())
def test_the_pinned_install_script_still_resolves(name: str, url: str) -> None:
    """A tag deleted upstream breaks a new machine's build and nothing else.

    A script and not only a 200, because that host answers some refs with an HTML page.
    """
    assert github_release.request(url).startswith(b'#!'), f'{name}: {url} did not come back as a script'


@pytest.mark.e2e
@pytest.mark.parametrize('platform_name', sorted(set(toolchain.SWIFT_PLATFORMS.values())))
@pytest.mark.parametrize('target', sorted(TARGETS[OSFamily.LINUX], key=str), ids=str)
def test_swift_org_signs_the_pinned_archive_each_distribution_takes(platform_name: str, target: Target) -> None:
    """A pin moved to a release that swift.org has not built for one distribution fails here, not on that box's apply."""
    url = toolchain.swift_archive_url(catalog.load().runtime('swift').version, platform_name, target)

    assert github_release.request(f'{url}.sig').startswith(b'-----BEGIN PGP SIGNATURE'), url


def test_an_install_script_is_fetched_from_a_tag_rather_than_a_branch() -> None:
    """`providers/custom.py` executes what this URL serves, and a branch serves whatever was pushed last."""
    refs = {name: url.split('/')[5] for name, url in fleet_install_scripts()}

    assert refs
    assert [name for name, ref in refs.items() if not ref.startswith('v')] == []


def test_every_declared_release_can_be_named_and_every_daemon_takes_over_from_a_package() -> None:
    """A release with no asset function cannot install, and one no platform can install is never asked for above.

    A daemon that supersedes nothing runs beside the package manager's copy, on one config
    directory and one port.
    """
    assert set(providers.ASSETS) == {name for name, targets in ASKED_FOR.items() if targets} == set(DECLARED)
    assert [name for name in providers.AGENTS if name not in DECLARED or not DECLARED[name].supersedes] == []


def test_every_section_declaring_a_checksum_refuses_a_word_outside_the_vocabulary() -> None:
    """Each class overrides `problems` for itself, so one can lose the check on its own."""
    declaring = {section for section, kind in catalog.SECTIONS.items() if 'checksum' in {field.name for field in dc.fields(kind)}}

    assert declaring == {'github_releases', *BUNDLED}
    for section in declaring:
        row: Any = catalog.load().section(section)[0]
        assert any('not one of' in problem for problem in dc.replace(row, checksum='maybe').problems()), section
    assert set(STATE_FOR_DECLARATION) == catalog.CHECKSUM_STATES


@pytest.mark.parametrize('section', BUNDLED)
def test_a_bundle_refuses_a_tampered_asset_under_the_name_its_provider_gives_it(
    section: str, upstreams: FakeUpstreams, home: Path, tmp_path: Path
) -> None:
    """The box this bundle is for cannot ask upstream, so an asset staged unchecked is never checked.

    The refusal names the asset, so a bundler that spells it another way than the provider fails here too.
    """
    entry: Any = next(e for e in catalog.load().section(section) if e.names_its_asset and '{' in getattr(e, e.asset_fields[1]))
    asset = BUNDLED[section].named(entry, 'v1.2.3')
    upstreams.tampered.add(asset)
    upstreams.publish_release(BUNDLED[section].repo(entry), 'v1.2.3', {asset: b'other bytes'})
    upstreams.publish_crate(entry.name, '1.2.3')
    item = planning.DesiredItem(
        section=section,
        provider='',
        resource='packages',
        stage=planning.Stage.TOOLS,
        name=entry.name,
        executable=entry.executable,
        evidence_path='',
        precondition=planning.Precondition.NONE,
        entry=entry,
        reason=planning.Reason(section, section),
    )
    bundle = create_bundle.Bundle(tmp_path / 'staging', 'linux', 'x86_64', 'box', dt.datetime.now(dt.UTC))

    BUNDLED[section].staged_by(bundle, create_bundle.DownloadCache(enabled=False), (item,))

    assert f'Checksum mismatch while bundling {asset}' in bundle.unstaged[entry.name]
