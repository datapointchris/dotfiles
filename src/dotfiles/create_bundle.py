"""Build an offline installation bundle for dotfiles.

Downloads every GitHub release binary, cargo binary, Go binary and install
script a manifest asks for, verifies each against the checksum its release
published, and writes them into one tarball for a machine that cannot reach the
network.

Reached only through `dotfiles bundle create`, which calls `build` directly.

Output:
    dotfiles-offline-v{YYYYMMDDTHHMMSSZ}-{manifest}-{os}-{arch}.tar.gz

Streams: everything a person reads goes to stderr, and stdout carries the
tarball path under --print-path and nothing else, so the build can be piped
into whatever consumes the bundle.
"""

from __future__ import annotations

import contextlib
import dataclasses as dc
import datetime as dt
import gzip
import json
import logging
import os
import re
import shutil
import tarfile
import tempfile
import tomllib
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx2

from dotfiles import catalog
from dotfiles import effects
from dotfiles import github_release
from dotfiles import installed_engine
from dotfiles import machine as machines
from dotfiles import paths
from dotfiles import profile as profiles
from dotfiles import publishing
from dotfiles import releases as upstream_releases
from dotfiles import resolve
from dotfiles import status
from dotfiles import versions
from dotfiles.coordinates import Arch
from dotfiles.coordinates import OSFamily
from dotfiles.coordinates import Target
from dotfiles.plan import DesiredItem
from dotfiles.plan import Plan
from dotfiles.providers import bundle as bundle_format
from dotfiles.providers import cargo
from dotfiles.providers import ghrelease
from dotfiles.providers import gotool
from dotfiles.providers import releases
from dotfiles.providers import toolchain
from dotfiles.providers import winget
from dotfiles.refusal import Refusal

log = logging.getLogger('create-bundle')


# Assets already downloaded by an earlier build, kept between runs. Regenerable
# from the network, so it belongs in the XDG cache rather than data or state.
#
# A function for the reason `paths.cache_home` is one: a constant bound at import
# cannot be redirected by the environment variable that already means "look
# somewhere else", so a test setting $XDG_CACHE_HOME moved the releases cache and
# left this one on the real machine.
def cache_root() -> Path:
    return paths.cache_home() / 'offline-bundle'


# Long enough that a tool untouched across a few months of rebuilds still hits,
# short enough that superseded versions do not accumulate forever.
CACHE_RETENTION_DAYS = 90

DOWNLOAD_ATTEMPTS = 3

VERDICT_VERIFIED = 'verified'
"""The cached digest was checked against the one the release published.

A claim about the bytes on disk, so it does not survive them being replaced.
"""

VERDICT_UNPUBLISHED = 'no-digest'
"""The release publishes no digest this bundler can read for the asset.

A claim about what upstream serves for one released tag, which the same asset
downloaded again cannot contradict — so it outlives a re-download, and losing it
sends the build back to an API it may not be able to reach.

Every way the live check finds nothing collapses to this one word: no checksums
file and no GitHub digest, or a checksums file that does not name the asset and
no GitHub digest. The declaration keeps `unpublished` and `unlisted` apart
because a reader has to fix different things; the cache does not, because both
mean the same thing to the next build.
"""

ARCHIVE_MEMBER = 'installers'
"""The archive's single top-level directory, whatever the tarball is called.

Written here and read nowhere else that matters: both stagers find the member by
its `manifest.txt` rather than by this name — `offline_bundle.stage` because it
takes whichever directory it finds, `install.sh` because a bootstrap that knew
the producer's word for its own staging directory was the only reader in the
fleet that cared. So this string is the bundler's choice alone, and changing it
breaks nothing but the tests that pack an archive with it.
"""

# Keep the tail of a failing command's output: a TLS, proxy or "too many errors"
# failure states its cause on the last lines, under however much progress
# preceded it.
FAILURE_DETAIL_MAX_LINES = 25

BUNDLE_README = """\
Dotfiles Offline Installers
============================

Copy this tarball to ~/ on the target machine, beside the box's
~/.config/dotfiles/profile.yml. Unpack it, then run the bootstrap from the base
it carries, in offline mode:

  tar -xzf <this tarball> && sh installers/base/install.sh --offline
  dotfiles apply --offline

The bootstrap installs the CLI from engine/ and stops, printing that second line
back. Everything comes out of $XDG_CACHE_HOME/dotfiles/staged/<this bundle's
name>/. bin/uv, wheels/ and engine/ are what let the bootstrap install the CLI
with no network at all; base/ is what the apply deploys, and the rest is what it
installs onto the machine.

Directory Structure:
  <bundle name>/
  |-- manifest.txt    # every included file, with its version
  |-- bundle.json     # what this bundle is: when, for which machine, full or sparse
  |-- checksums.txt   # sha256 of each GitHub release asset, verified here
  |-- README.txt      # this file
  |-- bin/            # the uv binary
  |-- wheels/         # the CLI's own dependency closure
  |-- engine/         # the CLI's wheel, built from the commit base/ holds
  |-- base/           # the trees an apply deploys, at that commit
  |-- binaries/       # GitHub release binaries + cargo tools
  |-- go-binaries/    # pre-built Go tool binaries
  |-- winget-binaries/ # Windows .exe files for a machine that cannot reach the Store
  `-- scripts/        # install scripts (theme, font, claude-code)

checksums.txt is what lets the installer verify a cached binary without
reaching GitHub. Keep it beside binaries/ — moving or deleting it makes every
GitHub release install fail on a missing checksum.

On a machine that is already built, `dotfiles apply --offline` unpacks a newer
tarball beside this one, needing none of the bootstrap. Each bundle keeps its
own directory: the newest carrying a file answers for it, and an older one
still answers for everything the newer left out. That is what lets a sparse
bundle carry only what changed.

Offline, this manifest is what "latest" means -- a tool older than the version
recorded here reads as out of date, and apply moves it onto the bundled one:

  dotfiles packages apply --offline

What a missing tool means depends on bundle.json, and on whether a bundle was
ever built to carry the tool at all -- an apt package, an npm global and a
git-installed uv tool are outside every bundle, and an offline run says so
rather than reporting them current or calling them a gap. Of the rest: in a
full bundle, a tool with no row cannot be measured offline and says so. In a
sparse one, the "current" map names the tools the builder measured on this
machine and deliberately left out, against the version it found upstream -- so
those read as up to date, and only a tool in neither place is unmeasurable.

Go tools take the bundled binary when proxy.golang.org is unreachable, so
that is how a firewalled machine moves off the version it was built with.
"""


class BundleError(Refusal):
    """A failure that should end the build with a message rather than a traceback."""


def bundle_name(manifest: str, os_name: str, arch: str, when: dt.datetime, *, sparse: bool = False) -> str:
    """Stamped to the second in UTC, so a name orders and dates itself.

    Three things read this stamp and a day is too coarse for all of them. Two
    builds of one manifest in a day collide outright. `offline_bundle.newest`
    ranks archives by sorting their names, and a tie there is decided by whatever
    order the filesystem listed them. And `bundle download` reports how long ago a
    bundle was built, which is the question a person asks first — "today" is not
    an answer when the loop runs twice in an afternoon.

    UTC, because two machines write into one remote directory and a local stamp
    would interleave them wrongly for half the year.
    """
    stamped = when.astimezone(dt.UTC).strftime('%Y%m%dT%H%M%SZ')
    return f'dotfiles-offline-v{stamped}-{manifest}-{os_name}-{arch}{"-sparse" if sparse else ""}'


@dataclass(frozen=True)
class BundleAsset:
    """One downloadable file, and what it *is* rather than where it came from.

    The identity is the release coordinate; the URL is one way to reach it. Keying
    the cache on the URL is the same thing only for as long as an asset has exactly
    one — and the release API hands back a `browser_download_url` whose host varies,
    so anything resolving a download that way makes the key depend on which server
    answered and every warm entry misses.
    """

    url: str
    key: tuple[str, ...]

    @property
    def filename(self) -> str:
        return self.url.rsplit('/', 1)[-1]

    @property
    def release(self) -> tuple[str, str] | None:
        """The (repo, tag) this came from, for the assets that have one."""
        return (self.key[1], self.key[2]) if self.key[0] == 'github' else None


def github_asset(repo: str, tag: str, name: str) -> BundleAsset:
    return BundleAsset(url=f'https://github.com/{repo}/releases/download/{tag}/{name}', key=('github', repo, tag, name))


def release_asset(url: str) -> BundleAsset:
    """Recover the release coordinate from a URL an installer script printed.

    The scripts emit a URL because that is what bash can pass through a pipe.
    Parsing it back is not a bandaid — it is the same parse `github_release`
    already does to verify a checksum, and it is what keeps a cache entry keyed
    on the release rather than on the host that happened to serve it.
    """
    parsed = github_release.parse_release_url(url)
    if parsed is None:
        return url_asset(url)
    repo, tag = parsed
    return github_asset(repo, tag, url.rsplit('/', 1)[-1])


