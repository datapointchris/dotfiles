"""Installing the language runtimes, one function per version manager.

Four unrelated mechanisms wearing one word, which is why this is four functions
rather than an engine with the variation pushed into a data class. uv is the
pinned release's archive, checked against the sha256 astral publishes beside it;
rustup publishes an install script and is one more caller of `providers/script.py`;
Go publishes a tarball that belongs under `/usr/local`, making it the one runtime
whose install needs root; Node is whatever fnm pins as its default alias, and fnm
itself arrives as a cargo package earlier in the same run.

*Which* of them a machine needs is not decided here. `registry.ToolchainProvider`
derives that from the tool sections that need one, so what is left here is only
how each is put on the box.

Every failure is returned rather than raised, like the custom installers: one
runtime that cannot install must not stop the other three, and the run reports
all of them together.

**A successful install puts its bin directory on this process's PATH.** The
converged providers run in one process, so a runtime installed at stage 30 is
invisible to the tools at stage 40 unless this happens — `shutil.which` reads
`os.environ`, and every command `processes.run` starts inherits it. `.zshenv` says
the same thing for the *next* shell, which is the one shell that cannot help the
run doing the installing.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
from pathlib import Path

import httpx2
import yaml

from dotfiles import archives
from dotfiles import catalog
from dotfiles import downloads
from dotfiles import github_release
from dotfiles import paths
from dotfiles import processes
from dotfiles import tool_homes
from dotfiles import versions
from dotfiles.coordinates import MACPORTS_PORT
from dotfiles.coordinates import OSFamily
from dotfiles.coordinates import Target
from dotfiles.output import err_console
from dotfiles.privilege import Escalates
from dotfiles.privilege import PrivilegeUnavailable
from dotfiles.privilege import refusal
from dotfiles.processes import Output
from dotfiles.providers import BIN_DIR
from dotfiles.providers import Kind
from dotfiles.providers import Result
from dotfiles.providers import bin_dir
from dotfiles.providers import bundle
from dotfiles.providers import cargo
from dotfiles.providers import npm
from dotfiles.providers import place
from dotfiles.providers import script
from dotfiles.providers import staged_bundles

# ─────────────────────────────────────────────────────────────────────────────
# uv
# ─────────────────────────────────────────────────────────────────────────────

UV_RELEASES = 'https://releases.astral.sh/github/uv/releases/download'
"""astral's mirror of uv's GitHub releases, one directory per release number.

Each archive has its `.sha256` beside it. The mirror rather than github.com,
because a network that refuses GitHub's release-asset hosts still reaches it, and
astral's own installer tries it first. `install.sh` fetches from the same place,
spelling the URL itself because it runs before this package is installed."""

UV_BUNDLED = 'uv'
"""The category and the name of the bundle row for `bin/uv`, as `create_bundle.add_uv` records it."""

BUNDLE_BIN = 'bin'
"""The bundle directory holding uv."""

UV_HOOK_REPO = 'https://github.com/astral-sh/uv-pre-commit'
"""The hook whose rev names the uv release, tagged as the bare release number."""

UV_PIN = re.compile(r'v?(\d+(?:\.\d+)*)')

FROZEN_REV = re.compile(r'rev:\s*(?P<sha>[0-9a-f]{40})\s+#\s*frozen:\s*(?P<release>\S+)')
"""A rev pinned to a commit, as `pre-commit autoupdate --freeze` writes it, with the release it froze in a comment."""

DEFAULT_PYTHON = '3.13'
"""The interpreter `uv run` and `uv tool install` resolve against when a project pins nothing.

Pinned in uv's global `.python-version`, because `--default` only links `python`
into `~/.local/bin`. uv itself prefers the newest interpreter it manages, and a
bootstrap `uv run` downloads the newest there is. A tool installed after that
lands on a Python its locked dependencies may ship no wheels for, and uv then
compiles them from source. A project whose `requires-python` excludes the pin
gets a compatible interpreter, because uv sets an incompatible global pin aside.
"""


def python_pin_file() -> Path:
    """uv's global `.python-version`, beside its `uv.toml`."""
    return paths.xdg_home('XDG_CONFIG_HOME', '.config') / 'uv' / '.python-version'


def pinned_python() -> str:
    """The version uv's global pin names, or '' where nothing is pinned.

    Read from the file rather than asked of `uv python pin --global`, which can
    download the interpreter it names, and a check never reaches the network.
    """
    try:
        return python_pin_file().read_text().strip()
    except OSError:
        return ''


def pin_default_python() -> Result:
    pinned = processes.run(['uv', 'python', 'pin', '--global', DEFAULT_PYTHON], output=Output.QUIET)
    if not pinned.ok:
        return Result(False, f'pinning python {DEFAULT_PYTHON} for uv exited {pinned.returncode}', kind=Kind.COMMAND_FAILED)
    return Result(True, f'uv resolves python {DEFAULT_PYTHON} where a project pins nothing', kind=Kind.APPLIED)


