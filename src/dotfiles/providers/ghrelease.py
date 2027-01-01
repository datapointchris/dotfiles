"""Installing one GitHub release: the seven steps all twenty-three of them share.

Resolve a tag, name the asset, fetch it, verify it, unpack it, place what came
out, confirm it answers on PATH. `install/common/lib/github-release-installer.sh`
is already exactly this, written twice — once for tarballs and once for zips —
with seven of the tools bypassing both because a bare binary, a gzipped one, a
tree or a second binary did not fit either. Every one of those bypasses skipped
checksum verification silently, which is how `hadolint` and `tenv` came to
install unverified from releases that publish perfectly good checksums.

So the engine is not a translation of that library. It is the same sequence with
the variation moved into `providers.releases.ReleaseArtifact`, where a bare binary is an
`Archive` value rather than a reason to write the sequence again:

    Archive.RAW           the download is the binary
    Archive.GZIP          gunzip it and the result is the binary
    TARBALL / ZIP         unpack, then take `path` out of it, plus any `extras`
    ReleaseArtifact.tree  unpack into ~/.local and symlink `path` out of the tree

An eighth step reaches a release that publishes a daemon rather than a command: a
supervision file, on Linux `ReleaseArtifact.unit` out of the archive or a
`releases.UNITS` unit authored here, and `releases.AGENTS` written into
`~/Library/LaunchAgents` on a Mac. `supervise` is
why that half is here and not in `install/system.yml` — a `systemd_units` row can
narrow on an OS family and on a *system* package, and neither says "the machines
declaring this release", so the row would reach every Linux box in the fleet.

Nothing here decides *whether* to install. Its caller does, from a `diff` it
already computed. An engine deciding again would be a second opinion, free to
disagree with the report the user was just shown.
"""

from __future__ import annotations

import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path

from dotfiles import archives
from dotfiles import catalog
from dotfiles import downloads
from dotfiles import file_placement
from dotfiles import github_release
from dotfiles import paths
from dotfiles.coordinates import Arch
from dotfiles.coordinates import OSFamily
from dotfiles.coordinates import Target
from dotfiles.output import err_console
from dotfiles.output import warn
from dotfiles.providers import Kind
from dotfiles.providers import Located
from dotfiles.providers import Result
from dotfiles.providers import bin_dir
from dotfiles.providers import bundle
from dotfiles.providers import launchd
from dotfiles.providers import local_dir
from dotfiles.providers import staged_bundles
from dotfiles.providers import systemd
from dotfiles.providers import unreadable_kind
from dotfiles.providers.releases import AGENTS
from dotfiles.providers.releases import ASSETS
from dotfiles.providers.releases import COMPANIONS
from dotfiles.providers.releases import HOME
from dotfiles.providers.releases import UNITS
from dotfiles.providers.releases import Archive
from dotfiles.providers.releases import LaunchAgent
from dotfiles.providers.releases import ReleaseArtifact
from dotfiles.providers.releases import UserUnit

BUNDLE_CHECKSUMS = 'checksums.txt'
BUNDLE_BINARIES = 'binaries'

__all__ = [
    'Result',
    'bin_dir',
    'declared_unit',
    'install',
    'installed_at',
    'local_dir',
    'missing_companions',
    'resolve_tag',
    'supervise',
    'unit_dir',
    'unresolved',
    'unsupervised',
]


