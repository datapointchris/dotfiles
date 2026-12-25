# Claude Code - Dotfiles Development Context

Cross-platform dotfiles for macOS, WSL Ubuntu and Arch Linux. The `dotfiles` CLI deploys the
configs, shell libraries, apps and packages each machine declares, and checks the machine against
them.

## An apply deploys the base packaged in the engine

`~` links through a generation, a snapshot of `configs/`, `shell/` and `apps/` from base and each
overlay. Every apply takes one. The `dotfiles` CLI is a uv tool. Its wheel carries the base under
`dotfiles/base/`. An apply deploys that packaged base rather than any checkout, so switching
branches changes nothing at once. On a box with `~/dotfiles`, `dotfiles update` pulls it and
rebuilds the engine from its HEAD, committed files only. Whatever is checked out then reaches the
machine. Nothing announces it.

Every other box installs a release once from the `datapointchris` index, which `install/packages.yml`
declares under `uv_indexes`: `uv tool install --force dotfiles --index datapointchris=<url>`. Its
`dotfiles update` reads that index back from uv's receipt. When a push to `main` carries a `feat`
or `fix`, `.github/workflows/release.yml` cuts a release and publishes its wheel to that index. The
offline bundle carries uv and the blocked apps, never the engine or the base.

- **`~/dotfiles` itself stays on `main`.** Every change, a small fix included, is made in a worktree
  rather than a checkout here. `worktree land` catches `main` up afterwards. Then
  `cd ~/dotfiles && dotfiles update` rebuilds the engine. `dotfiles --version` prints the version
  and the commit that built it.
- **`EnterWorktree(path=…)` refuses when the session's directory is outside this repo.** From any
  other directory, drive the worktree by absolute path instead.
- **Change the machine with the installed `dotfiles`, never `uv run dotfiles`.** The installed
  engine deploys its packaged base from any directory. `uv run` walks up from its own source to the
  checkout around it. In a worktree, an apply from there deploys the branch's config over the
  machine's.
