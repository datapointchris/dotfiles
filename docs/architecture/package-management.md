# Package Management Architecture

**Purpose**: Unified strategy for installing and managing CLI tools across all platforms

## Latest versions and one binary name beat package-manager convenience

Ubuntu LTS and its peers ship conservative versions, often 6-12 months behind
upstream. Neovim plugins are the first thing that breaks against a stale editor.
Ubuntu also renames binaries that collide with existing Debian packages, so `bat`
arrives as `batcat` and `fd` as `fdfind`. Cargo-binstall and GitHub releases put
one version and one name on macOS and Linux, in user space, with no sudo.

## Three install tiers, ordered by how much the version matters

### Tier 1: GitHub Releases (Latest Stable)

Pre-built binaries, into `~/.local/bin` or `~/.local/<tool-name>/`. Read the
roster with `dotfiles packages list --source github_releases`.

Default to a system package. Move a tool here only for a reason. The reasons
that hold up:

- Releases come faster than the package managers ship them. "Frequent" means the
  tool is actively evolving, not just patching.
- It is security tooling. `trivy` releases monthly, and a lagging vulnerability
  database means missed CVEs. That is the strongest case in the list.
- The binary is self-contained, so the distro's dependency handling gains
  nothing.
- The same version is wanted on macOS and Linux at once.

The inverse test names the tool that should *not* be here. `mkcert` last
released in 2022, ships as 1.4.4 in every package manager, and is
feature-complete. A GitHub-release installer for it would be a hand-maintained
version pin replacing something the OS updates for free.

### Tier 2: cargo-binstall (Rust Ecosystem)

Rust CLI tools, into `~/.local/share/cargo/bin`. `cargo-binstall` downloads the release
binary the project already published, where `cargo install` compiles the same
code from source. That is the whole reason it is the default here.

An entry names its asset without asking the network, which is what lets these
tools go into an offline bundle. Online, binstall is handed the same name as its
download URL, so both channels install the same file. The fields that do it are
`CargoPackage` in `src/dotfiles/catalog.py`.

**A Rust CLI needs no Rust toolchain, so a box gets rustup only where it names
`rust` under `runtimes`.** The provider runs the `cargo-binstall` binary rather
than `cargo binstall`, so no `cargo` has to exist. A fresh stable toolchain
(rustc 1.101.0) measured 1.6 GB in `RUSTUP_HOME` with `du -sh` on 2026-12-25, and
a box that installs Rust CLIs but never writes Rust has no use for it. Only a box
that writes Rust or compiles a crate needs it, so the tool set for those boxes
names it. A planned `rust-analyzer` also plans rustup, since it is a component of
rustup's stable toolchain.

Where no `cargo` is on PATH, binstall runs with its compile strategy off. A crate
with no published binary for the target then fails with exit 94 and says so,
rather than compiling for minutes and leaving a binary that `cargo-binstall` names
as installed from source. Such a crate belongs on a box that names the toolchain,
or in `system_packages`.

Every other box plans the rust row as `rust-toolchain/left-behind`. Its apply
removes what rustup put in this repo's tool homes: `RUSTUP_HOME`, rustup's `env`
script, and rustup with each proxy that is the same file as it. Every Rust CLI
and `.crates.toml` stay, which is why the removal never runs `rustup self
uninstall`: that deletes all of `CARGO_HOME`. A rustup that a package manager
installed elsewhere is left alone. *Rejected:* gating rustup on `cargo_packages`,
which put the whole toolchain on every box that installs one Rust CLI.

### Tier 3: System Package Managers (Stable)

apt, pacman, brew and MacPorts, at the lowest PATH priority. Use them for
system utilities whose version does not matter, and for anything dragging large
multimedia or compiled dependencies behind it. Read the roster with
`dotfiles packages list --source system_packages`.

#### Intel Macs take their formulas from MacPorts, with brew kept for casks

