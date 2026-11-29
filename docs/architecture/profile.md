# A Box's Profile

A profile is one file, `~/.config/dotfiles/profile.yml`, that says what a box is and
what it installs. It carries a manifest's keys and adds `overlays`, the trees laid
over this repo's own. `src/dotfiles/profile.py` reads and writes it, and
`dotfiles profile init` and `dotfiles profile show` are its verbs. The engine still
reads `install/manifests/`, and a profile is written beside the manifest until the
engine reads it instead.

## The profile lives on the box, so no box's declaration is public

Every manifest in `install/manifests/` is public with the rest of the repo. That
makes each box that it names public, and each private tool that it installs. The
profile sits in the box's config directory instead. The box's own backup keeps it.
The repo publishes the format and never an instance of it. When a box loses its
profile, its backup restores the file, or `dotfiles profile init` writes it again.

## A profile names rows, never a switch that gates them

In a manifest, `desk_nudge: true` gated one row. `primary_workstation: true` gated
three unrelated timers. Neither name said what it switched on, and no one name fits
three unrelated timers. A profile names each row under its section's key instead,
so the three timers are three names under `user_timers`. No grouping word stands
between the box and the row. The same reasoning renamed `auth` to `logged_in_clis`
and the `host` axis to `virtualization`. "Host" names a machine elsewhere, so
`host: native` read as a machine's name. Two booleans stay, `nvim_plugins` and
`deploy_by_copy`, because each swaps a mechanism and has no row behind it.

## The dataclass is the schema, and the loader reads through the same hints

`schemas/profile.schema.json` is generated from the `Profile` dataclass. Its type
hints give each property's type, and its attribute docstrings give each property's
description. The loader builds a `Profile` by walking those same hints. The
published schema and the loader then accept the same files, with no second rule to
drift from the first. A test fails when the committed schema differs from what the
dataclass derives, and `task schemas:write` regenerates it.

*Rejected:* pydantic. It derives a schema and validates in one call. The tool
installs on every box, including one fed only by an offline bundle. The catalog in
`src/dotfiles/catalog.py` already reads its rows by walking dataclass hints, so the
dependency would add a second way to do one job.

## Converting a manifest reads one file, so a manifest from any commit converts

`dotfiles profile init --from-manifest` reads the manifest it is handed and nothing
else from the repo. So `git show <commit>:install/manifests/<name>.yml | dotfiles
profile init --from-manifest -` works on a box with no checkout of that commit.
Every value that the converter writes passes through the profile's own reader. A
converted profile therefore meets the rules that a hand-written one meets.

`system_packages: core` is refused rather than widened to every package. The tier
belonged to the server manifest alone. Widened, it would install far more than the
manifest declared.

`init` refuses to replace a profile that is already there. `--force` replaces it.
The file is written beside its target and renamed over it, so a write that dies
part way leaves the old profile whole.
