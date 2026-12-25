"""The tools that ship themselves, one function each.

`github_releases` is many spellings of one sequence, which is why
`providers/ghrelease.py` is an engine with the variation pushed into a data
class. These are the opposite, and that is what `custom_installers` means:
a vendor install script, an S3 bucket with a GPG trust root, a HashiCorp mirror
carrying its own checksums file, git repos with a build, and a component that
rustup adds. No engine fits them, so this is a function each and a dispatch
table, and the only shared machinery is the part that genuinely is shared —
staging a vendor script from the offline bundle or the network, and running it.

The install/update split goes the way it went for releases. Each script had two
modes, and which one ran decided whether a tool already present was upgraded;
`apply` means "make this machine match what it declares", so every function here
converges.

**Whether a tool is behind is not asked here.** `resources/packages.CURRENCY`
measures it, off the `repo:` each entry declares or the vendor file
`version_file` names, so an installer that is called is one the machine needs
and every function below can simply converge. What differs between them is only
what converging means:

    theme, font, zmk         the tool has its own `update`, so delegate to it
    bashselfupdate           the install script is the update, so always run it
    claude-code              the install script is the update, so run it
    bats, terraform-ls       clone or download at the tag upstream reports
    telegraf                 download the signed tarball at the tag upstream reports
    rust-analyzer            rustup adds it to the stable toolchain, whose release it shares
    mount-s3                 the bucket serves `latest/`, so just fetch it
    awscli                   AWS's installer takes `--update`, so run it

Every failure is returned, never raised: one broken vendor must not stop the
ones after it, and the stage reports all of them together.
"""

from __future__ import annotations

import dataclasses as dc
import enum
import hashlib
import itertools
import os
import re
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path

from dotfiles import archives
from dotfiles import catalog
from dotfiles import downloads
from dotfiles import evidence
from dotfiles import file_placement
from dotfiles import github_release
from dotfiles import paths
from dotfiles import processes
from dotfiles import routing
from dotfiles import tool_homes
from dotfiles import versions
from dotfiles.coordinates import Target
from dotfiles.output import err_console
from dotfiles.output import warn
from dotfiles.privilege import Escalates
from dotfiles.privilege import PrivilegeUnavailable
from dotfiles.privilege import refusal
from dotfiles.processes import Output
from dotfiles.providers import Kind
from dotfiles.providers import Result
from dotfiles.providers import bin_dir
from dotfiles.providers import cargo
from dotfiles.providers import local_dir
from dotfiles.providers import script
from dotfiles.providers import toolchain
from dotfiles.providers import unreadable_kind


@dc.dataclass(frozen=True, slots=True)
class Request:
    """One tool to converge, and which hosts this run may reach for it.

    There is no force flag and nowhere for one to attach: currency is measured
    before an installer is called, so reaching a function below means the machine
    needs it. A flag overriding that could only mean "write despite the
    measurement", which turns converging into a different verb, and a flag never
    turns one verb into another.

    The routes rather than one offline flag, because one installer reaches several
    hosts. `theme` takes its script from a host the work network blocks and clones
    from one it allows, so each URL is asked about separately.
    """

    entry: catalog.CustomInstaller
    target: Target
    routes: routing.Routes = dc.field(default_factory=routing.Routes)
    privilege: Escalates | None = None
    """The run's door to root, for an installer that writes outside the home. `ESCALATES` names each."""

    def blocked(self, url: str) -> str:
        """'' where this run reaches the URL's host, else the clause saying why not."""
        route = self.routes.route(routing.ItemHosts(download=routing.hosts_of([url])))
        return route.because if route.bundled else ''


Installer = Callable[[Request], Result]


def install(
    entry: catalog.CustomInstaller, target: Target, *, routes: routing.Routes | None = None, privilege: Escalates | None = None
) -> Result:
    """Converge one custom installer, whatever converging means for it."""
    installer = INSTALLERS.get(entry.name)
    if installer is None:
        return Result(False, f'nothing in providers.custom installs {entry.name}', kind=Kind.DECLARATION_INVALID)
    return installer(Request(entry, target, routes or routing.Routes(), privilege))


def hosts(entry: catalog.CustomInstaller, target: Target) -> routing.ItemHosts:
    """The hosts this tool's version check asks, and the hosts its install reaches.

    The download half is `sources`, the same list `dotfiles network check` probes.
    A checkout tool's update is its own `update` over git, so its update half is
    the clone alone.
    """
    version = {routing.GITHUB_API} if entry.repo else set()
    return routing.ItemHosts(
        version=frozenset(version) | routing.hosts_of(filter(None, [version_file(entry)])),
        download=routing.hosts_of(source.url for source in sources(entry, target)),
        update=routing.hosts_of([git_repo(entry)]) if INSTALLERS.get(entry.name) is checkout_tool else None,
    )


def installed_path(declared: str, target: Target) -> str:
    """A declared `installed_path` as it reads on `target`, with `{target}` filled by its Rust
    triple and each tool home's variable, such as `{RUSTUP_HOME}`, by its place.

    rustup names a toolchain's directory after the triple, so one spelling cannot
    serve a Mac and a Linux desk. `tool_homes` owns where each home is, so the row
    names the variable rather than the place.
    """
    filled = declared.replace('{target}', cargo.triple(target))
    for variable, place in tool_homes.environment().items():
        filled = filled.replace(f'{{{variable}}}', place)
    return filled


def missing_parts(entry: catalog.CustomInstaller) -> tuple[str, ...]:
    """What this tool installs besides its own binary, and is not there. A read.

    `bats` can be on PATH and current while `~/.local/lib/bats-assert` is gone, which
    otherwise surfaces as a failing `load` line in a suite. Every other tool here
    installs its binary alone, or a tree that its own build lays out.
    """
    if entry.name != 'bats':
        return ()
    return tuple(f'bats-{helper}' for helper in BATS_HELPERS if not (local_dir() / 'lib' / f'bats-{helper}').is_dir())


CLAUDE_CODE_CHANNEL = 'latest'
"""The channel file Claude Code's install script reads, under the entry's `url`.

The script downloads the release this file names and runs its `claude install`
with no target. That installs the channel Claude's own settings choose, which
defaults to this one. A machine whose settings choose `stable` installs an older
release than this file names, so it reads behind after every apply.
"""


def version_file(entry: catalog.CustomInstaller) -> str:
    """Where a vendor publishes its newest version itself, or ''.

    The custom-installer twin of an entry's `repo:`, and code for the reason
    asset naming is: the host is declared, and which file on it names the
    version is the vendor's layout. Empty for every entry but claude-code, which
    leaves the rest measured against their `repo` or not at all.
    """
    if entry.name != 'claude-code' or not entry.url:
        return ''
    return f'{entry.url}/{CLAUDE_CODE_CHANNEL}'


# ─────────────────────────────────────────────────────────────────────────────
# What each one reaches for
# ─────────────────────────────────────────────────────────────────────────────


