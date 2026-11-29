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

## A machine is a point on six axes, not a platform string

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

`MACHINE` is the one value chosen by hand. It selects a manifest, and the
manifest declares where the machine sits on each of the six axes in
`src/dotfiles/coordinates.py`. Detection is what the declaration replaced, after
a guessed platform put the wrong shell tree on a wsl box for a whole install —
the docstring in `src/dotfiles/machine.py` carries that account. A guess also
cannot answer half the axes. Network trust and capacity are intentions, and
nothing on a box knows an intention.

No coordinate reaches `~/.env` at all. `coordinate_exports` in
`src/dotfiles/envfile.py` returns nothing, and its docstring holds why, along
with the disagreement that settled it.

## A manifest declares names, never installers

Installation is driven by machine manifests in `install/manifests/`. Every
installed tool is declared as a name in a list, and that name must resolve to a
catalog entry in `install/packages.yml`. `dotfiles machines check` enforces the
pairing in both directions: every name reaches an entry, and every entry is
reached by a name or warned about.

Runtime installation is derived from list presence rather than from an explicit
boolean. A non-empty `go_tools:` triggers the Go runtime, and `uv_tools:` or
`git_uv_tools:` triggers uv. A manifest setting one of the retired runtime-gate
booleans is refused by name rather than as merely unknown — `RETIRED_KEYS` in
`src/dotfiles/machine.py` says why the name has to be spoken.

`dotfiles machines show <name>` resolves any manifest by name, not only the one
this machine runs. `bash install.sh --machine <name>` bootstraps the CLI and
stops, printing the `dotfiles apply` that converges the machine.

## A manifest names its profiles, and every tool is declared in one file

A tool several machines share is declared once, in a profile, so adding a
machine means naming its profiles rather than copying a list. The pattern is
Puppet's roles and profiles. The manifest is the role. It holds what only that
machine is, and `MACHINE_ONLY` in `src/dotfiles/machine.py` lists those keys. A
profile declaring one of them is refused. Everything else a manifest could list
lives in `install/profiles/`, and a manifest names the profiles it takes. A
profile may name others, so a desk names one profile and gets the shell and the
workstation tooling through it.

The boundaries come from measuring, not from naming categories first. A profile
is a set of entries the same machines all carry, so a boundary falls wherever
grouping entries by the machines that want them splits a set.
`wsl-work-workstation` is where the split falls today. That is why
`fleet-member` and `repo-checkouts` are separate profiles: a fleet desk takes both,
and the nonfleet workstation takes only the second.

Each profile that carries CLIs Chris publishes keeps them in a `<profile>-clis`
file it composes, and `fleet-clis` composes every one of those. So a box can take
every published CLI whose help a headless box can read, without a second list of
them. A tool that fails that test stays in its machine profile, and
`fleet-clis.yml` gives the reason for each. A headless pod that installs each
CLI at its newest release and reads its help is that box, and `fleet-clis-pod`
is its manifest. It applies the toolchains and the packages, and nothing more:
it runs with no root, and the image it runs in owns its system packages.
`GITHUB_TOKEN` is the only credential it needs, because `effects.run` hands the
token to git for the private repos a Go module or a uv git install clones.

The container image agent runs start from is a machine too, and `fleet-run-image`
is its manifest. Its build holds a token that reads no private repo, and the image
carries its own build of the `fleet` CLI. So it takes `fleet-run-image-clis`, the
part of `fleet-member-clis` a public source installs, and `repo-checkouts-clis`.
Each profile it takes holds only CLIs from a public source. The build fetches this
repo at a commit the image pins, so a change here reaches the image only when that
pin moves. It runs dotfiles from that checkout with `uv run --project`, and applies
the packages alone. The image's build also copies the `git-commit-record` hook,
its library and its declaration out of the same checkout, so a pod's commits are
recorded as a desk's are. The image
pins the Go and uv every install runs on, and `toolchains apply` would move both.
Before it installs, `dotfiles packages resolve` names the version each install
would take. That keys the image layer, so the layer rebuilds only when one of them
moves.

A name is declared once. The load refuses a name that two files in one machine's
composition both declare, and `dotfiles machines check` refuses a name that two
files declare anywhere. The second is an error rather than a warning, though a
machine could install from it, because the commit hook stops only on an error and
the hook is what keeps a copy from landing.

A profile names a tool for every machine that takes it, including one that cannot
run it. The catalog row says where it cannot: `excludes_os_family` and
`requires_virtualization`, which `available()` in `src/dotfiles/plan.py` reads. atuin's
release is the case. Every shell takes it, and a Mac gets brew's bottle instead,
because upstream ships no Intel-mac binary.

`dotfiles machines show` prints the profiles a machine composes, and each row's
reason names the profile that pulled it in as `profile:<name>`.