Homebrew builds no new bottles for Intel Macs. Every formula upgrade there
becomes a source build. When one stops halfway, the binaries linked against it
lose their libraries. MacPorts still publishes Intel binaries for the current
macOS releases. So when a profile names the `port` manager, each
`system_packages` row installs from its `port:` column. Its installer family is
`port`, `cask` and `mas`. brew stays on the box for casks alone, because
MacPorts carries no GUI app bundles. The cask bootstrap registers the taps, since
no formula install runs on that box to do it.

A row with no `port:` name is skipped on such a box. Some rows have no port at
all, and some have a port that fails every build on the Intel builder. Each such
row carries a comment saying which. Keeping brew in the family as a fallback was
rejected. It would put the whole-manager `brew upgrade` back into every run, and
brew has no Intel bottle for any of these tools.

A MacPorts Mac that wants one of them names another source in its profile:

| Tool | Source on a MacPorts Mac | Why that source |
| --- | --- | --- |
| minikube | `github_releases`, with `supersedes` naming brew's copy | Its releases publish a darwin build with a checksum |
| borders | a `custom_installers` row that builds the latest tag with `make` | JankyBorders publishes no binary, and Homebrew's tap builds it the same way |
| mas | a `custom_installers` row that builds the latest tag with `swift build` | mas 7 declares Swift tools 6.2, and Intel's command line tools stop at Swift 6.1 |
| media-control | a `custom_installers` row that builds the latest tag with cmake into `~/.local` | It publishes no binary. Its script finds its framework from where it starts, so a symlinked binary cannot run |

The `cmake` row names only its port. Only a MacPorts Mac builds media-control, so
no other box installs cmake for it.

mas builds with swift.org's toolchain. `runtimes.swift` pins its release. Planning
the mas row plans the toolchain too. The package installs into
`~/Library/Developer/Toolchains` with no sudo. The install refuses a package
unless swift.org's team signed it and Apple notarized it. The build still names
the command line tools' SDK, because `xcrun` ignores `TOOLCHAINS` when no Xcode is
installed. The pin is 6.4.4, the Swift that Xcode 27's command line tools ship,
read with `swift --version` on such a Mac in December 2026. It moves with Xcode,
so swift-format and the compiler are one release on a Mac and on a Linux box. A
Linux box takes the same row, as the section on Swift's Linux toolchain says.
mas's own release `.pkg`
was rejected, because it is unsigned, publishes no checksum and installs into
brew's `/usr/local/bin`.

The App Store rows run in the `system` resource, before any custom installer. On
a Mac rebuilt from nothing, the first apply fails each app because mas is absent.
That apply then builds mas, so the second apply installs the apps.

Darwin detection asks for `port` before `brew`. A MacPorts Mac still has brew
installed, so asking brew first would report the profile's manager as wrong.

MacPorts installs versioned tools such as `kubectl-1.38` and `ruby40` without
their plain command. Its `port select` groups choose which one `kubectl` or
`ruby` names. The `port-selections` step in `install/system.yml` selects an
option only where the group has nothing chosen. The option also has to belong to a
requested port, or carry a requested port's name. PostgreSQL needs the name,
because a separate `postgresql_select-18` port owns its option's file. That leaves
a dependency's option unselected, such as the Python that another port needs.
A table of port to option was rejected, because it would drift with each version
bump.

`port outdated` reads the local ports tree. Only a `selfupdate` refreshes that
tree. The refresh before each install runs it, as brew refreshes its tap clone.
`port-maintenance` in `shell/pkg/port/` runs it by hand with the upgrade and the
cleanup. MacPorts itself installs from the release `.pkg` for the box's macOS
major. The bootstrap checks it against GitHub's published sha256 digest, because
the release's own checksum file lists no sha256.

#### A profile takes every system package or none

A profile's `system_packages: true` installs every `system_packages` row that the
box's package manager carries, and a profile without it installs none. No
smaller tier exists, because every box that applies this repo is a desk.