class Reach(enum.StrEnum):
    """How a source is contacted, which decides how a probe tests it."""

    DOWNLOAD = 'download'
    CLONE = 'clone'


@dc.dataclass(frozen=True, slots=True)
class Source:
    """One host this installer has to reach before it can do anything."""

    url: str
    reach: Reach = Reach.DOWNLOAD


def sources(entry: catalog.CustomInstaller, target: Target) -> tuple[Source, ...]:
    """Every URL installing this tool depends on, for a connectivity probe.

    One tool can need several. `theme` also fetches its install script from
    `raw.githubusercontent.com`, and `awscli` names a different zip per architecture.

    Empty when this platform installs the tool from somewhere else or not at all,
    because a probe there would report a block that does not exist.
    """
    return SOURCES.get(entry.name, no_sources)(entry, target)


def no_sources(entry: catalog.CustomInstaller, target: Target) -> tuple[Source, ...]:
    return ()


def script_and_clone(entry: catalog.CustomInstaller, target: Target) -> tuple[Source, ...]:
    """A vendor script that clones the repo it came from — both hosts matter."""
    return (Source(entry.install_url), Source(f'https://github.com/{entry.repo}.git', Reach.CLONE))


def claude_code_sources(entry: catalog.CustomInstaller, target: Target) -> tuple[Source, ...]:
    """The script, and the channel file on the host the script downloads the release from."""
    return (Source(entry.install_url), Source(version_file(entry))) if entry.url else (Source(entry.install_url),)


def bats_sources(entry: catalog.CustomInstaller, target: Target) -> tuple[Source, ...]:
    return tuple(Source(url, Reach.CLONE) for url in bats_repos(entry))


def awscli_sources(entry: catalog.CustomInstaller, target: Target) -> tuple[Source, ...]:
    url = awscli_zip(entry, target)
    return (Source(url),) if url else ()


def mount_s3_sources(entry: catalog.CustomInstaller, target: Target) -> tuple[Source, ...]:
    tarball = mount_s3_tarball(entry, target)
    # The tarball, never the bucket root: listing it 403s, so probing the root
    # reports a block that is really S3 refusing to enumerate.
    return (Source(tarball), Source(f'{entry.url}/public_keys/KEYS')) if tarball else ()


def terraform_ls_sources(entry: catalog.CustomInstaller, target: Target) -> tuple[Source, ...]:
    # The project directory, because the file name carries a version that is not
    # known until the release API answers — which the probe must not depend on.
    return (Source(f'{HASHICORP}/{entry.name}/'),)


def telegraf_sources(entry: catalog.CustomInstaller, target: Target) -> tuple[Source, ...]:
    # The product's directory answers, where `url` and each unversioned path
    # under it answer 404. The install also fetches the key file from its own host.
    return (Source(f'{entry.url.rsplit("/", 1)[0]}/'), Source(TELEGRAF_KEY_URL))


RUST_STABLE_CHANNEL = f'https://{routing.RUST_DIST}/dist/channel-rust-stable.toml.sha256'
"""The digest beside the stable channel's manifest, on the host rustup downloads every component from."""


def rust_analyzer_sources(entry: catalog.CustomInstaller, target: Target) -> tuple[Source, ...]:
    return (Source(RUST_STABLE_CHANNEL),)


def git_from_source_sources(entry: catalog.CustomInstaller, target: Target) -> tuple[Source, ...]:
    return (Source(git_tarball(entry)),)


def tagged_clone_sources(entry: catalog.CustomInstaller, target: Target) -> tuple[Source, ...]:
    return (Source(git_repo(entry), Reach.CLONE),)


SOURCES: dict[str, Callable[[catalog.CustomInstaller, Target], tuple[Source, ...]]] = {
    'theme': script_and_clone,
    'font': script_and_clone,
    'zmk': script_and_clone,
    'bashselfupdate': script_and_clone,
    'claude-code': claude_code_sources,
    'bats': bats_sources,
    'awscli': awscli_sources,
    'mount-s3': mount_s3_sources,
    'terraform-ls': terraform_ls_sources,
    'telegraf': telegraf_sources,
    'rust-analyzer': rust_analyzer_sources,
    'git-from-source': git_from_source_sources,
    'borders': tagged_clone_sources,
    'mas': tagged_clone_sources,
    'media-control': tagged_clone_sources,
}


# ─────────────────────────────────────────────────────────────────────────────
# Running a vendor's own install script
# ─────────────────────────────────────────────────────────────────────────────


def staged_script(request: Request, url: str, into: Path) -> script.Script:
    return script.staged(request.entry.name, url, into, offline=bool(request.blocked(url)))


def run_vendor_script(request: Request, url: str) -> Result:
    """Fetch and run one vendor install script, from the bundle where its host is blocked.

    Shared with the language runtimes, which converge the same way: `providers/
    script.py` holds it, and an empty detail on success is its rule as much as
    `delegate_update`'s below.
    """
    why = request.blocked(url)
    return script.run(request.entry.name, url, offline=bool(why), because=why)


def unstaged(request: Request, url: str, reason: str = '') -> str:
    if why := request.blocked(url):
        return f'{request.entry.name} installs from {url}; {why}, and no bundle staged at {paths.staging_dir()} carries its script'
    return script.unstaged(request.entry.name, url, offline=False, reason=reason)


def left_alone(request: Request, installed: bool, *urls: str) -> Result | None:
    """A working tool whose update reaches a blocked host is left as it is, not failed.

    Failing the stage would report a machine as broken for being exactly what its
    network allows. The row names the host, so the reason is on the screen.
    """
    why = next((reason for url in urls if (reason := request.blocked(url))), '')
    if installed and why:
        return Result(True, f'{request.entry.name} is installed and not updated: {why}', kind=Kind.UNCHANGED)
    return None


def cannot_reach(request: Request, what: str, *urls: str) -> Result | None:
    """A refusal where installing this tool reaches a blocked host and no bundle carries it."""
    blocked = next(((url, reason) for url in urls if (reason := request.blocked(url))), None)
    if blocked is None:
        return None
    url, why = blocked
    return Result(False, f'{what} installs from {url}; {why}, and no bundle stages it', kind=Kind.NOT_IN_BUNDLE, refused=True)


# ─────────────────────────────────────────────────────────────────────────────
# The personal CLIs: cloned by a vendor script, updated by themselves
# ─────────────────────────────────────────────────────────────────────────────


def checkout_tool(request: Request) -> Result:
    """theme, font and zmk: install once, then delegate to the tool.

    Each clones itself into `~/.local/share/<name>` and ships its own `update`,
    which knows how to fast-forward that checkout and rebuild whatever it
    generates. Re-running the install script over a live checkout would be a
    second, worse implementation of that.
    """
    name = request.entry.name
    checkout = local_dir() / 'share' / name
    installed = (checkout / '.git').is_dir()

    if kept := left_alone(request, installed, git_repo(request.entry)):
        return kept
    if installed:
        return delegate_update(name, checkout)
    return run_vendor_script(request, request.entry.install_url)


