"""What each GitHub release publishes, and where its binary sits once unpacked.

One small function per tool, all in one file, so a new tool is a copy of the one
above it and every spelling is visible side by side. This is the part that stays
**code**, and moving it into `packages.yml` as data has been rejected twice —
no placeholder vocabulary survives contact with these:

    shellcheck   darwin.aarch64,  and a .tar.xz
    trivy        macOS-ARM64 / Linux-64bit
    zk           x86_64 on macOS, amd64 on Linux — the same CPU, spelled two ways
    fzf          darwin_arm64 but linux_amd64, in one name
    just         GNU triples; yazi the same triples but a .zip

`packages.yml` keeps only the declarative facts it already carries — `repo`,
`release_tag_prefix`, `min_version`, `binary_link` — and the rationale from
`docs/architecture/github-releases.md` § "Why asset naming is code"
holds identically in Python: URL patterns vary enough that a template becomes
complex, and inline keeps it explicit and traceable.

Each function takes the resolved tag and a `Target`, and returns an `ReleaseArtifact`. It
does not build a URL: the repo lives in the catalog and the tag is resolved
upstream, so a function that built its own URL would be a second place for the
host and the path shape to be wrong.
"""

from __future__ import annotations

import dataclasses as dc
import enum
from collections.abc import Callable

from dotfiles.coordinates import Target


class Archive(enum.StrEnum):
    """How the asset is packed, which decides how the binary is extracted."""

    TARBALL = 'tarball'
    ZIP = 'zip'
    GZIP = 'gzip'
    """A bare gzipped binary, not a tar. tree-sitter alone."""

    RAW = 'raw'
    """The binary itself, downloaded and chmod +x. hadolint, terraformer, yq."""


@dc.dataclass(frozen=True, slots=True)
class Companion:
    """A file fetched at the release's tag that the release does not publish.

    Not new vocabulary: the offline bundler already has this concept as
    `--print-extras`, because a companion has to be staged like any other
    download for a restricted network to install the tool at all.

    **The name is static and only the URL moves with the tag.** Keep it that way:
    the split is what lets a checker ask what should be on disk without resolving a
    release first, and resolving one costs a network round trip that
    `ghrelease.missing_companions` has to answer without.
    """

    name: str

    url_template: str
    """Where to fetch it, with `{tag}` standing in for the release it is paired with."""

    def url(self, tag: str) -> str:
        return self.url_template.format(tag=tag)


HOME = '{home}'
"""The account's home directory inside a supervised daemon's arguments.

systemd expands `%h` itself and launchd expands nothing, so each supervision file
is written with its own spelling of it.
"""


@dc.dataclass(frozen=True, slots=True)
class UserUnit:
    """A systemd user unit authored here, for a release whose archive ships none.

    `ReleaseArtifact.unit` takes upstream's where it publishes a user unit. Alloy
    publishes only its distro packages' system unit, which reads an environment file
    under /etc, so its user unit is declared here the way every `LaunchAgent` is.
    """

    name: str
    description: str
    arguments: tuple[str, ...] = ()
    """What follows the binary in `ExecStart`, with `HOME` standing for the home directory."""


@dc.dataclass(frozen=True, slots=True)
class LaunchAgent:
    """How launchd is told to keep a release's daemon running.

    Authored here rather than taken out of the archive, which is the opposite call
    to `ReleaseArtifact.unit` beside it and is decided by what upstream publishes.
    syncthing's `etc/linux-systemd/user/syncthing.service` is the same unit its
    distro packages install, so copying it here would be a second copy of a working
    file. Its `etc/macos-launchd/syncthing.plist` is an example: the file names
    `/Users/USERNAME` four times, runs the binary out of `~/bin`, and its own README
    says to edit it and to turn off the browser it opens on every login. Nothing can
    install that as published, which is why Homebrew generates its own rather than
    shipping it.

    Built with `plistlib` for `providers/schedule.py`'s reason: serializing the same
    dict on both sides is what makes `check` an exact comparison rather than a diff
    of whitespace launchd does not care about.
    """

    label: str
    """launchd's name for the job, which is what `launchctl` addresses it by.

    Upstream's own reverse-DNS label, so a machine that still has the Homebrew
    service carries two visibly different jobs rather than one this repo might
    adopt by accident.
    """

    arguments: tuple[str, ...] = ()
    """What follows the binary in `ProgramArguments`.

    The binary itself is not here: it is wherever the install placed it, which is
    the same fact `exec_at` rewrites into the systemd unit for the same reason.
    """


