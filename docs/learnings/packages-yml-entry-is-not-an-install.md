# A packages.yml Entry Is Not an Install

## Problem

The offline WSL box died at the node phase with `fnm not found`, even though
`fnm` had a full `cargo_packages` entry in `packages.yml` — github repo, binary
pattern, description, tags. Three independent faults stacked up behind that one
message:

1. **No declaration listed it.** None named `fnm` under `cargo_packages`, so the
   cargo phase never had it to install. An entry in `packages.yml` only describes
   *how* a tool installs; the box's profile and the tool sets it takes decide
   *whether* it installs on this machine.
2. **The bundle could not have downloaded it anyway.** `{target}` expands to a Rust
   target triple, and fnm names its assets after the OS word — `fnm-linux.zip`,
   `fnm-macos.zip` — so the URL would have 404'd. The zip repackager also assumed
   broot's fat-zip layout (a target-named subdirectory) and could not see a binary
   sitting at the archive root.
3. **`install.sh` could not see it once installed.** It put only `~/.local/bin` on
   PATH, while `update.sh` carried the full set, so a phase consuming what an
   earlier phase installed to `~/.cargo/bin` worked on update and failed on install.

Offline made the stack visible because `cargo binstall` cannot paper over a missing
bundle entry when there is no network to fall back on.

## Solution

Adding to `packages.yml` is half the change — add the tool to the tool set or profile
that needs it, and check the asset name the bundler will construct actually exists:

```bash
gh api repos/<owner>/<repo>/releases/latest --jq '.tag_name, (.assets[].name)'
```

`linux_target` and `darwin_target` override the triple for tools named some other
way. The two entry points cannot diverge on PATH any more, because there are no
longer two: the whole install runs in one Python process and `Stage` in
`src/dotfiles/plan.py` is the single ordering every provider is placed in.

## Key Learnings

- packages.yml describes an install; a tool set or profile requests one. A tool in the first
  and none of the second is dead configuration that reads as working.
- A phase that consumes what an earlier phase installed is an ordering *and* a PATH
  dependency — the installers never read `.zshenv`.
- Test the invariant, not the instance: `tests/resolver/test_validate.py` asserts
  that any tool set with `npm_globals` also installs fnm, read off disk rather than
  from a list of names, so a new tool set is covered the day it is written.
- Anything the bundler only exercises for one tool (a zip layout, a naming scheme)
  should be a function with unit tests, not an inline block that has never met a
  second shape.