class UnpinnedUv(Exception):
    """.pre-commit-config.yaml names no single uv release, so there is nothing to converge to."""


def pinned_uv(config: Path | None = None) -> str:
    """The uv release the uv-pre-commit hook's rev names in `.pre-commit-config.yaml`.

    The uv-lock hook and CI's lock check run that release. A `uv.lock` records the
    format revision of whichever uv last changed it, so a machine at any other
    release flips the revision against theirs.

    Every scalar loads as a string, so a rev written `0.10` stays `0.10` rather
    than becoming the float `0.1`. A rev frozen to a commit names its release only
    in the `# frozen:` comment, which YAML drops, so that comment is read from the text.
    """
    path = config or paths.pre_commit_config()
    try:
        text = path.read_text()
        declared = yaml.load(text, Loader=catalog.BASE_LOADER)
    except (OSError, yaml.YAMLError) as error:
        raise UnpinnedUv(f'could not read the uv pin from {path}: {error}') from error
    hooks = declared.get('repos', []) if isinstance(declared, dict) else []
    revs = [hook.get('rev') for hook in hooks if isinstance(hook, dict) and hook.get('repo') == UV_HOOK_REPO]
    if not revs:
        raise UnpinnedUv(f'{path} carries no {UV_HOOK_REPO} hook, so no uv release is pinned')
    frozen = {found['sha']: found['release'] for found in FROZEN_REV.finditer(text)}
    exact = UV_PIN.fullmatch(frozen.get(revs[0] or '', revs[0] or ''))
    if exact is None:
        raise UnpinnedUv(f'{path} pins the uv hook at {revs[0]!r}, which is not a release number')
    return exact.group(1)


def install_uv(config: Path, target: Target, *, offline: bool) -> Result:
    """The uv release `config` pins, then the interpreter everything else resolves against.

    Never `uv self update`, which needs the receipt astral's installer writes, and
    neither a uv copied out of a bundle nor one unpacked from its archive has one.

    A uv at the pin is left wherever it is, since it writes the pinned lock format.

    Which Python is *default* is the second half, and it has no other home. The
    bootstrap installs uv to install this package, so the default interpreter is a
    convergence question about the machine rather than a bootstrap one.
    """
    try:
        version = pinned_uv(config)
    except UnpinnedUv as error:
        return Result(False, str(error), kind=Kind.DECLARATION_INVALID)

    found = shutil.which('uv')
    if found is None or not versions.exactly(uv_version() or '', version):
        if found is not None and (refusal := uv_installed_elsewhere(Path(found), version)):
            return refusal
        placed = uv_from_bundle(version) or uv_from_vendor(version, target, offline=offline)
        if not placed.ok:
            return placed
        put_on_path(bin_dir())
        reported = uv_version() if shutil.which('uv') else None
        if not versions.exactly(reported or '', version):
            held = f'uv {reported}' if reported else 'a uv that will not report a version'
            return Result(False, f'{bin_dir()} holds {held} after installing uv {version}', kind=Kind.VERIFY_FAILED)

    chosen = processes.run(
        ['uv', 'python', 'install', '--preview-features', 'python-install-default', '--default', DEFAULT_PYTHON],
    )
    if not chosen.ok:
        return Result(
            False,
            f'uv {version} is installed but making python {DEFAULT_PYTHON} the default exited {chosen.returncode}',
            kind=Kind.COMMAND_FAILED,
        )
    pinned = pin_default_python()
    if not pinned.ok:
        return pinned
    return Result(True, f'uv {version}, with python {DEFAULT_PYTHON} as the default', kind=Kind.APPLIED)


def uv_installed_elsewhere(found: Path, pin: str) -> Result | None:
    """The refusal for the uv at `found`, or None where `install_uv` wrote it.

    A uv outside `bin_dir()` came from a package manager, pip or cargo. Installing
    would write beside it, and PATH would still run the other one.
    `resources/toolchains.py` reports this detail and advice as a by-hand repair,
    so plan names the refusal apply would return.
    """
    if found.parent == bin_dir():
        return None
    return Result(
        False,
        f'uv resolves to {found}, which this repo did not install, so it cannot be held at {pin}',
        advice=f'remove that uv and apply again; the one this repo installs goes in {bin_dir()}',
        kind=Kind.TARGET_UNUSABLE,
        refused=True,
    )


def uv_archive(target: Target) -> str:
    """The release asset astral builds for `target`: a zip on Windows, where it publishes no tarball."""
    return f'uv-{cargo.triple(target)}.{"zip" if target.os_family is OSFamily.WINDOWS else "tar.gz"}'


def uv_archive_url(version: str, target: Target) -> str:
    """`uv_archive(target)` at `version` on astral's mirror, which the network probe checks too."""
    return f'{UV_RELEASES}/{version}/{uv_archive(target)}'