@dc.dataclass(frozen=True, slots=True)
class ReleaseArtifact:
    """One release asset, and how to get a binary out of it."""

    name: str
    archive: Archive
    path: str = ''
    """Where the binary sits inside the archive, when it is not at the root."""

    unit: str = ''
    """A systemd user unit inside the archive, placed under $XDG_CONFIG_HOME/systemd/user.

    A release that ships its own supervision should not need a copy of it kept
    here. syncthing publishes `etc/linux-systemd/user/syncthing.service` — the
    same unit its distro packages install — and moving it off pacman and brew to
    one release everywhere took that packaging with it.

    Unlike `extras`, a declared unit that the archive lacks is a failure. An extra
    is upstream's set, which grows and shrinks release by release; a unit is this
    fleet deciding the tool is supervised, and silently skipping it installs a
    daemon that never runs.

    Linux only, and the asset function decides: syncthing's macOS zip carries the
    same `etc/linux-systemd/` directory, where it means nothing. `AGENTS` is the
    macOS half, and it is a table rather than a field here because what it declares
    does not come out of the archive.
    """

    extras: tuple[str, ...] = ()
    """Other binaries in the same archive, placed beside the first under their own names.

    Each is placed if present and passed over if not. That tolerance is tenv's:
    its set of proxy shims has grown release by release — atmos and terramate
    arrived after the others — so an install that demanded all of them would break
    on the release *before* the one that added a name, and one that demanded a
    fixed subset would silently stop installing whatever came next.
    """

    tree: bool = False
    """The archive installs as a directory under `~/.local`, not as loose binaries.

    neovim alone: `nvim` will not start without the runtime files packaged beside
    it, so `path` is then relative to `~/.local` and what lands in `~/.local/bin`
    is a symlink into the unpacked tree rather than a copy of one file out of it.
    """

    share_links: tuple[str, ...] = ()
    """Directories of a tree, each linked into `~/.local/share` under its own name.

    xcodegen alone. It reads its setting presets from `../share/xcodegen` beside
    the directory it was started from. Foundation may name the link's directory,
    `~/.local/bin`, rather than the tree's `bin`, so the presets are reachable
    from both.
    """


def bare(tag: str) -> str:
    """The version without its leading `v`.

    Most publishers name the asset after the bare version while tagging with the
    `v`, so this appears in most of the functions below and never in the tag.
    """
    return tag.removeprefix('v')


def expand_pattern(pattern: str, version: str, target: Target, *, asset_target: str = '', arch: str = '') -> str:
    """A declared `binary_pattern` filled in for one platform and version.

    The vocabulary the file above rejects, kept for the two sections that can use
    it. That is not a contradiction: the 23 release entries defeated a template
    because each publisher invented its own spelling, while `go_tools` and
    `cargo_packages` are named by GoReleaser and cargo-dist conventions that vary
    within a small fixed set. Where an upstream steps outside it, the declaration
    overrides the piece that differs rather than the whole name — which is what
    `linux_target` and `darwin_target` are.

    `arch` is a parameter because the two sections disagree about what `{arch}`
    means: cargo tools name arm64 assets `aarch64` and Go tools do not. Passing
    the spelling from the caller keeps that a fact about each section rather than
    a branch in here that has to know who is asking.
    """
    # `{target}` is filled before `{arch}`, so a declared target may carry `{arch}`.
    replacements = {
        '{version}': version,
        '{version_num}': version.lstrip('v'),
        '{target}': asset_target,
        '{os}': str(target.os_family),
        '{arch}': arch or str(target.arch),
        '{go_arch}': 'arm64' if target.is_arm else 'amd64',
        '{Os}': 'Darwin' if target.is_darwin else 'Linux',
        '{Arch}': str(target.arch),
        '{os_mac}': 'macOS' if target.is_darwin else 'linux',
        '{Os_mac}': 'macOS' if target.is_darwin else 'Linux',
        '{platform}': 'apple_darwin' if target.is_darwin else 'linux',
    }
    expanded = pattern
    for placeholder, value in replacements.items():
        expanded = expanded.replace(placeholder, value)
    return expanded


