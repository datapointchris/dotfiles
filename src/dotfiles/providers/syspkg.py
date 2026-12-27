"""Installing OS packages: one transaction per manager, and the refresh before it.

The managers differ in three ways and agree on everything else, so each is one
`Manager` record in `MANAGERS` plus one function, rather than an installer apiece.

**Root is per manager, not per package.** pacman and apt write to the system and
escalate, and so does MacPorts, which writes `/opt/local` as root; brew owns its
own prefix and must *not* be run under sudo, which it refuses outright; yay escalates itself per operation and breaks if handed a
prefix it did not ask for. Getting that backwards is not a style question — `sudo
brew` is an error message, and `sudo yay` is a build running as root.

**The refresh is a precondition, not politeness.** `pacman -Syu` before `-S`
because Arch does not support partial upgrades: installing against a stale
database is how a machine ends up with a binary linked against a library version
the repo has already moved past. `apt update` because apt resolves against its
cached lists, and a cache older than the archive's last publish gives 404s on
files that exist. Once per manager per run, not once per package.

**A failed transaction is retried one package at a time.** That is not a
workaround for flakiness, it is how the report gets to name the package that
failed: `brew install a b c` exiting 1 says nothing about which of the three is
broken, and the machine still wants the other two. The bash did this for brew
alone; every manager gets it here, because the reason has nothing to do with
brew.
"""

from __future__ import annotations

import contextlib
import dataclasses as dc
import functools
import json
import shutil
import tempfile
from collections.abc import Sequence
from pathlib import Path

from dotfiles import catalog
from dotfiles import processes
from dotfiles.privilege import Escalates
from dotfiles.privilege import PrivilegeUnavailable
from dotfiles.privilege import refusal
from dotfiles.processes import Completed
from dotfiles.processes import Output
from dotfiles.providers import Kind
from dotfiles.providers import Result
from dotfiles.providers import systemd


