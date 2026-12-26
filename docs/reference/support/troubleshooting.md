# Troubleshooting

## Start here

```sh
dotfiles plan        # symlink health and drift from the declared packages
dotfiles packages check   # declared in packages.yml but not installed
```

Between them these answer most of "why isn't this working", and they answer it
against the current state rather than against a guess. Run them before reading
further.

Also search the learnings by **symptom**, not by tool — the error string is what
was recorded:

```sh
rg -i "no route to host" docs/learnings/
```

## Command not found after installing

Check where the shell is actually looking:

```sh
echo $PATH | tr ':' '\n'
```

If the directory is missing, the shell has not been reloaded (`exec zsh`) or the
entry was added to the wrong end of `.zshrc` — `add_path` prepends, so the last
call wins. See
[Package Management](../../architecture/package-management.md#installation-location-strategy).

## Config changes not taking effect

A deployed config is a symlink into the current generation, a snapshot of the
repo taken at the last apply. A config that is not such a link is a copy, and no
apply changes it:

```sh
eza -l ~/.config/zsh/.zshrc   # should point into ~/.local/share/dotfiles/generations/current/home
dotfiles symlinks apply       # reconcile every declared link
```

An edit in the repo reaches that snapshot only once the engine is rebuilt with
it. `dotfiles update` rebuilds the engine and applies the symlinks.

## ZDOTDIR lives in a different file per distribution

`ls /etc/zshenv /etc/zsh/zshenv` says which one this machine has; whichever it
is should contain `export ZDOTDIR="$HOME/.config/zsh"`. Reaching for the wrong
spelling is silent, because zsh reads the other and says nothing. The `zdotdir`
row in `install/system.yml` is opt-in. `dotfiles apply` writes it on a box that
takes the `interactive-shell` tool set, or whose profile names the row. On such a
box, a missing one means the apply did not finish — or was never run, the
bootstrap having only installed the CLI.

There is deliberately no `~/.zshenv` or `~/.zprofile`; see
[Architecture](../../architecture/index.md).

## A Neovim "module not found" is a stale symlink, not a plugin problem

That is true whenever the error arrives immediately after a repo change. Land
the change, then run `dotfiles update` before touching anything in `lazy.nvim`.
The installed engine deploys the base it was built with, so `dotfiles symlinks
apply` alone does not carry a repo edit. `update` rebuilds the engine and
applies the symlinks.

## Ghostty needs a full restart for some theme changes

See [Ghostty Shader Reload](../../learnings/ghostty-shader-reload.md).