def bundled_uv(version: str) -> Path | None:
    """`bin/uv` in the newest staged bundle whose own row names `version`, or None.

    The row and the binary come out of one bundle, so a newer bundle's row cannot
    vouch for an older bundle's binary.
    """
    for root in staged_bundles():
        row = bundle.row_in(root, UV_BUNDLED, UV_BUNDLED)
        if row is None or not versions.exactly(row.version, version):
            continue
        binary = root / BUNDLE_BIN / row.filename
        if binary.is_file():
            return binary
    return None


def uv_from_bundle(version: str) -> Result | None:
    """`bundled_uv(version)` placed in `bin_dir()`, or None where no staged bundle holds it.

    An online run takes it too, since the bytes are the pinned release's and need
    no download.
    """
    binary = bundled_uv(version)
    if binary is None:
        return None
    err_console.print(f'uv: {binary}', soft_wrap=True)
    place(binary, bin_dir() / binary.name)
    return Result(True, '', kind=Kind.APPLIED)


def uv_from_vendor(version: str, target: Target, *, offline: bool) -> Result:
    """`version`'s release archive from astral's mirror, placed only when it matches the `.sha256` beside it.

    The archive rather than astral's installer script, because piping the script
    into a shell runs it unchecked. Both `uv` and `uvx` are placed, as the script
    would have.
    """
    if offline:
        carried = bundle.staged(UV_BUNDLED, UV_BUNDLED)
        newest = f'. The newest staged bundle carries uv {carried.version}' if carried else ''
        return Result(
            False,
            f'no staged bundle holds uv {version}, the release the uv-pre-commit hook pins{newest}',
            advice=bundle.REBUILD,
            kind=Kind.NOT_IN_BUNDLE,
            refused=True,
        )
    url = uv_archive_url(version, target)
    suffix = '.exe' if target.os_family is OSFamily.WINDOWS else ''
    with tempfile.TemporaryDirectory(prefix='dotfiles-uv-') as scratch:
        staging = Path(scratch)
        archive = staging / uv_archive(target)
        published = staging / f'{archive.name}.sha256'
        err_console.print(f'uv {version}: {url}', soft_wrap=True)
        for source, destination in ((url, archive), (f'{url}.sha256', published)):
            arrived = downloads.fetch(source, destination)
            if not arrived:
                return Result(False, f'could not download {source}: {arrived.reason}', kind=Kind.DOWNLOAD_FAILED)
        expected = next(iter(published.read_text().split()), '')
        if not expected or not github_release.digests_match(expected, github_release.sha256_of(archive)):
            return Result(False, f'{archive.name} does not match the sha256 astral publishes beside it', kind=Kind.UNVERIFIED)

        unpacked = staging / 'unpacked'
        if not archives.unpack(archive, unpacked):
            return Result(False, f'{archive.name} would not extract', kind=Kind.ARCHIVE_UNREADABLE)
        for name in (f'uv{suffix}', f'uvx{suffix}'):
            found = next((path for path in unpacked.rglob(name) if path.is_file()), None)
            if found is None:
                return Result(False, f'{archive.name} carries no {name}', kind=Kind.ARCHIVE_INCOMPLETE)
            place(found, bin_dir() / name)
    return Result(True, '', kind=Kind.APPLIED)


def uv_version() -> str | None:
    """The release the uv on PATH reports, or None when it will not say."""
    reported = processes.run(['uv', '--version'], output=Output.QUIET)
    return versions.written_in(reported.transcript) if reported.ok else None


# ─────────────────────────────────────────────────────────────────────────────
# rust
# ─────────────────────────────────────────────────────────────────────────────

RUSTUP_URL = 'https://sh.rustup.rs'

CARGO_BIN = tool_homes.relative_place('CARGO_HOME') / 'bin'


def install_rust(*, offline: bool) -> Result:
    """rustup, which is what puts `rustc` and `cargo` on the machine.

    `--no-modify-path` because PATH belongs to this repo: `.zshenv` already names
    `CARGO_BIN`, and letting rustup append its own line to a shell rc would put
    a second writer on a file the symlink pass owns.

    Nothing stages rustup in the offline bundle, so an offline run is refused with
    that reason rather than left to fail inside curl. That costs an offline machine
    nothing it could have had: `providers/cargo.py` takes every declared package
    from the bundle rather than from a compiler, so the tools arrive without it.
    """
    placed = script.run('rustup', RUSTUP_URL, offline=offline, args=['-y', '--no-modify-path'])
    if not placed.ok:
        return placed

    put_on_path(Path.home() / CARGO_BIN)
    reported = processes.run(['rustc', '--version'], output=Output.QUIET)
    if not reported.ok:
        return Result(False, f'rustup ran but rustc is not in {Path.home() / CARGO_BIN}', kind=Kind.VERIFY_FAILED)
    return Result(True, reported.transcript.strip(), kind=Kind.APPLIED)


RUST_LEFT_BEHIND = 'left-behind'
"""The rust row's name on a box that does not ask for Rust, whose install removes what `rust_left_behind` finds."""