def url_asset(url: str) -> BundleAsset:
    """For a download whose identity really is its URL — a PyPI file, an install script."""
    return BundleAsset(url=url, key=('url', url.split('://', 1)[-1]))


def cache_path_for(key: tuple[str, ...]) -> Path:
    """Where an asset's bytes live in the download cache.

    One directory level per key part so an entry can be read, inspected and
    pruned by repo without a lookup table. Anything outside the portable
    character set becomes an underscore and '..' collapses, so a hostile or
    merely odd name cannot write outside the cache root.
    """
    parts = [re.sub(r'[^A-Za-z0-9._-]', '_', part).replace('..', '__') for part in key]
    return cache_root().joinpath(*parts)


def tail_lines(text: str, limit: int = FAILURE_DETAIL_MAX_LINES) -> str:
    """The tail is where a failing command states its cause."""
    lines = [line for line in text.splitlines() if line.strip()]
    return '\n'.join(lines[-limit:])


def fetch_latest_version(repo: str) -> str:
    """The tag of a repo's latest release, as a hard requirement.

    A bundle cannot name an asset without the version, so both of the misses are
    fatal here — and they are two sentences rather than one, because a repo that
    published nothing sends the reader to `packages.yml` and an unreadable API
    sends them to the network or the rate limit.
    """
    try:
        tag = github_release.latest_version(repo)
    except github_release.Unreadable as unreachable:
        raise BundleError(str(unreachable)) from unreachable
    if not tag:
        raise BundleError(f'Could not fetch version for {repo}')
    return tag


def download(url: str, destination: Path, asset: BundleAsset | None = None) -> None:
    """Fetch one asset, retrying what can pass on a second try.

    A 404 or any other client error is the same answer every time, so it is
    asked once. A timeout, a rate limit or a server error is retried.

    A GitHub release asset that 404s is asked once more through the REST asset
    endpoint. The browser URL 404s on a private repo whatever token is
    presented, and that endpoint is the one route serving a private asset.
    Public assets never reach it, so a build makes no extra API call for them.
    """
    destination.parent.mkdir(parents=True, exist_ok=True)
    last_error = ''
    status = 0

    for attempt in range(1, DOWNLOAD_ATTEMPTS + 1):
        try:
            destination.write_bytes(github_release.request(url))
        except httpx2.HTTPStatusError as refused:
            status = refused.response.status_code
            last_error = f'HTTP {status} {refused.response.reason_phrase}'.rstrip()
            if status < 500 and status not in (408, 429):
                break
        except (httpx2.HTTPError, OSError) as error:
            last_error = str(error)
        else:
            return
        if attempt < DOWNLOAD_ATTEMPTS:
            log.warning(f'Retry {attempt}/{DOWNLOAD_ATTEMPTS} for {url} ({last_error})')

    if status == 404 and asset is not None and asset.release is not None:
        refused_privately = private_download(asset, destination)
        if refused_privately is None:
            return
        last_error = f'{last_error}, and the asset API said {refused_privately}'
    raise BundleError(f'Failed to download {url}: {last_error}')


def checksums_file(repo: str, tag: str, name: str, asset_id: int) -> bytes:
    """A release's checksums file, through the asset API where a private repo's browser URL 404s."""
    try:
        return github_release.request(f'https://github.com/{repo}/releases/download/{tag}/{name}')
    except httpx2.HTTPStatusError as refused:
        if refused.response.status_code != 404 or not github_release.github_token():
            raise
    return github_release.asset_bytes(repo, asset_id)


def private_download(asset: BundleAsset, destination: Path) -> str | None:
    """A release asset through the REST asset endpoint: None once written, else why not."""
    if not github_release.github_token():
        return 'nothing, because no GitHub token is available'
    repo, tag = asset.release or ('', '')
    published = github_release.release_assets(repo, tag)
    if published is None:
        return f'nothing readable about release {tag}'
    listed = published.get(asset.filename)
    if listed is None:
        return f'release {tag} lists no {asset.filename}'
    try:
        destination.write_bytes(github_release.asset_bytes(repo, listed.id))
    except (httpx2.HTTPError, OSError) as refused:
        return github_release.Fetched.failed(refused).reason
    return None


# Install scripts never go through this cache. They are served from unversioned
# URLs, such as a raw.githubusercontent main branch, so a URL-keyed hit would pin
# whatever was current the first time and never update.


class DownloadCache:
    def __init__(self, enabled: bool):
        self.enabled = enabled
        self.hits = 0
        self.downloads = 0
        if enabled:
            try:
                cache_root().mkdir(parents=True, exist_ok=True)
            except OSError as unwritable:
                # A root that cannot be made is a cache that can serve nothing and
                # store nothing, so the build runs cold rather than warning per
                # asset about the same directory.
                log.warning(f'    could not open the download cache at {cache_root()}: {unwritable}')
                self.enabled = False

    def digest_file(self, asset: BundleAsset) -> Path:
        cached = cache_path_for(asset.key)
        return cached.with_name(cached.name + '.sha256')

    def status_file(self, asset: BundleAsset) -> Path:
        """What asking upstream for a checksum returned. An answer about one
        immutable asset, so caching it is as safe as caching the asset.
        """
        cached = cache_path_for(asset.key)
        return cached.with_name(cached.name + '.checksum-status')

    def entry_files(self, asset: BundleAsset) -> tuple[Path, Path, Path]:
        """The three files one cache entry is: the bytes, their digest, their verdict.

        `evict` removes exactly these and `status` requires exactly these, so what
        is written and what is trusted cannot come to describe different sets.
        """
        return cache_path_for(asset.key), self.digest_file(asset), self.status_file(asset)

    def fetch(self, asset: BundleAsset, destination: Path, label: str) -> None:
        """Put an asset at `destination`, from the cache when it is there.

        Prints the per-asset progress line itself, because whether the bytes came
        from the network or the cache is known only here. A build that reads
        identically warm and cold makes a working cache look broken, which is
        exactly how it was first reported.
        """
        cached = cache_path_for(asset.key)
        digest_file = self.digest_file(asset)
        destination.parent.mkdir(parents=True, exist_ok=True)

        if self.enabled and cached.is_file() and digest_file.is_file():
            if github_release.sha256_of(cached) == digest_file.read_text().strip():
                log.info(f'{label} [cached]')
                shutil.copyfile(cached, destination)
                # mtime is the clock the retention sweep reads, so a hit has to
                # count as use — otherwise a tool that never changes ages out
                # precisely because the cache kept working for it.
                now = None
                try:
                    # `entry_files`, because a hit restamps the whole entry and
                    # the set it restamps is the set `evict` removes and `status`
                    # requires. The `exists` guard stays: a verdict is written
                    # after the first fetch, so an entry legitimately arrives
                    # here without one.
                    for path in self.entry_files(asset):
                        if path.exists():
                            os.utime(path, now)
                except OSError as unwritable:
                    log.warning(f'    could not refresh the cache entry for {destination.name}: {unwritable}')
                self.hits += 1
                return
            log.warning(f'    cached copy of {destination.name} is corrupt, re-downloading')
            self.evict(asset)

        log.info(label)
        # Before the download rather than after, so an interrupted build leaves
        # an entry with no verdict about its bytes — which is re-checked, and is
        # the answer a cold build already gets.
        self.forget_digest_verdict(asset)
        download(asset.url, destination, asset)
        self.downloads += 1

        if not self.enabled:
            return

        # Publish through a temp name: an interrupted build must not leave a
        # truncated file that a later build reads as complete. A cache that
        # cannot be written is a slow build, not a failed one, so this never
        # aborts — and the guard opens at the directory, because making one is
        # itself a write into the cache and it is the write an asset nothing has
        # cached before needs first.
        try:
            cached.parent.mkdir(parents=True, exist_ok=True)
            partial = cached.with_name(f'{cached.name}.partial.{os.getpid()}')
            shutil.copyfile(destination, partial)
            partial.replace(cached)
            digest_file.write_text(github_release.sha256_of(cached) + '\n')
        except OSError as unwritable:
            log.warning(f'    could not cache {destination.name}: {unwritable}')

    def forget_digest_verdict(self, asset: BundleAsset) -> None:
        """Drop a verdict about the bytes, keeping one about the release.

        Which is which is `VERDICT_VERIFIED` and `VERDICT_UNPUBLISHED`. Narrower
        than `evict`, which throws the bytes away too.

        Warns rather than refusing: a verdict left behind is not trusted either
        way, because `status` declines an entry whose files disagree.
        """
        if not self.enabled:
            return
        # Read straight from the file rather than through `status`, which
        # requires a whole entry — the entry this is called on is about to be
        # completed and may be missing the very bytes that make it whole.
        recorded = self.status_file(asset)
        if not recorded.is_file() or recorded.read_text().strip() != VERDICT_VERIFIED:
            return
        try:
            self.status_file(asset).unlink(missing_ok=True)
        except OSError as unwritable:
            log.warning(f'    could not drop the stale checksum verdict for {asset.filename}: {unwritable}')

    def remember_status(self, asset: BundleAsset, status: str) -> None:
        """Written only once the asset is cached, so a status cannot outlive the
        digest it refers to.
        """
        if not self.enabled or not self.digest_file(asset).is_file():
            return
        try:
            self.status_file(asset).write_text(status + '\n')
        except OSError as unwritable:
            log.warning(f'    could not record the checksum verdict for {asset.filename}: {unwritable}')

    def status(self, asset: BundleAsset) -> str | None:
        """The verdict this entry carries, or None where the entry is not whole.

        `remember_status` refuses to write a verdict without the digest beside
        it, and this is that invariant on the read side. `evict` and `prune` both
        unlink an entry's files one at a time and warn-and-continue on `OSError`,
        so either can leave a verdict whose digest or whose bytes are absent.

        A verdict read over a missing file is the fault this guards: `fetch`
        replaces absent bytes and writes a fresh digest from them, and a
        surviving `verified` would put that digest into `checksums.txt` as
        upstream-checked. Nothing checked it, and that file is the only check the
        install machine has.

        None costs one release lookup and re-runs the check, which is what a
        build with no cached verdict does.
        """
        if not self.enabled:
            return None
        missing = [path.name for path in self.entry_files(asset) if not path.is_file()]
        if not missing:
            return self.status_file(asset).read_text().strip()
        # Bytes and digest with no verdict is what `fetch` leaves on every fresh
        # download, before the first check writes one.
        if missing != [self.status_file(asset).name] and len(missing) < len(self.entry_files(asset)):
            # A partial entry is an anomaly and the only place the build meets
            # it. Silent, the next failure downstream names the release API for
            # a fault that is a cache entry short of a file.
            log.warning(f'    cache entry for {asset.filename} is missing {", ".join(missing)}, re-checking upstream')
        return None

    def recorded_digest(self, asset: BundleAsset) -> str | None:
        """The digest `fetch` wrote for the cached bytes, or None where there is not one.

        `str | None` rather than `''`, so a call site handing this straight to
        `record_checksum` is rejected by name instead of writing an empty digest
        line into `checksums.txt`.

        Two states answer None and neither is a race. The file can be gone, which
        is an entry that lost it between this read and the last. And it can be
        empty: `fetch` publishes the bytes through a temp name and a rename, and
        writes the digest beside them with a bare `write_text`, so a build
        interrupted inside that write leaves a file that exists and says nothing.
        """
        digest_file = self.digest_file(asset)
        return digest_file.read_text().strip() or None if digest_file.is_file() else None

    def evict(self, asset: BundleAsset) -> None:
        for path in self.entry_files(asset):
            try:
                path.unlink(missing_ok=True)
            except OSError as unwritable:
                # A caller evicts on its way to a refusal it states itself, so
                # raising from here would replace that sentence with this one.
                log.warning(f'    could not evict {path.name}: {unwritable}')

    def prune(self) -> None:
        """Drop entries not used for CACHE_RETENTION_DAYS.

        Ageing on last use rather than on age drops superseded versions while
        leaving a still-current one that simply never changes.
        """
        if not cache_root().is_dir():
            return
        cutoff = dt.datetime.now().timestamp() - (CACHE_RETENTION_DAYS * 86400)
        for path in sorted(cache_root().rglob('*'), reverse=True):
            # Per entry, because one locked directory says nothing about the
            # rest: a guard around the walk would let the first refusal keep
            # every later entry past its retention, behind a warning naming only
            # the one that failed.
            try:
                if path.is_file() and path.stat().st_mtime < cutoff:
                    path.unlink(missing_ok=True)
                elif path.is_dir() and not any(path.iterdir()):
                    path.rmdir()
            except OSError as unwritable:
                log.warning(f'    could not sweep {path.name}: {unwritable}')


