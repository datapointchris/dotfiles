# cargo-binstall Falls Back to Compiling Only Where a cargo Exists

## Problem

`cargo-binstall` tries three sources in order — `crate-meta-data`,
`quick-install`, `compile`. The last is a source build, and it used to be taken
**silently**: no error, no output, just a long pause that could not be told from a
deadlock. `providers/cargo.py` streams the call, so binstall's own `will be
installed from source` and `Compiling` lines reach the screen.

The build needs `cargo`, which only a box that names `rust` under `runtimes` has.
Everywhere else `cargo.from_binstall` passes `--disable-strategies compile`, and a
crate with no binary for the target fails at once with exit 94:

```text
ERROR Fatal error:
  × For crate cowsay: Fallback to cargo-install is disabled
  ╰─▶ Fallback to cargo-install is disabled
```

On a box with the toolchain, a compiled crate still converges the machine. Slow
is not broken. Where upstream publishes no binary for the target, the build is
the price, and a second declaration for one platform costs more than the build
does.

**A compiled crate can be a different program.** StyLua's crate builds without the
LuaJIT syntax its release binary carries, so a source-built StyLua refuses a `goto`
label that Neovim runs:

```text
error parsing:
 - unexpected token `continue` (2:23 to 2:31), unexpected expression when looking for a statement
```

**A source build also breaks the offline bundle.** The bundler caches a binary
upstream published, so a crate with nothing to cache cannot ride along, and a
firewalled box with no toolchain cannot install it at all. `tokei` is that case, which is why it sits in
`system_packages`: it stopped attaching release binaries after `v13.0.0-alpha.0`
and its stable tags carry zero assets.

## Solution

binstall guesses asset names from the crate name, so it misses `fnm-linux.zip`,
`stylua-linux-x86_64.zip`, and `fd-v10.5.0-…` for the crate `fd-find`.
`providers/cargo.py` passes the asset `binary_pattern` names as `--pkg-url`, the
file the bundle stages, with binstall's own `{ version }` in the URL so the binary
and the version `.crates.toml` records agree. Ask binstall which source answers by
passing the same flags; it resolves exactly as an install would and writes nothing:

```bash
cargo-binstall --force --dry-run -y \
  --pkg-url 'https://github.com/JohnnyMorganz/StyLua/releases/download/v{ version }/stylua-linux-x86_64.zip' \
  --pkg-fmt zip stylua
```

`--force` is what makes it answer: without it a crate at the resolved version
reports `already installed` and never says where the binary would come from. The
URL names one target, so `--targets` has to match it.

**Naming the asset is not always enough.** binstall searches the archive at a few
paths built from the crate name, and git-delta's `delta-<version>-<target>/delta`
is in none of them:

```text
ERROR resolve: When resolving git-delta bin delta is not found.
 WARN The package git-delta v0.21.2 will be installed from source (with cargo)
```

A `--bin-dir` would fix that layout and break every root-level one: binstall
searches nowhere else once given one, and a miss compiles. So on Linux git-delta is
a `github_releases` row. Its function in `providers/releases.py` names the path
inside the archive, and `supersedes: ['cargo:git-delta']` removes the crate's copy
from `~/.local/share/cargo/bin`. A Mac keeps the crate, because upstream publishes no x86_64
macOS build, and binstall takes cargo-quickinstall's. cargo-quickinstall covers
`eza`, `oxker` and `broot` on x86_64 macOS too, where upstream publishes nothing.

## A binary restored from a bundle makes the source build fail

```text
error: binary `oxker` already exists in destination
Add --force to overwrite
ERROR Cargo errored! ExitStatus(unix_wait_status(25856))
```

**Read past the last four lines.** The refusal names `--force`, which reads as a
flag somebody forgot, and the two hosts that timed out are ten lines above it.
`providers/cargo.from_binstall` handles this and records why.

## Key Learnings

- A source build is visible, and acceptable on a box that names the toolchain.
  On any other box the crate fails with exit 94 instead, so a crate that every box
  wants needs a published binary for every target. Where one box compiles, do not
  move the tool to another package manager to avoid the build, which splits a
  declaration across two sections to buy a shorter install. Point binstall at the
  release asset instead. A published binary binstall cannot find inside its
  archive is the exception: a `github_releases` row names the path, and its
  `supersedes` removes the crate's copy.
- "Written in Rust" does not imply "installable via cargo binstall", and neither
  does a populated asset list. What decides it is whether a prebuilt binary exists
  for the target, from any of the three strategies, and whether binstall can find
  the binary inside it.
- A refused *download* host produces the same source build with every asset in
  place: the crates.io API and the release host are two hosts, and only the second
  has to be blocked. `dotfiles network check` says which half is answering.
- Cargo owning a binary is a fact with a receipt. `~/.local/share/cargo/.crates.toml` lists
  every binary cargo placed, and a file missing from it is one `cargo install`
  will not write over — which is what anything filling `~/.local/share/cargo/bin` by another
  route leaves behind. A binary cargo owns at the resolved version is skipped
  unless `--force` is passed, which is why `--reinstall` passes it.