# ─────────────────────────────────────────────────────────────────────────────
# The tools
# ─────────────────────────────────────────────────────────────────────────────


def abtop(tag: str, target: Target) -> ReleaseArtifact:
    """cargo-dist's GNU triples, a .tar.xz, and no version in the name."""
    if target.is_darwin:
        triple = 'aarch64-apple-darwin' if target.is_arm else 'x86_64-apple-darwin'
    else:
        triple = 'aarch64-unknown-linux-gnu' if target.is_arm else 'x86_64-unknown-linux-gnu'
    return ReleaseArtifact(f'abtop-{triple}.tar.xz', Archive.TARBALL, path=f'abtop-{triple}/abtop')


def alloy(tag: str, target: Target) -> ReleaseArtifact:
    """A zip holding one binary, named after the asset's own stem."""
    system = 'darwin' if target.is_darwin else 'linux'
    arch = 'arm64' if target.is_arm else 'amd64'
    stem = f'alloy-{system}-{arch}'
    return ReleaseArtifact(f'{stem}.zip', Archive.ZIP, path=stem)


ALLOY_ARGUMENTS = (
    'run',
    f'{HOME}/.config/alloy',
    f'--storage.path={HOME}/.local/state/alloy',
    '--stability.level=public-preview',
    '--disable-reporting',
)
"""One argument list for the unit and the agent, so both platforms run the same daemon.

The config is a directory. Alloy combines every `*.alloy` file directly inside it
into one configuration, so one writer's records arrive as one more file there.

The config's exporter keeps its queue in `otelcol.storage.file`, which Alloy ships
at `public-preview` and refuses to load below that level. The queue lives under
`--storage.path`. `--disable-reporting` stops the usage report Alloy sends Grafana
by default.
"""


def asl_language_server(tag: str, target: Target) -> ReleaseArtifact:
    """One JavaScript bundle for every platform, run by node through its shebang."""
    return ReleaseArtifact(f'asl-language-server-{bare(tag)}.cjs', Archive.RAW)


def atuin(tag: str, target: Target) -> ReleaseArtifact:
    """musl for both architectures, and no darwin spelling: atuin is declared on
    Linux only, which is why the arm target is still a linux triple."""
    triple = 'aarch64-unknown-linux-musl' if target.is_arm else 'x86_64-unknown-linux-musl'
    return ReleaseArtifact(f'atuin-{triple}.tar.gz', Archive.TARBALL, path=f'atuin-{triple}/atuin')


def duckdb(tag: str, target: Target) -> ReleaseArtifact:
    """The one entry here whose architecture is spelled the same on both systems,
    so only the OS stem moves. `osx-universal` is also published and was rejected:
    it is the two binaries in one file, twice the download, to dodge a branch every
    other entry already carries and that `Target` exists to answer."""
    system = 'osx' if target.is_darwin else 'linux'
    arch = 'arm64' if target.is_arm else 'amd64'
    return ReleaseArtifact(f'duckdb-cli-{system}-{arch}.tar.gz', Archive.TARBALL, path='duckdb')


def duf(tag: str, target: Target) -> ReleaseArtifact:
    system = 'darwin' if target.is_darwin else 'linux'
    arch = 'arm64' if target.is_arm else 'x86_64'
    return ReleaseArtifact(f'duf_{bare(tag)}_{system}_{arch}.tar.gz', Archive.TARBALL, path='duf')


def fzf(tag: str, target: Target) -> ReleaseArtifact:
    """Go's `amd64` and `arm64`, after the OS word.

    Its `fzf-tmux` companion is declared in `COMPANIONS` rather than here, because
    it is not part of the release this names.
    """
    system = 'darwin' if target.is_darwin else 'linux'
    arch = 'arm64' if target.is_arm else 'amd64'
    return ReleaseArtifact(f'fzf-{bare(tag)}-{system}_{arch}.tar.gz', Archive.TARBALL, path='fzf')


def gh(tag: str, target: Target) -> ReleaseArtifact:
    """A tarball on Linux and a zip on macOS, each nesting `bin/gh` under the asset's stem."""
    arch = 'arm64' if target.is_arm else 'amd64'
    stem = f'gh_{bare(tag)}_{"macOS" if target.is_darwin else "linux"}_{arch}'
    if target.is_darwin:
        return ReleaseArtifact(f'{stem}.zip', Archive.ZIP, path=f'{stem}/bin/gh')
    return ReleaseArtifact(f'{stem}.tar.gz', Archive.TARBALL, path=f'{stem}/bin/gh')