def install(
    entry: catalog.GithubRelease,
    target: Target,
    *,
    offline: bool = False,
    tag: str | None = None,
    before_place: Callable[[], Result] | None = None,
) -> Result:
    """Put one declared release on this machine.

    `tag` is for a caller that already resolved one to decide *whether* to
    install — passing it back is what keeps that decision from costing a second
    API call, and from being made about a different release than the one that
    then gets installed.

    `before_place` is what a caller that has to destroy something first hands in.
    It runs once the asset is downloaded and verified and before a byte is
    written to `~/.local/bin`, which is the only ordering that does not risk
    leaving the machine with neither copy: every step above it reaches the
    network or a checksum and can fail, and the caller's step is the one that
    cannot be undone. A failure from it stops the install and is reported as-is.

    Every failure returns rather than raises, and names the step it failed at.
    An install stage runs the whole list before reporting, because a broken
    release must not stop the twenty that follow it.
    """
    build = ASSETS.get(entry.name)
    if build is None:
        return Result(False, f'nothing in providers.releases names an asset for {entry.name}', kind=Kind.DECLARATION_INVALID)

    try:
        tag = tag or resolve_tag(entry, offline=offline)
    except github_release.Unreadable as unreachable:
        return Result(False, str(unreachable), kind=unreadable_kind(unreachable.reached))
    if tag is None:
        return Result(False, unresolved(entry, offline=offline), kind=Kind.VERSION_UNRESOLVED)

    asset = build(tag, target)
    url = f'https://github.com/{entry.repo}/releases/download/{tag}/{asset.name}'
    bundled = staged_release(entry, tag, asset.name)

    with tempfile.TemporaryDirectory(prefix=f'dotfiles-{entry.name}-') as scratch:
        staging = Path(scratch)
        download = staging / asset.name

        # soft_wrap so a long URL stays one selectable line: Rich's default wrap
        # inserts real newlines, and a download URL is the first thing anyone
        # copies out of a failed install.
        err_console.print(f'{entry.name} {tag}: {url}{", from the bundle" if offline else ""}', soft_wrap=True)
        if not stage(download, url, entry.repo, tag, asset.name, bundled, offline=offline):
            return Result(False, f'could not download {asset.name}', kind=Kind.DOWNLOAD_FAILED)

        refused = verify(download, asset.name, entry, tag, bundled=bundled, offline=offline)
        if refused:
            return Result(False, refused, kind=Kind.UNVERIFIED)

        if before_place is not None:
            cleared = before_place()
            if not cleared.ok:
                return cleared

        placed = place(asset, entry.executable, download, staging)
        if not placed.ok:
            return placed

    missing = companions(entry.name, tag, bundled, offline=offline)
    if missing:
        return Result(False, missing, kind=Kind.NOT_IN_BUNDLE if offline else Kind.DOWNLOAD_FAILED)

    if not shutil.which(entry.executable):
        return Result(False, f'{entry.executable} installed but is not on PATH — is {bin_dir()} in it?', kind=Kind.NOT_ON_PATH)

    supervised = supervise(entry, target)
    if not supervised.ok:
        return supervised
    return Result(True, f'{entry.name} {tag}', kind=Kind.APPLIED)


# ─────────────────────────────────────────────────────────────────────────────
# Which release
# ─────────────────────────────────────────────────────────────────────────────


def resolve_tag(entry: catalog.GithubRelease, *, offline: bool = False) -> str | None:
    """The tag to install, or None when it cannot be decided.

    Three sources, in the order that keeps each honest. Offline reads the bundle,
    because the network that makes a bundle necessary is the same one that blocks
    the release API — and because the asset filename is built from the version, so
    a version fetched live names a file the bundle does not contain the moment
    upstream ships. A pin is matched against published tags rather than spelled as
    one, since the same release is `v0.56.0` for lazygit and `cli/v0.9.0` for the
    personal CLIs. Latest is the default, and a `max_version` caps it at the
    newest release at or below the ceiling.

    A declared pin that matches no release answers None rather than falling
    through to latest. Falling through is exactly what a pin exists to prevent,
    and a ceiling with no release under it answers None for the same reason.

    `min_version` is not read here. A floor is measured against what resolves,
    which is `packages.currency_of`'s question, and refusing the install would
    leave a machine with no copy of the tool rather than an old one.

    **Raises `github_release.Unreadable`, which the annotation cannot say.** Both
    online branches do — `tag_for_version` and `latest_version` alike — so None
    means the API answered and named nothing, and a caller treating None as the
    only failure gets a traceback out of an `apply` the first time GitHub is
    unreachable. `install` below and `create_bundle.add_github_releases` each
    catch it and turn it into their own refusal;
    `test_resolve_tag_lets_an_unreadable_api_reach_the_caller_that_refuses_on_it`
    is what keeps a third caller from being written without one.
    """
    if offline:
        version = bundle_version(entry.name, bundle.categories_of(entry))
        return f'{entry.release_tag_prefix}{version}' if version else None
    if entry.version:
        return github_release.tag_for_version(entry.repo, entry.version, entry.release_tag_prefix)
    return github_release.latest_version(entry.repo, entry.release_tag_prefix, entry.max_version)