RUSTUP_BINARIES = (
    'rustc',
    'rustdoc',
    'cargo',
    'rust-lldb',
    'rust-gdb',
    'rust-gdbgui',
    'rls',
    'cargo-clippy',
    'clippy-driver',
    'cargo-miri',
    'rust-analyzer',
    'rustfmt',
    'cargo-fmt',
)
"""The proxies rustup links to itself in `CARGO_BIN`, as rustup's `TOOLS` and `DUP_TOOLS` name them."""

RUSTUP_ENV_HEADER = '# rustup shell setup'
"""The second line of the `env` script rustup writes into `CARGO_HOME`, even under `--no-modify-path`."""


def rust_left_behind() -> tuple[Path, ...]:
    """What a rustup in this repo's tool homes holds, on a box that no longer asks for it, rustup last.

    That is `RUSTUP_HOME`, rustup's `env` script, and each name in `RUSTUP_BINARIES`
    that is the same file as `rustup`. A Rust CLI that cargo placed under one of
    those names is another file, so it stays, as `.crates.toml` does.

    Empty where `CARGO_BIN` holds no rustup. A `RUSTUP_HOME` beside a rustup that a
    package manager installed belongs to that rustup.
    """
    rustup = cargo.cargo_bin() / 'rustup'
    if not rustup.is_file():
        return ()
    proxies = [rustup.parent / name for name in RUSTUP_BINARIES if (rustup.parent / name).exists()]
    home = tool_homes.place('RUSTUP_HOME')
    script = rustup.parent.parent / 'env'
    return (
        *([home] if home.exists() else []),
        *([script] if written_by_rustup(script) else []),
        *(proxy for proxy in proxies if os.path.samefile(proxy, rustup)),
        rustup,
    )


def written_by_rustup(script: Path) -> bool:
    try:
        return RUSTUP_ENV_HEADER in script.read_text().splitlines()[:2]
    except (OSError, UnicodeDecodeError):
        return False


def rust_left_said(left: tuple[Path, ...]) -> str:
    """What `rust_left_behind` found, as one line: each path outside `CARGO_BIN`, then rustup and its proxies by count."""
    binaries = cargo.cargo_bin()
    named = [paths.under_home(path) for path in left if path.parent != binaries]
    proxies = sum(1 for path in left if path.parent == binaries) - 1
    return ', '.join([*named, f'rustup and {proxies} of its proxies in {paths.under_home(binaries)}'])


def remove_rust() -> Result:
    """Delete what `rust_left_behind` finds, in its order, so rustup is the last to go.

    Never `rustup self uninstall`, which deletes all of `CARGO_HOME`, every Rust CLI
    and `.crates.toml` with it. A removal stopped partway leaves rustup, so the
    next apply finds the rest again.
    """
    left = rust_left_behind()
    for path in left:
        try:
            tool_homes.remove(path)
        except OSError as refused:
            return Result(False, f'could not remove {paths.under_home(path)}: {refused.strerror or refused}', kind=Kind.WRITE_FAILED)
    return Result(True, f'removed {rust_left_said(left)}', kind=Kind.APPLIED)


# ─────────────────────────────────────────────────────────────────────────────
# go
# ─────────────────────────────────────────────────────────────────────────────

GO_VERSION_URL = 'https://go.dev/VERSION?m=text'
GO_DOWNLOAD_URL = 'https://go.dev/dl'
GO_RELEASES_URL = 'https://go.dev/dl/?mode=json&include=all'
"""Every release go.dev has published. The list without `include=all` holds only the
newest patch of each current line, so a pinned patch drops off it at the next release."""
GO_ROOT = Path('/usr/local/go')

GO_ENV_SECONDS = 10.0
"""`go env` reads and writes one small file — no proxy, no network — so this
bounds a stuck subprocess rather than a slow download."""

GO_BIN = tool_homes.relative_place('GOPATH') / 'bin'
"""Where `go install` writes, relative to home: `GOPATH/bin`, with GOPATH where `tool_homes` puts it.

Beside `GO_ROOT` rather than in `gotool` because `TOOL_PATH_DIRS` has to name it
and cannot import a module that imports this one. `gotool.gobin()` reads it from
here, so the two cannot come apart.
"""


def go_command() -> str | None:
    """The `go` this repo installed, in preference to whatever PATH offers.

    `shutil.which` asks a different question, and both fleet machines answer it
    wrong. `.zshrc` added `/usr/local/go/bin` on Linux only, so a Mac found no
    `go` at all; an Arch shell that never sourced `.zshrc` found the pacman
    `/usr/bin/go` instead. The Mac then reports every Go tool unmeasurable, and
    Arch reads their build info with a toolchain this repo did not install while
    the one it did sits unused.

    `resources/toolchains.py` reached this rule from the other side — ask the
    provider where it put the runtime, never PATH what it can see. A measurement
    that consults PATH is measuring the shell that launched the run.

    Falls back to PATH so a machine whose Go came from elsewhere still measures,
    and answers None where there is no `go` at all.
    """
    installed = GO_ROOT / 'bin' / 'go'
    if installed.is_file():
        return str(installed)
    return shutil.which('go')