@dc.dataclass(frozen=True, slots=True)
class Manager:
    """Every command and trait this repo drives one package manager by.

    An empty field means the manager has no such command, and the readers below
    skip it rather than guess one. The constructor refuses a record missing a field
    that another field makes it owe, so a new manager learns what it owes when its
    record is written rather than inside a repair.
    """

    install: tuple[str, ...] = ()
    """How the manager is told to install, before the names are appended.

    `--needed` and `-y` and `--quiet` are all the same instruction in three dialects:
    do not ask, and do not reinstall what is already there. `apt-get` rather than
    `apt`, which prints "this is not a stable CLI" to stderr on every scripted call.

    `--adopt` is the cask equivalent of the same idea, one step further out. A cask
    whose app is already in /Applications — installed by hand before this repo
    managed it, or restored by Migration Assistant — fails with "It seems there is
    already an App at ...", every run, forever: the evidence check reads `brew list
    --cask`, which never learns about a bundle brew did not put there. `--adopt`
    takes ownership of an artifact *identical* to the one being installed and still
    refuses anything else, so it converges the machine without being able to
    overwrite a version nobody asked to replace.

    Empty for winget, which `providers.winget` drives itself.
    """

    remove_advice: str = ''
    """How a person is told to remove a package. A string to read and paste, not argv.

    Removal is inferred nowhere: a declaration names what a machine should have, and an
    uninstall worked out from what it does not name takes a package off the machine on
    the strength of a typo. The removals this repo performs are the ones a `supersedes`
    row names, reviewed in the commit that wrote it. `uninstall` performs a system
    manager's, and `superseded.UNINSTALL` a user-space installer's. Everything else
    measures the need and stops, with the sentence it stops with built from here.

    `aur` removes as `pacman`, because an AUR package is a pacman package once it is
    installed. `mas` has none — the App Store ships no uninstall verb, so there is no
    command to offer and a wrong one would be worse than none. Nothing looks one up
    for it either, because `evidence.blocker` reads `REMOVE` and an App Store app is
    measured by `by_app_store` instead.

    winget has advice and no `uninstall`, because nothing here removes a winget
    package. It takes no `sudo` and needs none: it asks Windows for elevation itself
    when the package requires it.
    """

    uninstall: tuple[str, ...] = ()
    """How the manager is told to remove one named package unattended.

    Deliberately not derived from `remove_advice` and not the source of it, because the
    two are written for different readers. A person pasting `sudo pacman -R nginx`
    is asked before anything happens, which is right at a prompt and a deadlock in a run
    nobody is watching, so deriving either from the other would put `--noconfirm` in
    front of a person or a prompt in front of a timer.

    **`dpkg --remove` rather than `apt-get remove -y`, and that is the second difference.**
    `pacman -R` refuses while another installed package needs the one being removed, so an
    authorization to remove one name cannot take a set. apt resolves reverse dependencies
    instead, and `-y` answers the confirmation that would have shown the list — so the same
    `--force` authorizing one removal on Arch authorizes an unbounded one on Debian. `dpkg
    --remove` is apt's fail-safe spelling of the same act: same database, same package
    state, and it refuses exactly where pacman does. What it does not do is resolve
    dependencies, which is the whole point here — this is only ever handed one name that a
    `supersedes` row already wrote down.

    **brew takes `--force`.** Without it a pinned formula prints an error and exits 0, so
    the removal reads as done with the formula still installed. brew's autoremove is left
    on. It removes only formulae installed as dependencies that nothing needs any more,
    and nothing else would ever clean those up.
    """

    refresh: tuple[str, ...] = ()
    """What has to happen once before the first install. brew, yay, mas and flatpak
    refresh themselves as part of installing, so naming one here would be a second
    download of the same index.

    `port selfupdate` syncs the ports tree and updates MacPorts itself. `port
    outdated` reads that tree, so a MacPorts Mac sees a newer version only once a
    `selfupdate` has run, which this refresh does before each install. brew's tap
    clone goes stale between installs the same way.
    """

    owner_query: tuple[str, ...] = ()
    """How to ask which package a file on disk came from.

    Only the managers whose answer is not on disk, because this answers one question:
    whether a second copy of a declared binary is something the machine asked for.
    brew needs no query, because `cellar_formula` reads its answer off the link.
    MacPorts writes its files straight into `/opt/local/bin`, so it is asked, and
    `-q` makes it print the port's bare name. A cask, an App Store app and a flatpak put nothing on PATH to
    attribute. winget lists what it installed and never what a file belongs to.
    """

    unchosen_query: tuple[str, ...] = ()
    """How to ask which packages are here to satisfy something else.

    The distinction every manager here keeps, and the one that separates a second
    copy somebody installed from a second copy that arrived underneath one they did.
    Measured in the Arch container: `/usr/lib/go/bin/go` sits beside the tarball's Go
    because yay needs a compiler to build AUR packages, and on the personal
    workstation `ripgrep` and `fzf` are there for the same kind of reason. On macOS,
    poppler pulls in `nss`, whose binaries carry generic names a declared tool can
    share without being the same program.

    brew's `--installed-as-dependency` is disabled, so its dependency set is asked
    for as the complement of `--installed-on-request`.
    """

    requested_query: tuple[str, ...] = ()
    """How to ask which packages somebody chose, for the managers whose answer is
    comparable to a declaration.

    **brew and MacPorts, and pacman and apt are not an oversight.** `pacman -Qqe` and
    `apt-mark showmanual` are the same query, and their answer is a different kind of
    thing: pacman and apt own the base system, so what they call explicitly installed
    includes packages no manifest here would ever name. Measured on an Arch
    workstation —`pacman -Qqe` returns 123 names and 40 of them appear nowhere in
    `packages.yml`, `base`, `linux` and `linux-firmware` among them. Those 40 rows
    would advise `pacman -R` on the kernel. brew and MacPorts each own a prefix of
    their own and nothing in it that was not asked for, so every name either returns
    is one somebody typed. Same reasoning as `packages.undeclared_own_tools` scoping
    itself to owners the plan names.

    **`--installed-on-request` rather than a bare `brew leaves`.** A dependency
    outliving whatever wanted it is a leaf nobody chose, and reporting it undeclared
    asks someone to tidy up after brew rather than after themselves.

    The membership of `REQUESTED` is pinned by a test rather than left to this
    sentence, because a name claiming a category invites an addition that the
    paragraph above would have refused.
    """

    outdated: tuple[str, ...] = ()
    """How the manager is asked what it has installed and behind.

    **A manager comparing against a local index answers from whenever that index was
    last synced.** `pacman -Qu` reports what was behind at the last `-Sy` and nothing
    since. `checkupdates` cures it by refreshing a private copy under `fakeroot`;
    refreshing the real one is not an option, because `pacman -Sy` without the `-u` is
    the partial-upgrade state Arch does not support. apt has the same defect and no
    equivalent, which is what `apt_outdated` does by hand.

    `--nocolor` because `Color` in `pacman.conf` puts escape codes in front of the
    first field, which `names` reads.

    `yay -Qu --aur` rather than a bare `-Qu`: only yay knows an AUR package's upstream
    version, and `--aur` stops the two Arch rows counting the same repo package twice.

    **The cask read is deliberately not greedy.** A cask declaring `auto_updates`
    carries its own updater, and brew reads the Caskroom metadata rather than the
    bundle — so a greedy ask reports an app that already updated itself as behind, and
    the row never converges however often `apply` runs.
    """

    upgrade: tuple[str, ...] = ()
    """How the manager upgrades everything it installed.

    Whole-machine rather than per package, which is not a shortcut: Arch does not
    support partial upgrades at all, and for the rest a declared package's
    dependencies are as much this repo's business as the package. `pacman -S <name>`
    would upgrade one package and leave the machine in a combination nobody tests.

    The pacman and yay commands repeat pacman's `refresh`, because on Arch the sync
    *is* the upgrade. Spelled twice deliberately: a later change to one must not
    silently move the other.

    **Brew is the cask's installer and never its updater**, which is what leaving
    `--greedy` off buys. An upgrade unpacks a fresh bundle, macOS can read it as a
    different app and drop the TCC grants the old one held — and for an app holding
    Accessibility that freezes mouse and keyboard until it is re-granted by hand.
    `--adopt` in the cask's `install` is the other half.
    """

    stop_service: tuple[str, ...] = ()
    """How the manager's own supervisor is told to stop a package, before the name.

    `brew services` supervises formulae and casks alike. systemd supervises a package
    from a manager that removes as root, and `stop_service` disables the unit named in
    the release's declaration, so those managers carry nothing here.
    """

    inventory: tuple[str, ...] = ()
    """The unprivileged read behind each privileged write: what the machine has.

    Every one answers without sudo, which is what lets `observe` never escalate — and
    what lets the container harnesses run without a passwordless-sudo carve-out.
    """

    inventory_of: str = ''
    """The manager whose `inventory` lists this one's packages, where that is another's.

    `aur` reads pacman's, because an AUR package is a pacman package once it is
    installed. winget has neither field, which is a real state rather than a gap: winget
    lists what winget installed, and the row it would answer for is a `.exe` copied out
    of a version-stamped package directory onto PATH. So PATH is the evidence, and
    `registry.WingetProvider.measure` is what reads it.
    """

    escalates: bool = False
    """Whether this package runs the manager's installs and upgrades through sudo.

    brew and its casks never do, and refuse to run as root; yay does not because it
    escalates itself for the parts that need it, and running the whole build as root is
    how an AUR package ends up with root-owned files in the build cache. mas installs
    into the user's App Store session and flatpak into a per-user installation, so
    neither runs under sudo.
    """

    calls_sudo_itself: bool = False
    """Whether the manager runs as the user and calls sudo itself, so the run obtains
    sudo before starting it. mas 7 requires root for `install` and `update`."""

    removes_as_root: bool = False
    """Whether `uninstall` escalates, which is not the same answer as `escalates`.

    `aur` is the difference. yay escalates itself for the parts of a *build* that need
    it, which is why it does not escalate; removing what it built is `pacman -R` and
    that escalates like any other pacman write.
    """

    empty_is_nonzero: bool = False
    """Whether the currency query reports "nothing to upgrade" as a failure.

    `checkupdates` exits 2 and `yay -Qu` exits 1 having printed nothing when every
    package is current — the empty-result convention `grep` uses. Read as "could not
    answer", a fully-current Arch box is unmeasurable.

    **Only with no output.** A genuine failure prints to stderr, which `Output.QUIET`
    keeps in the same transcript, so a non-zero exit that said something is still a
    non-answer — which is how `checkupdates` dies for every real fault it has.
    """

    networked: bool = False
    """Whether the currency read reaches the network, and so is one `--cached` declines.

    None has a local answer worth giving: Flathub's versions live on Flathub, the App
    Store has no offline catalog, and `yay -Qu --aur` asks the AUR's RPC per package.

    **`pacman` and `apt` look wrong here and are not.** Each names a read that
    refreshes a private index copy first, replacing a local answer that was worse than
    none — a stale index reports a machine current, which reads as measured.

    **brew and its casks are left out because nobody has measured them on a Mac**, not
    because they are exempt. `brew outdated` reads a tap clone that goes stale the same
    way. MacPorts is left out because its read is local: `port outdated` answers from
    the ports tree, and only root can sync that.

    This names round trips and does not ration them: all five are asked on a plain
    `plan` or `check`, and this is what a run declining the network skips.
    """

    def __post_init__(self) -> None:
        if self.install and not (self.outdated and self.upgrade and (self.inventory or self.inventory_of)):
            raise ValueError(
                f'{self.install[0]} installs, so it needs outdated, upgrade and an inventory: without them its '
                f'packages are never measured, and a repair that upgrades them raises'
            )
        if self.uninstall and not self.remove_advice:
            raise ValueError(f'{self.uninstall[0]} removes unattended, so it needs remove_advice, the sentence shown to a person first')
        if self.removes_as_root and not self.uninstall:
            raise ValueError('removes_as_root says how uninstall runs, and this manager has no uninstall')