- **To run the branch's logic against the real machine**: `DOTFILES_DIR=/home/chris/dotfiles uv run
  --quiet dotfiles <cmd>` from inside the worktree.
- **A `uv run` in a worktree leaves a `.venv` there**, which the packages resource reports as
  undeclared binaries. That is the harness, not a finding.
- `dotfiles update` warns when the clone is off `main` (`checkout.stray_branch`). So do `dotfiles
  check` and both apply paths, when they deploy a checkout under `DOTFILES_DIR` or `uv run`. A
  warning, not a refusal: being on a branch here is legitimate, and the failure guarded against is
  not knowing.

What to run to verify a change is `tests/README.md`; the roster is `task --list-all | rg test:`.

## dotfiles configures machines, never fleet data

A registry of repos, a roster of machines, a body of standards — these are the fleet's own data, and
dotfiles never owns, clones, installs, locates or checks them. A box with no overlay runs this same
engine with none of it, so an apply or a check that reaches for that data breaks there.

- **Permitted**: a config file in an overlay naming a path. Base carries no fleet file at all; the
  private overlay a profile names carries every one, and its file replaces base's at the same path.
- **Permitted**: a program's config that calls `fleet`, such as the waybar module running `fleet
  budget now`. That program makes the call, and a box without `fleet` loses that one module, as any
  config loses what its dependency provides. `dotfiles` itself and `dotfiles check` never call it.
- **Permitted**: reading a shared file `settings.SHARED_PATHS` names, where the tool compiles in its
  own default for a box that names none. The run log's scrub masks with the library's
  `secret-shapes.json` that way, and with `redaction.SECRET_SHAPES` where nothing names it.
- **Forbidden**: a fleet path hardcoded in `configs/common/`, `apps/common/` or `shell/common/`; a
  tool set declaring a fleet data clone; an engine resource that clones, pulls or reports on fleet data.
- **When common code needs the location**, it reads an environment variable declared in
  `install/flags.yml` below the OVERRIDES marker, the same way as `WINDOWS_USER`. No fallback default:
  a default is the hardcoding one indirection later, and it produces a wrong answer instead of a
  missing-value error.

## A process or a request leaves `src/dotfiles/` through one door

Each kind of effect has one module, and a new effect calls it. So a timeout or a redaction rule
lands once:

- `processes.run` runs a command. It closes the child's stdin, reports a missing binary as exit 127
  and a timeout as exit 124, and writes each command to the run's debug stream.
- `redaction` masks the secrets in the `ran` line that `processes.run` writes for each command, and
  in the line that `timer_reports.run` returns for each timer run.
- `github_release.request`, `revalidate` and `carries` make every HTTP read. No other function calls
  `httpx2` for one.
- `downloads.fetch` downloads a file for an install, through those requests.
- `archives.unpack` and `gunzip` open what it downloaded.
- `file_placement.install` puts the file at its path in one rename, over a binary that is running.

ruff's `TID251` holds the door. `pyproject.toml` bans each call that starts a process or a request
under `src/dotfiles/`, and exempts `processes.py`, `github_release.py` and the two modules below.

Two call sites stay outside, each needing what those modules do not give:

- `timer_reports.run` keeps stdout apart from stderr, and keeps what a timed-out child printed.
  `Completed` carries neither.
- `bundle_service.py` makes every bundle service call. Each carries a header made from a secret, the
  box's RFC 9421 signature or the build's bearer token, which must reach no log line, and the archive
  download resumes with `Range`.

## Dependencies accepted

Each of these handles a credential or private data, or runs code that this repo neither pins nor
checks. A new one like them gets the same three answers here before it is declared. Two kinds are left
out. A package manager checks what it installs, and `packages.yml` marks each release download that has
no published checksum on its own row.

**`httpx2`**, the engine's HTTP client. `pyproject.toml` says who publishes it.

- **What it can reach.** Every request the engine makes, and the GitHub token on requests to
  `api.github.com` and `github.com`. It also carries the bundle service's signature and bearer token.
  `github_release.request` relies on it to drop the token when a download redirects to another host.
- **What it gives that nothing safer does.** Timeouts, streamed downloads and that redirect rule in one
  maintained client. The alternative is to write them here, over the standard library.
- **Blast radius if it egresses once.** The GitHub token, with whatever scopes it holds, and anything
  the user running `dotfiles` can read. `dotfiles update` holds it to `uv.lock`, while a first install
  from the index resolves it within the floor in `pyproject.toml`.

**Shell, tmux, yazi and Neovim plugins**, cloned from the branch or release each repo serves that day.
`packages.yml`, `tmux.conf` and the Neovim config name them. Only two tmux plugins are pinned to a
commit.

- **What they can reach.** The zsh plugins, all but `git-open`, are sourced into interactive shells, so
  they can see each command typed and each exported variable. The others run as the user, most of them
  inside their program.
- **What they give that nothing safer does.** Editing, completion and session restore inside programs
  that load extensions only this way. A plugin row has no field for a commit, and lazy.nvim's lockfile
  stays on each machine, so an update arrives with no change here.
- **Blast radius if one egresses once.** Everything the user can read, tokens in the environment
  included. Each sourced zsh plugin has a `DOTFILES_SHELL_*` flag that leaves it unsourced.

**The Claude Code and rustup install scripts**, from `claude.ai/install.sh` and `sh.rustup.rs`. Neither
URL names a version.

- **What they can reach.** Each runs under `bash` as the user, with no checksum checked here.
- **What they give that nothing safer does.** Each is its vendor's supported install, and the Claude Code
  one is also its upgrade. When a bundle holds the Claude Code script, that copy runs instead.
- **Blast radius if one egresses once.** Everything the user can read or write. Each vendor also
  publishes the program that its script installs, so the script adds no party to trust.

**The extensions Vivaldi force-installs**, which `system.yml` names above their IDs: Dark Reader,
Bitwarden, uBlock Origin Lite, UnTrap and Claude in Chrome. Google's update service picks each version.

- **What they can reach.** The pages their permissions cover, logged-in ones included. Bitwarden also
  holds the vault, and Claude in Chrome acts in the browser.
- **What they give that nothing safer does.** The set Safari has, on every machine with Vivaldi, and the
  one route `claude --chrome` has into the browser. No managed policy installs an extension and still
  lets a person remove it.
- **Blast radius if one egresses once.** What is on those pages, and the sessions behind them. Removing
  an ID from both rows and applying stops the policy that installs it.

## Where things go

**Install patterns**, chosen by what a thing is, never by how large it grew:

| Pattern | Declared in | Installer |
| --- | --- | --- |
| Go app | `packages.yml` `go_tools` | `providers/gotool.py` → `~/.local/share/go/bin/` |
| Script app | `apps/common/` or `apps/<axis>/<value>/` | symlinked flat to `~/.local/bin/` by `TREES` in `symlinks/core.py` |
| Personal CLI (theme, font) | a function in `providers/custom.py` | clone to `~/.local/share/<tool>/`, symlink the bin |
| Python tool on a package index | `packages.yml` `uv_tools`, with `index:` naming a `uv_indexes` key, **and** one tool set or profile | `providers/uvtool.py` |
| Python tool from a private git repo | `packages.yml` `git_uv_tools` **and** one tool set or profile | `providers/uvtool.py` |

**A tool's name goes in one file: the tool set every machine that wants it already takes.** A
box's `~/.config/dotfiles/profile.yml` holds only what that box is and its own tools, and names its
tool sets from `install/tool-sets/`. A CLI Chris publishes goes in a `<tool-set>-clis` file. Where no
tool set fits the machines that want it, the boundary moves. `dotfiles tool-sets check` refuses a
name two files declare. `docs/architecture/index.md` holds why.

An app that is part of the CLI's own surface becomes a module in `src/dotfiles/` with a
`[project.scripts]` entry; a standalone tool stays in `apps/`.

**Choosing an install method.** `install/packages.yml` is the source of truth, and its header maps
each section to a method. OS utilities, GUI apps and compiled libraries go to `system_packages`. Rust
CLIs go to `cargo_packages` via `cargo binstall`, pointed at the release asset `binary_pattern` names.
Where the target has no such asset, binstall takes cargo-quickinstall's build or compiles from
source. Where binstall cannot find the binary inside a published asset, the tool is a
`github_releases` row on that platform, whose `supersedes` removes the crate's copy. A crate moves to the system manager only when
the offline bundle has to carry it and no source has a binary to cache. Tools needing the latest
upstream go to `github_releases`. Language
runtimes go through `providers/toolchain.py` — uv, rustup, the go.dev tarball, and fnm for Node —
never a system language package; none is subscribed to, so a machine gets Go because it declared
`go_tools`. Language-scoped tools use their own manager.

**Node is fnm, and repos pin different majors.** fnm's default version is linked by
`toolchain.py`; `.zshenv` puts that alias on PATH so non-interactive shells get it, and `.zshrc` adds
`--use-on-cd` so a repo's `.nvmrc` wins interactively. The brew or pacman node package is only the
bootstrap npm. *Rejected:* nvm, whose shell-function design is invisible to non-interactive shells —
a binary does not share that fault.

**`install/system.yml` holds what a machine *is* once the packages are on it** — group memberships,
unit enablement, files under `/etc`, the login shell. `packages.yml` deliberately holds none of that.
Scripts whose subject is the repo rather than a machine go in `install/ops/`.

**A new GitHub release tool is one function in `providers/releases.py` plus its `packages.yml`
entry.** `providers/ghrelease.py` is the engine. Verification is required by default; an entry that
cannot satisfy it declares `checksum: unpublished` or `checksum: unlisted`, and `go_tools`,
`cargo_packages` and `winget_packages` use the same field (`catalog.CHECKSUM_STATES`).
`docs/architecture/github-releases.md` and `offline-bundles.md` are the account.

**Shell libraries** live in `~/.local/shell/` — `flags.sh` for whether a feature is wanted here,
`logging.sh` for logged scripts, `formatting.sh` for interactive output, `error-handling.sh` for
strict mode and cleanup. `docs/architecture/shell-libraries.md`. A standalone script in `apps/` runs
in its own process, so it sources `logging.sh` itself.

**Resolve the repo root as `DOTFILES_DIR="${DOTFILES_DIR:-$(git rev-parse --show-toplevel)}"`.** The
CLI runs from any directory, so a bare `git rev-parse` resolves whatever repo the user is standing
in. Never navigate with `$(cd "$(dirname ...)/../.." && pwd)`.

## The coordinate model

**A box's profile is the one hand-written declaration.** `~/.config/dotfiles/profile.yml` names the
machine, places it on the four axes in `src/dotfiles/coordinates.py` (package manager, OS family,
display stack, virtualization), and lists the overlays it stacks over base. `dotfiles profile init`
writes one and `schemas/profile.schema.json` is its contract. Nothing is detected, because a guess
cannot tell a managed network from a personal one. A profile names a `platform:` bundle or writes
the four axes out, and both select the same directories. Never enumerate the coordinate directories
in prose — `eza -1 -D configs apps shell` lists the ones that exist. With no profile, a session
refuses while `MACHINE` is set, and prints the step that writes one from its manifest. Beside a
profile, a set `MACHINE` only warns. Why trust and capacity are not axes:
`docs/architecture/index.md`.

**An overlay is another tree of `configs/`, `apps/`, `shell/` and `install/` rows, stacked over
base.** Each apply snapshots base and every overlay into a generation under
`~/.local/share/dotfiles/generations/`, and `~` links through the newest. Across trees, a higher
overlay's file replaces a lower one's at the same deployed path, and `dotfiles plan` names each
replacement. `dotfiles symlinks apply --generation <n>` switches `~` back to a kept generation.

`shell/` is the one tree that keeps `<axis>/<value>/` in its deployed path under `~/.local/shell/`,
so a sourced file says which coordinate asked for it. `configs/` and `apps/` deploy flat.

**Within one tree, a deployed path lives in exactly one directory.** The same relative path in
`common/` and a coordinate directory is a collision, never an override. `placed_by` in
`generations.py` refuses the whole apply and names both files. `shell/` holds **layers**, and every
one a machine selects is sourced. `configs/` and `apps/` hold **variants**, and exactly one file
arrives — so a config differing on one machine moves out of `common/` whole rather than being patched.

**A config that has to name a per-machine value is a `.tmpl`.** It deploys without the suffix, rendered
with `${NAME}` filled from a `required:` value in `install/flags.yml`, and it collides by that deployed
name. `docs/reference/tools/symlinks.md` says when a file earns one.

**Machine-local shell code goes in `~/.local/shell/local.sh`**, sourced last by `.zshrc` and never in
this repo, because it holds internal hostnames. safekeep restores it, so it is legitimately absent
between an apply and the restore step. A generic mechanism belongs in its coordinate layer; the values
naming one organization's hosts, and any workaround only that network forces, go in the local file.

**A feature flag** in `install/flags.yml` is for code that is present and cheap, where the only
question is whether this machine wants it. Expensive payload stays a tool set or profile list. Config a
program finds by path and cannot branch on (hyprland, waybar, ghostty) stays a coordinate variant.

**This repo does not use `stow`.** After adding, removing or renaming anything under `configs/`,
`apps/` or `shell/`, run `dotfiles symlinks apply` — idempotent, one verb for the whole declaration.
It decides per link and never unlinks everything first: a remove-everything pass gave Hyprland a
window to find its config gone and write itself a default. `link_into_home` in `generations.py`
skips a link that already goes through `current`. Stale symlinks show as Neovim "module not found" or
a config not being picked up.

**Theme configs name `current`, never a theme.** `theme` installs each app config under the theme's id
and points a stable `current` symlink at it. `rg -l --hidden '/current\b' configs/` finds the pointers;
`--hidden` is load-bearing, since every one is under a `.config` directory.

## Things that bite

**Generated config is never hand-edited.** `.pre-commit-config.yaml`, `.github/workflows/validate.yml`,
`.editorconfig`, `.shellcheckrc` and `.markdownlint.yaml` come from forge (`forge repos apply precommit`,
`forge repos apply ci`); anything outside a `# > custom:` marker is overwritten. Two things specific
here: a repo CI step uses `# > custom:after:all` as a whole job, because an `after:<block>` section
absorbs the following jobs and then duplicates them. And shell style lives in `.editorconfig`, which
shfmt reads — a printer or parser flag on the shfmt hook replaces that file wholesale. The dies are
fleet-wide by default; `--filter dotfiles` narrows one to this repo.