def gonosumdb(declaration: catalog.Catalog) -> str:
    """`github.com/<owner>/*` for each owner of a `go_tools` row marked `requires_github_auth`, comma-joined.

    sum.golang.org fetches a module to hash it, and answers 404 for a private one, so
    `go install <module>@latest` would refuse to verify it and install nothing.

    GOPRIVATE would bypass the proxy as well, which needs no bypassing. `GOPROXY`
    ends in `,direct`, so a private module falls through to git and its GitHub login.
    """
    owners = sorted({row.owner for row in declaration.section('go_tools') if row.requires_github_auth and row.owner})
    return ','.join(f'github.com/{owner}/*' for owner in owners)


def install_go(target: Target, privilege: Escalates, *, offline: bool, module_env: str, version: str = '') -> Result:
    """The Go release `runtimes.go` pins, unpacked over `/usr/local/go`.

    Go is the one runtime with no version manager of its own, so this is the
    manager: take the pinned release, or what go.dev calls current where none is
    pinned, fetch the tarball, and replace the whole tree. `/usr/local/go` because that is where go.dev puts it on macOS
    and Linux alike, so there is no platform branch to write.

    The tarball must match the SHA-256 go.dev publishes, whichever source it came
    from, and a value that cannot be read refuses the install. go.dev answers that
    itself, where the tarball redirects to dl.google.com, so the value is readable
    wherever the version is and holds a copy left in `$HOME` to the same check.

    Moving it is a change to `GO_ROOT` and to `.zshenv`, and to nothing else:
    `TOOL_PATH_DIRS`, `go_command` and the registry's `installed_at` all read it
    from there. `.zshenv` is the one copy that cannot, and `tests/cli/test_apply.py`
    is what holds it in step.
    """
    if offline:
        return Result(
            False,
            f'go installs from {GO_DOWNLOAD_URL}, which no bundle staged at {paths.staging_dir()} carries it',
            kind=Kind.NOT_IN_BUNDLE,
            refused=True,
        )

    release = f'go{version}' if version else latest_release()
    if release is None:
        return Result(False, f'could not read the current Go release from {GO_VERSION_URL}', kind=Kind.VERSION_UNRESOLVED)

    archive_name = f'{release}.{go_platform(target)}.tar.gz'
    published = published_sha256(archive_name)
    if published is None:
        return Result(False, f'could not read the SHA-256 of {archive_name} from {GO_RELEASES_URL}', kind=Kind.UNVERIFIED)

    with tempfile.TemporaryDirectory(prefix='dotfiles-go-') as scratch:
        staging = Path(scratch)
        archive = tarball(archive_name, staging)
        if archive is None:
            return Result(
                False,
                f'could not download {GO_DOWNLOAD_URL}/{archive_name}, and no copy of it is in {Path.home()}',
                kind=Kind.DOWNLOAD_FAILED,
            )
        if not github_release.digests_match(published, github_release.sha256_of(archive)):
            return Result(False, f'{archive_name} does not match the SHA-256 {GO_RELEASES_URL} publishes', kind=Kind.UNVERIFIED)

        unpacked = staging / 'unpacked'
        if not archives.unpack(archive, unpacked):
            return Result(False, f'{archive_name} would not extract', kind=Kind.ARCHIVE_UNREADABLE)
        if not (unpacked / 'go' / 'bin' / 'go').is_file():
            return Result(False, f'{archive_name} carries no go/bin/go', kind=Kind.ARCHIVE_INCOMPLETE)

        replaced = replace_goroot(unpacked / 'go', privilege)
        if not replaced.ok:
            return replaced

    installed = processes.run([str(GO_ROOT / 'bin' / 'go'), 'version'], output=Output.QUIET)
    if not installed.ok:
        return Result(False, f'{GO_ROOT / "bin" / "go"} does not run after installing {release}', kind=Kind.VERIFY_FAILED)

    put_on_path(GO_ROOT / 'bin')
    set_go_env(go_env_wanted(module_env), GO_ROOT / 'bin' / 'go')
    return Result(True, installed.transcript.strip(), kind=Kind.APPLIED)


def latest_release(url: str = GO_VERSION_URL) -> str | None:
    """What go.dev calls current, as a release name: `go1.26.5`."""
    try:
        answered = github_release.request(url).decode()
    except httpx2.HTTPError:
        return None
    first = answered.strip().splitlines()
    return first[0].strip() if first else None


def published_sha256(archive_name: str, url: str = GO_RELEASES_URL) -> str | None:
    """The SHA-256 go.dev lists for one tarball, or None where it lists none or cannot be read."""
    try:
        releases = json.loads(github_release.request(url))
    except (httpx2.HTTPError, ValueError):
        return None
    for release in releases:
        for file in release['files']:
            if file['filename'] == archive_name:
                return str(file['sha256'])
    return None