def bundle_version(name: str, categories: tuple[str, ...]) -> str | None:
    """What version of a tool an offline bundle staged under its own category, from its manifest."""
    row = bundle.staged(name, *categories)
    return row.version if row and row.version else None


def published_version(name: str, categories: tuple[str, ...]) -> str | None:
    """What the staged stack says upstream published, newest bundle answering first.

    Both halves of one bundle before either half of the next, which is what keeps
    the answer ordered by bundle age rather than by which shape it arrived in.
    Separate from `bundle_version` because that one must name a tag whose asset is
    on disk — `resolve_tag` builds an asset name out of it — and a version a sparse
    bundle only measured has no file by definition.
    """
    return bundle.published(name, *categories)


def unresolved(entry: catalog.GithubRelease, *, offline: bool) -> str:
    """Why no tag could be decided, in the caller's words rather than a bare None.

    Public because `create_bundle` resolves a tag itself — to decide what to
    stage for an offline machine — and must report the same reason this would.

    Every branch here is a `None`, which means the API answered and named
    nothing. An API that could not be read raises `github_release.Unreadable`
    and never arrives here, so no sentence below may describe one — "did not
    answer" reads as exactly that and is the wording `custom.py` retired.
    """
    if offline:
        return f'no bundle staged at {paths.staging_dir()} carries a version of {entry.name}'
    if entry.version:
        return f'pinned to {entry.version}, which {entry.repo} publishes no release for'
    if entry.max_version:
        return f'{entry.repo} lists no release at or below max_version {entry.max_version} among its newest hundred'
    return f'{entry.repo} publishes no release'


# ─────────────────────────────────────────────────────────────────────────────
# Fetch and verify
# ─────────────────────────────────────────────────────────────────────────────


def staged_release(entry: catalog.GithubRelease, tag: str, asset_name: str) -> Located | None:
    """The newest staged copy of this release's asset, where its own bundle recorded it at `tag`.

    Many asset names carry no version, `nvim-linux-x86_64.tar.gz` among them, so
    the file alone cannot say which release it is. The bundle's manifest row can,
    because `create_bundle` records the tag without its prefix beside the file name.
    A copy from any other release is passed over, and an online install downloads.
    """
    version = tag.removeprefix(entry.release_tag_prefix)
    for root in staged_bundles():
        found = root / BUNDLE_BINARIES / asset_name
        row = bundle.row_in(root, entry.name, *bundle.categories_of(entry))
        if found.is_file() and row is not None and row.version == version and row.filename == asset_name:
            return Located(found, root)
    return None


def stage(download: Path, url: str, repo: str, tag: str, asset_name: str, bundled: Located | None, *, offline: bool) -> bool:
    """Get the asset onto disk, and say whether it arrived.

    The bundle is preferred over the network whenever it holds this release's
    asset, not only when offline: a staged file was verified against its release
    when the bundle was built, and re-downloading it would spend a request to
    arrive at the same bytes.
    """
    if bundled is not None:
        shutil.copy2(bundled.path, download)
        return True

    if offline:
        return False
    return bool(downloads.fetch(url, download, repo=repo, tag=tag, asset_name=asset_name))


