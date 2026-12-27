---
icon: material/lightbulb
---

# Learnings

Each learning is one bug, gotcha, or measured lesson from dotfiles development.

## Search by the symptom, not by the tool

Reach for these before diagnosing a broken install, a tool that stopped working, or an
error that makes no sense. A learning quotes the error text verbatim wherever there is
one, so the string on screen is the string to search for:

```bash
rg -i "no route to host" docs/learnings/
```

The site search above covers the same ground from a browser.

General technical notes that name nothing in this repo live on the hub at
<https://docs.ichrisbirch.com/>, so a symptom search covers both.

## The record, listed by what it looked like

- [App Installation Patterns](app-installation-patterns.md) — a new CLI tool and no obvious place
  for it; the four categories, and what picks between them
- [uv Tool Git Pins and Self-Update](uv-tool-git-pins.md) — the updater reports a tool already at
  the latest version, and the tool itself announces one eight releases newer
- [uv tool install Ignores the Lock](uv-tool-install-ignores-the-lock.md) — a git tool exits 3 on
  every clean run as installed while its CI passes, because the install resolved dependencies
  newer than its `uv.lock`
- [Undeclared Transitive Dependency](undeclared-transitive-dependency.md) — `ModuleNotFoundError:
  No module named 'click'` from the installed tool, after ruff, mypy, pytest and four CI jobs
  passed and the change merged
- [Symlinks Path Gotchas](symlinks-path-gotchas.md) — `.gitconfig` silently stops being symlinked,
  and a second path bug beside it that the unit tests did not catch
- [A Test Writes Through a Deployed Symlink](a-test-writes-through-a-deployed-symlink.md) — every
  tool that resolves the repo registry fails at once, and a deployed config is no longer a symlink
- [WSL Credential Helper Exec Format Error](wsl-credential-helper-exec-format-error.md) —
  `git-credential-manager.exe: Exec format error`, re-authenticating does nothing, and a reboot
  fixes it
- [pre-commit Stash Recovery](pre-commit-stash-recovery.md) — a killed pre-commit run and the tree
  comes back without the unstaged changes
- [Shared Stash Across Worktrees](shared-stash-across-worktrees.md) — edits disappear from one
  worktree and surface in another, and `git stash pop` conflicts on files the branch never touched
- [Task Shell Printf Compatibility](task-shell-printf-compatibility.md) — `invalid format char: *`
  from a `printf` that runs fine in a bash script
- [Profiling Zsh Startup](profiling-zsh-startup.md) — new shells intermittently take six seconds
  while most of them open in under half of one
- [Resilient Installation Patterns](resilient-installation-patterns.md) — one unresolvable name
  aborts a whole `brew install` batch, and the loss surfaces phases later as a missing binary
- [cargo-binstall Falls Back to Compiling Only Where a cargo Exists](cargo-binstall-falls-back-to-compiling.md) —
  an install pauses for minutes with no output, which cannot be told from a deadlock, a source-built
  StyLua refuses a `goto` label, or a crate fails with exit 94 and `Fallback to cargo-install is
  disabled`
- [A packages.yml Entry Is Not an Install](packages-yml-entry-is-not-an-install.md) — `fnm not
  found` on the offline box, with a complete `packages.yml` entry sitting right there
- [A CIFS Mount Hides a Missing Helper](cifs-mount-hides-a-missing-helper.md) —
  `mount error(113): No route to host` on a fresh distro, with DNS, hosts and routing all correct
- [Pyright Config File Precedence](pyright-config-file-precedence.md) — a basedpyright warning
  survives every LSP setting that should suppress it, including `ignore = { '*' }`
- [Ghostty Shader Reload](ghostty-shader-reload.md) — an edited GLSL shader keeps rendering the old
  picture after a config reload, so every round of tuning looks identical
- [The ORA by Kanto Volume Drop-in](usb-dac-lies-about-its-volume-range.md) — the lower half of the
  volume slider is silent on a USB DAC, and waybar's percentage means nothing
- [A USB Interface Keeps Its Own Master Volume](a-usb-interface-keeps-its-own-master-volume.md) —
  output to a USB mixer is barely audible with every control at full, and its meters do not light
- [A Pro Console Overdrives a Consumer Speaker Input](a-pro-console-overdrives-a-consumer-speaker-input.md)
  — music distorts above about 65% desktop volume while the room is still quiet, and turning up the
  speakers' own knob stays clean
- [Finding Where a Slow Run Went](finding-where-a-slow-run-went.md) — `dotfiles check` and `apply`
  take five silent minutes, and nothing in the output or the run record says which part was slow
- [A Conflicting Package Blocks an Install Forever](a-conflicting-package-blocks-an-install-forever.md)
  — `yay -S exited 1` on every run after a four-minute source build, with the reason only in the
  transcript
- [Go Was on No PATH, and Nothing Said So](go-was-on-no-path-and-nothing-said-so.md) — Go tools
  report an `unknown` version so `apply` never upgrades them, and gopls cannot find `go`
- [A Unix Socket Path Is Shorter Than tmp_path](unix-socket-path-is-shorter-than-tmp-path.md) —
  `tmux.sock (File name too long)` at fixture setup, on macOS only
- [tmux Before 3.6 Can Lose a Pane's Exit Status](tmux-before-3-6-can-lose-a-panes-exit-status.md)
  — a `remain-on-exit` pane reads dead with no status forever, its command `<defunct>` under the
  server, on CI only
- [A Cache Outlives the File You Restored](a-cache-outlives-the-file-you-restored.md) — a test
  fails on a mutation the file no longer contains, and two identical mypy runs disagree by hundreds
  of errors
- [Hyprland Keeps the Config Format It Started With](hyprland-keeps-the-config-format-it-started-with.md)
  — "You are using the .conf config format" survives a deployed `hyprland.lua` and a reload, then
  `keyword can't work with non-legacy parsers. Use eval.` from every script
- [A /bin/sh Stub Is Bash Here and Dash on CI](a-sh-stub-is-bash-here-and-dash-on-ci.md) — a test
  passes locally and fails on CI with `FileNotFoundError` for a file its stub writes, because dash
  printed `Bad substitution` into a tmux pane
- [Reloading a Running fzf From Outside](fzf-reload-from-outside.md) — a `change-header` chained
  after `reload-sync` over `--listen` answers 200 and does nothing, and a reload must not blank the
  list when a provider is unreachable
- [/tmp Has a Per-User Quota Below Its Size](tmp-has-a-per-user-quota-below-its-size.md) — `go
  build` fails with `disk quota exceeded` while `df` shows gigabytes free on `/tmp`
- [Removing iwd Renames wlan0 at the Next Boot](removing-iwd-renames-wlan0.md) — after a reboot,
  Wi-Fi stays disconnected and asks for the saved password again
- [macOS Deletes a Hand-Placed Managed Preference](macos-deletes-a-hand-placed-managed-preference.md)
  — Vivaldi opens without its force-installed extensions, and every apply finds the policy plist
  `missing` again