def delegate_update(name: str, checkout: Path) -> Result:
    if not shutil.which(name):
        return Result(False, f'{name} is checked out at {checkout} but is not on PATH — is {bin_dir()} in it?', kind=Kind.NOT_ON_PATH)
    completed = processes.run([name, 'update'])
    return Result(
        completed.ok,
        '' if completed.ok else f'{name} update exited {completed.returncode}',
        kind=Kind.APPLIED if completed.ok else Kind.COMMAND_FAILED,
    )


def bashselfupdate(request: Request) -> Result:
    """A sourced library, so there is no command to delegate to.

    Its install script *is* its update — it fetches and re-checks-out onto the
    newest tag whether or not the directory is already there — so there is
    deliberately no already-installed exit. The checkout is the only evidence it
    is installed, which is why the entry declares `installed_path`.
    """
    checkout = Path(request.entry.installed_path).expanduser()
    if kept := left_alone(request, checkout.exists(), git_repo(request.entry)):
        return kept
    return run_vendor_script(request, request.entry.install_url)


def claude_code(request: Request) -> Result:
    """Anthropic's install script, which is the upgrade as well as the install.

    Claude Code updates itself in the background on a desk, and a machine that
    only ever runs `claude -p` falls behind. So presence is not currency, and
    reaching here means missing or behind. Both converge the same way.

    The script rather than `claude update`. Both end in the same install routine
    under the same lock, but `claude update` runs it from the installed binary,
    which is the stale one. The script downloads the release its channel file
    names and runs *that* binary's installer, and it is the path the offline
    bundle already stages.

    The lock is also taken by the background updater on an interactive machine.
    Losing it is reported as unchanged: the process holding it is installing, and
    the next run measures whether the release arrived.
    """
    installed = evidence.reported_version(request.entry.executable) is not None
    if kept := left_alone(request, installed, request.entry.url):
        return kept

    blocked = bool(request.blocked(request.entry.install_url))
    with tempfile.TemporaryDirectory(prefix='dotfiles-claude-code-') as scratch:
        # Named before it is reached, as `theme`, `font` and the runtimes do through
        # `script.run`. This installer stages by hand and printed nothing, so it was
        # the one vendor script whose URL never reached the screen — on a firewalled
        # machine that is the single most useful line, because the host is what a
        # person has to get unblocked.
        source = f'from the bundle, because {request.blocked(request.entry.install_url)}' if blocked else request.entry.install_url
        err_console.print(f'claude-code: {source}', soft_wrap=True)
        staged = staged_script(request, request.entry.install_url, Path(scratch))
        if not staged:
            # `refused` where the bundle simply does not carry it, matching every
            # other installer: a machine that cannot reach the script's host and was
            # never given it is doing what it was built to do, and reporting a
            # failure makes the whole stage non-zero for it.
            return Result(
                False,
                unstaged(request, request.entry.install_url, staged.reason),
                kind=Kind.NOT_IN_BUNDLE if blocked else Kind.DOWNLOAD_FAILED,
                refused=blocked,
            )
        completed = processes.run(['bash', str(staged.path)], output=Output.STREAM)

    if completed.ok:
        return Result(True, 'claude-code installed', kind=Kind.APPLIED)
    if BUSY_INSTALLING.search(completed.transcript):
        return Result(True, 'claude-code skipped: another process is currently installing it', kind=Kind.UNCHANGED)
    return Result(False, script.failure('claude-code', completed), kind=Kind.COMMAND_FAILED)


BUSY_INSTALLING = re.compile(r'another process is currently installing|claude.*running', re.IGNORECASE)


# ─────────────────────────────────────────────────────────────────────────────
# Vendors with their own distribution
# ─────────────────────────────────────────────────────────────────────────────

AWSCLI_ZIPS = {'x86_64': 'awscli-exe-linux-x86_64.zip', 'arm64': 'awscli-exe-linux-aarch64.zip'}

AWSCLI_KEYS = ('FB5DB77FD5C118B80511ADA8A6310ACC4672475C',)
"""The AWS CLI Team key that signs every awscli zip, as AWS's install guide prints it.

AWS serves the key from no URL, so `signing_keys/aws-cli-team.asc` is the guide's
block, copied. gpg still reports a good signature from it once it expires, and
exits 0, so the copy changes only when AWS signs with another key.
"""

AWSCLI_KEY_FILE = Path(__file__).with_name('signing_keys') / 'aws-cli-team.asc'


def awscli_zip(entry: catalog.CustomInstaller, target: Target) -> str:
    """'' on macOS, where awscli is a Homebrew package and this installs nothing."""
    if target.is_darwin:
        return ''
    return f'{entry.url}/{AWSCLI_ZIPS[target.arch]}'


def awscli(request: Request) -> Result:
    """AWS's own installer, which is idempotent and expensive — so it is measured first.

    `aws/install --update` converges by itself, so the ideal is to run it every
    time — and it is a 73MB download every time, which is why nothing runs it
    without a reason.

    `aws/aws-cli` publishes no GitHub *release* — `releases/latest` answers 404 —
    but it tags every build, and the entry declares
    `version_source: tags` so `has_currency` can compare against them. Reaching
    here therefore means the machine is missing it or behind, and the 73MB is
    being spent on a difference someone measured.

    The zip's detached `.sig` is checked against AWS's pinned key before
    `aws/install` runs, because that installer runs with this user's rights.

    macOS never reaches this at all: Homebrew has the formula, and the entry
    declares `excludes_os_family: darwin` so the item is not planned there. That
    was a branch here returning success without installing anything, which left
    a Mac with nothing wrong printing a line about awscli on every run.
    """
    url = awscli_zip(request.entry, request.target)
    if kept := left_alone(request, evidence.reported_version(request.entry.executable) is not None, url):
        return kept
    if stopped := cannot_reach(request, 'awscli', url):
        return stopped

    with tempfile.TemporaryDirectory(prefix='dotfiles-awscli-') as scratch:
        staging = Path(scratch)
        archive = staging / 'awscliv2.zip'
        err_console.print(f'awscli: {url}', soft_wrap=True)
        arrived = downloads.fetch(url, archive)
        if not arrived:
            return Result(False, f'could not download {url}: {arrived.reason}', kind=Kind.DOWNLOAD_FAILED)

        refused = verify_signature('awscli', archive, f'{url}.sig', AWSCLI_KEY_FILE, AWSCLI_KEYS, staging)
        if refused:
            return Result(False, refused, kind=Kind.UNVERIFIED)

        if not archives.unpack(archive, staging / 'unpacked'):
            return Result(False, 'the awscli zip did not unpack', kind=Kind.ARCHIVE_UNREADABLE)

        installer = staging / 'unpacked' / 'aws' / 'install'
        if not installer.is_file():
            return Result(False, 'the awscli zip contains no aws/install', kind=Kind.ARCHIVE_INCOMPLETE)
        file_placement.make_executable(installer)
        completed = processes.run([str(installer), '--install-dir', str(local_dir() / 'aws-cli'), '--bin-dir', str(bin_dir()), '--update'])

    if not completed.ok:
        return Result(False, f"aws's own installer exited {completed.returncode}", kind=Kind.COMMAND_FAILED)
    remove_superseded_awscli_versions(local_dir() / 'aws-cli' / 'v2')
    return confirm_on_path('awscli', request.entry.executable)


