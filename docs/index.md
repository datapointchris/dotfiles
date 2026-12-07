# Dotfiles

Cross-platform machine configuration for macOS, WSL Ubuntu, and Arch Linux.
Manifest-driven installation, with shared configs and one directory per machine
coordinate beside them.

## Documentation

- [Apps](apps/index.md) — the personal CLI tools, each covered only where `--help` cannot say it
- [Architecture](architecture/index.md) — how the repo is organized and why: the coordinate model,
  what a manifest declares, how each install method works, what a run leaves behind
- [Configuration](configuration/index.md) — per-application config that needed a decision recorded
- [Reference](reference/index.md) — rebuilding a machine, the symlinks manager, the task runner,
  troubleshooting, and the restricted-network runbook
- [Development](development/index.md) — the test tiers, publishing this site, the docs audit record
- [Learnings](learnings/index.md) — one page per bug or measured lesson, searched by symptom

## Install

On a box that develops dotfiles, clone it and build the CLI from the clone:

```bash
git clone https://github.com/datapointchris/dotfiles.git ~/dotfiles
cd ~/dotfiles
bash install.sh
dotfiles profile init --machine <this box's name> --platform <its platform bundle>
dotfiles apply
```

On every other box, install a release from the package index. The release
carries the configs, shell and apps it deploys, so the box needs no clone:

```bash
uv tool install --force dotfiles --index datapointchris=<url>
dotfiles profile init --machine <this box's name> --platform <its platform bundle>
dotfiles apply
```

`<url>` is the `datapointchris` row under `uv_indexes` in `install/packages.yml`.
`dotfiles update` keeps either box current: from the clone on the first, and
from the index on the second.

`install.sh` is a bootstrap and nothing more: it puts uv and the `dotfiles` CLI
on the box, then prints those commands rather than running one. Converging is a
separate decision because it is a long networked run, and it is worth seeing
`dotfiles plan` first on a machine whose downloads are firewalled — with
`--offline` or `--cached` there, since a plan measures upstream by default.

The profile decides what a machine gets. Each box keeps its own at
`~/.config/dotfiles/profile.yml`, written by `dotfiles profile init`, and
`schemas/profile.schema.json` is its contract. A profile names the tool sets in
`install/tool-sets/` that carry the tools several machines share, and the
overlays it stacks over base.

There are no manual prerequisites on any platform. The apply sets up Homebrew,
and writes `ZDOTDIR` into the system zshenv itself, picking `/etc/zsh/zshenv` or
`/etc/zshenv` per distro. Restart the terminal or `exec zsh` when it finishes.

Rebuilding a machine from scratch, including what the automation cannot do:
[Rebuilding a Machine](reference/rebuilding-a-machine.md).

## Finding things

Every tool has `--help`, and that is the reference for its flags. For what
exists rather than how to call it:

```bash
dotfiles --help      # every machine operation, from anywhere
task --list-all      # the repo's own tasks: setup, tests, docs (from inside the repo)
howto list           # everything indexed, by collection
howto find <term>    # search tools, functions, aliases and keybindings at once
theme list
```

If something is broken, [Troubleshooting](reference/support/troubleshooting.md)
opens with the three commands that diagnose most of it, and
`rg -i "<the error>" docs/learnings/` searches the debugging record by symptom.
General technical notes that name nothing in this repo live on the hub at
<https://docs.ichrisbirch.com/>, so a symptom search covers both.