def verify(download: Path, asset_name: str, entry: catalog.GithubRelease, tag: str, *, bundled: Located | None, offline: bool) -> str:
    """'' when the asset may be installed, else why it may not.

    `required` is the default and the only state that installs on proof. The two
    exceptions are declared per entry in `packages.yml` and measured against live
    releases by `tests/install/test_release_urls.py`, so an entry claiming one it
    no longer needs fails there rather than quietly skipping verification here.

    **The checksums come from the bundle that staged the asset, not the newest one
    holding a `checksums.txt`.** Several bundles can be staged at once, and a
    digest is published for one build of one release — pairing a newer bundle's
    file with an older bundle's binary fails verification on a machine where
    nothing is wrong.
    """
    checksums = bundled.beside(BUNDLE_CHECKSUMS) if bundled else None
    if checksums is not None and not checksums.is_file():
        checksums = None
    if offline:
        # No fallthrough to the network: it is unreachable by definition, and
        # `verify_release_checksum` would spend its timeout arriving at
        # UNPUBLISHED, which reads as "upstream publishes nothing" and is a lie
        # about why nothing could be checked.
        outcome = github_release.verify_from_bundle(download, asset_name, checksums) if checksums else None
        if outcome is None:
            # Either exception excuses this, and the bundle cannot say which:
            # `create_bundle` records only digests it verified upstream, so an
            # entry whose release publishes none is simply absent from that file
            # — indistinguishable from one whose file does not name it. What is
            # *not* excused is `required`, where a missing digest means the
            # bundle failed at the one job it exists for.
            because = f'the offline bundle records no digest for {asset_name}'
            return permitted(entry, because, catalog.CHECKSUM_UNPUBLISHED, catalog.CHECKSUM_UNLISTED)
        return '' if outcome is github_release.Verification.VERIFIED else f'checksum mismatch against the offline bundle for {asset_name}'

    outcome = github_release.verify_release_checksum(
        download,
        asset_name,
        entry.repo,
        tag,
        bundle_checksums=checksums,
    )

    if outcome is github_release.Verification.VERIFIED:
        return ''
    if outcome is github_release.Verification.FAILED:
        return f'checksum mismatch for {asset_name}'
    if outcome is github_release.Verification.UNREADABLE:
        # No `excused_by`, so no declaration reaches it. `unpublished` is the
        # author saying upstream publishes nothing, which is a claim about the
        # release; this is not knowing what the release holds, and the bytes are
        # unverified either way.
        return permitted(entry, f'the release {tag} of {entry.repo} could not be read, so its checksums are unknown')
    if outcome is github_release.Verification.UNPUBLISHED:
        return permitted(entry, f'{entry.repo} publishes no checksum file for {tag}', catalog.CHECKSUM_UNPUBLISHED)
    return permitted(entry, f"{entry.repo}'s checksums file for {tag} does not name {asset_name}", catalog.CHECKSUM_UNLISTED)


def permitted(entry: catalog.GithubRelease, because: str, *excused_by: str) -> str:
    """Whether the entry's declaration excuses an unverified install of it.

    Anything the declaration does not name is refused, and `required` is never in
    `excused_by`. That is the whole value of defaulting to it: an install that
    cannot be verified stops, and making it proceed means writing down which
    reason applies, where a test can check the claim against what upstream
    actually publishes.
    """
    if entry.checksum in excused_by:
        warn(f'{because} (declared {entry.checksum}), so {entry.name} installs unverified')
        return ''
    return f'{because}, and {entry.name} does not declare that'


# ─────────────────────────────────────────────────────────────────────────────
# Placement
# ─────────────────────────────────────────────────────────────────────────────


def installed_at(executable: str) -> Path:
    """Where this provider puts a release binary, whatever shape its asset is.

    `evidence.by_release` reads this path to tell whether this provider installed it.
    """
    return bin_dir() / executable