def remove_superseded_awscli_versions(versions: Path) -> None:
    """Delete each version beside the one `current` names, because `aws/install --update` keeps every old one.

    Each version is a whole bundled Python, about 270 MB, and the installer never removes one.
    """
    current = (versions / 'current').resolve()
    if not current.is_dir():
        return
    for version in versions.iterdir():
        if not version.is_symlink() and version.is_dir() and version.resolve() != current:
            shutil.rmtree(version, ignore_errors=True)


MOUNT_S3_ARCHES = {'x86_64': 'x86_64', 'arm64': 'arm64'}

MOUNT_S3_KEYS = (
    '8AEFE705EBE329C0948C75A66F1C3B3AEF4B030B',
    '673FE4061506BB469A0EF857BE397A52B086DA5A',
)
"""AWS's mountpoint-s3 signing keys, from their KEYS file and install docs.

Pinned because the key is served from the same bucket as the tarball it signs:
importing whatever KEYS holds and verifying against it proves only that the
bucket is self-consistent. The first is valid until 2029-03-18, the second
expired 2026-07-31 and stays for signatures made before then.
"""


def mount_s3_tarball(entry: catalog.CustomInstaller, target: Target) -> str:
    """'' where there is no build: AWS ships mountpoint-s3 for Linux only."""
    if target.is_darwin:
        return ''
    return f'{entry.url}/latest/{MOUNT_S3_ARCHES[target.arch]}/mount-s3.tar.gz'


def mount_s3(request: Request) -> Result:
    """A tarball from AWS's bucket, verified against a pinned signing key.

    The bucket serves only `latest/`, so the download URL carries no version — but
    `awslabs/mountpoint-s3` publishes the same releases on GitHub, and `mount-s3
    --version` reports the number in that tag. That is what makes skipping
    possible at all: comparing against the release API costs one request, where
    the alternative is fetching the tarball to find out what is in it.

    macOS never reaches this: the entry excludes darwin, because AWS builds none.
    """
    tarball_url = mount_s3_tarball(request.entry, request.target)
    installed = evidence.reported_version(request.entry.executable)
    if kept := left_alone(request, installed is not None, tarball_url):
        return kept
    if stopped := cannot_reach(request, 'mount-s3', tarball_url):
        return stopped

    with tempfile.TemporaryDirectory(prefix='dotfiles-mount-s3-') as scratch:
        staging = Path(scratch)
        archive = staging / 'mount-s3.tar.gz'
        err_console.print(f'mount-s3: {tarball_url}', soft_wrap=True)
        arrived = downloads.fetch(tarball_url, archive)
        if not arrived:
            return Result(False, f'could not download {tarball_url}: {arrived.reason}', kind=Kind.DOWNLOAD_FAILED)

        refused = verify_signature(
            'mount-s3', archive, f'{tarball_url}.asc', f'{request.entry.url}/public_keys/KEYS', MOUNT_S3_KEYS, staging
        )
        if refused:
            return Result(False, refused, kind=Kind.UNVERIFIED)

        if not archives.unpack(archive, staging / 'unpacked'):
            return Result(False, 'the mount-s3 tarball did not unpack', kind=Kind.ARCHIVE_UNREADABLE)
        binary = staging / 'unpacked' / 'bin' / 'mount-s3'
        if not binary.is_file():
            return Result(False, 'the mount-s3 tarball contains no bin/mount-s3', kind=Kind.ARCHIVE_INCOMPLETE)
        if unplaced := place(binary, request.entry.executable):
            return unplaced

    if not have_fuse():
        warn('libfuse2 is not installed, so mount-s3 can run but cannot mount (apt: libfuse2, pacman: fuse2)')
    return confirm_on_path('mount-s3', request.entry.executable)


def verify_signature(tool: str, archive: Path, signature_url: str, keys: Path | str, pinned: tuple[str, ...], staging: Path) -> str:
    """'' when the archive's detached signature checks out, else why it does not.

    `keys` is a key file dotfiles ships, or the URL of one the vendor serves. A
    served one comes from the same bucket as the archive, so only the pinned keys
    stay in the scratch keyring. `gpg --verify` accepts a signature from any key it
    holds, and this leaves it holding no key an attacker could have added beside them.

    Fails closed on a bad signature, an unpinned key, or a signature or key file
    that does not arrive, because the host that just served the archive could as
    easily withhold its signature. A missing gpg refuses too: `gnupg` is a core
    package, so a machine without it is broken rather than one that may skip the check.
    """
    if not shutil.which('gpg'):
        return f'gpg is not installed, so the {tool} signature cannot be checked; install gnupg and apply again'

    signature = staging / f'{archive.name}.sig'
    arrived = downloads.fetch(signature_url, signature)
    if not arrived:
        return f'could not download the {tool} signature {signature_url}: {arrived.reason}'
    if isinstance(keys, str):
        served = staging / 'KEYS'
        arrived = downloads.fetch(keys, served)
        if not arrived:
            return f'could not download the {tool} signing keys {keys}: {arrived.reason}'
        keys = served

    home = staging / 'gnupg'
    home.mkdir(mode=0o700)
    environment = {'GNUPGHOME': str(home)}
    processes.run(['gpg', '--quiet', '--import', str(keys)], env=environment, output=Output.QUIET)

    listed = processes.run(['gpg', '--list-keys', '--with-colons'], env=environment, output=Output.QUIET)
    imported = primary_fingerprints(listed.stdout)
    if not imported & set(pinned):
        return f'the {tool} signing key is not one of the pinned fingerprints'

    unpinned = sorted(imported - set(pinned))
    if unpinned and not processes.run(['gpg', '--batch', '--yes', '--delete-keys', *unpinned], env=environment, output=Output.QUIET).ok:
        return f'the {tool} signing keys include an unpinned one that could not be removed'

    verified = processes.run(['gpg', '--verify', str(signature), str(archive)], env=environment, output=Output.QUIET)
    return '' if verified.ok else f'the {tool} GPG signature did not verify against a pinned key'


def primary_fingerprints(listing: str) -> set[str]:
    """Each key's own fingerprint in `--with-colons` output: the `fpr:` after a `pub:`, never one after a `sub:`."""
    return {
        after.split(':')[9]
        for before, after in itertools.pairwise(listing.splitlines())
        if before.startswith('pub:') and after.startswith('fpr:')
    }


def have_fuse() -> bool:
    listed = processes.run(['ldconfig', '-p'], output=Output.QUIET)
    return listed.ok and 'libfuse.so.2' in listed.transcript