def gh_dash(tag: str, target: Target) -> ReleaseArtifact:
    """The tag whole, `v` included, which is unusual enough to be the reason this
    docstring exists — `bare` appears in most of the functions here and would
    name an asset the release does not publish."""
    system = 'darwin' if target.is_darwin else 'linux'
    arch = 'arm64' if target.is_arm else 'amd64'
    return ReleaseArtifact(f'gh-dash_{tag}_{system}-{arch}', Archive.RAW)


def git_delta(tag: str, target: Target) -> ReleaseArtifact:
    """GNU triples with no `v` anywhere, and the binary under the asset's stem,
    which is where `cargo binstall` cannot find it. Linux only: no x86_64 macOS
    build is published, so a Mac keeps the crate."""
    triple = 'aarch64-unknown-linux-gnu' if target.is_arm else 'x86_64-unknown-linux-gnu'
    stem = f'delta-{tag}-{triple}'
    return ReleaseArtifact(f'{stem}.tar.gz', Archive.TARBALL, path=f'{stem}/delta')


def hadolint(tag: str, target: Target) -> ReleaseArtifact:
    """Ships the binary itself, with `macos` for the OS and `x86_64` for Intel."""
    if target.is_darwin:
        suffix = 'macos-arm64' if target.is_arm else 'macos-x86_64'
    else:
        suffix = 'linux-arm64' if target.is_arm else 'linux-x86_64'
    return ReleaseArtifact(f'hadolint-{suffix}', Archive.RAW)


def just(tag: str, target: Target) -> ReleaseArtifact:
    """Named after the tag as published, `v` and all — unlike almost every other."""
    if target.is_darwin:
        triple = 'aarch64-apple-darwin' if target.is_arm else 'x86_64-apple-darwin'
    else:
        triple = 'aarch64-unknown-linux-musl' if target.is_arm else 'x86_64-unknown-linux-musl'
    return ReleaseArtifact(f'just-{tag}-{triple}.tar.gz', Archive.TARBALL, path='just')


def kustomize(tag: str, target: Target) -> ReleaseArtifact:
    """The tag carries a `kustomize/` prefix the asset drops, while the asset always
    spells the version with its `v`, whichever way the tag arrives."""
    version = bare(tag.rsplit('/', 1)[-1])
    os_name = 'darwin' if target.is_darwin else 'linux'
    arch = 'arm64' if target.is_arm else 'amd64'
    return ReleaseArtifact(f'kustomize_v{version}_{os_name}_{arch}.tar.gz', Archive.TARBALL, path='kustomize')


def lazygit(tag: str, target: Target) -> ReleaseArtifact:
    """Lowercase `linux_x86_64`. It was fetched as `Linux_x86_64` for a while and
    downloaded fine, because GitHub resolves asset paths case-insensitively —
    which then missed the checksum entry recorded under the real name."""
    system = 'darwin' if target.is_darwin else 'linux'
    arch = 'arm64' if target.is_arm else 'x86_64'
    return ReleaseArtifact(f'lazygit_{bare(tag)}_{system}_{arch}.tar.gz', Archive.TARBALL, path='lazygit')


def mermaid_ascii(tag: str, target: Target) -> ReleaseArtifact:
    """goreleaser's uname spellings, `Linux_x86_64` and `Darwin_arm64`, with no
    version in the name and the binary at the tarball's root."""
    system = 'Darwin' if target.is_darwin else 'Linux'
    arch = 'arm64' if target.is_arm else 'x86_64'
    return ReleaseArtifact(f'mermaid-ascii_{system}_{arch}.tar.gz', Archive.TARBALL, path='mermaid-ascii')


def minikube(tag: str, target: Target) -> ReleaseArtifact:
    """The binary itself, named for the OS and Go's arch, with a `.sha256` beside it."""
    system = 'darwin' if target.is_darwin else 'linux'
    arch = 'arm64' if target.is_arm else 'amd64'
    return ReleaseArtifact(f'minikube-{system}-{arch}', Archive.RAW)