def go_platform(target: Target) -> str:
    """`linux-amd64`, `darwin-arm64` — Go's own spelling of a platform.

    `amd64` rather than the `x86_64` this repo's `Arch` uses, because a release
    asset is named by whoever publishes it and Go publishes Go's names.
    """
    return f'{target.os_family}-{"arm64" if target.is_arm else "amd64"}'


def tarball(name: str, into: Path) -> Path | None:
    """The tarball, from go.dev or from a copy left in `$HOME`.

    The home-directory fallback is the work firewall's escape hatch and predates
    this: fetch the tarball by hand on a machine that can reach go.dev, drop it in
    `$HOME`, re-run. It only helps once the *version* has been resolved, which is
    why an unreachable go.dev fails above rather than here.
    """
    archive = into / name
    if downloads.fetch(f'{GO_DOWNLOAD_URL}/{name}', archive):
        return archive

    manual = Path.home() / name
    if manual.is_file():
        shutil.copy2(manual, archive)
        return archive
    return None


def replace_goroot(unpacked: Path, privilege: Escalates) -> Result:
    """Swap the whole tree, which is the only supported way to move Go versions.

    Unpacked as this user first and copied in as root, rather than handing the
    tar to `sudo tar -C /usr/local`: `archives.unpack` extracts under
    `filter='data'`, which refuses absolute paths, `..` traversal and device
    nodes. This is an archive off the internet, unpacked as root.

    `cp -a` keeps the unpacking user as owner, so `chown` hands the tree to root:
    every Go tool is built with this compiler, and a process running as this user
    has no business rewriting it.
    """
    try:
        removed = privilege.run(['rm', '-rf', str(GO_ROOT)], reason=f'replace the Go toolchain in {GO_ROOT}')
        if not removed.ok:
            return Result(False, f'could not remove {GO_ROOT}: {removed.transcript.strip()}', kind=Kind.WRITE_FAILED)
        placed = privilege.run(['cp', '-a', str(unpacked), str(GO_ROOT)], reason=f'install the Go toolchain into {GO_ROOT}')
        if placed.ok:
            placed = privilege.run(['chown', '-R', '0:0', str(GO_ROOT)], reason=f'make root the owner of {GO_ROOT}')
    except PrivilegeUnavailable:
        return Result(False, refusal(privilege.state), kind=Kind.PRIVILEGE_UNAVAILABLE)

    if not placed.ok:
        return Result(False, f'could not write {GO_ROOT}: {placed.transcript.strip()}', kind=Kind.WRITE_FAILED)
    return Result(True, '', kind=Kind.APPLIED)


def go_env_setting(go: str | Path, name: str) -> str | None:
    """What `go env` answers for one variable, asked of a named binary.

    The empty string is a real answer that means unset, so only a `go` that would not
    run is None.

    The caller names the binary it located. Resolving one here could ask another `go`,
    such as the machine's own in place of a test's stub.
    """
    asked = processes.run([str(go), 'env', name], output=Output.QUIET, timeout=GO_ENV_SECONDS)
    return asked.stdout.strip() if asked.ok else None


def go_env_file_setting(go: str | Path, name: str) -> str | None:
    """What the Go env file holds for one variable, or Go's default where it holds none.

    An exported GOPATH answers `go env GOPATH` ahead of the file, and `processes.run`
    exports the declared one. Go reads its env file wherever the OS variable is unset.
    """
    asked = processes.run([str(go), 'env', name], output=Output.QUIET, timeout=GO_ENV_SECONDS, unset=(name,))
    return asked.stdout.strip() if asked.ok else None


def go_env_wanted(module_env: str) -> dict[str, str]:
    """What the Go env file should hold: the module setting, and the GOPATH `tool_homes` declares.

    The file reaches every `go`, whatever started it. An exported GOPATH reaches only
    the processes that inherit it, and a launchd job inherits none.
    """
    return {'GONOSUMDB': module_env, 'GOPATH': str(tool_homes.place('GOPATH'))}