## Shell plugin load order lives in `.zshrc`, not in a tool set

ZSH plugins that need sourcing directly are git-cloned into
`~/.config/zsh/plugins/` by `src/dotfiles/resources/plugins.py`.

`zsh-syntax-highlighting` must be sourced last so it can wrap every widget the
other plugins define. `zsh-vi-mode` overwrites the whole keymap when it
initializes, which is why every other keybinding is re-applied from
`zvm_after_init`.

## Installation Location Strategy

Every install method writes to its own directory, and PATH order decides which
copy wins. User-installed tools outrank system ones, and each ecosystem keeps its
own prefix.

**A declared tool is measured in its own provider's directory, not by name on
PATH.** `evidence.in_provider_dir` is where that happens, and the two questions
come apart wherever another manager ships the same tool: a `cargo_packages` entry
answering from `/usr/local/bin` is a brew formula somebody installed, not a
declaration this repo has ever satisfied. Such an entry reads `missing` and the
row names the copy that does answer, so a machine whose `rg --version` works is
never reported as simply lacking it.

**PATH is built in two places, and they are not the same order.** `.zshenv` sets
a base every shell gets, including non-interactive ones. Interactive shells then
run `.zshrc`, which rebuilds the front of PATH with `add_path`. **`add_path`
prepends, so the last call wins** — the list there is written deliberately
backwards, system directories first and user ones last. Add a new entry at the
wrong end and everything below it shadows it.

Read the current answer rather than a copy of it:

```sh
echo $PATH | tr ':' '\n'
```

**The `bat`/`batcat` split is a naming problem, not a version one.** Nothing that
calls `bat` finds `batcat`, so config and scripts would need per-platform
branching. Installing both through `cargo binstall` sidesteps it entirely — one
name on every platform, which is why they are `cargo_packages` and not
`system_packages`.

## Neovim ships a bundle, so the tree is what gets installed

The `nvim` binary resolves its runtime files relative to its own location, at
`../share/nvim/runtime/`. Moving the binary alone into `~/.local/bin/` therefore
sends it looking in `~/.local/share/nvim/runtime/`, and it fails with "runtime
files not found". The whole extracted tree lands in `~/.local/nvim-linux-x86_64/`
and only the binary is symlinked onto PATH, which keeps the relative path intact.
`src/dotfiles/providers/releases.py` declares that with `tree=True`.

## Swift's Linux toolchain unpacks whole under `~/.local/lib`, with its ncurses gap closed inside the tree

A Linux box that names the `swift-linux-toolchain` tool set takes `runtimes.swift`
as swift.org's signed archive for its distribution. The tree lands in
`~/.local/lib/swift`, and only `swift`, `swiftc` and `sourcekit-lsp` link into
`~/.local/bin`. Its own clang and lld stay off PATH, so they never shadow the
system's. The driver finds `swift format` and `swift test` beside its resolved
path, so the links are enough. `src/dotfiles/providers/toolchain.py` holds which
archive each distribution takes.

swift.org builds nothing for Arch, so Arch takes the Ubuntu 24.04 archive. On
Arch it lacks these libraries:

| Missing | Who needs it | How the install meets it |
| --- | --- | --- |
| `libncurses.so.6` | the driver, SwiftPM and `sourcekit-lsp` | a link to the wide library inside `usr/lib/swift/linux`, which their RUNPATH searches |
| `libform.so.6`, `libpanel.so.6` | lldb alone | a link to the wide library inside `usr/lib/swift/linux`, which their RUNPATH searches |
| `libxml2.so.2` | lld, and through FoundationXML SwiftPM (`swift build`, `swift test`, `swift package`) and `sourcekit-lsp` | the `libxml2-legacy` system package |

Debian 13 lacks only the narrow ncurses names, and the same links close that.
Arch's libxml2 2.15 is `libxml2.so.16`, and only the system package can supply
`.so.2`. A profile takes every system package or none, so each Arch box that
takes them gets `libxml2-legacy`, whether or not it builds Swift.

