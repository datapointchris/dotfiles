# A Box's Profile

A profile is one file, `~/.config/dotfiles/profile.yml`, that says what a box is and
what it installs. It carries the box's name, its four axes, its tool sets and its own tools, plus
`overlays`, the trees laid over this repo's own. `src/dotfiles/profile.py` reads and writes it, and
`dotfiles profile init` and `dotfiles profile show` are its verbs.

## The profile lives on the box, so no box's declaration is public

A declaration committed here is public with the rest of the repo. That would make
each box that it names public, and each private tool that it installs. So the
profile sits in the box's config directory instead. The repo publishes the format
and never an instance of it.

## A profile names rows, never a switch that gates them

In a manifest, `desk_nudge: true` gated one row. `primary_workstation: true` gated
three unrelated timers. Neither name said what it switched on, and no one name fits
three unrelated timers. A profile names each row under its section's key instead,
so the three timers are three names under `user_timers`. No grouping word stands
between the box and the row. The same reasoning renamed `auth` to `logged_in_clis`
and the `host` axis to `virtualization`. "Host" names a machine elsewhere, so
`host: native` read as a machine's name. A switch stays a boolean only where it
swaps a mechanism, such as `nvim_plugins`, or takes a whole section, such as
`shell_plugins`. Where a switch picked some rows out of a section, the profile names
those rows.

## The dataclass is the schema, and the loader reads through the same hints

`schemas/profile.schema.json` is generated from the `Profile` dataclass. Its type
hints give each property's type, and its attribute docstrings give each property's
description. The loader builds a `Profile` by walking those same hints. The
published schema and the loader then accept the same files, with no second rule to
drift from the first. A test fails when the committed schema differs from what the
dataclass derives, and `task schemas:write` regenerates it.

*Rejected:* pydantic. It derives a schema and validates in one call. The tool
installs on every box, including one fed only by an offline bundle, so each
dependency ships to all of them. Reading a dataclass's hints takes none. The catalog
in `src/dotfiles/catalog.py` reads its rows that way too, through a smaller reader
of five scalar shapes in its own row wording.

## Converting a manifest reads one file, so a manifest from any commit converts

`dotfiles profile init --from-manifest` reads the manifest it is handed and nothing
else from the repo. So `git show <commit>:install/manifests/<name>.yml | dotfiles
profile init --from-manifest -` works on a box with no checkout of that commit.
Every value that the converter writes passes through the profile's own reader. A
converted profile therefore meets the rules that a hand-written one meets. The
converter's tables are its own record of the manifest's keys, so it reads nothing
from the catalog. When a later catalog drops a manifest's vocabulary, the manifest
still converts.

Each comment block above a manifest key lands above the key that it becomes. A
manifest's comments carry the reasons behind its choices, such as why a box takes
one tool set and not another. The profile keeps them where a person editing that
key reads them.

When a manifest's platform sets `network_trust: fleet`, `init` converts it only
with an overlay named by `--overlay`. What that trust value selected moves into an
overlay. Without one, the profile would install less than the manifest did.

`system_packages: core` is refused rather than widened to every package. The tier
belonged to the server manifest alone. Widened, it would install far more than the
manifest declared.

`init` refuses to replace a profile that is already there. `--force` replaces it.
`init` stages the file under a unique name beside its target, then renames it over
the target. So a write that dies part way leaves the old profile whole. The staged
file is removed on any failure. `init` writes mappings in block style and lists in
flow style. When a person appends a key to the file, the file still parses.