MANAGERS: dict[str, Manager] = {
    'pacman': Manager(
        install=('pacman', '-S', '--needed', '--noconfirm'),
        remove_advice='sudo pacman -R',
        uninstall=('pacman', '-R', '--noconfirm'),
        refresh=('pacman', '-Syu', '--noconfirm'),
        owner_query=('pacman', '-Qoq'),
        unchosen_query=('pacman', '-Qdq'),
        outdated=('checkupdates', '--nocolor'),
        upgrade=('pacman', '-Syu', '--noconfirm'),
        inventory=('pacman', '-Qq'),
        escalates=True,
        removes_as_root=True,
        empty_is_nonzero=True,
        networked=True,
    ),
    'apt': Manager(
        install=('apt-get', 'install', '-y'),
        remove_advice='sudo apt-get remove',
        uninstall=('dpkg', '--remove'),
        refresh=('apt-get', 'update'),
        owner_query=('dpkg-query', '-S'),
        unchosen_query=('apt-mark', 'showauto'),
        outdated=('apt-get', '-s', 'upgrade'),
        upgrade=('apt-get', 'upgrade', '-y'),
        inventory=('dpkg-query', '-W', '-f=${Package}\n'),
        escalates=True,
        removes_as_root=True,
        networked=True,
    ),
    'port': Manager(
        install=('port', '-N', 'install'),
        remove_advice='sudo port uninstall',
        uninstall=('port', '-N', 'uninstall'),
        refresh=('port', '-N', 'selfupdate'),
        owner_query=('port', '-q', 'provides'),
        unchosen_query=('port', '-q', 'echo', 'unrequested'),
        requested_query=('port', '-q', 'echo', 'requested'),
        outdated=('port', '-q', 'outdated'),
        upgrade=('port', '-N', 'upgrade', 'outdated'),
        inventory=('port', '-q', 'echo', 'active'),
        escalates=True,
        removes_as_root=True,
    ),
    'brew': Manager(
        install=('brew', 'install', '--quiet'),
        remove_advice='brew uninstall',
        uninstall=('brew', 'uninstall', '--force'),
        unchosen_query=('brew', 'list', '--formula', '--no-installed-on-request'),
        requested_query=('brew', 'leaves', '--installed-on-request'),
        outdated=('brew', 'outdated', '--formula', '--quiet'),
        upgrade=('brew', 'upgrade'),
        stop_service=('brew', 'services', 'stop'),
        inventory=('brew', 'list', '--formula', '-1'),
    ),
    'aur': Manager(
        install=('yay', '-S', '--needed', '--noconfirm'),
        remove_advice='sudo pacman -R',
        uninstall=('pacman', '-R', '--noconfirm'),
        outdated=('yay', '-Qu', '--aur'),
        upgrade=('yay', '-Syu', '--noconfirm'),
        inventory_of='pacman',
        removes_as_root=True,
        empty_is_nonzero=True,
        networked=True,
    ),
    'cask': Manager(
        install=('brew', 'install', '--quiet', '--cask', '--adopt'),
        remove_advice='brew uninstall --cask',
        uninstall=('brew', 'uninstall', '--cask'),
        outdated=('brew', 'outdated', '--cask', '--quiet'),
        upgrade=('brew', 'upgrade', '--cask'),
        stop_service=('brew', 'services', 'stop'),
        inventory=('brew', 'list', '--cask', '-1'),
    ),
    'mas': Manager(
        install=('mas', 'install'),
        remove_advice='sudo mas uninstall',
        uninstall=('mas', 'uninstall'),
        outdated=('mas', 'outdated'),
        upgrade=('mas', 'upgrade'),
        inventory=('mas', 'list'),
        calls_sudo_itself=True,
        removes_as_root=True,
        networked=True,
    ),
    'flatpak': Manager(
        install=('flatpak', 'install', '-y', 'flathub'),
        remove_advice='flatpak uninstall',
        uninstall=('flatpak', 'uninstall', '-y'),
        outdated=('flatpak', 'remote-ls', '--updates', '--columns=application'),
        upgrade=('flatpak', 'update', '-y'),
        inventory=('flatpak', 'list', '--app', '--columns=application'),
        networked=True,
    ),
    'winget': Manager(remove_advice='winget uninstall'),
}
"""Every installer named by a declaration or a coordinate, keyed by that name.

The system managers come first, in `PREFERENCE` order, so a reader walking this in
order meets them as the declaration prefers them.
"""