def installed_versions(document: Any) -> dict[str, str]:
    """What a status document says the target has, keyed by the plan address.

    Three lists rather than `examined` alone, and that is what makes a sparse
    build possible at all. `examined` is the itemized set of items that produced
    *no* change, because `reconcile._unreported` subtracts every item that did —
    and the document is composed offline, where a tool the target has no bundle
    row for is `UNKNOWN`, which is a change. So on a machine with nothing staged
    every bundlable tool lands in `others` and `examined` is empty. Reading it
    alone returns nothing, no tool is ever found current, and `--against` builds a
    full bundle that still names and describes itself sparse.

    `examined` wins where an item appears twice: its `detail` is the measured
    version, where a changed row carries the same fact in `observed`.

    Keyed on the whole `provider/name` address, because that is the identity the
    rest of the chain uses — `Description.current` is keyed `category/name` and
    `bundle.measured_in` matches the whole key, on the reasoning that one tool is
    a `binary` on one machine and a `cargo` on another. Dropping the provider half
    here would let two providers naming one tool collapse into whichever resource
    was walked last.

    A row whose detail is evidence prose rather than a version answers nothing and
    is kept anyway: the comparison it fails is what decides the tool goes in the
    bundle, which is the safe direction. Filtering here would need this module to
    know which strings are versions, and `versions.exactly` already does.
    """
    found: dict[str, str] = {}
    if not isinstance(document, dict):
        return found
    for resource in document.get('resources') or ():
        if not isinstance(resource, dict):
            continue
        for listed, field in (('others', 'observed'), ('findings', 'observed'), ('examined', 'detail')):
            for row in resource.get(listed) or ():
                if isinstance(row, dict) and isinstance(row.get('item'), str) and row.get(field):
                    found[str(row['item'])] = str(row[field])
    return found


def read_status(path: Path) -> dict[str, Any]:
    """One status document from disk, refusing anything that is not one.

    Version-checked rather than duck-typed. `status.VERSION` 2 is the generation
    that carries rows, and 1 carried counts alone — a builder handed one of those
    would find no `examined` anywhere and quietly bundle the entire declaration,
    reporting it as a sparse build. That is worse than refusing, because the
    output is plausible.

    **Scope-checked for the same reason, through the door the version check does
    not cover.** One shape now comes from three widths, and a `check --json` or a
    resource-scoped document is a perfectly valid version 2 that says nothing
    about packages. Handed one, the builder measures nothing, carries everything,
    and writes it under a `-sparse` name — which `carries_everything` reads off
    the name, so `base_of` will not pin it and retention can sweep the only
    complete bundle on the box that cannot fetch another.
    """
    try:
        document = json.loads(path.read_text())
    except (OSError, ValueError) as unreadable:
        raise BundleError(f'{path} is not a readable status document: {unreadable}') from unreadable
    if not isinstance(document, dict) or document.get('version') != status.VERSION:
        raise BundleError(f'{path} is not a version {status.VERSION} status document, so its rows cannot be trusted')

    # A membership test rather than a set intersection: the document is untrusted
    # — `--against` takes any path and `status download` pulls one off a shelf —
    # and an unhashable element makes `set()` raise `TypeError` past the refusal
    # contract every other malformed shape in this function honors.
    scope = document.get('scope')
    covered = [one for one in scope if one in publishing.PUBLISHABLE] if isinstance(scope, list) else []
    if isinstance(scope, list) and not covered:
        raise BundleError(
            f'{path} covers {", ".join(str(one) for one in scope) or "nothing"}, and a bundle is planned against '
            f'{" or ".join(publishing.PUBLISHABLE)}\n'
            'publish one from that machine with: dotfiles status upload'
        )
    return document