def set_go_env(settings: dict[str, str], go: str | Path | None = None) -> Result:
    """Put the declared settings into the Go env file.

    Written to that file rather than to shell config because tool installs run
    non-interactively and never source one.

    **Takes the binary where the caller has one.** `install_go` has just unpacked
    and verified `GO_ROOT/bin/go`, so resolving a second time there asks a
    question already answered — and answers it differently on a machine with no
    Go at `GO_ROOT`, which is every CI runner. Resolving unconditionally made this
    a no-op under the installer's own test: `go_command` fell through to a PATH
    with no `go` on it, returned None, and the write never happened. Green on a
    developer Mac that has Go, red on ubuntu-latest that does not.

    Resolves only for the caller that genuinely has no binary in hand — the
    toolchains resource repairing drift, on a machine where `observe` has just
    confirmed the runtime is where the registry says.

    **Public, so the resource can reach it without installing Go.** A private step
    inside the installer runs only when a machine's Go is replaced, which on a
    machine that already has Go is never — the toolchain is measured against a
    version floor, an installed runtime clears it forever, and the installer is not
    called again. The setting would then reach no machine that was already correct.
    """
    binary = str(go) if go else go_command()
    if not binary:
        return Result(False, f'there is no go at {GO_ROOT / "bin" / "go"} to configure', kind=Kind.PREREQUISITE_MISSING)
    assignments = [f'{name}={value}' for name, value in settings.items()]
    written = processes.run([binary, 'env', '-w', *assignments], output=Output.QUIET, timeout=GO_ENV_SECONDS)
    if not written.ok:
        named = ' '.join(settings)
        return Result(False, f'`go env -w {named}` exited {written.returncode}: {written.transcript.strip()}', kind=Kind.COMMAND_FAILED)
    return Result(True, ' '.join(assignments), kind=Kind.APPLIED)


# ─────────────────────────────────────────────────────────────────────────────
# swift
# ─────────────────────────────────────────────────────────────────────────────

SWIFT_DOWNLOAD_URL = 'https://download.swift.org'
SWIFT_TOOLCHAINS = Path.home() / 'Library' / 'Developer' / 'Toolchains'
SWIFT_LATEST = SWIFT_TOOLCHAINS / 'swift-latest.xctoolchain'
"""The link swift.org's package points at the toolchain it installed."""

SWIFT_TEAM = 'V9AUD2URP3'
"""The Apple developer team that signs swift.org's toolchain packages."""


def swift_package_url(version: str) -> str:
    tag = f'swift-{version}-RELEASE'
    return f'{SWIFT_DOWNLOAD_URL}/{tag.lower()}/xcode/{tag}/{tag}-osx.pkg'


def install_swift(target: Target, *, offline: bool, version: str) -> Result:
    """swift.org's toolchain package at the release `runtimes.swift` pins, installed into the home without sudo.

    For a Mac whose command line tools carry a Swift older than a package it builds. The package must be
    notarized and signed by swift.org's team, and each older toolchain goes once the new one answers.
    """
    if not target.is_darwin:
        return Result(False, 'swift.org publishes this toolchain as a macOS package', kind=Kind.DECLARATION_INVALID)
    if offline:
        return Result(False, f'swift installs from {SWIFT_DOWNLOAD_URL}, and no bundle carries it', kind=Kind.NOT_IN_BUNDLE, refused=True)
    if not version:
        return Result(False, 'runtimes.swift pins no version', kind=Kind.DECLARATION_INVALID)

    url = swift_package_url(version)
    with tempfile.TemporaryDirectory(prefix='dotfiles-swift-') as scratch:
        package = Path(scratch) / url.rsplit('/', 1)[1]
        err_console.print(f'swift {version}: {url}', soft_wrap=True)
        arrived = downloads.fetch(url, package)
        if not arrived:
            return Result(False, f'could not download {url}: {arrived.reason}', kind=Kind.DOWNLOAD_FAILED)
        if refused := swift_signature_refused(package):
            return Result(False, refused, kind=Kind.UNVERIFIED)
        installed = processes.run(['installer', '-pkg', str(package), '-target', 'CurrentUserHomeDirectory'], output=Output.QUIET)
        if not installed.ok:
            return Result(False, f'installer exited {installed.returncode} on {package.name}', kind=Kind.COMMAND_FAILED)

    swift = SWIFT_LATEST / 'usr' / 'bin' / 'swift'
    reported = processes.run([str(swift), '--version'], output=Output.QUIET)
    if not reported.ok or f'swift-{version}-RELEASE' not in reported.transcript:
        return Result(False, f'{swift} does not report swift-{version}-RELEASE after the install', kind=Kind.VERIFY_FAILED)
    remove_older_swift(version)
    return Result(True, f'swift {version} installed', kind=Kind.APPLIED)


def swift_signature_refused(package: Path) -> str:
    """'' when Apple notarized the package and swift.org's team signed it, else why not."""
    checked = processes.run(['pkgutil', '--check-signature', str(package)], output=Output.QUIET)
    said = checked.transcript
    signed = 'issued by Apple for distribution' in said and f'({SWIFT_TEAM})' in said
    if checked.ok and signed and 'trusted by the Apple notary service' in said:
        return ''
    return f'{package.name} is not notarized and signed by swift.org team {SWIFT_TEAM}: {said.strip()}'


def remove_older_swift(version: str) -> None:
    keep = f'swift-{version}-RELEASE.xctoolchain'
    for older in SWIFT_TOOLCHAINS.glob('swift-*-RELEASE.xctoolchain'):
        if older.name != keep:
            shutil.rmtree(older, ignore_errors=True)


# ─────────────────────────────────────────────────────────────────────────────
# node
# ─────────────────────────────────────────────────────────────────────────────