*Rejected:* a manifest taking a profile minus some names. `wsl-work-workstation`
would have been a desk minus most of what makes it one, and reading what it
installs would mean reading two files and subtracting. Moving the
boundary says the same thing in one place.

*Rejected:* the pod narrowing a desk's manifest with `--owner`. That flag narrows
a run rather than a declaration, so the pod would declare a whole desk and
install a fraction of it, and `dotfiles check` there would report the rest
missing.

*Rejected:* a profile selecting catalog rows by a tag, the way `tier: core`
selects system packages. A tool would then reach a machine through a name in one
file or a tag in another, and finding why a machine has it would mean reading
both.

## The Windows side is a machine, not a bridge

Group policy on that box forbids symlink creation, so its manifest declares
`deploy_by_copy` and every declared file arrives as a regular file. The module
docstring in `src/dotfiles/resources/symlinks.py` holds what a copy gives up.
`DEPLOY_BY_COPY` beside it holds why the manifest states the fact rather than the
OS implying it.

The reasoning is inherited rather than new. Windows Git Bash cannot follow a
symlink across the WSL boundary either. So for as long as the Windows side was
reached from WSL, a script copied the files across and wrote the `.bashrc` that
loaded them. It sourced each file separately rather than concatenating them into
one `combined.sh`. Concatenating bought about 0.1ms of saved file opens against a
~60ms startup, and it turned one syntax error into a shell with no aliases or
functions at all. The script also refused to delete, for the reason the copy mode
still refuses to prune.

What that arrangement could not do is anything else a machine needs. It carried
shell files and `~/.env` and nothing more, because the Windows side was not a
machine this repo could address. It had no manifest, no coordinates and no way to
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
Most of the six axes have no directory at all, because an axis earns one only
where something actually differs along it.

### The machine-local file is declared, never shipped

`~/.local/shell/local.sh` is shell code this repo declares and deliberately never
contains: a nonfleet machine's own infrastructure, meaning internal hostnames,
share paths and SSO profiles. It is a real file among the symlinks, sourced last
so it can build on what the coordinate layers exported.

The repo knows it exists without knowing its contents. `install/flags.yml`
declares it as a `required_files` entry narrowed on `network_trust: nonfleet`
rather than on a machine name, and the comment there carries why: naming a single
machine had the Windows half of one laptop declare no need for a file it reads.
`~/.env` names the path, which is what tells a rebuild where the file goes, and
`dotfiles check` reports it missing.

safekeep restores it rather than an installer writing it, so a machine part way
through a rebuild is legitimately without one. Both consumers guard on the file
existing. `dotfiles symlinks apply` removes only links that resolve into the
repo, so a real file there survives every run untouched.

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
`dotfiles machines requirements` is the listing. Each entry names its own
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
the Linux side is edited from Windows tools too, and `fleet.gitconfig` or
`nonfleet.gitconfig` carries identity. All are ignored while absent, so a machine
needing none ships nothing. Trust comes last, because its nonfleet form overrides
a default with an `includeIf` and git resolves last-wins. A file that
`configs/common/` ships beside `common.gitconfig`, such as
`run-repo-hooks.gitconfig`, is read only behind an `includeIf`. It is named for
what it holds, because it belongs to no coordinate value.

Two rules hold that scheme together. Git enforces neither, so
`dotfiles machines check` does. `git_variants` in `src/dotfiles/validate.py` is
the pair, and its docstring carries why a broken one is invisible on the machine
it breaks.

The `gh` credential helper is common rather than a variant, which is what
collapsed three near-identical files into one. It was per-platform only because
it named an absolute path — `/usr/bin/gh` on Linux, `/usr/local/bin/gh` on an
Intel Mac, and `/opt/homebrew/bin/gh` on an Apple Silicon one, a distinction no
platform string draws. `gh` unqualified resolves everywhere git runs here.

Identity rides the trust axis, because that is the thing it actually varies with.
A machine hosting two identities needs a different default from one hosting one.
A fleet machine's `fleet.gitconfig` includes `personal.gitconfig`
unconditionally, so the personal machines take their
identity from the repo and nobody sets one by hand. The personal address is in
the repo because it is already in every commit object here. Shipping it discloses
nothing, and a value the repo owns cannot drift on one machine or vanish when a
symlink is pruned.

A machine off the fleet inverts the pair. `local.gitconfig` is the default, and
`personal.gitconfig` is included behind
`includeIf "hasconfig:remote.*.url:..."`. That direction is deliberate. A repo
slipping through the match commits under the other address, which is wrong and
stays inside. The reverse puts a personal address into history that is not
personal, which does not come back. `hasconfig` keys on the remote rather than
the checkout path, so it holds wherever a repo is
cloned. It takes two blocks, because the condition matches the URL literally and
HTTPS and SSH spell the same remote differently.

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