class Bundle:
    def __init__(self, staging: Path, os_name: str, arch: str, machine: str, when: dt.datetime):
        self.staging = staging
        self.os_name = os_name
        self.arch = arch
        self.machine = machine
        self.when = when
        self.built_from = ''
        self.built_for = ''
        self.current: dict[str, str] = {}
        self.installed: dict[str, str] = {}
        self.requested: tuple[str, ...] = ()
        self.left_out: tuple[str, ...] = ()
        self.request = ''
        self.unstaged: dict[str, str] = {}
        self.binaries = staging / 'binaries'
        self.go_binaries = staging / 'go-binaries'
        self.winget_binaries = staging / winget.BUNDLE_BINARIES
        self.scripts = staging / 'scripts'
        self.bin = staging / 'bin'
        self.wheels = staging / 'wheels'
        self.entries: list[str] = []
        self.checksums: list[str] = []

        for directory in (self.binaries, self.go_binaries, self.winget_binaries, self.scripts, self.bin, self.wheels):
            directory.mkdir(parents=True, exist_ok=True)

    @contextlib.contextmanager
    def entry(self, name: str) -> Iterator[None]:
        """Stage one declared entry, or record why it could not be and take back what it wrote.

        One entry upstream broke, such as an asset renamed in a new release, then
        costs that entry alone rather than the bundle every other entry is in.
        """
        before = set(self.staging.rglob('*'))
        rows, sums = len(self.entries), len(self.checksums)
        try:
            yield
        except BundleError as refused:
            for path in sorted(set(self.staging.rglob('*')) - before, reverse=True):
                if path.is_dir() and not path.is_symlink():
                    path.rmdir()
                else:
                    path.unlink()
            del self.entries[rows:]
            del self.checksums[sums:]
            reason = ' '.join(line.strip() for line in str(refused).splitlines() if line.strip())
            self.unstaged[name] = reason
            log.warning(f'  {name} is left out: {reason}')

    def plan_against(self, path: Path, document: dict[str, Any]) -> None:
        """Build sparsely, against what one machine reported it already had."""
        self.built_from = path.name
        self.installed = installed_versions(document)

    def already_current(self, provider: str, category: str, name: str, version: str) -> bool:
        """Whether the target has this exact version, so the bundle can leave it out.

        Recorded in `current` as it answers, so the two cannot disagree: what a
        sparse bundle omits and what it says it measured are decided in one place
        rather than assembled twice.

        The provider and the category are both taken because they are different
        keys into different maps. `installed` is keyed on the plan address the
        target reported, and `current` on the category a bundle row uses — `go`
        against `go-binary`, `ghrelease` against `binary`. Collapsing either to a
        bare name lets two providers naming one tool answer for each other.

        `versions.exactly` is the comparator a pinned entry is already checked
        with, asked rather than reimplemented: ask whatever owns a fact, and never
        work it out a second time. A reported string
        that is not a version at all compares False, so the tool goes into the
        bundle, which is the direction a wrong answer has to fail in.
        """
        if not self.built_from:
            return False
        reported = self.installed.get(f'{provider}/{name}')
        if not reported or not versions.exactly(reported, version):
            return False
        self.current[f'{category}/{name}'] = version
        return True

    def record(self, category: str, name: str, version: str, filename: str) -> None:
        self.entries.append(f'{category}|{name}|{version}|{filename}')

    def record_checksum(self, digest: str, filename: str) -> None:
        self.checksums.append(f'{digest}  {filename}')

    def describe(self) -> bundle_format.Description:
        """What this bundle is, for the file that answers that question.

        Completeness follows `built_from` — whether the build was planned against
        a report of what the target already had — and never `bool(current)`.
        `bundle_name` fixes the `-sparse` suffix before a single tool has been
        measured, so it can only key on the same thing. A build planned against a
        report that turned out to omit nothing would then be named `-sparse` while
        its document read `full`, which is the disagreement between an archive and
        its own description that `bundle check` exists to make impossible.

        So a sparse build with an empty `current` is a legitimate artifact and
        says what it is: planned against a report, and it left nothing out.

        `built_for` is which *box* the premise came from, where `machine` is the
        manifest. Two machines share one manifest, so the manifest cannot say
        whether a sparse bundle's omissions are true of the box unpacking it — and
        the builder never knows which box it is building for. Recorded here so the
        target, which does know, can refuse it.

        A build scoped by `--entry` is sparse too. It carries less than the plan,
        and a full one would be pinned as the base the stack reads through.
        """
        return bundle_format.Description(
            created=self.when.astimezone(dt.UTC).isoformat().replace('+00:00', 'Z'),
            machine=self.machine,
            platform=f'{self.os_name}/{self.arch}',
            completeness=bundle_format.Completeness.SPARSE if self.scoped else bundle_format.Completeness.FULL,
            built_from=self.built_from,
            built_for=self.built_for,
            current=dict(self.current),
            requested=self.requested,
            left_out=self.left_out,
            request=self.request,
            unstaged=dict(self.unstaged),
        )

    @property
    def scoped(self) -> bool:
        return bool(self.built_from or self.requested)

    def write_metadata(self) -> None:
        """The four files at the bundle root, each answering one question.

        `manifest.txt` carries the rows alone. What the bundle *is* — when, for
        which machine, what it measured and left out — is `bundle.json`, so the
        created-at and platform facts are stated once rather than in both.
        """
        header = '# Dotfiles Offline Bundle\n#\n# Format: category|name|version|filename\n'
        (self.staging / bundle_format.MANIFEST).write_text(header + '\n'.join(self.entries) + '\n')
        (self.staging / bundle_format.DOCUMENT).write_text(json.dumps(self.describe().as_dict(), indent=2) + '\n')
        (self.staging / 'checksums.txt').write_text('\n'.join(self.checksums) + ('\n' if self.checksums else ''))
        (self.staging / 'README.txt').write_text(BUNDLE_README)


def verify_against_upstream(bundle: Bundle, cache: DownloadCache, path: Path, asset: BundleAsset) -> None:
    """Check a downloaded asset against the checksum its release published.

    Verification has to happen here. The install machine cannot resolve which
    asset holds the checksum without the release API, and on the network this
    bundle exists for, that API is unreachable — so an unverified bundle would
    force the installer to accept unverified bytes.

    Only digests actually checked against upstream are recorded. Writing one for
    an asset whose release publishes nothing usable would make the installer log
    'verified' for bytes nobody verified.
    """
    parsed = asset.release
    if parsed is None:
        log.warning(f'    not a GitHub release, no checksum recorded: {path.name}')
        return
    repo, tag = parsed
    asset_name = asset.filename

    # What upstream publishes for a released tag does not change, so the answer
    # from an earlier build still holds — and it is the expensive half, one API
    # call to find the checksums asset plus one download to read it.
    status = cache.status(asset)
    if status == VERDICT_VERIFIED:
        digest = cache.recorded_digest(asset)
        if digest:
            bundle.record_checksum(digest, path.name)
            return
    if status == VERDICT_UNPUBLISHED:
        # Said again on every build, not only the one that discovered it. The
        # cache short-circuits the API call and must not short-circuit the
        # report: an asset staged with no digest is the one thing a reader of
        # this log cannot recover afterwards, and a warm cache is the normal
        # state. `checksums.txt` records what was checked, so it cannot name
        # what was not.
        log.warning(f'    {repo} publishes no checksum for {asset_name}, staged unverified')
        return

    published = github_release.release_assets(repo, tag)
    if published is None:
        # Never cached: the cache records what upstream publishes, and this says
        # only that the attempt failed. Recording it as `unpublished` would make
        # one rate-limited build the permanent answer for every build after it.
        raise BundleError(f'Could not read the release {tag} of {repo}, so its checksums are unknown')

    digest = github_release.published_digest(published, asset_name)
    checksum_asset = github_release.select_checksum_asset(sorted(published), asset_name)
    if checksum_asset is None and not digest:
        log.warning(f'    {repo} publishes no checksums, none recorded')
        cache.remember_status(asset, VERDICT_UNPUBLISHED)
        return

    expected = digest
    if checksum_asset is not None:
        try:
            checksums_text = checksums_file(repo, tag, checksum_asset, published[checksum_asset].id).decode()
        except (httpx2.HTTPError, UnicodeDecodeError) as error:
            raise BundleError(f'Failed to download {checksum_asset} from {repo}: {error}') from error

        listed = github_release.checksum_for_asset(
            checksums_text, asset_name, checksum_asset.endswith(github_release.CHECKSUM_SIDECAR_SUFFIXES)
        )
        if listed is None and not digest:
            # yq's checksums is an rhash table (name first, then one column per
            # algorithm), which the sha256sum parser cannot read.
            log.warning(f'    {checksum_asset} has no readable entry for {asset_name}, none recorded')
            cache.remember_status(asset, VERDICT_UNPUBLISHED)
            return
        expected = listed or digest

    actual = github_release.sha256_of(path)
    if not github_release.digests_match(expected, actual):
        # Bytes that failed against upstream must not be served to the next build.
        cache.evict(asset)
        raise BundleError(f'Checksum mismatch while bundling {asset_name}\n  published:  {expected}\n  downloaded: {actual}')

    bundle.record_checksum(actual, path.name)
    cache.remember_status(asset, VERDICT_VERIFIED)


def extract_all(archive: tarfile.TarFile, destination: Path) -> None:
    """Unpack a tarball, refusing members that would write outside `destination`.

    `filter='data'` unconditionally. It landed in 3.11.4 and becomes the default
    in 3.14, and the floor here is `pyproject.toml`'s `requires-python = ">=3.13"`
    — this module is reached only through `dotfiles bundle create`, which runs
    under the uv-managed interpreter that constraint governs. Nothing else
    imports it, and the bootstrap cannot: the CLI is the thing a bundle exists to
    install.
    """
    archive.extractall(destination, filter='data')


