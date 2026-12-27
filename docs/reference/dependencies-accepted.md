# Dependencies accepted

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
  an ID from the `vivaldi-extensions` row and applying stops the policy that installs it. A Mac
  gets the shorter list once its person installs the profile that the apply offers again.