# Each name below is one field of every record that has it, for callers that index a manager by name.
INSTALL: dict[str, tuple[str, ...]] = {name: m.install for name, m in MANAGERS.items() if m.install}
REMOVE: dict[str, str] = {name: m.remove_advice for name, m in MANAGERS.items() if m.uninstall}
UNINSTALL: dict[str, tuple[str, ...]] = {name: m.uninstall for name, m in MANAGERS.items() if m.uninstall}
REQUESTED: dict[str, tuple[str, ...]] = {name: m.requested_query for name, m in MANAGERS.items() if m.requested_query}
OUTDATED: dict[str, tuple[str, ...]] = {name: m.outdated for name, m in MANAGERS.items() if m.outdated}
ESCALATES: frozenset[str] = frozenset(name for name, m in MANAGERS.items() if m.escalates)
NEEDS_ROOT: frozenset[str] = ESCALATES | frozenset(name for name, m in MANAGERS.items() if m.calls_sudo_itself)
REMOVES_AS_ROOT: frozenset[str] = frozenset(name for name, m in MANAGERS.items() if m.removes_as_root)
NETWORKED: frozenset[str] = frozenset(name for name, m in MANAGERS.items() if m.networked)

PREFERENCE: tuple[str, ...] = catalog.SystemPackage.MANAGERS
"""Which manager wins where an entry declares a package under several.

The declaration's own column order, which puts the AUR last for the reason
`SystemPackage.MANAGERS` gives. The order is otherwise irrelevant, since no
installer family holds two of the first four. A MacPorts Mac keeps brew for its
casks, and its family leaves brew's formulas out.

Casks, App Store apps and flatpak apps are absent because their sections declare
one name and no alternative — there is nothing to prefer between.
"""