def place(asset: ReleaseArtifact, executable: str, download: Path, staging: Path) -> Result:
    """Get binaries out of what was downloaded and into `~/.local/bin`."""
    target = installed_at(executable)
    target.parent.mkdir(parents=True, exist_ok=True)

    if asset.archive is Archive.RAW:
        if not file_placement.install(download, target):
            return Result(False, unplaceable(executable, target), kind=Kind.WRITE_FAILED)
        return Result(True, str(target), kind=Kind.APPLIED)

    if asset.archive is Archive.GZIP:
        # Decompressed beside the download rather than onto `target`, because
        # opening the destination for writing is the thing that fails when the
        # destination is running. `install` is what lands it.
        plain = staging / executable
        if not archives.gunzip(download, plain):
            return Result(False, f'{asset.name} did not decompress', kind=Kind.ARCHIVE_UNREADABLE)
        if not file_placement.install(plain, target):
            return Result(False, unplaceable(executable, target), kind=Kind.WRITE_FAILED)
        return Result(True, str(target), kind=Kind.APPLIED)

    if asset.tree:
        return place_tree(asset, download, target)

    unpacked = staging / 'unpacked'
    if not archives.unpack(download, unpacked):
        return Result(False, f'{asset.name} is neither a tar nor a zip this could open', kind=Kind.ARCHIVE_UNREADABLE)

    source = unpacked / asset.path
    if not source.is_file():
        return Result(False, f'{asset.name} contains no {asset.path}', kind=Kind.ARCHIVE_INCOMPLETE)
    if not file_placement.install(source, target):
        return Result(False, unplaceable(executable, target), kind=Kind.WRITE_FAILED)

    for extra in asset.extras:
        beside = unpacked / extra
        if not beside.is_file():
            continue
        placed = bin_dir() / Path(extra).name
        if not file_placement.install(beside, placed):
            return Result(False, unplaceable(Path(extra).name, placed), kind=Kind.WRITE_FAILED)

    if asset.unit:
        source = unpacked / asset.unit
        if not source.is_file():
            return Result(False, f'{asset.name} contains no {asset.unit}', kind=Kind.ARCHIVE_INCOMPLETE)
        source.write_text(exec_at(source.read_text(), target))
        placed = unit_dir() / Path(asset.unit).name
        if not file_placement.install(source, placed, executable=False):
            return Result(False, unplaceable(Path(asset.unit).name, placed), kind=Kind.WRITE_FAILED)

    return Result(True, str(target), kind=Kind.APPLIED)


def exec_at(unit: str, binary: Path) -> str:
    """Upstream's unit, pointed at where this actually installed the binary.

    A published unit names the path its distro package uses — syncthing ships
    `ExecStart=/usr/bin/syncthing` — and a release install puts the binary under
    ~/.local/bin, so the unit as written fails with 203, exec-not-found. Measured
    on a Debian server 2026-08-16.

    Only the path moves. The arguments stay upstream's, so a release that changes
    them is followed rather than overridden, and an Exec line calling some other
    binary is left alone because that call is upstream saying what it needs.
    """
    lines = []
    for line in unit.splitlines(keepends=True):
        key, sep, rest = line.partition('=')
        first, space, arguments = rest.strip().partition(' ')
        if sep and key.strip().startswith('Exec') and Path(first).name == binary.name:
            lines.append(f'{key}={binary}{space}{arguments}\n')
            continue
        lines.append(line)
    return ''.join(lines)


def unit_dir() -> Path:
    """Where systemd reads a user unit, which is not where binaries go."""
    return paths.xdg_home('XDG_CONFIG_HOME', '.config') / 'systemd' / 'user'


def unit_text(unit: UserUnit, binary: Path) -> str:
    """The unit this repo authors, starting the binary this install placed.

    `Restart=on-failure` is `KeepAlive`'s half on this platform, and the ten-second
    wait keeps a daemon whose config has not arrived yet under systemd's start limit.
    """
    command = ' '.join([str(binary), *(argument.replace(HOME, '%h') for argument in unit.arguments)])
    return (
        f'[Unit]\nDescription={unit.description}\n\n'
        f'[Service]\nExecStart={command}\nRestart=on-failure\nRestartSec=10\n\n'
        '[Install]\nWantedBy=default.target\n'
    )


