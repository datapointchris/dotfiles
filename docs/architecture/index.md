---
icon: material/city
---

# Architecture

How the dotfiles repository is organized and why.

## Pages

- [Management Interface](management-interface.md) — the `dotfiles` CLI and what `task` keeps
  for itself, the noun-verb grammar, and why a CLI was built after being rejected
- [A Box's Profile](profile.md) — the one file on a box that says what it is and installs, and
  why it names rows rather than the switches that gated them
- [Generations](generations.md) — each apply's whole snapshot of base and the overlays, the one
  rename that makes it current, and why the lock covers only the verbs that write one
- [Shell Libraries](shell-libraries.md) — the libraries a script sources from `~/.local/shell/`, and
  why one of them may never touch shell options
- [tmux Sessions](tmux-sessions.md) — a session is an initiative and a window is the unit of work;
  why naming a session after a repo was abandoned
- [Package Management](package-management.md) — the three install tiers, ordered by how much the
  version matters, and why upstream beats a distro package
- [GitHub Releases](github-releases.md) — installing from a binary a project published, and why
  asset naming is code rather than a `packages.yml` field
- [Custom Installers](custom-installers.md) — the entries that share no mechanism at all; check a
  tool really is custom before writing one
- [Offline Bundles](offline-bundles.md) — the exchange between a connected box and one that cannot
  reach GitHub, and how narrow the channel back has to be
- [System Configuration](system-configuration.md) — groups, units, files under `/etc`, the login
  shell and macOS defaults; why they are a second file from packages
- [Desktop Memory Reservations](desktop-memory-reservations.md) — the memory the kernel never
  reclaims from the terminal, tmux and audio, and why every ancestor carries its children's sum
- [Observability](observability.md) — the run record, the log stream and the status file, split by
  who reads each one

## A machine is a point on four axes, not a platform string

Which coordinate directories a machine deploys is decided by where it sits on the
axes, never by a platform name. So the Wayland tree lives once under
`display/wayland/`, whatever Linux runs beneath it, and the apt helpers reach the
Ubuntu WSL box as well as the Debian LXC. The trees, their destinations, and
what a coordinate directory means inside each are
[Symlinks Manager](../reference/tools/symlinks.md).

A single fused `PLATFORM` string could express neither of those. Why it was split
into axes, and why a label like `archlinux` survives as a bundle over the tuple,
is the module docstring in `src/dotfiles/coordinates.py`.

A `MACHINE_ROLE` axis — work, personal, server — was tried alongside `PLATFORM`
and dropped before the split. It was rendered from the same manifest, so it
carried no information `MACHINE` did not. It declared three values while shipping
a single file that served a single machine. That file named hosts on a network
this repo is not party to, which the machine-local file handles instead. That is
the better fit, because the code was never shareable in the first place.

Deploy with `dotfiles symlinks apply`, which works from any directory. The verbs
are [Management Interface](management-interface.md).

## Nothing detects what a machine is

A box's profile, `~/.config/dotfiles/profile.yml`, is the one declaration chosen
by hand. It names the machine and places it on each of the four axes in
`src/dotfiles/coordinates.py`: package manager, OS family, display stack and
virtualization. Detection is what the declaration replaced, after a guessed
platform put the wrong shell tree on a wsl box for a whole install — the
docstring in `src/dotfiles/machine.py` carries that account.

Neither network trust nor capacity is an axis. Each is an intention rather than
a fact about the box, and each did jobs that have nothing to do with where a
file deploys. Trust picked a status filename's discriminator, the remote a box
reached, the Go modules exempt from the checksum database, and the git identity.
Each of those jobs reads its own answer:

| Job | Read from |
| --- | --- |
| A status filename's discriminator | `[publishing] hostname` in `config.toml` |
| The remote a box reaches | the highest overlay's `config.toml` |
| `GONOSUMDB` | the `go_tools` rows marked `requires_github_auth` |
| The git identity | `local.gitconfig`, which every box writes itself |

What trust selected among files lives in an overlay, which is the next section.
Every box that applies this repo is a workstation, so no smaller package set
exists.

No coordinate reaches `~/.env` at all. `coordinate_exports` in
`src/dotfiles/envfile.py` returns nothing, and its docstring holds why, along
with the disagreement that settled it.

## A profile stacks overlays over base, and a higher overlay's file wins

Base is this repo. An overlay is another tree with the same layout, named in the
profile's `overlays:` list, lowest first. The fleet's private files live in one
such overlay, and a box with an employer's answers keeps a local overlay of its
own. Within one tree, `shell/` holds layers and `configs/` and `apps/` hold
variants, as [Symlinks Manager](../reference/tools/symlinks.md) says. Across
trees, a higher overlay's file replaces a lower one's at the same deployed path,
and `dotfiles plan` names each replacement.

Each apply snapshots base and every overlay into a numbered generation under
`~/.local/share/dotfiles/generations/`, and `~` links through the newest one. An
apply that fails partway leaves the previous generation in place.
`dotfiles symlinks apply --generation <n>` switches `~` back to a kept one. The
module docstring in `src/dotfiles/generations.py` holds the layout and the lock
that refuses a second apply while one runs.

## A profile declares names, never installers

Every installed tool is declared as a name in a list, in a profile or a tool set,
and that name must resolve to a catalog entry in `install/packages.yml`.
`dotfiles tool-sets check` enforces the pairing in both directions: every name
reaches an entry, and every entry is reached by a name or warned about.

Runtime installation is derived from list presence rather than from an explicit
boolean. A non-empty `go_tools:` triggers the Go runtime, and `uv_tools:` or
`git_uv_tools:` triggers uv.

`dotfiles profile show` prints what this box's profile resolves to, and
`--profile <file>` resolves any other. `profile init --from-manifest` converts
a manifest from any commit.

## A profile names its tool sets, and every tool is declared in one file

A tool several machines share is declared once, in a tool set, so adding a
machine means naming its tool sets rather than copying a list. The pattern is
Puppet's roles and profiles. The profile is the role. It holds what only that
machine is, and `MACHINE_ONLY` in `src/dotfiles/profile.py` lists those keys. A
tool set declaring one of them is refused. Everything else lives in
`install/tool-sets/`, or in an overlay's own `install/tool-sets/`, and a profile
names the sets it takes. A tool set may name others under `tool_sets:`, so a
desk names one set and gets the shell and the development tooling through it.
The engine refuses an overlay's set whose name base also declares.

The boundaries come from measuring, not from naming categories first. A tool set
is a set of entries the same machines all carry, so a boundary falls wherever
grouping entries by the machines that want them splits a set. That is why
`repo-checkouts` stands apart from `software-development`: a box can want the
checkouts without the whole development toolchain.

Each set that carries CLIs Chris publishes keeps them in a `<tool-set>-clis` file
that it composes. A headless image that installs only CLIs then takes the `-clis`
sets alone, without a second list of them.

A name is declared once. The load refuses a name that two files in one machine's
composition both declare, and `dotfiles tool-sets check` refuses a name that two
of base's files declare anywhere. The second is an error rather than a warning,
though a machine could install from it, because the commit hook stops only on an
error and the hook is what keeps a copy from landing.

A tool set names a tool for every machine that takes it, including one that
cannot run it. The catalog row says where it cannot: `excludes_os_family` and
`requires_virtualization`, which `available()` in `src/dotfiles/plan.py` reads.
atuin's release is the case. The `shell-history` set names it for every box that
keeps a record of its commands. A Mac gets brew's bottle instead, because
upstream ships no Intel-mac binary.

`dotfiles profile show` prints the tool sets a machine composes, and each row's
reason names the set that pulled it in as `tool-set:<name>`.

*Rejected:* a profile taking a tool set minus some names. A work box would have
been a desk minus most of what makes it one, and reading what it installs would
mean reading two files and subtracting. Moving the boundary says the same thing
in one place.

*Rejected:* a tool set selecting catalog rows by a tag, the way `tier: core` once
selected system packages. A tool would then reach a machine through a name in
one file or a tag in another, and finding why a machine has it would mean
reading both.

## The Windows side is a machine, not a bridge

Group policy on that box forbids symlink creation, so its profile declares
`deploy_by_copy: true` and every declared file arrives as a regular file, copied
from the generation. [Generations](generations.md) holds how a copy pass works
and what a copy cannot show. The profile states the fact rather than the OS
implying it, because the refusal is that box's policy and not its platform's.

The reasoning is inherited rather than new. Windows Git Bash cannot follow a
symlink across the WSL boundary either. So for as long as the Windows side was
reached from WSL, a script copied the files across and wrote the `.bashrc` that
loaded them. It sourced each file separately rather than concatenating them into
one `combined.sh`. Concatenating bought about 0.1ms of saved file opens against a
~60ms startup, and it turned one syntax error into a shell with no aliases or
functions at all. The script also refused to delete, because nothing recorded
which files it had written. A generation's record does, so `apply` removes a
recorded copy that no tree declares.

What that arrangement could not do is anything else a machine needs. It carried
shell files and `~/.env` and nothing more, because the Windows side was not a
machine this repo could address. It had no declaration, no coordinates and no way to
run the CLI. Declaring it as one makes its whole deploy an ordinary
`dotfiles apply`, and nothing reaches across the boundary beside that. Two owners
of one act is how a machine comes to disagree with itself about what has run.

## Nothing tells `.zshrc` which shell code to load

Shell functions and aliases live in `shell/` and deploy as symlinks, with no
build step. A machine sources every layer its coordinates select. `configs/` and
`apps/` do the opposite with their coordinate directories, and
[Symlinks Manager](../reference/tools/symlinks.md) owns that distinction.

`.zshrc` sources `common/` and then globs `~/.local/shell/*/*/*.sh`, sourcing
every one it finds and `local.sh` last. It reads no list to decide which. The
deployed tree is the resolved answer, so nothing has to be told what to load.
An axis has a directory only in the trees where something actually differs along
it.

### The machine-local file is declared, never shipped

`~/.local/shell/local.sh` is shell code this repo declares and deliberately never
contains: a managed machine's own infrastructure, meaning internal hostnames,
share paths and SSO profiles. It is a real file among the symlinks, sourced last
so it can build on what the coordinate layers exported.

Base declares nothing about it. The box's local overlay does: `profile init
--local-overlay-from <commit>` writes the `required_files` row into that
overlay's `install/flags.yml`, beside the box's own `config.toml`. `~/.env` names
the path, which is what tells a rebuild where the file goes, and `dotfiles check`
reports it missing on a box whose overlay declares it.

safekeep restores it rather than an installer writing it, so a machine part way
through a rebuild is legitimately without one. Both consumers guard on the file
existing. `dotfiles symlinks apply` removes only links that resolve into
`~/.local/share/dotfiles/generations/`, so a real file there survives every run
untouched.

The split to hold to is mechanism versus values. Mounting a Windows share is a
WSL capability, so `mount-cifs` lives in `shell/virtualization/wsl/wsl.sh` and takes the
share as an argument. Only the wrappers naming actual hosts go in `local.sh`.

A second test sits beside it, and it is the one that is easy to miss. A
workaround only one restricted network forces belongs there too, however generic
it looks. `update-tldr` installs tldr pages from a zip downloaded by hand, and it
reaches the Windows Downloads folder through `$winchris`. Read as a mechanism it
is plainly a WSL function. No personal WSL box would ever run it, because every
one of them can just fetch the pages. It sat in the coordinate layer for months
on the strength of the mechanism test alone.

### The register is what `apply` will never supply

`required:` and `required_files:` in `install/flags.yml` are the whole set of
things a machine needs that no apply can produce, and
`dotfiles profile requirements` is the listing. Each entry names its own
`restore:`, because where a file comes back from is a property of the file. A
credential comes from Vaultwarden rather than from a backup of the machine that
lost it.

A required value can reach a config file as well as a shell. A `.tmpl` under
`configs/` is rendered with it, for a program that has to find the value in
every process, including one that never sourced `~/.env`.
[Symlinks Manager](../reference/tools/symlinks.md) says when a file earns one.

`--safekeep` emits the files as the `[[back_up_paths]]` blocks safekeep's config
wants. Blocks to paste rather than a generated config, and `safekeep_block` in
`src/dotfiles/commands/profile.py` holds why that boundary is load-bearing.

## Git builds its own layering on top of what arrived

One file arrives at each destination under `configs/`, and nothing merges it with
the variants a machine did not select. Git is the exception. It chains the
deployed files itself through `include.path`, last-wins.

`~/.config/git/config` is the entry point. It is a real file holding a single
include of `common.gitconfig`, written by the deploy epilogue. Both of its jobs
rule out a link, and `src/dotfiles/deploy.py` holds them beside what one there
would cost.

Everything shared ships from `configs/common/.config/git/common.gitconfig`. Below
it sits one include per variant, each named for the coordinate **value** rather
than for the axis. `wsl.gitconfig` carries `core.autocrlf`, because a checkout on
the Linux side is edited from Windows tools too. All are ignored while absent, so a
machine needing none ships nothing. An overlay adds `overlay.gitconfig`, which
`common.gitconfig` includes by that fixed name. A file that
`configs/common/` ships beside `common.gitconfig`, such as
`run-repo-hooks.gitconfig`, is read only behind an `includeIf`. It is named for
what it holds, because it belongs to no coordinate value.

Two rules hold that scheme together. Git enforces neither, so
`dotfiles tool-sets check` does. `git_variants` in `src/dotfiles/validate.py` is
the pair, and its docstring carries why a broken one is invisible on the machine
it breaks.

The `gh` credential helper lives in the fleet overlay's `overlay.gitconfig`,
because only a box that takes the fleet's tool sets logs `gh` in. It is one file
rather than a variant per platform. It was per-platform only because it named an
absolute path — `/usr/bin/gh` on Linux, `/usr/local/bin/gh` on an
Intel Mac, and `/opt/homebrew/bin/gh` on an Apple Silicon one, a distinction no
platform string draws. `gh` unqualified resolves everywhere git runs here.

Identity is the box's own. `local.gitconfig`, included at the foot of
`common.gitconfig`, carries `user.name` and `user.email`, and no tree ships one.
A box hosting two identities writes the second behind
`includeIf "hasconfig:remote.*.url:..."` in that same file. `hasconfig` keys on
the remote rather than the checkout path, so it holds wherever a repo is cloned.
It takes two blocks, because the condition matches the URL literally and HTTPS
and SSH spell the same remote differently.

Four levels of include is more than prose can keep anyone oriented in, so
`dotfiles identity show` draws the chain this machine actually resolved — which
file contributed what, which variant is legitimately absent, and which
conditional include did not fire here. `dotfiles check` reports the two ways the
arrangement fails silently: a `~/.gitconfig`, which git prefers over the entry
point for reads and writes both, and two files setting one key to different
values.

`local.gitconfig` is the one identity this repo never ships, so
`install/flags.yml` declares it and `dotfiles check` fails while it is missing.
That declaration is load-bearing. Git ignores an absent include silently, and
`user.useConfigOnly = true` would then refuse every commit while naming nothing.
The module docstring in `src/dotfiles/resources/identity.py` holds the read that
check has to make to see an identity at all, and why a plainer one calls every
machine unset.

## The cost of the split

The common-plus-coordinate scheme buys one shared edit reaching every platform.
It charges one recurring question: does this belong in `configs/common/` or in a
coordinate directory? Getting it wrong is quiet. A setting lands in `common/`
that only one OS can honor, and the others carry it harmlessly until the day one
does not.

The test is whether the *other* platforms would want it if they could run it. A
`.gitconfig` alias belongs in common even though only one machine uses that
remote. A Homebrew path does not, because it is meaningless elsewhere rather than
merely unused. See [Tool Availability](../reference/platforms/tools.md).