def answers(binary: str) -> bool:
    """Whether a package manager is here and will run.

    **The cache is keyed on the resolved path, never on the name.** PATH changes
    within a process, as `toolchain.put_on_path` extends it and as each test sets its
    own. A bare name would let one test's fake `pacman` answer for the next test's.
    """
    found = shutil.which(binary)
    return bool(found) and probe(found)


@functools.cache
def probe(path: str) -> bool:
    return runs(path)


VERSION_ARGS: dict[str, tuple[str, ...]] = {'port': ('version',)}
"""What makes a manager's binary answer without doing anything, where `--version` does not.

port's top-level parser rejects any long option it does not know, so `port --version`
exits 1 on a working MacPorts, and the manager would read as absent.
"""


def runs(binary: str) -> bool:
    """Whether a manager's binary, by name or path, answers its version ask."""
    arguments = VERSION_ARGS.get(Path(binary).name, ('--version',))
    return processes.run([binary, *arguments], output=Output.QUIET, timeout=PROBE_SECONDS).ok


def unchosen() -> frozenset[str]:
    """Every package installed as a dependency rather than asked for by name."""
    found: set[str] = set()
    for record in MANAGERS.values():
        if not record.unchosen_query or not answers(record.install[0]):
            continue
        listed = processes.run(list(record.unchosen_query), output=Output.QUIET, timeout=PROBE_SECONDS)
        if listed.ok:
            found.update(line.strip() for line in listed.stdout.splitlines() if line.strip())
    return frozenset(found)


def requested(manager: str) -> frozenset[str] | None:
    """Which of this manager's packages someone asked for by name, or None.

    **None rather than an empty set where the manager cannot be asked**, for the
    reason `outdated` gives: "nobody chose anything" and "nobody was asked" would
    otherwise both read as a machine whose declaration explains all of it, and the
    second is the state of every machine without brew.

    **That is the one place this and `unchosen` deliberately part**, and they are
    otherwise complements — `pacman -Qqe` is the exact inverse of pacman's
    `unchosen_query`. `unchosen` unions every manager and skips one that fails, because
    its caller is asking whether *some* manager explains a second copy on PATH and a
    silent manager subtracts nothing from that. This answers per manager and reports
    a failed read as unknown, because its caller subtracts the declaration from this
    set and a silent manager would turn into a clean machine. Whoever adds a manager
    here inherits the second convention, and the choice is what decides whether a
    failed read reads as "nothing" or as "cannot say".

    Tap-qualified names are reduced to the formula, because that is the spelling
    every other reader uses. `brew leaves` prints `felixkratz/formulae/borders`
    while `brew list --formula` prints `borders`, so a declaration naming the
    short form would be reported undeclared against the long one on every run.
    """
    command = REQUESTED.get(manager)
    if command is None or not answers(command[0]):
        return None
    # `PROBE_SECONDS`, not `CURRENCY_SECONDS`. This reads bookkeeping the manager
    # already holds and touches no network, which is what the currency bound is for
    # — `unchosen` above is the mirror local read and uses the same one. Measured:
    # `brew leaves --installed-on-request` answers 67 names in about 1.4s, against a
    # whole `dotfiles system check` of 4.4s. A wedged brew holds the scheduled timer
    # for 10 seconds rather than 90.
    listed = processes.run(list(command), output=Output.QUIET, timeout=PROBE_SECONDS)
    if not listed.ok:
        return None
    return frozenset(line.strip().rsplit('/', 1)[-1] for line in listed.stdout.splitlines() if line.strip())