NODE_DEFAULT_VERSION = '24'
"""The version most of the portfolio pins and every CI workflow uses. Held here
rather than read from any one repo's `.nvmrc`: this is what a project with no pin
at all gets, and a repo wanting another version says so itself.

Not a `runtimes` row, because `version:` there means an exact pin and this is a
major line — `fnm install 24` takes the newest 24.x. Declaring it properly needs
the `version`/`min_version`/`max_version` vocabulary to grow a fourth key, one
meaning a release line."""

FNM_HOME = Path('.local/share/fnm')

FNM_ALIAS_BIN = Path('aliases/default/bin')
"""fnm's default alias, relative to whichever fnm home a run resolved.

Relative rather than absolute because `install_node` honors an `FNM_DIR`
override and `TOOL_PATH_DIRS` cannot — one names the directory a run was told to
use, the other the directory `.zshenv` hardcodes.
"""


def install_node(home: Path, *, offline: bool) -> Result:
    """The fleet's default Node, linked as fnm's `default` alias.

    The alias is what `.zshenv` puts on PATH, so this is what a bare `node`
    resolves to in every non-interactive shell — pre-commit hooks, scripts,
    agents. A repo pinning something else in `.nvmrc` gets it from `--use-on-cd`
    in `.zshrc`, or from `fnm exec` when the caller is not an interactive shell.
    """
    if shutil.which('fnm') is None:
        return Result(
            False,
            "fnm is not on PATH — it ships as a cargo package, so check this machine's cargo_packages",
            kind=Kind.PREREQUISITE_MISSING,
        )
    if offline:
        return Result(
            False,
            f'fnm downloads Node {NODE_DEFAULT_VERSION} from nodejs.org, which the offline bundle does not stage',
            kind=Kind.NOT_IN_BUNDLE,
            refused=True,
        )

    directory = os.environ.get('FNM_DIR') or str(home / FNM_HOME)
    for command in (('fnm', 'install', NODE_DEFAULT_VERSION), ('fnm', 'default', NODE_DEFAULT_VERSION)):
        completed = processes.run(list(command), env={'FNM_DIR': directory})
        if not completed.ok:
            return Result(False, f'`{" ".join(command)}` exited {completed.returncode}', kind=Kind.COMMAND_FAILED)

    alias = Path(directory) / FNM_ALIAS_BIN
    put_on_path(alias)
    reported = processes.run([str(alias / 'node'), '--version'], output=Output.QUIET)
    if not reported.ok:
        return Result(False, f'fnm reported success but there is no node at {alias}', kind=Kind.VERIFY_FAILED)
    return Result(True, f"node {reported.transcript.strip()} is fnm's default alias", kind=Kind.APPLIED)


def under_home(relative: Path) -> str:
    """One home-relative directory, spelled the way a shell reads it.

    `$HOME` rather than a resolved path because the readers are `.zshenv` and a
    container's PATH, and both run under a home this process does not have.
    """
    return f'$HOME/{relative}'


TOOL_PATH_DIRS = (
    under_home(FNM_HOME / FNM_ALIAS_BIN),
    under_home(npm.PREFIX / 'bin'),
    under_home(BIN_DIR),
    under_home(CARGO_BIN),
    under_home(GO_BIN),
    str(GO_ROOT / 'bin'),
    str(MACPORTS_PORT.parent),
    '/opt/local/sbin',
    '/opt/homebrew/bin',
    '/opt/homebrew/sbin',
    '/usr/local/bin',
)
"""Where a stage finds what an earlier stage installed.

Nothing in a run reads `.zshenv`, so a tool is invisible to the provider that
consumes it unless it is named here: the cargo provider needs the cargo-binstall it
placed, the node toolchain needs the fnm that arrives as a cargo package, and npm-globals
needs the Node that fnm links as its default alias. Order mirrors `.zshenv` so a
run resolves the same binary an interactive shell would.

**Every entry is read from whichever module installs into it**, so a provider
that moves its directory moves this list with it. Retyping them is what the
`.zshenv` history records: the npm prefix reached three of the four lists that
name these directories and not the fourth, and eleven installed language servers
reported missing. Only npm was bound to its owner after that, and the entry that
stayed a literal is the one that went wrong next — `/usr/local/go/bin` was in
this tuple and in neither shell file, on any platform, for as long as the file
has existed.

This is the *declaration* of those directories rather than something applied
here: `put_on_path` is what places them, called by each provider as it installs.
What reads the list is the e2e harness, which has to rebuild the PATH `docker
exec` does not supply, and the test that holds `.zshenv` to it.
"""


def put_on_path(directory: Path) -> None:
    """Make what was just installed visible to the rest of this run.

    Mutating `os.environ` rather than threading a PATH through every caller,
    because that is what both readers already consult: `shutil.which` reads it
    directly, and `processes.run` merges it into every child.
    """
    entry = str(directory)
    current = os.environ.get('PATH', '')
    if entry not in current.split(os.pathsep):
        os.environ['PATH'] = os.pathsep.join([entry, current]) if current else entry