*Option rejected:* the UBI 10 archive, which the AUR's `swift-bin` packages. It
needs the same two fixes, and differs only in lldb's libedit, which no hook or
test reaches.

*Option rejected:* `patchelf --replace-needed`, as `swift-bin` does. It rewrites
binaries off the internet after their signature was checked, and adds a system
package.

*Option rejected:* links in `/usr/lib`, as `swiftly-bin` does, and Debian's
`libncurses6`. Each needs root, while links inside the tree need none.

## Currency is asked only of the tools that can answer it

**Go, cargo, release, custom-installer and git uv entries carry currency; npm and
PyPI do not.** That is not an inconsistency to even up. `go install @latest` and
`cargo binstall` *are* the upgrade and nothing else moves them, so being behind
the repo the declaration names is drift `plan` reports. npm and PyPI decide what
latest means and upgrade in bulk, so asking per package is asking their own
question back.

**An npm row naming a `lockfile` is measured against that lock instead.** `npm
install -g` pins the top package and resolves every dependency fresh on each
machine. A tool that runs over personal files then runs an uncommitted tree. A locked row installs into `~/.local/share/npm-locked/<name>/` with
`npm ci --ignore-scripts`, and links its command into `~/.local/bin`. The install
writes the lock's sha256 beside the tree once `npm ci` succeeds. A row whose
committed lock no longer matches that digest reads `stale`, so a bump is one
commit to the lock and the next apply installs it.

**A uv tool naming an index is measured against that index.** The index is one
these tools publish to, so no registry above it decides when they move. Its
project page lists every file with its version, and the newest final release is
the answer.

**A uv tool whose receipt names another source than its row is stale.** A machine
still holding a git install of a tool its row now takes from an index, or from
PyPI, is moved there by a reinstall. A PyPI row is held only against a git or
path source, because uv also records an index a config file supplied.

**A cargo package is measured against crates.io, not its repo.** The registry is
what `cargo binstall` resolves from, and it trails any project that tags ahead of
publishing there. Comparing against the tag in that window reports drift `apply`
cannot close. The repo names only the release asset binstall downloads.

An offline bundle stages that same crates.io version. Offline, the bundle row is
the upstream the check compares against. A row at a tag ahead of the crate reads
as stale on every apply when the binary prints the crate's version, as sd's
`v1.1.0` asset prints `sd 1.0.0`.

**A Go tool that names no release is measured against the module proxy.** `go
install @latest` resolves through the proxy, so its highest listed release is what
`apply` installs. A Go tool that names a `github_repo` stays measured against that
release, because its asset is what an offline bundle stages. No bundle stages a
tool without one, so an offline run leaves it unmeasured rather than guessing.

An entry that cannot be asked declares so rather than being probed and hoped for.
Which clauses have to hold, and the GUI whose probe blocked three `dotfiles plan`
runs on its own event loop, are `has_currency` in
`src/dotfiles/resources/packages.py`.

## Implementation

### Single Source of Truth: packages.yml

All package versions, repositories, and configurations are centralized in
`install/packages.yml`. This repo once maintained both a Brewfile and
packages.yml, which guaranteed drift — the migration found ~70 duplicate packages
and tools that existed in one list but not the other. Lesson: if two lists
describe the same things, one of them is wrong.

**Every installation type is catalogd, including custom installers.** There is
no auto-detection anywhere: `install.sh`, `dotfiles apply` and
`src/dotfiles/create_bundle.py` all drive from the corresponding packages.yml
section rather than listing directories. An entry nothing can install is a hard
error, and the reverse — an installer function nothing declares — is asserted by
`tests/install/`.

Read the file for the entries; the header comment on each section states what its
fields mean.

### Version constraints

**Latest is the default.** An entry that declares no constraint installs whatever
upstream calls newest, and almost every entry declares none.