def owner_of(path: str) -> str:
    """The package that put a file there, or '' when no manager claims it.

    Empty for a file this repo installed itself — a release binary in
    `~/.local/bin`, a Go tool in `~/.local/share/go/bin` — which is the answer, not a failure:
    those are placed by a provider rather than by a package manager, and the
    caller is asking precisely whether something *else* put a copy on PATH.

    The first manager that answers wins, and no machine here has two of them.
    """
    if formula := cellar_formula(path):
        return formula
    for record in MANAGERS.values():
        if not record.owner_query or not answers(record.owner_query[0]):
            continue
        found = processes.run([*record.owner_query, path], output=Output.QUIET, timeout=PROBE_SECONDS)
        if found.ok and found.stdout.strip():
            return package_named(found.stdout.splitlines()[0])
    return ''


def package_named(line: str) -> str:
    """The package in the first line of an `owner_query` answer.

    `pacman -Qoq` prints the bare name, which passes through unchanged. `dpkg-query -S`
    prints `<package>: <path>`, with `:<arch>` after a multiarch package, and a diverted
    file lists several packages comma-separated.
    """
    return line.split(':')[0].split(',')[0].strip()


def cellar_formula(path: str) -> str:
    """The Homebrew formula a file links into, or '' when it is not brew's.

    brew links each formula's files from `<prefix>/Cellar/<formula>/<version>/`,
    so the owner is on disk and no query is needed. `brew which-formula` answers
    a different question, which formula would provide a command name, and took
    five seconds to do it.
    """
    try:
        parts = Path(path).resolve().parts
    except OSError:
        return ''
    if 'Cellar' not in parts:
        return ''
    after = parts[parts.index('Cellar') + 1 :]
    return after[0] if after else ''


def run_for(record: Manager, command: list[str], privilege: Escalates, *, reason: str) -> Completed:
    """One install or upgrade command: under sudo, as the user once sudo is live, or as the user."""
    if record.escalates:
        return privilege.run(command, reason=reason, output=Output.STREAM)
    if record.calls_sudo_itself:
        return privilege.run_as_user(command, reason=reason, output=Output.STREAM)
    return processes.run(command)


def install(manager: str, names: Sequence[str], privilege: Escalates) -> Result:
    """One transaction. The caller has already refreshed and grouped.

    Streamed on both branches, and the escalating one has to ask: `Escalates.run`
    defaults to `Output.QUIET` where `processes.run` defaults to `Output.STREAM`, so
    without this apt and pacman — the two managers that install the most — go
    silent through a transaction over every declared package while brew and
    flatpak do not. `Output.STREAM` records the reason in its own docstring, and
    it keeps the transcript, so the failure detail below is unaffected.
    """
    record = MANAGERS[manager]
    command = [*record.install, *names]
    try:
        completed = run_for(record, command, privilege, reason=f'install {len(names)} package(s) with {manager}')
    except PrivilegeUnavailable:
        return Result(False, refusal(privilege.state), kind=Kind.PRIVILEGE_UNAVAILABLE)

    if completed.ok:
        return Result(True, f'{manager}: {" ".join(names)}', kind=Kind.APPLIED)
    return Result(False, f'{" ".join(command[:2])} exited {completed.returncode}', kind=Kind.COMMAND_FAILED)


def stop_service(manager: str, package: str, unit: str) -> None:
    """Stop whatever supervises a package, before the package goes.

    Neither `pacman -R` nor `brew uninstall` stops a running daemon, so the process
    outlives its package holding the ports and state directory the replacement is
    about to be pointed at.

    **Best effort by design**: a package with no service, one already stopped, and a
    `brew` that never registered one all report failure and are all ordinary. So is a
    removal from an installer with no record here, such as `cargo`.

    `unit` comes from the release's declaration rather than the package, because
    upstream and the distro publish the same unit filename.
    """
    record = MANAGERS.get(manager)
    if record is None:
        return
    if record.removes_as_root and unit and systemd.available():
        systemd.disable(unit)
    elif record.stop_service and shutil.which(record.stop_service[0]):
        processes.run([*record.stop_service, package], output=Output.QUIET)


