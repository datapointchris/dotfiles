# Generations

A generation is one apply's whole snapshot of base and of every overlay that the box's
profile names. It lives under `~/.local/share/dotfiles/generations/<n>/`, and `~` links
into it only through `current`. `src/dotfiles/generations.py` writes, plans and switches
generations. No verb calls the module yet, so `dotfiles apply` still links `~` straight
into the repo through the symlink resource.

```text
~/.local/share/dotfiles/generations/
├── apply.lock                    the apply lock, never removed
├── 42/
│   ├── base/                     each file base deploys here, and base's install/
│   ├── team-overlay/             the same, from the overlay's working tree
│   ├── home/                     one-hop links into the two trees beside it
│   └── generation.json           each overlay's commit, and each file's sha256
└── current -> 42

~/.config/atuin/config.toml -> ~/.local/share/dotfiles/generations/current/home/.config/atuin/config.toml
42/home/.config/atuin/config.toml -> ../../../team-overlay/configs/common/.config/atuin/config.toml
```

Which directory of each tree deploys comes from `Profile.coordinates`: a platform
bundle's row, or the four axes written out in the profile.

## A generation is whole, so an apply that fails changes nothing

The symlink resource links `~` into the working tree, so every link is live. Every
program then reads each edit in the checkout the moment it lands, a branch switch and a
half-finished pull included. When a run stops part way, some paths are left on the new
tree and some on the old. A generation copies every deployed file before anything in `~`
changes. So when a branch is checked out in base's tree, nothing on the box changes until
the next apply.

Each generation is written under a unique `.staging-` name. It is renamed to its number
only after its record is written. So every numbered generation is complete by
construction. When an apply is killed, its staged directory has no number, so nothing
mistakes it for a generation. The next apply removes it under the lock.

The copy gives each file one owner. `readlink -f` on a path in `~` names the overlay, and
the directory inside it, that the file came from. Within one overlay a path lives in one
directory, so two files that land on one path refuse the generation. Across overlays, a
higher one's file replaces a lower one's, and plan names each replacement as `replace`.
When the lower copy changes after an apply, plan names the path `shadowed`. That edit
would otherwise never reach the box, and nothing would say so.

Templates render into the generation with the box's values. A placeholder with no value
refuses the whole generation rather than leaving one path out. A generation without that
path would remove its link.

## One rename switches every path at once

`~` links only into `generations/current/home/`, never into a numbered generation. So one
`rename(2)` of `current` switches generations. POSIX makes that rename atomic. Each
program then reads the old generation or the new one, never a mix. A path new to the
generation is linked after the rename, so no link points at a file that does not exist
yet. When the generation drops a path, its link is removed after the rename as well.

A failure before the rename leaves `current` and `~` on the previous generation. When the
failure comes after it, only new paths are left unlinked. The next apply links them.

Five generations are kept, the current one among them. `--generation <n>` makes a kept
one current again without writing a new one. That is the rollback. home-manager's
generations work the same way: `~` links into a Nix store path through one profile link.

## apply refuses to discard an edit made through a link

home-manager's store is read-only, so an edit through a link fails there. Here the
snapshot stays writable. Programs such as lazy.nvim rewrite their own files through the
link, and failing those writes would break the program. Each file's sha256 in
`generation.json` catches the edit instead. plan names the file and its source path as
`drift`. apply refuses to replace a drifted generation without `--discard-drift`, and the
edit then stays in its generation until that one is pruned. `--force` keeps its one
meaning: replace a target that this manager did not create.

## A box that refuses symlinks copies from the generation

Where `deploy_by_copy` is set, `~` holds copies of the generation's files, and the
generation holds no `home/` links. There `current` is a file holding `<n>`, written by
write-then-rename after the last copy lands. No rename switches many copies at once.
When a pass stops part way, `~` is left between two generations. plan compares each copy
with both generations' sha256s and names the pass `partly applied`. When a copy matches
the newer generation, plan counts it as the stopped pass's work rather than drift. The
next apply finishes the pass.

## The lock covers only the verbs that write a generation

`apply.lock` is a `flock(2)` on a held descriptor. The kernel releases it when the holder
exits, however it exits, so a crash leaves nothing to clear. The file is never removed,
because removing it would let the next process lock a fresh file while a holder still
held the old one. A second writer refuses at once and names the holder's pid, command and
start time. On Windows, `msvcrt.locking` holds one byte far past the holder's record,
because Windows refuses reads inside a locked range.

Two writers would each stage a generation and then race to rename `current`. Only the
verbs that write a generation take the lock: `apply` and `symlinks apply`. A
resource-scoped apply, such as `packages apply --package <name>`, writes no generation, so
it takes no lock. An unattended install of one package would otherwise fail whenever a
person happened to be applying config on the same box.