def neovim(tag: str, target: Target) -> ReleaseArtifact:
    """Installs a tree rather than a binary: `bin/nvim` plus its runtime."""
    system = 'macos' if target.is_darwin else 'linux'
    stem = f'nvim-{system}-{"arm64" if target.is_arm else "x86_64"}'
    return ReleaseArtifact(f'{stem}.tar.gz', Archive.TARBALL, path=f'{stem}/bin/nvim', tree=True)


def ntfy(tag: str, target: Target) -> ReleaseArtifact:
    """One universal `darwin_all` asset, so darwin is the only entry here that does
    not branch on `is_arm` — an Apple Silicon box and an Intel one fetch the same
    file. Linux still splits, and the binary sits under a stem directory.
    """
    suffix = 'darwin_all' if target.is_darwin else ('linux_arm64' if target.is_arm else 'linux_amd64')
    stem = f'ntfy_{bare(tag)}_{suffix}'
    return ReleaseArtifact(f'{stem}.tar.gz', Archive.TARBALL, path=f'{stem}/ntfy')


def shellcheck(tag: str, target: Target) -> ReleaseArtifact:
    """`aarch64` where everything else says arm64, dots where everything else
    says dashes, and the only `.tar.xz` in the set."""
    system = 'darwin' if target.is_darwin else 'linux'
    suffix = f'{system}.{"aarch64" if target.is_arm else "x86_64"}'
    return ReleaseArtifact(f'shellcheck-{tag}.{suffix}.tar.xz', Archive.TARBALL, path=f'shellcheck-{tag}/shellcheck')


def syncthing(tag: str, target: Target) -> ReleaseArtifact:
    """Two archive formats from one project, and three files named `syncthing`.

    macOS ships `.zip` where Linux ships `.tar.gz`, so the archive kind branches
    with the platform rather than being a property of the tool. The stem keeps the
    tag's `v`, unlike most entries here.

    `path` is exact because the archive also carries `etc/freebsd-rc/syncthing` and
    `etc/firewall-ufw/syncthing` — an rc script and a ufw profile. Matching on
    basename installs a shell script as the binary.
    """
    system = 'macos' if target.is_darwin else 'linux'
    arch = 'arm64' if target.is_arm else 'amd64'
    stem = f'syncthing-{system}-{arch}-{tag}'
    if target.is_darwin:
        return ReleaseArtifact(f'{stem}.zip', Archive.ZIP, path=f'{stem}/syncthing')
    return ReleaseArtifact(
        f'{stem}.tar.gz',
        Archive.TARBALL,
        path=f'{stem}/syncthing',
        unit=f'{stem}/etc/linux-systemd/user/syncthing.service',
    )


TENV_PROXIES = ('terraform', 'tofu', 'terragrunt', 'terramate', 'atmos', 'tf')
"""The shims tenv ships beside itself, each dispatching to the version it manages.

`terraform` on PATH being one of these is the whole point of installing tenv: it
is what makes a `.terraform-version` file decide which binary runs.
"""


def taplo(tag: str, target: Target) -> ReleaseArtifact:
    """The OS word then the CPU, and a bare gzip like tree-sitter's."""
    os_name = 'darwin' if target.is_darwin else 'linux'
    arch = 'aarch64' if target.is_arm else 'x86_64'
    return ReleaseArtifact(f'taplo-{os_name}-{arch}.gz', Archive.GZIP)


def tenv(tag: str, target: Target) -> ReleaseArtifact:
    """Keeps the `v` in the asset name, and capitalizes the platform."""
    platform_name = 'Darwin' if target.is_darwin else 'Linux'
    arch = 'arm64' if target.is_arm else 'x86_64'
    return ReleaseArtifact(f'tenv_{tag}_{platform_name}_{arch}.tar.gz', Archive.TARBALL, path='tenv', extras=TENV_PROXIES)


def terraformer(tag: str, target: Target) -> ReleaseArtifact:
    """`all` is the provider bundle; the per-provider builds are not what is declared."""
    system = 'darwin' if target.is_darwin else 'linux'
    arch = 'arm64' if target.is_arm else 'amd64'
    return ReleaseArtifact(f'terraformer-all-{system}-{arch}', Archive.RAW)


def tflint(tag: str, target: Target) -> ReleaseArtifact:
    """The asset carries no version at all, so the tag appears only in the path."""
    system = 'darwin' if target.is_darwin else 'linux'
    arch = 'arm64' if target.is_arm else 'amd64'
    return ReleaseArtifact(f'tflint_{system}_{arch}.zip', Archive.ZIP, path='tflint')