def agent_plist(agent: LaunchAgent, binary: Path) -> bytes:
    """The job this repo declares for a release's daemon.

    The two log paths are not optional. launchd sends a job's output nowhere by
    default, so a daemon that will not start would leave no evidence.
    """
    logs = Path.home() / 'Library' / 'Logs'
    return launchd.serialize(
        {
            'Label': agent.label,
            'ProgramArguments': [str(binary), *(argument.replace(HOME, str(Path.home())) for argument in agent.arguments)],
            'KeepAlive': True,
            'RunAtLoad': True,
            'ProcessType': 'Background',
            'LowPriorityIO': True,
            'StandardOutPath': str(logs / f'{binary.name}.log'),
            'StandardErrorPath': str(logs / f'{binary.name}-errors.log'),
        }
    )


def supervise(entry: catalog.GithubRelease, target: Target) -> Result:
    """Hand a declared daemon to whichever supervisor this machine has.

    Public because a machine whose binary is current and whose supervisor is not
    owes only this — `registry.ReleaseProvider` calls it directly rather than
    spending a download on a state no download changes.

    **The two platforms differ in what placing the file buys, and that difference is
    the init systems' rather than this design's.** A plist under
    `~/Library/LaunchAgents` is loaded at the next login whether or not anything
    asked, so the file *is* the declaration and bootstrapping it only saves the
    wait — which is why a `launchctl` that will not answer warns instead of failing.
    A systemd user unit is inert until something enables it, so writing one and
    stopping is a daemon that never runs, and the enable is part of the install.
    """
    if target.is_darwin:
        return supervise_launchd(entry) if entry.name in AGENTS else Result(True, '', kind=Kind.UNCHANGED)
    if systemd.available() and declared_unit(entry.name):
        return supervise_systemd(entry)
    return Result(True, '', kind=Kind.UNCHANGED)


def unsupervised(name: str, executable: str) -> str:
    """Why a declared daemon is not supervised on this machine, or '' where it is.

    The observation half of `supervise`, and answered without resolving a release
    for `missing_companions`' reason: a checker offline, or one that has spent its
    API budget, still gets an answer.

    Three states rather than two on each platform, because a *stale* supervision
    file is the one nobody can see. launchd goes on running the definition it
    loaded and systemd the unit it read at boot, so a daemon whose arguments moved
    in this repo is running the old ones with nothing on the machine saying so.

    Which supervisor is asked is decided by whether it is on the machine, where
    `supervise` above is handed the declared target. This is the right test for a
    reading and the wrong one for a write: the question here is whether launchd or
    systemd can be *asked*, and a machine where neither can be owes no supervision
    — while an install already knows what kind of machine it is installing for.
    `sysconfig.observe_unit` opens with the same guard for the same reason.
    """
    if launchd.available() and name in AGENTS:
        return unsupervised_launchd(name, executable)
    if systemd.available() and declared_unit(name):
        return unsupervised_systemd(name, executable)
    return ''


def declared_unit(name: str) -> str:
    """The unit filename a declared release publishes, or '' where it declares none.

    Read off `ASSETS` without resolving a release, which is why the tag and the
    target are placeholders: `ReleaseArtifact.unit` is a constant of the builder
    rather than a fact about a particular release, and asking upstream for one
    would cost `check` an API call per entry.
    """
    if name in UNITS:
        return UNITS[name].name
    build = ASSETS.get(name)
    if build is None:
        return ''
    asset = build('0', Target(OSFamily.LINUX, Arch.X86_64))
    return Path(asset.unit).name if asset.unit else ''


def supervise_launchd(entry: catalog.GithubRelease) -> Result:
    """Write the plist and load it, failing only on the write.

    The agent is on disk and the next login loads it, so failing on a refused
    `launchctl` would report a machine broken over the step whose whole value is
    not having to log out — and would leave the binary installed and the run
    non-zero. A plist that cannot be *written* is a failure, for the reason a
    declared unit the archive lacks is one: silently skipping it installs a daemon
    that never runs.
    """
    agent = AGENTS[entry.name]
    plist = launchd.agent_path(agent.label)
    try:
        plist.parent.mkdir(parents=True, exist_ok=True)
        plist.write_bytes(agent_plist(agent, installed_at(entry.executable)))
    except OSError as unwritable:
        return Result(False, f'could not write {plist}: {unwritable.strerror}', kind=Kind.WRITE_FAILED)

    if not (launchd.available() and launchd.reload(agent.label).ok):
        warn(f'{plist} is written and launchctl would not load {agent.label}, so {entry.executable} starts at the next login')
    return Result(True, str(plist), kind=Kind.APPLIED)


