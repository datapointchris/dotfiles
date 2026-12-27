"""Every release names one finished file, for every target a machine here asks for.

`test_release_urls.py` asks the release whether a spelling is right, which costs an API
call per tool and is gated behind `--e2e`. What needs no network is the shape of the
answer. A `{version}` left in a name, a `cli/` tag reaching it, or an arm branch that
stopped being reachable each fails on one machine and passes on the rest.

The table drives itself: every entry in `ASSETS` against every target, with no expected
filename written down. A tool added tomorrow is covered the day it lands.
"""

from __future__ import annotations

from itertools import product
from pathlib import PurePosixPath

from dotfiles import catalog
from dotfiles import coordinates
from dotfiles import github_release
from dotfiles import plan as planning
from dotfiles.coordinates import Arch
from dotfiles.coordinates import OSFamily
from dotfiles.coordinates import Target
from dotfiles.providers import releases as providers
from dotfiles.providers.releases import Archive
from dotfiles.providers.releases import ReleaseArtifact

TARGETS = tuple(Target(family, arch) for family, arch in product((OSFamily.DARWIN, OSFamily.LINUX), Arch))

DECLARED = {entry.name: entry for entry in catalog.load().section('github_releases') if isinstance(entry, catalog.GithubRelease)}

ONE_FILE_ON_BOTH_MACS = {
    'ntfy': 'publishes one darwin_all asset, so an Apple Silicon box and an Intel one fetch the same file',
    'asl-language-server': 'publishes one JavaScript bundle that node runs, the same bytes on every system',
    'xcodegen': 'publishes one zip whose binary is universal, arm64 and x86_64 in one Mach-O file',
}
ONE_FILE_EVERYWHERE = {'asl-language-server', 'win32yank'}
"""Exempt from the rule on macs and on systems. Each still owes one artifact, never one name unpacked two ways."""


def artifact(name: str, target: Target) -> ReleaseArtifact:
    return providers.ASSETS[name](f'{DECLARED[name].release_tag_prefix}v1.2.3', target)


def packed_as(name: str) -> Archive:
    """What a filename says it is packed as, read the way an extractor reads it."""
    if name.endswith(('.tar.gz', '.tar.xz', '.tgz')):
        return Archive.TARBALL
    if name.endswith('.zip'):
        return Archive.ZIP
    return Archive.GZIP if name.endswith('.gz') else Archive.RAW


def misdeclared(asset: ReleaseArtifact, target: Target) -> list[str]:
    """What an install of this asset would get wrong. `place` reads the archive kind and never the name."""
    path = PurePosixPath(asset.path)
    unpacked = asset.archive in (Archive.TARBALL, Archive.ZIP)
    faults = {
        'keeps a placeholder': any('{' in value for value in (asset.name, asset.path, asset.unit, *asset.extras)),
        'is not one segment of a URL': not asset.name or '/' in asset.name or ' ' in asset.name,
        'is packed as another kind': packed_as(asset.name) is not asset.archive,
        'says which file to take where nothing reads it, or fails to where something does': bool(asset.path) is not unpacked,
        "takes a unit from outside the binary's own directory": bool(asset.unit) and asset.unit.split('/')[0] != path.parts[0],
        'takes an extra from beside another file': any(PurePosixPath(extra).parent != path.parent for extra in asset.extras),
        'installs a tree its binary is not inside': asset.tree and '/' not in asset.path,
        'declares a systemd unit on a mac': bool(asset.unit) and target.is_darwin,
    }
    return [fault for fault, found in faults.items() if found]


def test_every_asset_is_one_finished_file_whose_members_sit_inside_it() -> None:
    faults = []
    for name in providers.ASSETS:
        fetched: dict[str, ReleaseArtifact] = {}
        for target in TARGETS:
            asset = artifact(name, target)
            faults += [f'{name} on {target}: {asset.name!r} {fault}' for fault in misdeclared(asset, target)]
            if fetched.setdefault(asset.name, asset) != asset:
                faults.append(f'{name} on {target}: {asset.name!r} is unpacked another way on another target')

    assert not faults

    linux = [artifact(name, Target(OSFamily.LINUX, Arch.X86_64)) for name in providers.ASSETS]
    assert any(asset.unit for asset in linux), 'no release ships a unit, so the rules about one check nothing'
    assert any(asset.tree for asset in linux), 'no release installs as a tree, so the rule about one checks nothing'


def test_no_two_platforms_that_install_a_release_fetch_the_same_file() -> None:
    """An arm branch that stops being reachable fetches the Intel binary.

    On a Mac it runs under Rosetta and reads as installed. On arm64 Linux it fails with an
    exec format error. Scoped to what each platform installs. win32yank is one Windows
    binary, and no Mac asks for it.
    """
    installed_on = {
        name: {point.os_family for point in coordinates.PLATFORM_BUNDLES.values() if planning.available(entry, point)}
        for name, entry in DECLARED.items()
    }
    faults = []
    for name in providers.ASSETS:
        arm, intel = (artifact(name, Target(OSFamily.DARWIN, arch)) for arch in (Arch.ARM64, Arch.X86_64))
        linux_arm, linux = (artifact(name, Target(OSFamily.LINUX, arch)) for arch in (Arch.ARM64, Arch.X86_64))
        if OSFamily.DARWIN in installed_on[name] and (arm == intel if name not in ONE_FILE_ON_BOTH_MACS else arm != intel):
            faults.append(f'{name} fetches {arm.name} and {intel.name} on the two macs')
        if OSFamily.LINUX in installed_on[name] and (linux_arm == linux) is not (name in ONE_FILE_EVERYWHERE):
            faults.append(f'{name} fetches {linux_arm.name} and {linux.name} on the two linux CPUs')
        if installed_on[name] >= {OSFamily.DARWIN, OSFamily.LINUX} and (intel.name == linux.name) is not (name in ONE_FILE_EVERYWHERE):
            faults.append(f'{name} fetches {intel.name} on a mac and {linux.name} on linux')

    assert not faults


def test_a_tag_reaches_the_url_whole_and_the_asset_name_as_a_bare_version() -> None:
    """Four CLIs are tagged `cli/v…`, because their repos also release an app.

    `parse_release_url` is how a private repo's asset is found, so a URL it cannot read is one
    no box can download.
    """
    target = Target(OSFamily.LINUX, Arch.X86_64)
    prefixed = [name for name in providers.ASSETS if DECLARED[name].release_tag_prefix]

    assert prefixed
    for name in prefixed:
        assert artifact(name, target) == providers.ASSETS[name]('1.2.3', target), name
    for name in providers.ASSETS:
        declared, asset = DECLARED[name], artifact(name, target)
        tag = f'{declared.release_tag_prefix}v1.2.3'
        url = providers.asset_url(declared.repo, tag, asset)
        assert (*(github_release.parse_release_url(url) or ()), url.rsplit('/', 1)[-1]) == (declared.repo, tag, asset.name)