def tree_sitter(tag: str, target: Target) -> ReleaseArtifact:
    """`x64`, not `x86_64` or `amd64`, and a bare gzip rather than a tarball."""
    system = 'macos' if target.is_darwin else 'linux'
    arch = 'arm64' if target.is_arm else 'x64'
    return ReleaseArtifact(f'tree-sitter-{system}-{arch}.gz', Archive.GZIP)


def trivy(tag: str, target: Target) -> ReleaseArtifact:
    """`macOS-ARM64` and `Linux-64bit`: capitalization and a bit-width, unique here."""
    system = 'macOS' if target.is_darwin else 'Linux'
    suffix = f'{system}-{"ARM64" if target.is_arm else "64bit"}'
    return ReleaseArtifact(f'trivy_{bare(tag)}_{suffix}.tar.gz', Archive.TARBALL, path='trivy')


def win32yank(tag: str, target: Target) -> ReleaseArtifact:
    """One asset for every target, because it is a Windows binary reached from WSL."""
    return ReleaseArtifact('win32yank-x64.zip', Archive.ZIP, path='win32yank.exe')


def xcodegen(tag: str, target: Target) -> ReleaseArtifact:
    """One universal macOS zip: `bin/xcodegen` beside the setting presets it reads from `share/xcodegen`."""
    return ReleaseArtifact('xcodegen.zip', Archive.ZIP, path='xcodegen/bin/xcodegen', tree=True, share_links=('xcodegen/share/xcodegen',))


def yazi(tag: str, target: Target) -> ReleaseArtifact:
    """GNU triples like `just`, but a zip, and gnu rather than musl on Linux.

    `ya` is yazi's own package manager and ships beside the binary, but nothing
    here calls it: the plugins are declared in `packages.yml` under
    `yazi_plugins` and cloned by the plugins resource, four stages later. `ya pkg
    add` ran from this install once, six stages before the symlink pass, and
    wrote its state file to a path this repo also deployed to.
    """
    if target.is_darwin:
        triple = 'aarch64-apple-darwin' if target.is_arm else 'x86_64-apple-darwin'
    else:
        triple = 'aarch64-unknown-linux-gnu' if target.is_arm else 'x86_64-unknown-linux-gnu'
    return ReleaseArtifact(f'yazi-{triple}.zip', Archive.ZIP, path=f'yazi-{triple}/yazi', extras=(f'yazi-{triple}/ya',))


def yq(tag: str, target: Target) -> ReleaseArtifact:
    """Go arch, a bare binary, and the one release publishing a checksums file its
    own asset cannot be found in — see `PUBLISHES_NO_CHECKSUM` in the corpus test."""
    arch = 'arm64' if target.is_arm else 'amd64'
    os_name = 'darwin' if target.is_darwin else 'linux'
    return ReleaseArtifact(f'yq_{os_name}_{arch}', Archive.RAW)


def zk(tag: str, target: Target) -> ReleaseArtifact:
    """Spells the same CPU two ways depending on the OS — `x86_64` on macOS and
    `amd64` on Linux. This is the entry that defeats a flat placeholder outright."""
    if target.is_darwin:
        platform_name, arch = 'macos', ('arm64' if target.is_arm else 'x86_64')
    else:
        platform_name, arch = 'linux', ('arm64' if target.is_arm else 'amd64')
    return ReleaseArtifact(f'zk-{tag}-{platform_name}-{arch}.tar.gz', Archive.TARBALL, path='zk')


def go_release_cli(binary: str) -> Callable[[str, Target], ReleaseArtifact]:
    """A goreleaser build, with the binary at the tarball's root.

    A data CLI's tag carries a `cli/` prefix because the same repo releases an API
    and a web app, so the version in the asset name is the tag with any prefix and
    the `v` both removed.
    """

    def build(tag: str, target: Target) -> ReleaseArtifact:
        version = bare(tag.rsplit('/', 1)[-1])
        os_name = 'darwin' if target.is_darwin else 'linux'
        arch = 'arm64' if target.is_arm else 'amd64'
        return ReleaseArtifact(f'{binary}_{version}_{os_name}_{arch}.tar.gz', Archive.TARBALL, path=binary)

    return build