def repackage_zip_as_tarball(zip_path: Path, tool: str, target: str, version_num: str) -> str:
    """Rewrite a release zip as a standard single-platform tarball.

    So install_from_cache on the target machine needs no zip handling at all.
    Two layouts occur: fat zips (broot) hold every platform in target-named
    subdirectories, and single-platform zips (fnm) hold the bare binary, so the
    subdirectory lookup falls back to searching the whole extraction.

    Returns the tarball's filename; the zip is consumed.
    """
    repackaged = f'{tool}_{version_num}_{target}.tar.gz'
    destination = zip_path.parent / repackaged

    with tempfile.TemporaryDirectory() as workspace:
        extracted = Path(workspace)
        with zipfile.ZipFile(zip_path) as archive:
            archive.extractall(extracted)  # noqa: S202

        binary = next((path for path in (extracted / target).glob(tool) if path.is_file()), None)
        if binary is None:
            binary = next((path for path in extracted.rglob(tool) if path.is_file()), None)
        if binary is None:
            raise BundleError(f'Could not find {tool} in {zip_path.name}')

        binary.chmod(0o755)
        with tarfile.open(destination, 'w:gz') as tar:
            tar.add(binary, arcname=binary.name)

    zip_path.unlink()
    return repackaged


PACKED_SUFFIXES = (
    '.tar.gz',
    '.tgz',
    '.tar.xz',
    '.txz',
    '.tar.bz2',
    '.tbz2',
    '.tar.zst',
    '.tar',
    '.gz',
    '.xz',
    '.bz2',
    '.zst',
    '.zip',
    '.7z',
    '.rar',
)
"""Every suffix meaning "this asset is packed", whether or not anything here unpacks it.

Named so that "unpacked by a branch below" and "not packed at all" stay two
answers rather than one fallthrough. A Go release legitimately ships the bare
executable under a name with no suffix, so `extract_go_binary` cannot make the
unrecognized case and the bare-binary case the same branch — a `.zip` taking the
bare-binary path is moved under the tool's name, chmod'd 0755 and recorded staged,
and the only machine that reads the result is the one with no network to work out
why nothing runs.

Deliberately wider than what any branch handles. The point is to catch a shape
nobody wrote code for, so a format arriving with no reader has to be *in* here to
be refused.
"""


def extract_go_binary(archive_path: Path, binary_name: str, destination: Path) -> None:
    """Pull a Go tool's binary out of whatever shape its release ships.

    Three shapes: a tarball, a lone gzipped binary, and the bare executable. Some
    archives name the binary with a platform suffix (gdu_linux_amd64), so an exact
    match is tried before a prefix match.

    The bare executable is the *last* branch and not the fallthrough, because it is
    a real shape rather than the absence of one. Anything carrying a
    `PACKED_SUFFIXES` this cannot open is refused between the two.
    """
    if archive_path.name.endswith(('.tar.gz', '.tgz')):
        with tempfile.TemporaryDirectory() as workspace:
            extracted = Path(workspace)
            with tarfile.open(archive_path) as tar:
                extract_all(tar, extracted)

            found = next((path for path in extracted.rglob(binary_name) if path.is_file()), None)
            if found is None:
                found = next((path for path in extracted.rglob(f'{binary_name}_*') if path.is_file()), None)
            if found is None:
                raise BundleError(f'Could not find {binary_name} binary in {archive_path.name}')
            shutil.move(str(found), destination)
    elif archive_path.name.endswith('.gz'):
        with gzip.open(archive_path, 'rb') as source, destination.open('wb') as target:
            shutil.copyfileobj(source, target)
    elif archive_path.name.endswith(PACKED_SUFFIXES):
        raise BundleError(f'{archive_path.name} is packed in a format this bundler cannot open, so {binary_name} cannot be staged')
    else:
        shutil.move(str(archive_path), destination)

    destination.chmod(0o755)
    if archive_path.exists() and archive_path != destination:
        archive_path.unlink()


def extract_windows_exe(archive: Path, exe_name: str, destination: Path) -> None:
    """Pull one `.exe` out of a release zip, and consume the zip.

    Searched rather than read from a known path: these publishers disagree about
    whether the binary sits at the archive root or under a versioned directory,
    and a declaration naming the executable says which file is wanted without
    also having to say where inside the archive each publisher put it.
    """
    with tempfile.TemporaryDirectory() as workspace:
        extracted = Path(workspace)
        with zipfile.ZipFile(archive) as opened:
            opened.extractall(extracted)  # noqa: S202

        found = next((path for path in sorted(extracted.rglob(exe_name)) if path.is_file()), None)
        if found is None:
            raise BundleError(f'Could not find {exe_name} inside {archive.name}')
        shutil.move(str(found), destination)

    archive.unlink()


def add_winget_binaries(bundle: Bundle, cache: DownloadCache, items: tuple[DesiredItem, ...]) -> None:
    """Stage every declared Windows CLI's executable, named by its own provider.

    The category whose machine cannot use its declared installer at all. Everywhere
    else the bundle is an alternative to a slow or unreachable source; here the
    restricted network blocks the Store outright, so a Windows manifest that declares
    only `winget_packages` has exactly one install route and this is the other end
    of it. That is what the `repo` and `asset` columns are declared for.

    The asset is named by `providers.winget.stage`, which is the module that
    installs the result — the same arrangement `add_go_binaries` records, for the
    failure it measured: two sides expanding one declaration in two files, so a
    change moves one of them and the miss is silent on the only machine affected.

    Verified against the checksum the publisher wrote, like every other GitHub
    asset here. The machine this is built for cannot reach the release API to
    resolve which asset carries the checksum, so verification happens on this side
    or it does not happen.

    Filtered through `bundleable` like the go and cargo staging paths, so a row
    naming no asset is refused with a log line before anything is downloaded
    rather than raising on the shape check after it.
    """
    log.info('Downloading Windows executables...')

    for entry in bundleable(items):
        assert isinstance(entry, catalog.WingetPackage)
        with bundle.entry(entry.name):
            version = fetch_latest_version(entry.repo)
            if bundle.already_current('winget', 'winget', entry.name, version):
                log.info(f'  {entry.name} ({version}) is what the target already has')
                continue
            asset = github_asset(entry.repo, version, winget.stage(entry, version))

            downloaded = bundle.winget_binaries / asset.filename
            cache.fetch(asset, downloaded, f'  {entry.name} ({version})')
            verify_against_upstream(bundle, cache, downloaded, asset)

            # Staged under the name it has to land on PATH as, so the install is a
            # copy. A zip or the bare exe, and which one is a fact about the asset
            # rather than about the tool — so the whole vocabulary is written out and
            # a third shape is refused. Renaming an unopened `.tar.gz` to `rg.exe`
            # records it staged, and Windows declines to run it on the one machine
            # with no other way to get the tool.
            executable = bundle.winget_binaries / entry.filename
            if asset.filename.endswith('.zip'):
                extract_windows_exe(downloaded, entry.filename, executable)
            elif asset.filename.endswith('.exe'):
                if downloaded != executable:
                    downloaded.replace(executable)
            else:
                raise BundleError(f'{entry.name} declares the asset {asset.filename}, which is neither a .zip nor a .exe')

            bundle.record('winget', entry.name, version, entry.filename)


def add_github_releases(bundle: Bundle, cache: DownloadCache, items: tuple[DesiredItem, ...]) -> None:
    """Stage every declared release, named by the same functions that install it.

    Asked of `providers.releases` directly, rather than of each installer script
    over a `name|version|url` pipe that bash could not hand back anything richer
    than. The pipe costs a subprocess per declared release, and it lets a bundle
    stage one asset while the installer goes looking for another.

    The version recorded is the tag without its prefix, which is what
    `ghrelease.resolve_tag` reads back when installing offline. Recording the
    full `cli/v0.9.0` would have the install rebuild it as `cli/cli/v0.9.0`.
    """
    log.info('Downloading GitHub releases...')
    target = Target(OSFamily(bundle.os_name), Arch(bundle.arch))

    for item in items:
        entry = item.entry
        assert isinstance(entry, catalog.GithubRelease)
        tool = entry.name
        with bundle.entry(tool):
            build = releases.ASSETS.get(tool)
            if build is None:
                raise BundleError(f"packages.yml github_releases entry '{tool}' has no asset function in providers/releases.py")

            try:
                tag = ghrelease.resolve_tag(entry)
            except github_release.Unreadable as unreachable:
                raise BundleError(str(unreachable)) from unreachable
            if tag is None:
                raise BundleError(f'Could not resolve a release tag for {tool} from {entry.repo}')
            version = tag.removeprefix(entry.release_tag_prefix)

            # A tool that owes companions is carried whatever the target reported.
            # `already_current` records only `binary/<tool>` in `current`, and the
            # `continue` skips the companion loop below — so a sparse bundle drops
            # both the binary and its companions and says nothing about either.
            # `missing_companions` exists because a companion can go missing while the
            # binary is current, and it runs on the target after the status was taken.
            # Hit that on the one machine that cannot fetch anything and there is no
            # recovery: the binary is not in the bundle either.
            #
            # The `not COMPANIONS` test short-circuits first, deliberately, because
            # `already_current` mutates `current` as it answers.
            if not releases.COMPANIONS.get(tool) and bundle.already_current('ghrelease', 'binary', tool, version):
                log.info(f'  {tool} ({version}) is what the target already has')
                continue

            published = build(tag, target)
            asset = github_asset(entry.repo, tag, published.name)
            destination = bundle.binaries / asset.filename
            cache.fetch(asset, destination, f'  {tool} ({version})')
            verify_against_upstream(bundle, cache, destination, asset)
            bundle.record('binary', tool, version, asset.filename)

            for companion in releases.COMPANIONS.get(tool, ()):
                extra = url_asset(companion.url(tag))
                extra_destination = bundle.binaries / companion.name
                cache.fetch(extra, extra_destination, f'    extra: {companion.name} ({version})')
                verify_against_upstream(bundle, cache, extra_destination, extra)
                bundle.record('extra', companion.name, version, companion.name)