Constraint values are **bare versions, never tags and never operators**: `0.56.0`,
not `v0.56.0`, `cli/v0.9.0` or `>=0.56.0`. The same release is spelled three
different ways across this catalog, so resolving a version to a tag is the
resolver's job rather than the declaration's.

| key | means | resolver behavior |
| --- | --- | --- |
| `version` | install exactly this | resolve to this release; never report OUTDATED |
| `min_version` | floor | a resolved version below it is an issue, not drift |
| `max_version` | ceiling | resolve to the newest release at or below it |

All three absent means latest. `version` excludes the other two, and
`min_version` must not exceed `max_version`. The case the keys cannot express,
"anything but this one broken release", is covered by holding `max_version`
below it.

*Rejected:* a constraint expression such as `>=1.2,<2.0`. Versions across the
catalog are neither PEP 440 nor consistent semver, so an expression parser over
them would need a second comparator. Three keys map one-to-one onto three
resolver behaviors over the one comparator in `versions.py`.

A profile overrides one entry's constraints by listing it as a mapping,
`- {name: lazygit, max_version: "0.63.0"}`, under the same rules. Why that replaces
the row's constraints rather than merging with them is `Subscription.constraints`
in `src/dotfiles/machine.py`.

Why a section whose provider honors none of the keys refuses them outright is
the `Entry` docstring in `src/dotfiles/catalog.py`. Why an offline run reads the
bundle before any constraint resolves is `resolve_tag` in
`src/dotfiles/providers/ghrelease.py`.

### Drift Detection

`dotfiles tool-sets check` asks whether `packages.yml`, base's tool sets and
what can install them still agree. It runs on every commit via pre-commit. Which
questions it asks, and why each is a relationship no single file can answer about
itself, are the module docstring in `src/dotfiles/validate.py`.

**`dotfiles plan` is the machine-side counterpart** and is deliberately a separate
command. This one compares the repo against itself and runs on every commit;
`plan` compares *this machine* against what its profile declares, and a box
part-way through a rollout is not a repo defect that should fail a commit.
`dotfiles check` asks the third question — whether anything is actually wrong —
and a machine merely behind on versions answers no.

Evidence that a declared item is installed is the provider's own, in
`src/dotfiles/evidence.py`. Two fields on the declaration are the editor's job
there. Declare `command` where the binary name differs from the entry name
(`markdownlint-cli` → `markdownlint`, `awscli` → `aws`). Declare `installed_path`
for an entry that PATH cannot answer for. `bashselfupdate` is a sourced library,
and `rust-analyzer` sits behind a rustup proxy that is on PATH without it.
Without those, an installed tool reads as missing forever, which is the failure
mode that makes a checker get ignored.

### Every section installs through a provider, never a script

`eza -1 src/dotfiles/providers/` is the roster, and `install/packages.yml`'s header
comment maps each section to its install method. A provider is a module rather
than one line in a registry because some carry a precondition the runtime does
not — cargo-binstall itself, and npm's prefix. See
[GitHub Releases](github-releases.md) and
[Custom Installers](custom-installers.md).

What is left in `install/common/lib/` is the bash that a human still runs by hand.
Its README says why each file is there, which is the part a reader cannot recover
from the code.

### Main Installation Flow

`install.sh` is a POSIX bootstrap whose only job is reaching the CLI. It stops
once the package is installed and prints the `dotfiles apply` that installs the
machine. What that apply does is the whole plan, sorted by `plan.Stage`, whose
order is a dependency chain rather than a listing.

## Related Documents

- [Shell Libraries](shell-libraries.md) - The libraries installers source
- [Task Reference](../reference/tools/tasks.md) - How the Taskfile is organized
- [App Installation Patterns](../learnings/app-installation-patterns.md) - Go apps vs shell scripts
- [Resilient Installation Patterns](../learnings/resilient-installation-patterns.md) - Failure isolation and re-runnability