def supervise_systemd(entry: catalog.GithubRelease) -> Result:
    """Write an authored unit, then reload the manager, enable the unit and restart it.

    A failure here fails the install, which is the opposite call to launchd's above
    and is decided by the same question: what does the file buy on its own. Nothing,
    here — an unenabled user unit is a daemon that does not start at the next login
    or any login after it.

    Both callers reach this only after something changed: a binary replaced, or a
    unit `unsupervised` reported. `enable --now` leaves a running daemon alone, so
    the restart is what makes the change run before the next login.
    """
    unit = declared_unit(entry.name)
    placed = unit_dir() / unit
    if entry.name in UNITS:
        try:
            placed.parent.mkdir(parents=True, exist_ok=True)
            placed.write_text(unit_text(UNITS[entry.name], installed_at(entry.executable)))
        except OSError as unwritable:
            return Result(False, f'could not write {placed}: {unwritable.strerror}', kind=Kind.WRITE_FAILED)
    if not placed.is_file():
        return Result(False, f'{placed} was not placed, so nothing keeps {entry.executable} running', kind=Kind.ARCHIVE_INCOMPLETE)
    enabled = systemd.enable(unit)
    if not enabled.ok:
        return Result(False, f'could not enable {unit}: {enabled.transcript.strip()}', kind=Kind.COMMAND_FAILED)
    restarted = systemd.restart(unit)
    if not restarted.ok:
        return Result(False, f'could not restart {unit}: {restarted.transcript.strip()}', kind=Kind.COMMAND_FAILED)
    return Result(True, str(placed), kind=Kind.APPLIED)


def unsupervised_launchd(name: str, executable: str) -> str:
    agent = AGENTS[name]
    plist = launchd.agent_path(agent.label)
    if not plist.is_file():
        return f'{plist} does not exist, so nothing keeps {executable} running'
    if plist.read_bytes() != agent_plist(agent, installed_at(executable)):
        return f'{plist} differs from what this repo declares'
    if not launchd.loaded(agent.label):
        return f'{agent.label} is installed and launchd has not loaded it'
    return ''


def unsupervised_systemd(name: str, executable: str) -> str:
    """The three states, with the middle one narrowed to what is knowable offline.

    An authored unit is compared whole. An archive's unit comes out of the release
    rather than from this repo, so there is nothing here to compare it against
    without a download. What `place` *does* author is the `ExecStart` path, and that
    is the half that goes wrong — a unit still naming `/usr/bin` after the package it
    came from was removed is exec-not-found on every start.
    """
    placed = unit_dir() / declared_unit(name)
    if not placed.is_file():
        return f'{placed} does not exist, so nothing keeps {executable} running'
    if name in UNITS:
        if placed.read_text() != unit_text(UNITS[name], installed_at(executable)):
            return f'{placed} differs from what this repo declares'
    elif exec_at(placed.read_text(), installed_at(executable)) != placed.read_text():
        return f'{placed} does not start {installed_at(executable)}'
    if not systemd.enabled(placed.name):
        return f'{placed.name} is installed and systemd has not enabled it'
    return ''


def unplaceable(executable: str, target: Path) -> str:
    """Why a replace failed, naming the directory it failed in.

    `install` replaces rather than writes through, so a running target is never the
    cause. What is left is a filesystem the user cannot write to, or one with no room.
    """
    return f'{executable} downloaded but could not be placed in {target.parent}'