HASHICORP = 'https://releases.hashicorp.com'

TERRAFORM_LS_ARCHES = {'x86_64': 'amd64', 'arm64': 'arm64'}


def terraform_ls(request: Request) -> Result:
    """Released on GitHub, distributed from HashiCorp's own mirror.

    Which is the whole reason it is not a `github_releases` entry: the version
    comes from the release API, and the zip and its `SHA256SUMS` come from
    `releases.hashicorp.com`, so the checksum file cannot be discovered among the
    release assets and has to be named directly.

    Nothing stages it into a bundle for the same reason, so a run that cannot reach
    either host refuses it rather than failing the stage — the alternative is a
    machine that cannot finish an install because of a language server.
    """
    entry = request.entry
    api = f'https://{routing.GITHUB_API}'
    if kept := left_alone(request, evidence.reported_version(entry.executable) is not None, HASHICORP, api):
        return kept
    if stopped := cannot_reach(request, 'terraform-ls', HASHICORP, api):
        return stopped

    try:
        latest = github_release.latest_version(entry.repo, '')
    except github_release.Unreadable as unreachable:
        return Result(False, str(unreachable), kind=unreadable_kind(unreachable.reached))
    if latest is None:
        return Result(False, f'{entry.repo} publishes no release', kind=Kind.VERSION_UNRESOLVED)

    version = latest.lstrip('v')
    os_word = 'darwin' if request.target.is_darwin else 'linux'
    release = f'{HASHICORP}/terraform-ls/{version}'
    asset = f'terraform-ls_{version}_{os_word}_{TERRAFORM_LS_ARCHES[request.target.arch]}.zip'

    with tempfile.TemporaryDirectory(prefix='dotfiles-terraform-ls-') as scratch:
        staging = Path(scratch)
        archive = staging / asset
        err_console.print(f'terraform-ls {latest}: {release}/{asset}', soft_wrap=True)
        arrived = downloads.fetch(f'{release}/{asset}', archive)
        if not arrived:
            return Result(False, f'could not download {release}/{asset}: {arrived.reason}', kind=Kind.DOWNLOAD_FAILED)

        refused = verify_checksum(archive, asset, f'{release}/terraform-ls_{version}_SHA256SUMS', staging)
        if refused:
            return Result(False, refused, kind=Kind.UNVERIFIED)

        if not archives.unpack(archive, staging / 'unpacked'):
            return Result(False, 'the terraform-ls zip did not unpack', kind=Kind.ARCHIVE_UNREADABLE)
        binary = staging / 'unpacked' / 'terraform-ls'
        if not binary.is_file():
            return Result(False, 'the terraform-ls zip contains no terraform-ls', kind=Kind.ARCHIVE_INCOMPLETE)
        if unplaced := place(binary, entry.executable):
            return unplaced

    return confirm_on_path(f'terraform-ls {latest}', entry.executable)


def verify_checksum(archive: Path, asset_name: str, checksums_url: str, staging: Path) -> str:
    """'' when the download matches the published digest, else why it does not.

    Refuses rather than warns when the checksums file cannot be read: HashiCorp
    publishes one for every release, so failing to get it means something is wrong
    with the download path, and that is exactly when a checksum matters.
    """
    published = staging / 'SHA256SUMS'
    arrived = downloads.fetch(checksums_url, published)
    if not arrived:
        # The reason matters most here of anywhere: the whole justification for
        # refusing rather than warning is that a miss indicates something specific
        # about the download path, and the message named nothing specific.
        return f'could not download {checksums_url}, so {asset_name} could not be verified: {arrived.reason}'

    expected = github_release.checksum_for_asset(published.read_text(errors='replace'), asset_name)
    if expected is None:
        return f'{checksums_url} does not name {asset_name}'
    if not github_release.digests_match(expected, github_release.sha256_of(archive)):
        return f'checksum mismatch for {asset_name}'
    return ''


TELEGRAF_KEYS = ('24C975CBA61A024EE1B631787C3D57159FC2F927',)
"""InfluxData's package signing key, by its primary fingerprint.

Pinned by the primary, so a signing subkey InfluxData adds under it verifies
with no change here. Its 2023 subkey expired in January 2026, and the one
added in July 2025 signs every release since.
"""

TELEGRAF_KEY_URL = 'https://repos.influxdata.com/influxdata-archive.key'
"""Fetched on each install, so a rotated subkey arrives with the key file."""

TELEGRAF_ARCHES = {'x86_64': 'amd64', 'arm64': 'arm64'}


def telegraf(request: Request) -> Result:
    """Released on GitHub with no assets, distributed from InfluxData's own host.

    The version comes from the release API. The tarball and its detached `.asc`
    come from `dl.influxdata.com`, and the signature is checked against the
    pinned key before the binary is placed. The tarball lays the binary out as a
    package would, under `telegraf-<version>/usr/bin/`.

    macOS never reaches this: the entry excludes darwin, where Homebrew has it.
    """
    entry = request.entry
    api = f'https://{routing.GITHUB_API}'
    if kept := left_alone(request, evidence.reported_version(entry.executable) is not None, entry.url, TELEGRAF_KEY_URL, api):
        return kept
    if stopped := cannot_reach(request, 'telegraf', entry.url, TELEGRAF_KEY_URL, api):
        return stopped

    try:
        latest = github_release.latest_version(entry.repo, '')
    except github_release.Unreadable as unreachable:
        return Result(False, str(unreachable), kind=unreadable_kind(unreachable.reached))
    if latest is None:
        return Result(False, f'{entry.repo} publishes no release', kind=Kind.VERSION_UNRESOLVED)

    version = latest.lstrip('v')
    tarball_url = f'{entry.url}/telegraf-{version}_linux_{TELEGRAF_ARCHES[request.target.arch]}.tar.gz'
    inside = Path(f'telegraf-{version}') / 'usr' / 'bin' / 'telegraf'

    with tempfile.TemporaryDirectory(prefix='dotfiles-telegraf-') as scratch:
        staging = Path(scratch)
        archive = staging / 'telegraf.tar.gz'
        err_console.print(f'telegraf {latest}: {tarball_url}', soft_wrap=True)
        arrived = downloads.fetch(tarball_url, archive)
        if not arrived:
            return Result(False, f'could not download {tarball_url}: {arrived.reason}', kind=Kind.DOWNLOAD_FAILED)

        refused = verify_signature('telegraf', archive, f'{tarball_url}.asc', TELEGRAF_KEY_URL, TELEGRAF_KEYS, staging)
        if refused:
            return Result(False, refused, kind=Kind.UNVERIFIED)

        if not archives.unpack(archive, staging / 'unpacked'):
            return Result(False, 'the telegraf tarball did not unpack', kind=Kind.ARCHIVE_UNREADABLE)
        binary = staging / 'unpacked' / inside
        if not binary.is_file():
            return Result(False, f'the telegraf tarball contains no {inside}', kind=Kind.ARCHIVE_INCOMPLETE)
        if unplaced := place(binary, entry.executable):
            return unplaced

    return confirm_on_path(f'telegraf {latest}', entry.executable)


