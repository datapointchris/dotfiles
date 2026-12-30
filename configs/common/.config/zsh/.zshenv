# shellcheck shell=bash
# Each tool's home under the XDG directories, from the file the systemd user manager
# reads too, so a shell and a unit agree. Exported over whatever the parent passed,
# because a tmux server started before the move still hands every pane the old homes.
if [[ -r "$HOME/.config/environment.d/tool-homes.conf" ]]; then
  set -a
  # shellcheck source=/dev/null
  source "$HOME/.config/environment.d/tool-homes.conf"
  set +a
fi

# Minimal PATH for non-interactive shells (SSH commands, cron, scripts).
# Full PATH setup with logging and platform branching is in .zshrc.
#
# fnm's default alias comes first so bare `node` is the fleet version rather
# than whatever brew last upgraded to. It has to be here and not in .zshrc:
# pre-commit hooks, agents and scripts run non-interactive, and that is exactly
# where the wrong node bites — life pins 24 and its vitest suite fails
# outright on 26. --use-on-cd in .zshrc handles per-directory overrides on top.
#
# $HOME/.local/share/goroot/bin is the Go toolchain itself, and it belongs here
# rather than only in .zshrc for the same reason as fnm. Without it `go` is on no
# PATH a non-interactive shell has: gopls fails to load every Go workspace, and
# `dotfiles check` reports every declared Go tool unmeasurable because nothing can
# run `go version -m` to read them.
#
# /opt/homebrew is Homebrew's prefix on Apple silicon, and no macOS default PATH
# names it, where Intel's /usr/local/bin is on every one. /opt/local is MacPorts',
# ahead of both so a Mac that takes MacPorts runs its ports.
#
# The cargo and Go bins come from the homes the file above set. Held to
# toolchain.TOOL_PATH_DIRS by tests/cli/test_apply.py, which is the only thing that
# stops this line and that tuple drifting apart again.
export PATH="$HOME/.local/share/fnm/aliases/default/bin:$HOME/.local/share/npm/bin:$HOME/.local/bin:$CARGO_HOME/bin:$GOPATH/bin:$HOME/.local/share/goroot/bin:/opt/local/bin:/opt/local/sbin:/opt/homebrew/bin:/opt/homebrew/sbin:/usr/local/bin:$PATH"

# terraform checks for a new release on each run, and keeps that check in
# ~/.terraform.d, which no variable moves.
export CHECKPOINT_DISABLE=1

# The prefix this Mac's brew is under, which .zshrc builds the GNU tools' paths and
# brew's completion directory from.
if [[ -z "${HOMEBREW_PREFIX:-}" ]]; then
  for brew_prefix in /opt/homebrew /usr/local; do
    if [[ -x "$brew_prefix/bin/brew" ]]; then
      export HOMEBREW_PREFIX="$brew_prefix"
      break
    fi
  done
  unset brew_prefix
fi

# Absolute, so a command run with HOME pointed at a scratch directory still shares
# this cache instead of compiling everything again. An apply names the same cache in
# Go's env file, for a go that no shell started. tool-homes.conf names the module
# cache, with GOPATH. -modcacherw keeps a module cache deletable, because Go
# otherwise leaves it read-only and nothing cleaning a temporary directory can
# remove it. -trimpath keeps a package's directory out of its build cache key, so
# every worktree of a commit shares one compile instead of caching its own. Stack
# traces then name files by module path rather than absolute path.
export GOCACHE="${GOCACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/go-build}"
export GOFLAGS="${GOFLAGS:--modcacherw -trimpath}"

# A desktop session starts from a login shell that reads this file and not .zshrc.
# So does AeroSpace's zsh -c. Each program they start, such as a terminal run with
# -e, finds the editor here.
export EDITOR="nvim"

# SSH sessions inherit no locale (no SendEnv/AcceptEnv), leaving LC_CTYPE=C,
# where zsh's $'\uXXXX' escapes fail with "character not in range".
export LANG="${LANG:-en_US.UTF-8}"

# sops looks in ~/Library/Application Support on macOS, so a Mac decrypted nothing.
export SOPS_AGE_KEY_FILE="${SOPS_AGE_KEY_FILE:-${XDG_CONFIG_HOME:-$HOME/.config}/sops/age/keys.txt}"

# Claude Code's Bash tool runs bash rather than the login shell. The model writes
# bash, and two zsh defaults break it: an unquoted variable is not word-split, and
# a glob matching nothing aborts the command. Here and not in .zshrc because a
# tmux pane starts claude from non-interactive zsh. Below the PATH line, so a Mac
# resolves Homebrew's bash ahead of its own 3.2. A systemd unit reads none of this
# file, so environment.d/claude-code-shell.conf sets it for the sessions a unit starts.
CLAUDE_CODE_SHELL="$(command -v bash)"
export CLAUDE_CODE_SHELL

# Claude Code puts each session's scratch under $CLAUDE_CODE_TMPDIR/claude-<uid>,
# and /tmp by default. A session builds virtualenvs and clones there, and on a
# tmpfs /tmp those are held in RAM. /var/tmp is on disk on every platform. A
# systemd unit reads none of this file, so environment.d/scratch-on-disk.conf sets
# the same for the sessions a unit starts.
export CLAUDE_CODE_TMPDIR=/var/tmp

# On macOS Claude Code keeps its login in a Keychain item. When
# CLAUDE_SECURESTORAGE_CONFIG_DIR is set, even to ~/.claude, the item's name
# carries a hash of that directory. A session with a CLAUDE_CONFIG_DIR of its own
# needs the variable to reach the desk's login. So every session sets it, and all
# of them read one item. To run a second account side by side, unset it.
if [[ "$OSTYPE" == darwin* ]]; then
  export CLAUDE_SECURESTORAGE_CONFIG_DIR="$HOME/.claude"
fi