ASSETS: dict[str, Callable[[str, Target], ReleaseArtifact]] = {
    'abtop': abtop,
    'alloy': alloy,
    'asl-language-server': asl_language_server,
    'atuin': atuin,
    'calendarboard': go_release_cli('calendarboard'),
    'content-library': go_release_cli('content-library'),
    'dectl-tui': go_release_cli('dectl-tui'),
    'doit': go_release_cli('doit'),
    'duckdb': duckdb,
    'duf': duf,
    'fzf': fzf,
    'gh': gh,
    'gh-dash': gh_dash,
    'git-delta': git_delta,
    'hadolint': hadolint,
    'just': just,
    'kustomize': kustomize,
    'lazygit': lazygit,
    'learning': go_release_cli('learning'),
    'life': go_release_cli('life'),
    'mermaid-ascii': mermaid_ascii,
    'minikube': minikube,
    'meso': go_release_cli('meso'),
    'neovim': neovim,
    'nomad': go_release_cli('nomad'),
    'ntfy': ntfy,
    'producer': go_release_cli('producer'),
    'psyche': go_release_cli('psyche'),
    'shellcheck': shellcheck,
    'slate': go_release_cli('slate'),
    'start-claude': go_release_cli('start-claude'),
    'syncthing': syncthing,
    'taplo': taplo,
    'tenv': tenv,
    'ypl': go_release_cli('ypl'),
    'terraformer': terraformer,
    'tflint': tflint,
    'tree-sitter': tree_sitter,
    'trivy': trivy,
    'tuidrive': go_release_cli('tuidrive'),
    'weatherboard': go_release_cli('weatherboard'),
    'win32yank': win32yank,
    'xcodegen': xcodegen,
    'yazi': yazi,
    'yq': yq,
    'zk': zk,
}
"""Keyed by the `packages.yml` entry name, which is what a manifest declares.

`tests/install/test_release_urls.py` asserts this covers every declared release
and that each function names the asset the release actually publishes.
"""

COMPANIONS: dict[str, tuple[Companion, ...]] = {
    'fzf': (Companion('fzf-tmux', 'https://raw.githubusercontent.com/junegunn/fzf/{tag}/bin/fzf-tmux'),),
}
"""Files that ship *with* a tool without being in its release, by entry name.

Its own table rather than a field on `ReleaseArtifact`, because a companion is not part of
the release the asset function describes and does not depend on the tag or the
target the way an asset name does. Separating them is what makes a companion
*observable*: `dotfiles check` can ask what fzf owes without resolving a release,
where reading it off a `ReleaseArtifact` needed a tag and therefore a network call.

Nothing else on disk says a companion is owed, which is why reading it from here
is what lets `check` see one is gone: fzf installs cleanly without `fzf-tmux` and
the tmux popup binding then silently does nothing, surfacing days later at a
keystroke rather than in any verdict.
"""

AGENTS: dict[str, LaunchAgent] = {
    'alloy': LaunchAgent('com.grafana.alloy', ALLOY_ARGUMENTS),
    'syncthing': LaunchAgent('net.syncthing.syncthing', ('serve', '--no-browser', '--no-restart')),
}
"""Which tools launchd supervises on a Mac, by entry name.

The arguments are the systemd unit's, so one release is supervised the same way on
both platforms: `--no-restart` makes syncthing exit rather than restart itself, and
the supervisor is then the only thing deciding when it comes back — `KeepAlive`
here, `Restart=on-failure` there. `--no-browser` because a daemon loaded at login
must not open one.

Keyed by entry name and off `ReleaseArtifact` for `COMPANIONS`' reason, which is
the whole argument for a second table: an asset is named from a tag and a target,
so reading a fact off one costs a release lookup and therefore a network call.
`check` asks what a machine owes without either.
"""

UNITS: dict[str, UserUnit] = {
    'alloy': UserUnit('alloy.service', 'Grafana Alloy, an OpenTelemetry Collector', ALLOY_ARGUMENTS),
}
"""Which tools systemd supervises from a unit authored here, by entry name.

Keyed off `ReleaseArtifact` for `AGENTS`' reason. An entry is in this table or
names its archive's unit, never both.
"""


def asset_url(repo: str, tag: str, asset: ReleaseArtifact) -> str:
    """The browser download URL. Private repos need the asset-id endpoint instead,
    which `github_release.download_asset` falls back to on its own."""
    return f'https://github.com/{repo}/releases/download/{tag}/{asset.name}'