# ─────────────────────────────────────────────────────────────────────────────
# Built from source
# ─────────────────────────────────────────────────────────────────────────────

BATS_HELPERS = ('support', 'assert')


def bats_repos(entry: catalog.CustomInstaller) -> tuple[str, ...]:
    return tuple(f'https://github.com/{slug}.git' for slug in (entry.repo, entry.support_repo, entry.assert_repo))


def bats(request: Request) -> Result:
    """Three repos: the test runner, and the two assertion libraries it loads.

    The runner is cloned at a tag and installs itself with its own `install.sh`.
    The helpers are cloned at HEAD and copied into `~/.local/lib`, where the
    `load` lines in the bats suites expect them — they are unversioned upstream,
    with no tags to pin to.

    A helper that will not clone is a warning rather than a failure: bats itself
    runs without them, and a suite that needs one fails loudly at its `load` line
    with a message naming the file. Failing the whole install instead would take
    the runner away too.
    """
    entry = request.entry
    installed = evidence.reported_version(entry.executable)
    api = f'https://{routing.GITHUB_API}'
    core_repo = bats_repos(entry)[0]
    if kept := left_alone(request, installed is not None, api, core_repo):
        return kept
    if stopped := cannot_reach(request, 'bats', api, core_repo):
        return stopped

    try:
        latest = github_release.latest_version(entry.repo, '')
    except github_release.Unreadable as unreachable:
        return Result(False, str(unreachable), kind=unreadable_kind(unreachable.reached))
    if latest is None:
        return Result(False, f'{entry.repo} publishes no release', kind=Kind.VERSION_UNRESOLVED)

    core = bats_repos(entry)[0]
    with tempfile.TemporaryDirectory(prefix='dotfiles-bats-') as scratch:
        checkout = Path(scratch) / 'bats-core'
        err_console.print(f'bats {latest}: {core}', soft_wrap=True)
        cloned = processes.run(['git', 'clone', '--quiet', '--depth', '1', '--branch', latest, core, str(checkout)])
        if not cloned.ok:
            return Result(False, f'could not clone {core} at {latest}', kind=Kind.DOWNLOAD_FAILED)

        completed = processes.run(['bash', str(checkout / 'install.sh'), str(local_dir())])
        if not completed.ok:
            return Result(False, f"bats-core's own install.sh exited {completed.returncode}", kind=Kind.COMMAND_FAILED)

    install_bats_helpers(entry)
    return confirm_on_path(f'bats {latest}', entry.executable)


def install_bats_helpers(entry: catalog.CustomInstaller) -> None:
    """The two assertion libraries, refreshed alongside the runner.

    Always both, never only the absent ones: reaching here means the runner is
    being installed, and the three pieces are meant to be one set. Whether a helper
    is *missing* is `missing_parts`, and it is a question for the observation rather
    than for this.
    """
    _, support, assertions = bats_repos(entry)
    for url, helper in zip((support, assertions), BATS_HELPERS, strict=True):
        clone_bats_helper(url, helper)


def clone_bats_helper(url: str, helper: str) -> None:
    destination = local_dir() / 'lib' / f'bats-{helper}'

    with tempfile.TemporaryDirectory(prefix=f'dotfiles-bats-{helper}-') as scratch:
        checkout = Path(scratch) / helper
        cloned = processes.run(['git', 'clone', '--quiet', '--depth', '1', url, str(checkout)], output=Output.QUIET)
        if not cloned.ok or not checkout.is_dir():
            warn(f'could not clone bats-{helper} from {url}; bats runs without it, but a suite loading it will fail')
            return
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.rmtree(destination, ignore_errors=True)
        shutil.move(str(checkout), destination)


def git_repo(entry: catalog.CustomInstaller) -> str:
    return f'https://github.com/{entry.repo}.git'


GIT_FLOOR = '2.54'
"""The oldest git that runs a hook declared in git config. Debian 13 ships 2.47, and trixie-backports 2.53."""

GIT_VERSION = '2.56.0'
GIT_SHA256 = '26c56c296b38c0695b26fa95f475f1d01704d2d38e73465ca30b0b2f5dc789d3'
"""The release built, and the SHA-256 that kernel.org's `sha256sums.asc` lists for its tarball."""

GIT_MAKE_FLAGS = ('NO_RUST=YesPlease', 'NO_TCLTK=YesPlease', 'NO_GETTEXT=YesPlease')
"""No Rust, no Tk tools and no translations, so the build needs a compiler and curl's, expat's and zlib's headers alone."""

GIT_BUILD_SECONDS = 1800

GIT_PREFIX = Path('/usr/local')
"""Where git is installed, and the prefix compiled into it, by which it finds its helpers and templates.

Outside the home, because a unit that hides the home still has to run git. A desk's walled run is one.
"""

ESCALATES = frozenset({'git-from-source'})
"""The installers that write as root, and are handed the run's privilege for it."""


def git_tarball(entry: catalog.CustomInstaller) -> str:
    return f'{entry.url}/git-{GIT_VERSION}.tar.xz'


def falls_short(entry: catalog.CustomInstaller) -> str:
    """Why a tool already on PATH still needs its installer, or ''. A read.

    Only git has a reason. A build under `/usr/local` other than the pinned release is behind, because
    nothing else updates it. With no build there, a git on PATH at or above the floor stands, so the
    git that Arch's or Homebrew's own updates keep is never shadowed.
    """
    if entry.name != 'git-from-source':
        return ''
    built = GIT_PREFIX / 'bin' / entry.executable
    if built.exists():
        reported = evidence.reported_version(str(built))
        return (
            ''
            if versions.exactly(reported or '', GIT_VERSION)
            else f'{built} reports {reported or "no version"}, and the build is pinned to {GIT_VERSION}'
        )
    reported = evidence.reported_version(entry.executable)
    if reported is None or versions.at_least(reported, GIT_FLOOR) is not False:
        return ''
    return f'git {reported} is on PATH, and a hook declared in git config runs only from git {GIT_FLOOR}'