def bundleable(items: tuple[DesiredItem, ...]) -> list[catalog.GoTool | catalog.CargoPackage | catalog.WingetPackage]:
    """The declared entries a bundle can stage, with the rest said out loud.

    An entry naming no release asset cannot be staged, and the machine that
    installs from this bundle then has no source for it at all. Dropping those
    silently carries the same information as a log line and none of the evidence.

    **Every staging path that names its asset from the declaration comes through
    here.** One gate rather than a filter per staging function: `add_winget_binaries`
    had none, so an entry with an empty `asset` reached `winget.stage`, staged a
    file named for nothing, and raised on the shape check further down — on the one
    machine a Windows bundle exists for, and after the download.

    The sections are named rather than reached through `getattr` defaults: a
    default standing in for "this subclass has no such field" answers
    *unbundleable* for an entry whose field was merely renamed, and the symptom is
    a bundle silently one tool
    short on the machine that cannot fetch it.

    `names_its_asset` is asked rather than spelled, so this and the corpus in
    `tests/install/test_release_urls.py` cannot come to disagree about which
    entries a bundle reaches.
    """
    staged = []
    for item in items:
        entry = item.entry
        if isinstance(entry, catalog.GoTool | catalog.CargoPackage | catalog.WingetPackage) and entry.names_its_asset:
            staged.append(entry)
        else:
            wanted = (' and '.join(entry.asset_fields) if entry else '') or 'a release asset'
            log.warning(f'  {item.name} does not name {wanted}, so nothing is staged for it')
    return staged


def add_go_binaries(bundle: Bundle, cache: DownloadCache, items: tuple[DesiredItem, ...]) -> None:
    """Stage every declared Go tool's prebuilt binary.

    The asset is named by `providers.gotool.stage`, which is the same module that
    installs from it. Naming it here as well is what went wrong before: the two
    sides expanded `binary_pattern` off different data, so a pattern change moved
    one and not the other, silently, on the one machine the bundle exists for.

    Verified against the checksum the release published, like every other GitHub
    asset here. The archive is what carries a published digest, and the binary
    pulled out of it is a file no release ever named — so the check happens on
    the archive, before `extract_go_binary` consumes it.
    """
    log.info('Downloading Go tool binaries...')
    target = Target(OSFamily(bundle.os_name), Arch(bundle.arch))

    for entry in bundleable(items):
        assert isinstance(entry, catalog.GoTool)
        with bundle.entry(entry.name):
            version = fetch_latest_version(entry.github_repo)
            # `entry.name`, because the target reported itself under the plan address
            # `go/<name>`. The `record` below keeps `entry.executable`, which is what
            # `gotool` opens the staged file as — the two are different questions, and
            # a Go tool declaring `command` is where they diverge.
            if bundle.already_current('go', gotool.BUNDLE_CATEGORY, entry.name, version):
                log.info(f'  {entry.executable} ({version}) is what the target already has')
                continue
            asset = github_asset(entry.github_repo, version, gotool.stage(entry, version, target))

            archive_path = bundle.go_binaries / asset.filename
            cache.fetch(asset, archive_path, f'  {entry.executable} ({version})')
            # Before the extraction, because the archive is the file upstream
            # published a digest for and the extraction consumes it.
            verify_against_upstream(bundle, cache, archive_path, asset)
            extract_go_binary(archive_path, entry.executable, bundle.go_binaries / entry.executable)
            # Keyed by `name` and filed under `executable`. Every version lookup asks
            # by the declared name — `packages._bundled` reads `item.name` — while
            # `gotool.bundled` opens `binaries/<executable>`, so the row answers both
            # only if the two halves carry the two different facts.
            bundle.record(gotool.BUNDLE_CATEGORY, entry.name, version, entry.executable)


def add_cargo_binaries(bundle: Bundle, cache: DownloadCache, items: tuple[DesiredItem, ...]) -> None:
    """Stage every declared Rust CLI's release binary, named by its own provider.

    Recorded under the *crate* name rather than the binary's, because that is what
    `providers.cargo` looks the row up by — a declaration agreeing with itself,
    rather than two halves agreeing by convention.

    Verified against the checksum the release published, like every other GitHub
    asset here. A crate shipping a zip is repacked as a tarball, so the digest is
    recorded for the zip that was checked rather than for the file this bundler
    wrote in its place.
    """
    log.info('Downloading Cargo tool binaries...')
    target = Target(OSFamily(bundle.os_name), Arch(bundle.arch))

    for entry in bundleable(items):
        assert isinstance(entry, catalog.CargoPackage)
        with bundle.entry(entry.name):
            version = cargo_release_tag(entry)
            if bundle.already_current('cargo', cargo.BUNDLE_CATEGORY, entry.name, version):
                log.info(f'  {entry.name} ({version}) is what the target already has')
                continue
            filename = cargo.stage(entry, version, target)
            asset = github_asset(entry.github_repo, version, filename)

            destination = bundle.binaries / filename
            cache.fetch(asset, destination, f'  {entry.name} ({version})')
            # Before the repack, for the reason `add_go_binaries` records: the zip is
            # what the digest was published for, and the tarball written in its place
            # is this bundler's own file that no release ever named.
            verify_against_upstream(bundle, cache, destination, asset)

            if filename.endswith('.zip'):
                filename = repackage_zip_as_tarball(destination, entry.executable, cargo.asset_target(entry, target), version.lstrip('v'))

            bundle.record(cargo.BUNDLE_CATEGORY, entry.name, version, filename)


def cargo_release_tag(entry: catalog.CargoPackage) -> str:
    """The tag of the version currency measures the package against.

    Offline, this row is the upstream the check compares the installed binary
    with, so staging any other version leaves the apply never converging.
    """
    newest = upstream_releases.newest(cargo.wanted(entry)).version
    if not newest:
        raise BundleError(f'could not read the newest version of {entry.name} from crates.io')
    try:
        tag = cargo.release_tag(entry, newest)
    except github_release.Unreadable as unreachable:
        raise BundleError(str(unreachable)) from unreachable
    if not tag:
        raise BundleError(f'Could not fetch version for {entry.github_repo}')
    return tag


UV_REPO = 'astral-sh/uv'

PYPI_RELEASE = 'https://pypi.org/pypi/{name}/{version}/json'

WHEEL_PLATFORMS = {
    ('linux', 'x86_64'): ('manylinux', 'x86_64'),
    ('linux', 'arm64'): ('manylinux', 'aarch64'),
    ('darwin', 'x86_64'): ('macosx', 'x86_64'),
    ('darwin', 'arm64'): ('macosx', 'arm64'),
    ('windows', 'x86_64'): ('win', 'amd64'),
    ('windows', 'arm64'): ('win', 'arm64'),
}
"""The `(prefix, suffix)` a wheel's platform tag has to carry, per target.

Total over `OSFamily` x `Arch` rather than over the families that existed when it
was written. `wheel_matches` subscripts it directly, so a coordinate a manifest
can legally declare and this cannot answer is a bare `KeyError` from the middle of
a download loop — which is what a Windows manifest got, on the first wheel PyPI
serves for any platform. A bundle for that machine could not be built at all,
which is a strange way for a table to report a missing row.
"""


def python_floor() -> int:
    """The lowest CPython minor this package can be installed on.

    Read from `requires-python` rather than written here, because a number in
    this file is true only until the floor moves — and the symptom of it being
    stale is a bundle quietly carrying wheels for interpreters uv would refuse.
    """
    declared = tomllib.loads(paths.PYPROJECT_FILE.read_text())['project']['requires-python']
    return int(declared.lstrip('>=~^ ').split('.')[1])