def uninstall(manager: str, names: Sequence[str], privilege: Escalates) -> Result:
    """Take named packages off the machine, for a caller that was authorized to.

    Nothing here decides that it should happen. An entry's `supersedes` names the
    package. `--force` authorizes removing it before the entry installs, and the
    entry being installed already authorizes removing a copy left beside it. So
    this is handed a list somebody wrote down and confirmed, and never infers one,
    which `Manager.remove_advice` refuses to do.

    Streamed on both branches for `install`'s reason: a removal that resolves reverse
    dependencies can take a while, and a silent transaction reads as a hung run.
    """
    record = MANAGERS[manager]
    command = [*record.uninstall, *names]
    try:
        completed = (
            privilege.run(command, reason=f'remove {", ".join(names)} with {manager}', output=Output.STREAM)
            if record.removes_as_root
            else processes.run(command)
        )
    except PrivilegeUnavailable:
        return Result(False, refusal(privilege.state), kind=Kind.PRIVILEGE_UNAVAILABLE)

    if completed.ok:
        return Result(True, f'{manager}: removed {" ".join(names)}', kind=Kind.APPLIED)
    return Result(False, f'{" ".join(command[:2])} exited {completed.returncode}', kind=Kind.COMMAND_FAILED)


def refresh(manager: str, privilege: Escalates) -> Result:
    """Bring the manager's index up to date, or say why the install should stop.

    A failure here is fatal to the batch rather than a warning. Installing against
    a database that could not be refreshed is the partial-upgrade case on Arch and
    the 404 case on apt, and both fail later in a way that names the wrong cause.

    Streamed for `install`'s reason. On Arch this is `pacman -Syu`, which upgrades
    the whole machine, kernel included. Silent, it reads as a hung run, and a run
    stopped inside mkinitcpio's hook leaves the boot entry naming an initramfs that
    was never written.
    """
    command = MANAGERS[manager].refresh
    if not command:
        return Result(True, '', kind=Kind.UNCHANGED)
    try:
        completed = privilege.run(list(command), reason=f'refresh the {manager} package database', output=Output.STREAM)
    except PrivilegeUnavailable:
        return Result(False, refusal(privilege.state), kind=Kind.PRIVILEGE_UNAVAILABLE)
    return (
        Result(True, '', kind=Kind.APPLIED)
        if completed.ok
        else Result(False, f'{" ".join(command)} exited {completed.returncode}', kind=Kind.COMMAND_FAILED)
    )


def available(manager: str) -> bool:
    return runs(MANAGERS[manager].install[0])


# ─────────────────────────────────────────────────────────────────────────────
# Currency: what is installed and behind
# ─────────────────────────────────────────────────────────────────────────────

APT_LISTS = Path('/var/lib/apt/lists')
"""The index an apt upgrade resolves against, which an unprivileged run cannot refresh.

Read to seed the private copy below. Never written: refreshing it is `apt-get
update` as root, which a read verb does not get to be.
"""


def apt_redirect(scratch: Path) -> tuple[str, ...]:
    """Where an unprivileged apt keeps the state it would otherwise need root for.

    Both options are needed. `Dir::State::lists` is the index itself, and
    `Dir::Cache` moves the partial downloads that land beside it — without the
    second, apt writes into `/var/cache/apt/archives/partial` and complains it
    cannot.
    """
    return ('-o', f'Dir::State::lists={scratch / "lists"}', '-o', f'Dir::Cache={scratch / "cache"}')


def apt_outdated() -> frozenset[str] | None:
    """apt's currency, measured against an index this run refreshed itself.

    apt reads `/var/lib/apt/lists`, so an unrefreshed ask answers from whenever that
    was last updated — the defect `checkupdates` cures on Arch, with no apt
    equivalent. A redirected `update` needs no root and touches nothing the machine
    reads, seeded from `APT_LISTS` because a cold fetch is 25.6 MB against a 2.8 MB
    delta. `simulated` says why the ask is a simulated upgrade.

    **A refresh that fails is a non-answer, never a smaller one.** An empty seed
    reports *nothing behind*, which declares a machine current on a run that
    reached no archive — and the Debian test image builds exactly that state.
    `by_currency` turns the `None` into UNKNOWN with a cause.

    An `apply` therefore runs `apt-get update` twice, which is the order working:
    measuring must not escalate, and installing must resolve against the machine's
    real index.
    """
    with tempfile.TemporaryDirectory(prefix='dotfiles-apt-') as directory:
        scratch = Path(directory)
        for leaf in ('lists/partial', 'cache/archives/partial'):
            (scratch / leaf).mkdir(parents=True)
        # Whatever it managed to copy is the seed. `copytree` collects per-file
        # failures and raises at the end, so a `lists/partial` this account cannot
        # read costs the files under it and not the other forty megabytes.
        with contextlib.suppress(OSError, shutil.Error):
            shutil.copytree(APT_LISTS, scratch / 'lists', dirs_exist_ok=True)
        redirect = apt_redirect(scratch)
        refreshed = processes.run(['apt-get', 'update', '-qq', *redirect], output=Output.QUIET, timeout=CURRENCY_SECONDS)
        if not refreshed.ok:
            return None
        listed = processes.run([*MANAGERS['apt'].outdated, *redirect], output=Output.QUIET, timeout=CURRENCY_SECONDS)
    return simulated(listed.stdout) if listed.ok else None


