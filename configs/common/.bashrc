# shellcheck shell=bash
# shellcheck disable=SC1091

# Claude Code sources this file to build its Bash tool's shell, then copies every
# alias, function and shopt it defines into each command an agent runs. Agents
# get stock bash instead: `ls` as ls, `diff` as diff, globs matching case.
[[ -n "${CLAUDECODE:-}" ]] && return

DOTFILES_SHELL_DIR="${DOTFILES_SHELL_DIR:-$HOME/.local/shell}"

# Deployed by `dotfiles symlinks apply`, and sourced without testing for them.
# Whether they are there is the declaration's question, and `dotfiles symlinks
# check` answers it by name rather than by a path this file happened to try.
source "$DOTFILES_SHELL_DIR/colors.sh"
source "$DOTFILES_SHELL_DIR/formatting.sh"
source "$DOTFILES_SHELL_DIR/functions.sh"
source "$DOTFILES_SHELL_DIR/aliases.sh"
source "$DOTFILES_SHELL_DIR/prompt.bash"

# Guarded, and deliberately: `~/.env` is written by `dotfiles env apply`, which
# runs after this file is deployed. A fresh box has a shell before it has this,
# and bootstrap ordering is not a fault to report.
[[ -f "$HOME/.env" ]] && source "$HOME/.env"

# The coordinate layers, read off the disk. `symlinks apply` deploys only the
# directories this machine's coordinates select and prunes the ones it no longer
# does, so this tree is the resolved answer — no list in `~/.env`, and nothing to
# fall out of step with it. nullglob keeps an unmatched pattern from arriving as
# a literal, which is bash's default and the reason the old loop tested -r.
shopt -s nullglob
for layer_file in "$DOTFILES_SHELL_DIR"/*/*/*.sh; do
  source "$layer_file"
done
shopt -u nullglob
unset layer_file

# Machine-local file, after the layers so it can build on what they exported.
# Guarded where the layers above are not, and for the opposite reason: this one
# is declared in `install/flags.yml` and never deployed, because it holds shell
# code that deliberately stays out of this repo — internal hostnames and the
# like. safekeep restores it, so it is legitimately absent between an apply and
# that restore, and `dotfiles check` is what reports it rather than this line.
[[ -f "$DOTFILES_SHELL_DIR/local.sh" ]] && source "$DOTFILES_SHELL_DIR/local.sh"

# Guarded: rustup writes this, dotfiles never deploys it, so its absence says
# nothing about whether this machine is converged.
[[ -f "${CARGO_HOME:-$HOME/.cargo}/env" ]] && source "${CARGO_HOME:-$HOME/.cargo}/env"

# Bash's history file, set here and never exported, so zsh keeps its own.
HISTFILE="${XDG_STATE_HOME:-$HOME/.local/state}/bash/history"
[[ -d "${HISTFILE%/*}" ]] || mkdir -p "${HISTFILE%/*}"

command -v zoxide >/dev/null 2>&1 && eval "$(zoxide init bash)"
command -v fzf >/dev/null 2>&1 && eval "$(fzf --bash)"