def wheel_matches(filename: str, os_name: str, arch: str) -> bool:
    """Whether a wheel can install on the target machine.

    A wheel name ends `-{python}-{abi}-{platform}.whl`. `any` is pure python and
    installs anywhere, which covers all but one of this CLI's dependencies.
    Everything else has to name this OS and architecture. CPython only, because
    uv will not pick a pypy interpreter here; glibc rather than musl, which is
    what every machine on this fleet runs.

    Interpreters below `requires-python` are refused too. pyyaml publishes a
    wheel per CPython version back to 3.8, and carrying all of them was 7MB of an
    8.7MB wheelhouse for interpreters uv could not install this package on.
    """
    if not filename.endswith('.whl'):
        return False
    tags = filename[: -len('.whl')].split('-')
    if len(tags) < 5:
        return False

    python_tag, platform_tag = tags[-3], tags[-1]
    if python_tag.startswith('pp'):
        return False
    if python_tag.startswith('cp') and int(python_tag[3:] or 0) < python_floor():
        return False
    if platform_tag == 'any':
        return True

    family, machine = WHEEL_PLATFORMS[(os_name, arch)]
    return any(
        tag.startswith(family) and (tag.endswith(machine) or (os_name == 'darwin' and tag.endswith('universal2')))
        for tag in platform_tag.split('.')
    )


def declared_closure() -> list[tuple[str, str]]:
    """The CLI's runtime dependencies, pinned, from uv's own lockfile.

    Environment markers are read but deliberately not evaluated. A wheel included
    for a platform that will not install it costs a few KB and uv applies the
    marker itself at install time; a wheel wrongly *excluded* fails the bootstrap
    on the one machine that cannot go and fetch it.
    """
    exported = effects.run(
        ['uv', 'export', '--no-default-groups', '--no-emit-project', '--no-hashes', '--no-header', '--no-annotate'],
        cwd=paths.REPO_ROOT,
        output=effects.Output.QUIET,
    )
    if not exported.ok:
        raise BundleError(f'could not read the dependency closure from uv:\n{tail_lines(exported.transcript)}')

    closure = []
    for line in exported.stdout.splitlines():
        requirement = line.split(';')[0].strip()
        if not requirement or requirement.startswith('#') or '==' not in requirement:
            continue
        name, version = requirement.split('==', 1)
        closure.append((name.strip(), version.strip()))
    if not closure:
        raise BundleError('uv export returned no dependencies, so the bundle would install nothing')
    return closure


def add_uv(bundle: Bundle, cache: DownloadCache) -> None:
    """The uv binary at the release the uv-pre-commit hook pins.

    `install.sh --offline` copies it onto PATH before anything else, and
    `toolchain.install_uv` places it wherever this bundle's row names the pin. The bundle carries the binary
    rather than astral's installer script: the script downloads the release it
    names, so it is no use on the network this exists for.

    Windows takes the other archive format astral publishes and keeps the `.exe`
    suffix, because both are facts about the asset rather than decoration: the
    release carries `uv-{triple}.zip` there and no tarball, and a PE without its
    suffix is a file Windows declines to execute. `install.sh` derives the same
    name from `uname -s` and copies `bin/uv.exe` onto PATH, so the suffix is a
    contract between two files rather than a label. `tests/shell/test_install_handover.py`
    holds them to it, both ways: the bootstrap must not hardcode `bin/uv`, and it
    must recognize the same Git Bash unames the CLI does.
    """
    log.info('Downloading uv...')
    try:
        version = toolchain.pinned_uv()
    except toolchain.UnpinnedUv as unpinned:
        raise BundleError(str(unpinned)) from unpinned
    target = Target(OSFamily(bundle.os_name), Arch(bundle.arch))
    windows = target.os_family is OSFamily.WINDOWS
    binary = 'uv.exe' if windows else 'uv'
    asset = github_asset(UV_REPO, version, toolchain.uv_archive(target))

    archive = bundle.bin / asset.filename
    cache.fetch(asset, archive, f'  uv ({version})')
    verify_against_upstream(bundle, cache, archive, asset)

    if windows:
        extract_windows_exe(archive, binary, bundle.bin / binary)
    else:
        with tempfile.TemporaryDirectory() as workspace:
            extracted = Path(workspace)
            with tarfile.open(archive) as tar:
                extract_all(tar, extracted)
            found = next((path for path in extracted.rglob(binary) if path.is_file()), None)
            if found is None:
                raise BundleError(f'no uv binary inside {asset.filename}')
            shutil.move(str(found), bundle.bin / binary)
        archive.unlink()

    (bundle.bin / binary).chmod(0o755)
    bundle.record(toolchain.UV_BUNDLED, toolchain.UV_BUNDLED, version, binary)


def add_wheels(bundle: Bundle, cache: DownloadCache) -> None:
    """The CLI's own dependency closure, so `uv tool install` needs no index.

    Every version of a platform-specific wheel is taken rather than one chosen
    against a guessed interpreter. The machine's python is whatever it is —
    picking here would be deciding, from the wrong side of a firewall, a fact
    only the target knows.
    """
    log.info("Downloading the CLI's dependency wheels...")

    for name, version in declared_closure():
        payload = json.loads(github_release.request(PYPI_RELEASE.format(name=name, version=version)).decode())
        wheels = [file for file in payload['urls'] if wheel_matches(file['filename'], bundle.os_name, bundle.arch)]
        if not wheels:
            raise BundleError(f'{name} {version} publishes no wheel for {bundle.os_name}/{bundle.arch}')

        for file in wheels:
            asset = url_asset(file['url'])
            destination = bundle.wheels / file['filename']
            # One wheel per CPython ABI where the package is compiled, cp314 and
            # free-threaded cp314t among them, so the ABI tag tells the lines apart.
            abi_tag = f' ({file["filename"].split("-")[-2]})' if len(wheels) > 1 else ''
            cache.fetch(asset, destination, f'  {name} {version}{abi_tag}')

            # PyPI publishes the digest alongside the file, so an unverified
            # wheel here would be a supply-chain hole the release assets beside
            # it do not have — and the machine installing from this bundle is
            # the one that cannot check for itself.
            published = file['digests']['sha256']
            actual = github_release.sha256_of(destination)
            if not github_release.digests_match(published, actual):
                cache.evict(asset)
                raise BundleError(f'checksum mismatch for {file["filename"]}\n  published:  {published}\n  downloaded: {actual}')

            bundle.record_checksum(actual, file['filename'])
            bundle.record('wheel', name, version, file['filename'])


def add_engine_and_base(bundle: Bundle) -> None:
    """The engine's wheel and the base at the commit it was built from, both or neither.

    A box that takes its bundles runs that wheel and deploys that base, so it needs
    no clone. A base that names no commit carries neither, because a wheel could
    not then say which engine it is.
    """
    if not installed_engine.base_commit(paths.REPO_ROOT):
        log.warning(f'{paths.REPO_ROOT} names no commit, so this bundle carries no engine and no base')
        return
    log.info('Building the engine and copying the base...')
    wheel = installed_engine.build_wheel(paths.REPO_ROOT, bundle.staging / installed_engine.ENGINE_DIR)
    installed_engine.export_base(paths.REPO_ROOT, bundle.staging / installed_engine.BASE_DIR)
    log.info(f'  engine {wheel.name} and base at {installed_engine.base_commit(paths.REPO_ROOT)[:12]}')


def version_the_script_installs(entry: catalog.CustomInstaller) -> str:
    """The tool version a staged install script produces, or '' where nothing says.

    Not the tag in `install_url`, which pins the *script*: every one of these
    clones its repo and moves to the newest tag, so what running it installs is
    whatever that repo has released. Asked of the release API, which is how every
    other category here resolves what it stages.

    An entry naming no repo has nothing to ask — claude.ai serves one unversioned
    script — and the field is then absent rather than filled with a word. `latest`
    stood here, and `ghrelease.bundle_version` hands whatever it finds to a tag
    comparison, so offline the row read as a release nobody published.

    Info rather than a warning for the repo-less case, because it is the permanent
    and correct state of a vendor script rather than a fault. A warning that fires
    on every build for something no commit can fix is what teaches a reader to skip
    the warnings that mean something. `has_currency` asks a repo-less entry only
    online, through its vendor's version file, so no offline run reads this row
    for a verdict.
    """
    if not entry.repo:
        log.info(f'  {entry.name} names no repo, so the bundle records no version for it')
        return ''
    return fetch_latest_version(entry.repo).removeprefix(entry.release_tag_prefix)