def place_tree(asset: ReleaseArtifact, download: Path, target: Path) -> Result:
    """Unpack under `~/.local` and link the binary out of the tree.

    The release is unpacked into a scratch directory beside the installed tree,
    and replaces that tree whole only once it holds its binary. Never unpacked
    over the old one, because an upgrade that merges two releases leaves the
    runtime files of both, and neovim's runtime is version-locked to its binary.
    Never removed before the unpack, because an archive that will not unpack, or
    one without its binary, would then leave no install at all.
    """
    tree = Path(asset.path).parts[0]
    root = local_dir() / tree
    root.parent.mkdir(parents=True, exist_ok=True)
    # Beside the root rather than under /tmp, so the swap is a rename on one filesystem.
    with tempfile.TemporaryDirectory(prefix=f'.{tree}.', dir=root.parent) as scratch:
        unpacked = Path(scratch)
        if not archives.unpack(download, unpacked):
            return Result(False, f'{asset.name} did not unpack into {unpacked}', kind=Kind.ARCHIVE_UNREADABLE)
        if not (unpacked / asset.path).is_file():
            return Result(False, f'{asset.name} unpacked without a {asset.path}', kind=Kind.ARCHIVE_INCOMPLETE)
        try:
            file_placement.replace_tree(unpacked / tree, root)
        except OSError as refused:
            return Result(False, f'could not place {asset.name} at {root}: {refused}', kind=Kind.WRITE_FAILED)

    binary = local_dir() / asset.path
    file_placement.make_executable(binary)
    target.unlink(missing_ok=True)
    target.symlink_to(binary)

    for shared in asset.share_links:
        link = local_dir() / 'share' / Path(shared).name
        if link.exists() and not link.is_symlink():
            return Result(False, f'{link} is a directory this did not link, so it was left alone', kind=Kind.WRITE_FAILED)
        link.parent.mkdir(parents=True, exist_ok=True)
        link.unlink(missing_ok=True)
        link.symlink_to(local_dir() / shared)
    return Result(True, f'{target} -> {binary}', kind=Kind.APPLIED)


def missing_companions(name: str) -> tuple[str, ...]:
    """Which of an entry's companion files are not on disk. A read, and a cheap one.

    `fzf-tmux` is a separate file under `~/.local/bin`. fzf runs without it, and then
    the tmux popup binding does nothing.

    Asks `COMPANIONS` rather than an asset function, so a checker running offline
    still answers.
    """
    return tuple(companion.name for companion in COMPANIONS.get(name, ()) if not (bin_dir() / companion.name).exists())


def companions(name: str, tag: str, staged_asset: Located | None, *, offline: bool) -> str:
    """Fetch the files that ship with a tool without being in its release.

    '' when there is nothing to do or it was done. A companion is not optional,
    which is why a failure here fails the install rather than warning.

    Every companion, never only the absent ones: the caller is placing the binary,
    and a companion is fetched at that binary's tag so the two are a matched pair.
    Whether one is *missing* is `missing_companions`, and it belongs to the
    observation rather than to this.

    `staged_asset` is the bundle the binary came out of, and the companion is
    taken from beside it — the same pinning `verify` does for a checksum, for the
    same reason. A companion filename carries no version, so an unpinned lookup
    returns whichever staged bundle is newest: a binary from an older full bundle
    would take `fzf-tmux` from a newer sparse one, which is the mismatched pair
    the paragraph above says must not happen. None where the binary came off the
    network, and the companion follows it there.
    """
    for companion in COMPANIONS.get(name, ()):
        destination = bin_dir() / companion.name
        destination.parent.mkdir(parents=True, exist_ok=True)

        url = companion.url(tag)
        cached = staged_asset.beside(f'{BUNDLE_BINARIES}/{companion.name}') if staged_asset else None
        if cached is not None and cached.is_file():
            shutil.copy2(cached, destination)
        elif offline:
            return f'{companion.name} is not in the offline bundle and cannot be downloaded'
        else:
            arrived = downloads.fetch(url, destination)
            if not arrived:
                return f'could not download {companion.name} from {url}: {arrived.reason}'

        file_placement.make_executable(destination)
    return ''
