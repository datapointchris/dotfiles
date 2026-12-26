# Tool Availability

What is installed on a machine is `howto list`, or
`dotfiles packages list --source <section>` for one install method. This page covers
only the tools where the *choice* of method needed a decision, and the
per-platform quirks that decision produced.

## Binary names are uniform on every platform

`~/.local/bin` is the user binary directory everywhere, and a tool answers to
the same name on every machine. The Ubuntu `batcat`/`fdfind` rename never
arises, because `bat` and `fd` install through `cargo binstall` rather than apt.
That uniformity is a consequence of the
[package strategy](../../architecture/package-management.md), not an accident.

## atuin is the one split-method tool

atuin installs from GitHub releases on Linux, like fzf and neovim. macOS falls
back to Homebrew. Upstream publishes no Intel-macOS release binary, only Apple
Silicon, and `cargo binstall` would fall through to compiling from source.
brew's bottle covers both Mac architectures. So every Mac takes brew while every
other platform takes the uniform GitHub-releases path.

atuin is the exception because no Mac ever installed it the Linux way. A tool
already installed one way does not get split for being slow — see
[cargo binstall falls back to compiling](../../learnings/cargo-binstall-falls-back-to-compiling.md).

## fnm reaches non-interactive shells, and nvm cannot

Node.js versions come from **fnm**, installed as a cargo package. Repos across
the portfolio pin different versions in `.nvmrc` — several want 24, meso wants
26. Running the wrong one is not a subtle failure: life's frontend suite
dies outright on 26 with `localStorage is undefined`.

`src/dotfiles/providers/toolchain.py` installs the fleet default and links it
as fnm's `default` alias. `.zshenv` puts `~/.local/share/fnm/aliases/default/bin`
on PATH ahead of everything else. Scripts, editors, agents and pre-commit hooks
therefore resolve `node` to that version with no shell integration at all.
`.zshrc` layers `fnm env --use-on-cd` over it, so entering a directory with an
`.nvmrc` switches.

nvm is a shell function defined in `.zshrc`, so it does not exist in a
non-interactive shell. fnm is a binary, so the default alias and `fnm exec` work
anywhere. Dropping nvm on the grounds that per-project switching was unused was
the wrong diagnosis of a real problem.

The brew/pacman `node` package stays declared as the bootstrap npm the installer
needs before fnm has fetched anything. It is also the only Node a machine that
applies offline ever runs, because fnm downloads Node from nodejs.org and no
bundle stages it. So the node toolchain accepts the system package's `node` on an
offline run. Online it accepts fnm's default alias alone, so a machine missing
that alias gets it on the next apply.

## rust-analyzer comes from rustup, because its proxy hides every other copy

rustup puts a `rust-analyzer` proxy in `~/.local/share/cargo/bin`. The proxy runs the copy
inside the active toolchain. It is there whether or not that toolchain holds the
component, and it exits 1 where the component is absent. When a GitHub release,
pacman or brew installs another copy, the proxy sits ahead of it on PATH and that
copy never runs. brew also has no Intel bottle.

When a repo's `rust-toolchain.toml` lists the component, rustup fetches it on
first use. When a repo pins nothing, the proxy runs the default toolchain's copy.
The `rust-analyzer` row in `install/packages.yml` installs that copy.
`~/rust-toolchain.toml` would reach every repo under `$HOME` too, but it
overrides `rustup default` there.

The language server serves only the editing of Rust, so no shared tool set names
the row. Running a Rust CLI never needs it.

## npm's prefix is set twice, because the two stages run in the wrong order

npm's global prefix points at `~/.local/share/npm` through an XDG-located user
config at `~/.config/npm/npmrc`, deployed from
`configs/common/.config/npm/npmrc`. `.zshrc` points npm at that file by
exporting `NPM_CONFIG_USERCONFIG`. This keeps globally-installed tools — LSPs,
formatters — in a user-writable location, independent of the Node.js package
itself. On Arch, where system npm's default prefix is `/usr`, it is what makes
`npm install -g` work without sudo.

The installing side cannot rely on that file. The npmrc is a symlink, and the
symlink stage runs *after* the npm one. On a first install the file does not
exist yet, npm falls back to its built-in prefix, and every global install dies
with EACCES. So `src/dotfiles/providers/npm.py` passes `NPM_CONFIG_PREFIX` on
every call. The environment variable outranks every config file, so it holds in
both orders.

## Platform-Specific Quirks

=== "macOS"

    GNU coreutils install from Homebrew under unprefixed names. `.zshrc`
    prepends them to PATH and `.zshenv` does not. So GNU wins over BSD in an
    interactive shell and what it starts. A launchd job, a GUI app or a
    non-interactive shell finds BSD first. A script that may run there keeps
    to flags both accept.

    Homebrew's prefix differs by architecture: `/usr/local` on Intel,
    `/opt/homebrew` on Apple Silicon. Each reader probes both rather than
    assume one. The engine resolves through `BREW_PREFIXES` in
    `src/dotfiles/providers/bootstrap.py`. The shell builds its paths from
    `HOMEBREW_PREFIX`, which `.zshenv` sets to the first prefix holding a
    `brew`.

=== "Ubuntu/WSL"

    Install a font into Windows with
    `install/wsl/install-windows-font.sh <font-file>`. It needs no admin
    rights, because it writes to the per-user font directory under
    `%LOCALAPPDATA%`. The `windows-fonts` step in `install/system.yml` installs
    no font. It points fontconfig at that directory, so `fc-list` and the
    `font` CLI both see what Windows has.

    `/etc/wsl.conf` belongs to the distro and this repo does not deploy it.
    `apps/virtualization/wsl/wsl-tools` reports what it holds and what each setting buys —
    most usefully that `appendWindowsPath=false` is what takes the Windows
    directories back off PATH.