def add_install_scripts(bundle: Bundle, items: tuple[DesiredItem, ...]) -> None:
    """The install scripts of the custom installers declaring bundle_install_script: true.

    Their URLs are read from the declaration rather than asked of an external
    script over a `name|version|url` pipe. Such a pipe is a second place for the
    bundler and the installer to disagree about which file to stage.

    These are never cached. A custom installer's script is served from an
    unversioned URL, so a URL-keyed hit would pin whatever was current the first
    time, and the version on its row cannot come from the URL.
    """
    log.info('Downloading install scripts...')

    for item in items:
        entry = item.entry
        assert isinstance(entry, catalog.CustomInstaller)
        if not entry.bundle_install_script:
            continue
        with bundle.entry(entry.name):
            if not entry.install_url:
                raise BundleError(f"packages.yml custom_installers entry '{entry.name}' opts into bundling but declares no install_url")
            log.info(f'  {entry.name}...')
            download(entry.install_url, bundle.scripts / f'{entry.name}-install.sh')
            bundle.record('script', entry.name, version_the_script_installs(entry), f'{entry.name}-install.sh')


def left_out_of(plan: Plan, entries: tuple[str, ...]) -> tuple[str, ...]:
    """Every bundlable plan entry outside `entries`, keyed `section/name`.

    Refuses a name the plan bundles nothing under. A builder whose checkout is
    behind the requester's is the usual cause, and a bundle quietly missing the
    one tool asked for would answer the request with nothing. `uv` is accepted
    alone, because every build carries it.
    """
    if not entries:
        return ()
    bundled = [item for item in plan.items if bundle_format.bundlable(item.entry)]
    unknown = set(entries) - {item.name for item in bundled} - {toolchain.UV_BUNDLED}
    planned = {item.name for item in plan.items}
    refused = []
    if undeclared := sorted(unknown - planned):
        refused.append(f'--entry {", ".join(undeclared)}: not in the plan this checkout resolves for {plan.machine.name}')
    if unstaged := sorted(unknown & planned):
        refused.append(f'--entry {", ".join(unstaged)}: planned, and no bundle stages that kind of entry')
    if refused:
        raise BundleError('; '.join(refused))
    return tuple(sorted(f'{item.section}/{item.name}' for item in bundled if item.name not in entries))


def within(items: tuple[DesiredItem, ...], entries: tuple[str, ...]) -> tuple[DesiredItem, ...]:
    """The items `--entry` asked for, or all of them where it named none."""
    return tuple(item for item in items if not entries or item.name in entries)


def build(
    profile: profiles.Profile,
    arch: str,
    use_cache: bool,
    when: dt.datetime | None = None,
    against: Path | None = None,
    entries: tuple[str, ...] = (),
    request: str = '',
) -> Path:
    """Build the bundle and return the tarball's path.

    A return value, not a printed side effect: that is the whole reason this
    file is not a shell script.

    The OS is read off the profile and only the CPU is passed in, which is the
    split `Target` already makes: a profile declares what a machine is, and no
    profile says what processor it runs on. Taking both from a caller let them
    contradict each other, and a linux box asked for with a darwin target built a
    tarball of the wrong binaries without saying so.

    **The profile is input from another machine**, so its overlays are dropped and
    only what base declares resolves. A request's profile comes off a shared
    remote, and an overlay path it names is a path on that box, never here.

    `against` is a status document the target published, and it makes the build
    *sparse*: every tool it reports at the version upstream currently publishes is
    left out and recorded in `bundle.json`'s `current` instead. That map is what
    keeps the omission legible on the other end — without it, a bundle that
    carried less would be indistinguishable from one that failed to carry more.

    The document is refused where it names a different machine. A bundle is built
    for one profile and its contents are that profile's plan, so diffing it
    against another machine's report omits whatever the two happen to share and
    reports the result as measured.
    """
    # The same resolution the install performs, for a machine that is not this one
    # and a target that need not be its own. Asking the resolver rather than
    # re-reading the profile is what stops the bundle staging one set of tools
    # while `dotfiles apply` on the target goes looking for another — and it is
    # what makes a coordinate the profile declares (`requires_virtualization`) narrow
    # the bundle, which a filter over entry names cannot see.
    manifest_name = profile.machine
    try:
        base_only = dc.replace(profile, overlays=())
        machine = machines.load(base_only, paths.REPO_ROOT, source=Path(f'{manifest_name}.yml'), home=Path.home())
        plan = resolve.resolve(catalog.load(), machine)
    except (catalog.CatalogError, machines.MachineError, profiles.ProfileError) as refused:
        raise BundleError(str(refused)) from refused

    if arch not in set(Arch):
        raise BundleError(f'Unsupported arch: {arch}\nSupported: {", ".join(Arch)}')

    os_name = str(machine.coordinates.os_family)
    reported = read_status(against) if against else None
    if reported is not None and reported.get('machine') != manifest_name:
        raise BundleError(
            f'{against} reports {reported.get("machine")!r} and this builds for {manifest_name!r}\n'
            'a sparse bundle diffs one machine against its own report, never against another one'
        )

    left_out = left_out_of(plan, entries)

    built_at = when or dt.datetime.now(dt.UTC)
    name = bundle_name(manifest_name, os_name, arch, built_at, sparse=reported is not None or bool(entries))
    log.info(f'Creating offline bundle: {name}')
    log.info(f'Target platform: {os_name}/{arch}')
    log.info(f'Profile: {manifest_name}')
    if entries:
        log.info(f'Scoped to {", ".join(sorted(entries))}, leaving out {len(left_out)} other entry(s)')
    if request:
        log.info(f'Answering request {request}')

    cache = DownloadCache(enabled=use_cache)
    # Into the cache the rest of the lifecycle reads, not the checkout. `newest`
    # searches ARCHIVE_DIR, the cwd and home, and `prune` sweeps ARCHIVE_DIR — so
    # a bundle in the repo root was found by a bare `bundle upload` only from
    # inside the checkout, and never swept at all while `prune` printed a count.
    paths.archive_dir().mkdir(parents=True, exist_ok=True)
    tarball_path = paths.archive_dir() / f'{name}.tar.gz'

    with tempfile.TemporaryDirectory() as workspace:
        bundle = Bundle(Path(workspace) / ARCHIVE_MEMBER, os_name, arch, manifest_name, built_at)
        if reported is not None and against is not None:
            bundle.built_for = publishing.published_by(reported, against.name)
            bundle.plan_against(against, reported)
            log.info(f'Sparse: against {against.name}, which reports {len(bundle.installed)} installed tool(s)')
        bundle.requested = tuple(sorted(entries))
        bundle.left_out = left_out
        bundle.request = request

        add_uv(bundle, cache)
        add_wheels(bundle, cache)
        add_engine_and_base(bundle)
        add_github_releases(bundle, cache, within(plan.for_section('github_releases'), entries))
        add_go_binaries(bundle, cache, within(plan.for_section('go_tools'), entries))
        add_cargo_binaries(bundle, cache, within(plan.for_section('cargo_packages'), entries))
        add_winget_binaries(bundle, cache, within(plan.for_section('winget_packages'), entries))
        add_install_scripts(bundle, within(plan.for_section('custom_installers'), entries))
        bootstrap = {'wheel', toolchain.UV_BUNDLED}
        if bundle.unstaged and not any(row.split('|', 1)[0] not in bootstrap for row in bundle.entries):
            reasons = '; '.join(f'{name}: {reason}' for name, reason in sorted(bundle.unstaged.items()))
            raise BundleError(f'nothing asked for could be staged, so no bundle was written: {reasons}')
        bundle.write_metadata()

        log.info('Creating tarball...')
        with tarfile.open(tarball_path, 'w:gz') as tar:
            tar.add(bundle.staging, arcname=ARCHIVE_MEMBER)

    size_mb = tarball_path.stat().st_size / (1024 * 1024)
    log.info('Bundle created successfully!')
    log.info(f'  File: {tarball_path}')
    log.info(f'  Size: {size_mb:.1f} MB')
    log.info(f'  Downloads: {cache.downloads}')
    if bundle.built_from:
        log.info(f'  Left out as already current: {len(bundle.current)}')
    if bundle.left_out:
        log.info(f'  Left out as not requested: {len(bundle.left_out)}')
    if bundle.unstaged:
        log.warning(f'  Left out as unstageable: {", ".join(sorted(bundle.unstaged))}')
    # `cache.enabled` and never `use_cache`: the flag is what the run asked for
    # and the attribute is what it got, and they part company when the root could
    # not be opened. Reporting the flag prints `From cache: 0` beside a directory
    # that does not exist, hundreds of lines below the one warning that said so.
    if cache.enabled:
        log.info(f'  From cache: {cache.hits} ({cache_root()})')
    # A requested bundle is collected and staged by the box that asked for it.
    if not request:
        log.info('To use this bundle:')
        log.info('  1. Copy the tarball to ~/ on the target machine, beside its ~/.config/dotfiles/profile.yml')
        log.info('  2. Bootstrap: ./install.sh --offline')
        log.info('  3. Install:   dotfiles apply --offline')

    # After the tarball, so a build is never delayed or failed by housekeeping.
    if cache.enabled:
        cache.prune()

    return tarball_path
