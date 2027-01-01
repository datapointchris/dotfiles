# System Configuration

A machine is not converged when its packages are installed. It still has to do
these things:

- hold the group memberships that those packages assume
- enable the units that they ship
- unlock the login keyring with the password typed at TTY1
- point `/etc/zshenv` at the XDG config
- run zsh as its login shell
- on a Mac, hold its `defaults` keys where this repo put them

`install/system.yml` declares all of it. Four kinds share one mechanism and live
in `src/dotfiles/providers/sysconfig.py`. Preference keys are their own kind, in
`providers/macdefaults.py`. The Dock's apps are one array of tile dictionaries
rather than a typed key, so they are another kind, in `providers/dock.py`. It is
the one macOS row whose repair restarts an app. Commands run on an interval are their own kind, in
`providers/timers.py`, and commands kept running are another, in
`providers/user_services.py`. What is left shares no mechanism at all and is
`providers/steps.py`. Root is `src/dotfiles/privilege.py` and nowhere else. Each
of those docstrings is the account of how its own rows converge. This page holds
what no one of them can state.

## Configuration is a second file because payload is a different question

Every section of `install/packages.yml` names bytes: something that arrives from
somewhere, carries a version, and can fall behind. A group membership has none of
those properties. One file for both would make `packages` the noun a reader
reaches for to ask whether this account is in the docker group, and the `system`
resource exists so that it is not. The header of `install/system.yml` makes the
argument at the point where a row gets added.

## An entry narrows itself, and one narrowing forces a second pass

A package section is one question asked of every machine. These rows are not:
three of them can turn on three unrelated conditions, so the condition sits on
the entry instead. `SystemConfig` in `src/dotfiles/catalog.py` carries the fields
and refuses a key that is not one of them.

`requires_package` is the only narrowing that depends on the rest of the plan:
what a machine installs is settled before what a machine configures can be.
`src/dotfiles/registry.py` orders the providers so that dependency is satisfied
by position, which is what keeps it from being a special case in the resolver.

## Every read is unprivileged, and a new row has to keep it that way

`check` never escalates. That is what lets it run from a plain shell, on a timer
with nobody at the keyboard, and inside a container that has no passwordless
sudo. It holds only because every observation was chosen for a read that needs no
root, so a new row is not free to observe itself however it likes. A row that
cannot be seen unprivileged reports `UNKNOWN` with its reason instead of
guessing.

`src/dotfiles/privilege.py` holds the acquisition model and the design it
reversed.

## `steps` is the name for no shared mechanism

Rows with nothing in common except needing to be reconciled. Each is a pair of
functions in `providers/steps.py`, and `tests/resources/test_steps.py` asserts
that the declared set and the implemented set match in both directions. These
are worth knowing about from here.

**The scheduled check is a `steps` row.** `providers/steps.py` hands it to
`providers/schedule.py`, which installs the timer and argues why a machine opts
in rather than getting one by default. What each check leaves for a reader who
is not watching is `src/dotfiles/status.py`.

Its state depends on the profile it is measured for. A profile's
`check_schedule` overrides the deployed config's `[schedule] enabled` for that
machine. A machine that declines still plans the row, so a timer installed
earlier is found and removed. `registry.SystemConfigProvider.states` is how the
profile reaches the row.

**The `/etc/hosts` sudo grant is a `steps` row, though it writes one file.** A
`managed_files` row observes by reading the file, and a sudoers drop-in cannot be
read unprivileged. On Arch, `/etc/sudoers.d` is 0750, so the row would report
missing forever and ask for a password on every apply. A managed file is also
installed unchecked, and one unparseable drop-in stops sudo running at all. The
step reads the grant's effect from `sudo -n -l` instead, through
`privilege.passwordless`. It installs nothing that `visudo` has not parsed first.

**A step runs at `system_config` unless its row names `system_apps_config`.**
Every other `system.yml` row runs last, after what it configures is installed.
`xcode-developer-directory` cannot wait that long. Once the App Store installs
Xcode, macOS makes it the developer directory by itself, and `git` refuses to run
until its license is accepted. The brew upgrade runs `brew tap`, and every clone
from the toolchains on runs `git`. So a license accepted at the end left each of
them refused until a second apply. The row's state is the selection and the
license together, because the selection alone reads as matched the moment Xcode
lands.