def outdated(manager: str) -> frozenset[str] | None:
    """What this manager has installed and behind, or None where it cannot say.

    **None rather than an empty set**: "nothing is behind" and "nobody asked" are
    MATCHED against UNKNOWN, and reporting a machine current because its package
    manager is absent is the failure this resource exists to avoid. An empty set is
    the answer for a manager that listed nothing.

    apt branches here rather than in its record because its read is two commands
    and a scratch directory, both `apt-get`.
    """
    record = MANAGERS.get(manager)
    if record is None or not record.outdated:
        return None
    if not runs(record.outdated[0]):
        return None
    if manager == 'apt':
        return apt_outdated()
    listed = processes.run(list(record.outdated), output=Output.QUIET, timeout=CURRENCY_SECONDS)
    if listed.ok:
        return names(listed.stdout)
    # A timeout is not the "exited non-zero having printed nothing" that
    # `empty_is_nonzero` decodes as *nothing behind*. `processes.run` names the
    # expiry in the transcript, so the silence test already separates them — and
    # getting it wrong would report a firewalled Arch box as current.
    silent = not listed.transcript.strip()
    return frozenset() if record.empty_is_nonzero and silent else None


def names(transcript: str) -> frozenset[str]:
    """The package each line names, ignoring the lines that name none.

    Field one, since every one of these prints `<name> <versions…>` or a bare
    name — `mas` included, whose field one is the numeric id it is addressed by.
    A first field ending in `.` or `:` is a manager talking on the stream it
    answers on, rather than answering.
    """
    found = set()
    for line in transcript.splitlines():
        field = listed_package(line)
        if not field or field.endswith(('.', ':')):
            continue
        found.add(field)
    return frozenset(found)


def listed_package(line: str) -> str:
    """A line's field one, or its `adamID` where mas 7 prints a JSON object because its output is no terminal."""
    if line.lstrip().startswith('{'):
        with contextlib.suppress(json.JSONDecodeError, AttributeError):
            return str(json.loads(line).get('adamID', ''))
        return ''
    fields = line.split()
    return fields[0] if fields else ''


def simulated(transcript: str) -> frozenset[str]:
    """The packages an `apt-get -s upgrade` would install, one per `Inst` line.

    The simulation rather than `apt list --upgradable`, because `apt-get upgrade`
    defers a phased update and the listing does not. Read off the listing, a
    package phased away from this machine is behind on every run until its phase
    arrives, and every apply asks for a password to upgrade nothing.
    """
    return frozenset(line.split()[1] for line in transcript.splitlines() if line.startswith('Inst '))


def upgrade(manager: str, privilege: Escalates) -> Result:
    """Bring everything this manager installed up to date."""
    record = MANAGERS[manager]
    command = list(record.upgrade)
    try:
        completed = run_for(record, command, privilege, reason=f'upgrade every {manager} package')
    except PrivilegeUnavailable:
        return Result(False, refusal(privilege.state), kind=Kind.PRIVILEGE_UNAVAILABLE)
    if completed.ok:
        return Result(True, f'{" ".join(command)}', kind=Kind.APPLIED)
    return Result(False, f'{" ".join(command[:2])} exited {completed.returncode}', kind=Kind.COMMAND_FAILED)


PROBE_SECONDS = 10.0
"""Long enough for a cold binary, short enough that a manager which is not going
to answer does not hold the run. Same bound and same reason as
`evidence.PROBE_SECONDS`."""

CURRENCY_SECONDS = 90.0
"""How long a currency read may take before it is a non-answer.

**Bounded here because no layer above does**: `httpx2` carries its own timeout and
`processes.run` defaults to none, so a subprocess reaching the network is unbounded
otherwise. A `checkupdates` hanging behind a firewall hangs `dotfiles plan` with
nothing on screen, and hangs the timer's `Type=oneshot` unit — whose start timeout
systemd disables by default, so an active unit suppresses its own next fire.

Much longer than `PROBE_SECONDS`, which bounds a local binary answering
`--version` rather than a package-index sync.
"""