def git_from_source(request: Request) -> Result:
    """kernel.org's tarball at the pinned release, checked against its SHA-256, built as this user and installed as root.

    `make install` lays the tree out under a staging directory, and root copies it into `/usr/local`.
    So the Makefile of an archive off the internet never runs as root, as `replace_goroot` keeps Go's.
    """
    entry = request.entry
    tarball_url = git_tarball(entry)
    built = GIT_PREFIX / 'bin' / entry.executable
    if kept := left_alone(request, built.exists(), tarball_url):
        return kept
    if stopped := cannot_reach(request, 'git', tarball_url):
        return stopped
    if request.privilege is None:
        return Result(False, f'git installs under {GIT_PREFIX} as root, and this run holds no privilege', kind=Kind.PRIVILEGE_UNAVAILABLE)

    with tempfile.TemporaryDirectory(prefix='dotfiles-git-') as scratch:
        staging = Path(scratch)
        archive = staging / f'git-{GIT_VERSION}.tar.xz'
        err_console.print(f'git {GIT_VERSION}: {tarball_url}', soft_wrap=True)
        arrived = downloads.fetch(tarball_url, archive)
        if not arrived:
            return Result(False, f'could not download {tarball_url}: {arrived.reason}', kind=Kind.DOWNLOAD_FAILED)
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        if digest != GIT_SHA256:
            return Result(False, f'{tarball_url} hashes to {digest}, not the pinned {GIT_SHA256}', kind=Kind.UNVERIFIED)
        if not archives.unpack(archive, staging / 'unpacked'):
            return Result(False, 'the git tarball did not unpack', kind=Kind.ARCHIVE_UNREADABLE)
        source = staging / 'unpacked' / f'git-{GIT_VERSION}'
        if not (source / 'Makefile').is_file():
            return Result(False, f'the git tarball holds no git-{GIT_VERSION}/Makefile', kind=Kind.ARCHIVE_INCOMPLETE)

        image = staging / 'image'
        err_console.print(f'git {GIT_VERSION}: building for {GIT_PREFIX}', soft_wrap=True)
        jobs = f'-j{os.cpu_count() or 1}'
        make = ['make', '-C', str(source), jobs, f'prefix={GIT_PREFIX}', f'DESTDIR={image}', *GIT_MAKE_FLAGS, 'all', 'install']
        made = processes.run(make, output=Output.QUIET, timeout=GIT_BUILD_SECONDS)
        if not made.ok:
            tail = ' '.join(made.transcript.strip().splitlines()[-3:])
            return Result(False, f'git {GIT_VERSION} did not build: make exited {made.returncode}: {tail}', kind=Kind.COMMAND_FAILED)
        if failed := copy_in_as_root(image / GIT_PREFIX.relative_to('/'), GIT_PREFIX, request.privilege):
            return failed

    reported = evidence.reported_version(str(built))
    if not versions.exactly(reported or '', GIT_VERSION):
        return Result(False, f'{built} reports {reported or "no version"} after the build of {GIT_VERSION}', kind=Kind.VERIFY_FAILED)
    found = shutil.which(entry.executable)
    if found is None or Path(found) != built:
        return Result(False, f'git {GIT_VERSION} is at {built}, and PATH finds {found or "no git"} first', kind=Kind.NOT_ON_PATH)
    return Result(True, f'git {GIT_VERSION} installed', kind=Kind.APPLIED)


def copy_in_as_root(tree: Path, prefix: Path, privilege: Escalates) -> Result | None:
    """Copy a staged tree over `prefix` as root, so root owns each file. None once it lands.

    `--preserve=links` keeps git's builtins as hard links to one binary. `--remove-destination` unlinks
    each file it replaces rather than writing into it, so a git that runs meanwhile keeps its own copy.
    """
    try:
        copied = privilege.run(
            ['cp', '-R', '--preserve=mode,timestamps,links', '--remove-destination', f'{tree}/.', f'{prefix}/'],
            reason=f'install git {GIT_VERSION} into {prefix}',
        )
    except PrivilegeUnavailable:
        return Result(False, refusal(privilege.state), kind=Kind.PRIVILEGE_UNAVAILABLE)
    if not copied.ok:
        return Result(False, f'could not write {prefix}: {copied.transcript.strip()}', kind=Kind.WRITE_FAILED)
    return None


# ─────────────────────────────────────────────────────────────────────────────
# A component of rustup's toolchain
# ─────────────────────────────────────────────────────────────────────────────


def rust_analyzer(request: Request) -> Result:
    """The Rust language server, for a repo that pins no toolchain of its own.

    The toolchain is named because a bare `component add` acts on the active one,
    which inside a pinned repo is that repo's. The binary is run by its path in the
    toolchain, because `~/.local/share/cargo/bin/rust-analyzer` is rustup's proxy and is there
    whether or not the component is.
    """
    landed = Path(installed_path(request.entry.installed_path, request.target)).expanduser()
    if kept := left_alone(request, landed.exists(), RUST_STABLE_CHANNEL):
        return kept
    if stopped := cannot_reach(request, 'rust-analyzer', RUST_STABLE_CHANNEL):
        return stopped
    rustup = cargo.cargo_bin() / 'rustup'
    if not rustup.is_file():
        return Result(False, f'rust-analyzer is a rustup component, and there is no rustup at {rustup}', kind=Kind.PREREQUISITE_MISSING)

    named = f'stable-{cargo.triple(request.target)}'
    added = processes.run([str(rustup), 'component', 'add', '--toolchain', named, 'rust-analyzer'])
    if not added.ok:
        return Result(False, f'rustup component add rust-analyzer exited {added.returncode} for {named}', kind=Kind.COMMAND_FAILED)

    reported = processes.run([str(landed), '--version'], output=Output.QUIET)
    if not reported.ok:
        return Result(False, f'rustup added rust-analyzer to {named}, and {landed} does not run', kind=Kind.VERIFY_FAILED)
    return Result(True, f'{reported.transcript.strip()} in {named}', kind=Kind.APPLIED)


# ─────────────────────────────────────────────────────────────────────────────


# ─────────────────────────────────────────────────────────────────────────────
# Built from a release tag on a MacPorts Mac, where no port or binary serves them
# ─────────────────────────────────────────────────────────────────────────────

BORDERS_BUILD_SECONDS = 600
MAS_BUILD_SECONDS = 1800
"""mas's clean release build took 228 s on an i9-8950HK on 2026-12-25, so this leaves a slower Mac room."""


def clone_latest_tag(request: Request, checkout: Path) -> tuple[str, Result | None]:
    """The entry's repo and its submodules cloned at the release upstream reports as latest, with that tag, or why not."""
    entry = request.entry
    try:
        latest = github_release.latest_version(entry.repo, '')
    except github_release.Unreadable as unreachable:
        return '', Result(False, str(unreachable), kind=unreadable_kind(unreachable.reached))
    if latest is None:
        return '', Result(False, f'{entry.repo} publishes no release', kind=Kind.VERSION_UNRESOLVED)
    url = git_repo(entry)
    err_console.print(f'{entry.name} {latest}: {url}', soft_wrap=True)
    clone = ['git', '-c', 'advice.detachedHead=false', 'clone', '--quiet', '--depth', '1', '--branch', latest]
    cloned = processes.run([*clone, '--recurse-submodules', '--shallow-submodules', url, str(checkout)])
    if not cloned.ok:
        return latest, Result(False, f'could not clone {url} at {latest}', kind=Kind.DOWNLOAD_FAILED)
    return latest, None


def last_lines(completed: processes.Completed) -> str:
    return ' '.join(completed.transcript.strip().splitlines()[-3:])


