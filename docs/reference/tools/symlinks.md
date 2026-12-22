# Symlinks Manager

Deploys this repo into `$HOME`: a common base, plus one `<axis>/<value>`
directory per coordinate axis the machine sits on. `dotfiles symlinks --help`
lists the verbs, and `dotfiles profile show` prints the point a machine sits at.

## Two of the three trees do not mirror into `$HOME`

`configs/` mirrors into `$HOME` directly. `apps/` lands in `~/.local/bin/`.
`shell/` lands in `~/.local/shell/` — shell *code*, functions and aliases,
rather than config, which is why it does not sit under `~/.config`. `TREES` in
`src/dotfiles/symlinks/core.py` is the declaration, and its docstring says
why two of them flatten and one keeps its axis path.

An app whose job is to change the calling shell cannot live in `apps/` at all.
A symlinked command runs in its own process. It cannot export into the shell
that ran it, so it becomes a function in `shell/common/functions.sh` instead.

Go apps, and personal CLI tools like `theme` and `font`, are not symlinked. They
have their own installers — see
[App Installation Patterns](../../learnings/app-installation-patterns.md).

## The trees mean two opposite things by their coordinate directories

`configs/` and `apps/` hold **variants**. They flatten onto the destination, so
exactly one file arrives. The rest are versions this machine did not select.

`shell/` holds **layers**. Every directory this machine's coordinates select is
sourced together, and each keeps its `<axis>/<value>` path so a sourced file
says which coordinate asked for it.

## Two variants may never claim one target

When two files of one tree land at one path, the whole apply is refused and the
refusal names both. `placed_by` in `src/dotfiles/generations.py` makes that
check. It sees only the coordinates of the box it runs on. So
`tests/symlinks/test_coordinate_directories.py` asserts the same at commit time,
against every machine the axes can express.

Across trees, a higher overlay's file replaces a lower one's at the same path.
That is an override rather than a collision, and `plan` names each one.

## Nothing is unlinked before being rewritten

A link already deployed produces no change at all, so `apply` leaves it
untouched. That closes the window a daemon watching its own config regenerates a
default inside. Hyprland found its file gone mid-pass, wrote itself a default,
and the create pass then refused the target as foreign. Never reinstate a pass
that unlinks everything first — the window is closed by deciding per link, not
by ordering two passes. `link_into_home` in `src/dotfiles/generations.py` is
where that happens. It skips a link that already goes through `current`.

## A copy shows nothing of where it came from, so the generation's record says it

A machine whose profile sets `deploy_by_copy: true` gets the same three trees
at the same destinations, written as regular files. The profile declares it,
rather than `os_family` deriving it, because the refusal of symlinks is a box's
policy and not its platform's.

A link names its source and a copy does not. The record of each generation holds
the sha256 of every file it placed, and that stands in for the link. `apply`
removes a recorded copy that no tree declares, and `dotfiles symlinks unlink`
takes back the copies it finds in place. Both compare bytes first, so neither
removes a copy that somebody edited.

`--force` is refused at the door. A copy overwrites a regular file at any target
but a template's, so the flag would decide nothing. The section of
[Generations](../../architecture/generations.md) on a box that refuses symlinks
holds the rest of copy mode.

## A template carries a per-machine value into a file that cannot read one

A file ending in `.tmpl` deploys without the suffix, rendered into the generation
with its `${NAME}` placeholders filled from `~/.env`. It is for a program that
reads its one config file in every process, such as atuin. A value the program
takes from its environment reaches only processes that sourced `~/.env`, and an
`ssh host cmd` never does. `src/dotfiles/symlinks/template.py` holds the syntax.

Every placeholder is a `required:` entry in `install/flags.yml`.
`dotfiles tool-sets check` fails a template whose placeholder some machine
selecting it is never asked for. On that machine only the refused generation
would name the value. The env check and the generated block in `~/.env` list
only the machine's `required:` entries. An unset value refuses the whole
generation, so `apply` leaves every target as it found it.

A regular file can already stand at a template's target. The template then says
whose it is. A file that fits the template, whatever stands where a placeholder
sits, is an earlier rendering, and `apply` replaces it. Anything else is
somebody's file, and `apply` refuses it like a foreign link unless given
`--force`. A copy machine refuses it too, because the template can tell the two
apart where a copy cannot.

A template deleted from the repo takes its rendering with it, as any dropped file
does. `apply` removes what the current generation's record lists and the new one
does not. This is the diff home-manager runs at activation. *Rejected:* an
explicit removal list, as chezmoi's `.chezmoiremove` is. Every template deletion
would need a second edit, and the forgotten edit is the failure this prevents.

*Rejected:* a `templates/` tree with a resource of its own. It is a second walk
with a second collision domain and a new CLI noun, and one file's variants would
sit in two trees: the atuin config's nonfleet variant is a plain file under
`configs/`. *Rejected:* `managed_files` in `install/system.yml`, which writes
root-owned files with escalation and fills only `{user}`. *Rejected:* keeping the
file hand-written and checking only that it names an address, which lets every
other setting in it drift between machines. *Rejected:* a linked config naming no
address, leaving atuin to read `ATUIN_SYNC_ADDRESS` itself. An interactive shell
then syncs to the right server, while `ssh host atuin doctor` on the same machine
reports atuin's hosted service.

## Prune broken links with `apply`, never with `find -delete`

`plan` finds them and `apply` repairs them by pruning, and both touch only links
resolving into this repo. A `find -delete` sweep across `$HOME` deletes every
broken link on the machine, including ones this manager never created and is not
responsible for.

`~/.local/shell/local.sh` is the file that proves the boundary matters. It is a
real file that no repo declares, holding machine-local shell code that exists
nowhere else. It survives every deploy because only a link resolving into the
source tree is ever unlinked.

## The exclusion rules carry their constraints beside the constants

`EXCLUDE_PATTERNS` decides what never gets linked, and path handling around it
has failed in two ways that are easy to reintroduce. Substring matching on
`.git/` excluded `.gitconfig`. Hand-rolled relative paths broke 122 symlinks in
one pass. Both are worked through with the failing code and the regression
assertions in
[Learnings: Symlinks Path Gotchas](../../learnings/symlinks-path-gotchas.md).

`EXCLUDE_SEARCH_DIRS` is a separate list governing where the orphan walk
descends rather than what gets linked, and `SEARCH_DEPTH` bounds how far down it
goes. Both carry their reasoning and their rejected alternatives in comments
beside them in `src/dotfiles/symlinks/core.py`, where anyone about to change a
value is already reading.

## Deciding and acting live in separate modules

`src/dotfiles/generations.py` decides what a generation holds, what stands at
each target, and how `~` switches from one generation to the next.
`src/dotfiles/resources/symlinks.py` turns its plan into findings and its apply
into outcomes. `src/dotfiles/symlinks/core.py` holds the primitives both use.
`src/dotfiles/deploy.py` is the epilogue that runs after a deploy.

Decisions are tested in `tests/generations/` and
`tests/resources/test_symlinks.py`, which build a whole synthetic repo and home
per test. The primitives are covered in `tests/symlinks/`.