**A commit runs the test suite, so running pytest before it spends the time twice.** The `pytest`
hook runs all of `tests/` when a commit touches `src/`, `tests/`, `install/`, `apps/`, the
dependency files or the zsh and shell trees under `configs/`. The `pytest-trees` hook runs
`tests/symlinks`, `tests/shell` and `tests/configs` when it touches `configs/` or `shell/`. A
commit of docs alone runs neither.

**Zsh is XDG and correct as it is.** `ZDOTDIR` is set system-wide to `~/.config/zsh`, from
`/etc/zshenv` or `/etc/zsh/zshenv` depending on distribution — `install/system.yml` declares both
through `path` and `alternate_path`. There is no `.zprofile` or `.zshenv` in `$HOME`, and there
should not be.

**Never run `./install.sh` or a whole `dotfiles apply` in a Claude Code session.** Its system
part needs interactive sudo. Test a provider directly, or in a Docker container with passwordless
sudo. `dotfiles apply --skip system`, `dotfiles apply --entry <name>` and a scoped `dotfiles
packages apply --package <name>` need none, so a session may run them on a workstation, here or
over SSH. On an Intel Mac, a session runs only `dotfiles packages apply --package <name>`. A whole
apply there builds every system package, for the reason the next paragraph gives.

**Homebrew builds no new Intel bottles, and the macOS machines here are Intel.** Intel drops to Tier 3
in September 2026 and is unsupported from September 2027. This is settled; the errors are the expected
consequence, not a defect to chase. `brew upgrade` fails and the run is unconverged, because
`UPGRADE` in `providers/syspkg.py` is whole-manager — while `dotfiles packages check` stays green,
because it measures presence and a broken binary is present. A half-done upgrade breaks a linked
binary with `Library not loaded`, because brew builds a formula from source as a *dependency* but
refuses as the *dependent*. The repair is `brew install --build-from-source <name>`, confirmed with
`otool -L` rather than the exit code. The `Tier 3 configuration` line in a no-bottle error is
boilerplate about source builds, not the machine's tier. Before assuming a source build, check the
formula still has an Intel bottle — the bare macOS keys are Intel:

```bash
curl -sf https://formulae.brew.sh/api/formula/<name>.json | jq -r '.bottle.stable.files | keys | join(" ")'
```

**When an Intel Mac's profile names the `port` manager, the box installs its formulas from MacPorts
binaries** and keeps brew for casks alone. None of the brew failures above reach it. Its ports install
as root under `/opt/local`, so its system apply needs sudo as pacman's does.
`docs/architecture/package-management.md` holds why, and which rows have no port.

**macOS**: `.zshrc` prepends the GNU tools unprefixed, so an interactive shell and what it starts get
them. `.zshenv` does not. So a process started outside an interactive shell, such as a launchd job, a
GUI app's git or the `claude` a tmux pane starts, finds the BSD tools first. A script that may run there
keeps to flags both accept. Development uses uv-managed Python; Homebrew Python stays only where `brew uses
--installed python@X.XX` needs it.

## Documentation

Docs here are a reference for a reader six months later. Write in the imperative ("Copy the config
file", never "You should"), in paragraphs that keep the reasoning, factual rather than promotional.
Add every new doc to `mkdocs.yml` navigation. Notes naming nothing in this repo belong on the hub
(`~/docs`).

**A commit or doc says what the thing is and what changed, never what work needed.** It names no
employer, no employer VPN or network, and no incident at work that prompted the change.
"Individual to each computer" is a whole reason.

**A doc earns its lines by explaining what the code cannot state** — a decision, a rejected
alternative, a non-obvious constraint, a measured tradeoff. Never write a list a command produces:
`task --list-all`, `dotfiles packages list --source <x>`, `eza -1 install/tool-sets/`, `<tool> --help`. If
`--help` would regenerate a section correctly, delete it. `docker.md`, `tmux-sessions.md` and
`custom-installers.md` are the models; nothing in them changes when code changes.
`docs/development/docs-audit.md` is the dated baseline — add to it, never edit it.

**A page never explains a mechanism its module docstring explains.** Two sources for one subject
diverge. `task docs:duplication` ranks pages by six-word runs shared with docstrings under
`src/dotfiles/`.

**Search `docs/learnings/` by symptom before diagnosing anything** — `rg -i "no route to host"
docs/learnings/`. Nothing surfaces the directory at the moment something breaks, so it is only
consulted when searching it is a deliberate first step. A learning quotes its error verbatim, because
the literal string is what gets searched. Keep one to 30–50 lines: Problem, Solution, Key Learnings.

The `dotfiles` CLI's three reconcile verbs are `plan`, `apply` and `check` — `check` reports what is
*wrong*, which a machine merely behind on versions is not. `dotfiles --help` and
`docs/architecture/management-interface.md` cover the rest.