def borders(request: Request) -> Result:
    """JankyBorders' latest tag built with `make` and signed ad hoc, as its own Homebrew tap builds it.

    It publishes no binary and MacPorts has no port, so the command line tools build it here.
    """
    entry = request.entry
    api = f'https://{routing.GITHUB_API}'
    if kept := left_alone(request, evidence.reported_version(entry.executable) is not None, api, git_repo(entry)):
        return kept
    if stopped := cannot_reach(request, 'borders', api, git_repo(entry)):
        return stopped

    with tempfile.TemporaryDirectory(prefix='dotfiles-borders-') as scratch:
        source = Path(scratch) / 'JankyBorders'
        latest, failed = clone_latest_tag(request, source)
        if failed:
            return failed
        made = processes.run(['make', '-C', str(source)], output=Output.QUIET, timeout=BORDERS_BUILD_SECONDS)
        if not made.ok:
            return Result(
                False, f'borders {latest} did not build: make exited {made.returncode}: {last_lines(made)}', kind=Kind.COMMAND_FAILED
            )
        binary = source / 'bin' / 'borders'
        signed = processes.run(['codesign', '--force', '--sign', '-', str(binary)], output=Output.QUIET)
        if not signed.ok:
            return Result(False, f'codesign exited {signed.returncode} on {binary}: {last_lines(signed)}', kind=Kind.COMMAND_FAILED)
        if unplaced := place(binary, entry.executable):
            return unplaced
    return confirm_on_path(f'borders {latest}', entry.executable)


def mas(request: Request) -> Result:
    """mas's latest tag built in release mode with the swift.org toolchain that `runtimes.swift` pins.

    MacPorts' mas fails every build on its Intel builder, and an Intel Mac's command line tools carry a
    Swift older than mas declares. Their SDK still serves, so the build names it.
    """
    entry = request.entry
    api = f'https://{routing.GITHUB_API}'
    if kept := left_alone(request, evidence.reported_version(entry.executable) is not None, api, git_repo(entry)):
        return kept
    if stopped := cannot_reach(request, 'mas', api, git_repo(entry)):
        return stopped
    swift = toolchain.SWIFT_LATEST / 'usr' / 'bin' / 'swift'
    if not swift.is_file():
        return Result(False, f'mas builds with {swift}, which is absent: dotfiles toolchains apply', kind=Kind.PREREQUISITE_MISSING)
    sdk = processes.run(['xcrun', '--show-sdk-path'], output=Output.QUIET)
    if not sdk.ok:
        return Result(False, 'xcrun names no macOS SDK: xcode-select --install', kind=Kind.PREREQUISITE_MISSING)

    with tempfile.TemporaryDirectory(prefix='dotfiles-mas-') as scratch:
        source = Path(scratch) / 'mas'
        latest, failed = clone_latest_tag(request, source)
        if failed:
            return failed
        err_console.print(f'mas {latest}: building with {swift}', soft_wrap=True)
        build = [str(swift), 'build', '-c', 'release', '--product', 'mas', '--package-path', str(source)]
        built = processes.run(build, env={'SDKROOT': sdk.stdout.strip()}, output=Output.QUIET, timeout=MAS_BUILD_SECONDS)
        if not built.ok:
            return Result(
                False, f'mas {latest} did not build: swift build exited {built.returncode}: {last_lines(built)}', kind=Kind.COMMAND_FAILED
            )
        if unplaced := place(source / '.build' / 'release' / 'mas', entry.executable):
            return unplaced
    return confirm_on_path(f'mas {latest}', entry.executable)


MEDIA_CONTROL_BUILD_SECONDS = 600


def media_control(request: Request) -> Result:
    """media-control's latest tag built with cmake and installed under `~/.local`, as Homebrew installs it under its prefix.

    The script finds its framework at `../Frameworks` from the directory it was started from, and a
    symlink does not move that. So the install keeps upstream's layout under the prefix.
    """
    entry = request.entry
    api = f'https://{routing.GITHUB_API}'
    if kept := left_alone(request, evidence.reported_version(entry.executable) is not None, api, git_repo(entry)):
        return kept
    if stopped := cannot_reach(request, 'media-control', api, git_repo(entry)):
        return stopped
    if not shutil.which('cmake'):
        return Result(False, 'media-control builds with cmake, which is absent: dotfiles system apply', kind=Kind.PREREQUISITE_MISSING)

    prefix = bin_dir().parent
    with tempfile.TemporaryDirectory(prefix='dotfiles-media-control-') as scratch:
        source = Path(scratch) / 'media-control'
        latest, failed = clone_latest_tag(request, source)
        if failed:
            return failed
        build = Path(scratch) / 'build'
        steps = (
            ['cmake', '-S', str(source), '-B', str(build), '-DCMAKE_BUILD_TYPE=Release'],
            ['cmake', '--build', str(build)],
            ['cmake', '--install', str(build), '--prefix', str(prefix)],
        )
        for step in steps:
            ran = processes.run(step, output=Output.QUIET, timeout=MEDIA_CONTROL_BUILD_SECONDS)
            if not ran.ok:
                return Result(
                    False,
                    f'media-control {latest}: {" ".join(step[:2])} exited {ran.returncode}: {last_lines(ran)}',
                    kind=Kind.COMMAND_FAILED,
                )
    return confirm_on_path(f'media-control {latest}', entry.executable)


def place(binary: Path, executable: str) -> Result | None:
    """Put one unpacked binary in `~/.local/bin` under the name it is called by, or say why not.

    Through `file_placement.install`, which replaces a binary that is running, as a
    service's is. A move from the tmpfs staging directory copies into the live
    path instead, and the kernel refuses that with ETXTBSY.
    """
    destination = bin_dir() / executable
    if file_placement.install(binary, destination):
        return None
    return Result(False, f'could not write {destination}', kind=Kind.WRITE_FAILED)


def confirm_on_path(what: str, executable: str) -> Result:
    """Everything above ends here: installed is a claim PATH has to agree with."""
    if not shutil.which(executable):
        return Result(False, f'{executable} installed but is not on PATH — is {bin_dir()} in it?', kind=Kind.NOT_ON_PATH)
    return Result(True, f'{what} installed', kind=Kind.APPLIED)


INSTALLERS: dict[str, Installer] = {
    'theme': checkout_tool,
    'font': checkout_tool,
    'zmk': checkout_tool,
    'bashselfupdate': bashselfupdate,
    'claude-code': claude_code,
    'awscli': awscli,
    'mount-s3': mount_s3,
    'terraform-ls': terraform_ls,
    'telegraf': telegraf,
    'bats': bats,
    'rust-analyzer': rust_analyzer,
    'git-from-source': git_from_source,
    'borders': borders,
    'mas': mas,
    'media-control': media_control,
}
"""Which function installs which entry.

`validate.py` checks this against `packages.yml` in one direction and
`tests/install/test_custom_installers.py` in the other, so an entry nothing can
install and a function nothing declares are both errors rather than silence.
"""