*Rejected:* running every step at the earlier stage. `check-schedule` reads the
config the symlink pass deploys, and the iOS platform download takes minutes.

**`install/wsl/docker-repo.sh` is deliberately not a row.** Nothing in the
install path runs it. WSL borrows its engine from Docker Desktop, and
`docs/configuration/docker.md` presents that script as the manual escape hatch
for a machine that cannot have Docker Desktop. Declaring it would make the
installer run it, and that page promises the reverse.

## A timer row's unit runs `dotfiles timers run`, never the command itself

A row's unit starts `dotfiles timers run <name>` rather than the command. So
every run is recorded by this repo's code, whatever the command is.
`timer_reports.py` says what a record holds.

dotfiles posts the record nowhere. Where a machine runs an OTLP agent, the agent
tails the reports directory and ships each line. That keeps one path for
everything a machine produces, and the agent queues on disk while the collector
is out of reach. A machine with no agent keeps the file, and `dotfiles check`
reads each row's newest run from it.

A run passes on exit 0, and on each code the row lists in `passing_exit_codes`.
The list is for a command whose nonzero exit says it waits rather than that it
broke, such as a send that holds its work until a server answers. Read as a
failure, every fire during an outage would fail the unit, and `dotfiles check`
would call the row stale with nothing for a person to fix.

*Rejected:* wrapping such a command in `sh -c` to turn its code into 0. The
line would then record 0, and a reader could no longer tell a wait from a send.

`dotfiles check` names each installed timer that no row declares, with the
command that removes it, and removes nothing. Under `--entry`, every other timer
would read as undeclared. So when a row replaces timers, its `supersedes` key
names them. Once the row's own units install, `apply` disables and deletes
each superseded timer's units. Even where no session reaches a box, its next
apply sheds the old timer, as a package's `supersedes` row does for a package.

A row marked `opt_in: true` applies only where a profile or a tool set names it
under its section's key, such as `user_timers` or `systemd_units`. The header of
`install/system.yml` lists the narrowing keys.

Some timers build a thing that syncs to the other machines, such as a search
index. Each of those is opt-in, because running it on every machine would repeat
the work.

The unit that runs what a desk's own sessions queued is opt-in too. A profile
names it for one desk at a time, and only once that desk holds the service's
client and secret.

`mas_apps` is the one `packages.yml` section that takes the same mark. Every Mac
takes every App Store app the catalog lists, so a profile names no App Store row
to get one. Xcode is the exception. Its row is opt-in, and the
`swift-development` tool set names it under `mas_apps`, beside the two Xcode
steps, so only a Mac that builds iPhone apps takes it.

*Rejected:* a list of names for the whole section, as `github_releases` takes.
Every Mac's profile would then repeat each app that every Mac wants.

## A service row applies where the plan installs its program

A `user_services` row keeps a command running, and that command is a program some
`packages.yml` entry installs. So the row applies only where the first pass plans
that program, and names it once, in `argv`. A Linux server on a trusted network
that never installs the program owes no unit, and its apply has nothing to fail.

*Rejected:* widening `requires_package` to every section. It reads system
packages alone, and a cask or a release sharing a name with one would carry
existing rows, such as the docker group, onto machines they were never written
for.

## A browser's extensions are configuration where the browser has a policy

Vivaldi is the browser on every machine for now. Zen and LibreWolf were both
tried before it and dropped, so neither is installed or configured here.

Safari's extensions are App Store apps, so they are declared in `packages.yml`.
Vivaldi's are not. Chromium installs
whatever an enterprise policy file names, which makes the file the declared state
and the extensions a consequence of it. So the set is a `managed_files` row and
not a `vivaldi_extensions` section with a provider behind it: writing one file is
the whole of the work, and a section would be a mechanism built for one short
list.

It takes two rows, because Linux and macOS disagree about what a policy *is*
rather than about where one lives. `install/system.yml` carries both, with the
path that took reading the binary to find and the reason a Mac cannot say this
with a preference key.

The trade is that `dotfiles packages list` cannot see the extensions, and that
one list is spelled twice in two syntaxes. That is what a section and a provider
would earn themselves against. One short list does not.
