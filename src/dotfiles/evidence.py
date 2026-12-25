"""Whether a declared item is actually installed, and how that was decided.

One module because two resources ask it. `packages` owns the tools and `system`
owns what the OS package manager put there, and both need the same answer to "is
this present" — so the evidence rules live below both rather than in one of them
importing the other.

The rules are per provider rather than one function branching on a section name.
`check_installed` was the latter, with a chain of `if section in (...)` tests,
which is why a section it did not name defaulted to "look for a binary called
that" and read as permanently missing.

Which rule answers for which provider is not here: it is the provider's own, in
`registry.py`. This file holds the rules and the inventory queries — the parts
that are about *how* to look rather than about *who* installs what.

An item nothing can measure comes back `UNKNOWN`. Unverified is not permission,
and "will reinstall" from an empty version string is the wrong answer with no way
to tell it from a measured one.
"""

from __future__ import annotations

import dataclasses as dc
import enum
import importlib.metadata
import os
import re
import shutil
import tomllib
import urllib.parse
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol
from typing import assert_never

from dotfiles import catalog
from dotfiles import paths
from dotfiles.plan import DesiredItem
from dotfiles.plan import Precondition
from dotfiles.plan import Preconditions
from dotfiles.processes import Output
from dotfiles.processes import run
from dotfiles.providers import bin_dir
from dotfiles.providers import ghrelease
from dotfiles.providers import gotool
from dotfiles.providers import npm
from dotfiles.providers import syspkg
from dotfiles.resources import Blocker
from dotfiles.resources import Verdict


@dc.dataclass(frozen=True, slots=True)
class Evidence:
    """What was found for one item, and where."""

    verdict: Verdict
    detail: str = ''

    blocked_by: Blocker | None = None
    """An installed package that stands between this item and being installed.

    Kept apart from `detail` because the two answer different questions and are
    read by different code. `detail` says what was found, for a person. This says
    the finding cannot be repaired by `apply`, for `repair_for` — which is what
    moves the item out of the plan and into what `check` reports.
    """

    unmeasured: Unmeasured | None = None
    """Why an UNKNOWN row has no answer, where the row is a currency read.

    Kept apart from `detail` for `blocked_by`'s reason, one field down: the
    sentence is for a person and this is for anything that has to tell the causes
    apart without matching it. A test is the caller that matters today.
    """

    binary: Path | None = None
    """The file a MATCHED row found, where what was found is a binary.

    The version probe asks this file. Asking PATH for the name instead answers
    for whichever copy comes first, or for none at all under a unit's PATH.
    """


def uv_tool_pin(name: str) -> str | None:
    """The revision `uv tool install` recorded for a tool, or None if unpinned.

    uv writes the requirement it resolved into the tool's own receipt, so the
    pinned tag is readable without running the tool or asking GitHub. That matters
    beyond saving a subprocess per tool: several of these CLIs cannot report their
    own version at all, and one that answers with a hardcoded placeholder is worse
    than silence because it parses.

    None means unpinned, which is not the same as absent. A repo publishing no
    release installs from its default branch and records no `rev=`, and nothing
    in the declaration says which repos those are — so the receipt is what
    decides whether a version can be compared at all.

    `rev` is read as one query parameter among others, because a workspace
    member's receipt records `?subdirectory=<member>&rev=<tag>`.
    """
    try:
        recorded = tomllib.loads((paths.uv_tool_dir() / name / 'uv-receipt.toml').read_text())
    except (OSError, tomllib.TOMLDecodeError):
        return None
    for requirement in recorded.get('tool', {}).get('requirements', ()):
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(str(requirement.get('git', ''))).query)
        if (revision := query.get('rev')) and requirement.get('name') == name:
            return revision[0]
    return None


@dc.dataclass(frozen=True, slots=True)
class UvToolSource:
    """Where uv's receipt says a tool was installed from."""

    direct: str
    """The git URL, path or file URL the requirement names, empty for a registry install."""

    indexes: tuple[str, ...]
    """The index URLs uv recorded beside the requirement, which a registry install resolved against."""

    def from_index(self, url: str) -> bool:
        return not self.direct and url.rstrip('/') in {recorded.rstrip('/') for recorded in self.indexes}

    @property
    def named(self) -> str:
        return self.direct or ', '.join(self.indexes) or 'PyPI'


def uv_tool_source(name: str) -> UvToolSource | None:
    """What a tool's receipt records about its source, or None where there is no readable receipt for it.

    uv keeps the requirement and the index flags it was given, so this is exact
    for an install whatever made it: dotfiles, the tool's own `update`, or a
    `uv tool install` typed by hand.
    """
    try:
        recorded = tomllib.loads((paths.uv_tool_dir() / name / 'uv-receipt.toml').read_text()).get('tool', {})
    except (OSError, tomllib.TOMLDecodeError):
        return None
    requirement = next((row for row in recorded.get('requirements', ()) if row.get('name') == name), None)
    if requirement is None:
        return None
    direct = next((str(requirement[key]) for key in ('git', 'url', 'path', 'directory', 'editable') if requirement.get(key)), '')
    indexes = tuple(str(index['url']) for index in recorded.get('options', {}).get('index', ()) if index.get('url'))
    return UvToolSource(direct, indexes)


def uv_tool_entrypoints(name: str) -> tuple[Path, ...]:
    """The executables a tool's receipt lists, which `uv tool uninstall` deletes, or none where uv has no such tool.

    A tool and its executables are named apart: the `httpie` package installs `http`.
    """
    try:
        recorded = tomllib.loads((paths.uv_tool_dir() / name / 'uv-receipt.toml').read_text()).get('tool', {})
    except (OSError, tomllib.TOMLDecodeError):
        return ()
    return tuple(Path(row['install-path']) for row in recorded.get('entrypoints', ()) if row.get('install-path'))


def uv_tool_version(name: str) -> str | None:
    """The version of a tool's own distribution in its environment, or None where none is installed.

    Read from the `dist-info` uv installed, so a tool that cannot answer
    `--version` is still measured, and nothing is run to measure it.
    """
    tool = paths.uv_tool_dir() / name
    sites = [str(found) for found in (*tool.glob('lib/python*/site-packages'), *tool.glob('Lib/site-packages'))]
    own = re.sub(r'[-_.]+', '-', name).lower()
    for distribution in importlib.metadata.distributions(path=sites):
        if re.sub(r'[-_.]+', '-', distribution.metadata['Name'] or '').lower() == own:
            return distribution.version
    return None


def uv_tool_held(name: str) -> bool:
    """Whether a uv tool's install held its dependencies to a lock, or had none to hold.

    `uv_lock` hands a lock to uv as constraints and overrides, and uv records both
    lists in the receipt. A receipt with neither was resolved fresh. An
    environment holding no distribution but the tool's own counts as held: its
    lock pinned nothing, so its receipt records no lists, and reporting it would
    reinstall it on every apply.

    True where the receipt cannot be read, because a tool with no readable receipt
    is `uv_tool_pin`'s finding and not this one's.
    """
    tool = paths.uv_tool_dir() / name
    try:
        recorded = tomllib.loads((tool / 'uv-receipt.toml').read_text()).get('tool', {})
    except (OSError, tomllib.TOMLDecodeError):
        return True
    if recorded.get('constraints') or recorded.get('overrides'):
        return True
    own = re.sub(r'[-_.]+', '_', name).lower()
    installed = [*tool.glob('lib/python*/site-packages/*.dist-info'), *tool.glob('Lib/site-packages/*.dist-info')]
    return all(re.sub(r'[-_.]+', '_', found.name.split('-')[0]).lower() == own for found in installed)


def macos_app(name: str) -> Path | None:
    """A `.app` bundle by name, case-insensitively.

    The declaration spells an app the way the App Store does, and the bundle on
    disk does not always agree.
    """
    wanted = f'{name}.app'.lower()
    for base in (Path('/Applications'), Path.home() / 'Applications'):
        if not base.is_dir():
            continue
        for entry in base.iterdir():
            if entry.name.lower() == wanted:
                return entry
    return None


def executables_on_path(checkout: Path, search: str | None = None, wanted: frozenset[str] | None = None) -> dict[str, tuple[str, ...]]:
    """Every name PATH can resolve, to every location that answers for it.

    `shutil.which` answers with the winner alone, which says nothing about how many
    copies there are. Deduplicated by real path, so `~/.local/bin/fd` pointing at
    `/usr/bin/fd` is one installation. Order is PATH order.

    **`checkout` is excluded**: `uv run dotfiles check` from the repo puts
    `.venv/bin` in front, and a `mypy` that exists for one command is not machine
    state.

    **`wanted` bounds the three syscalls per entry, not the walk.** `is_file`,
    `access` and `realpath` are three round trips each. On WSL with Windows PATH
    interop on, `$PATH` carries `/mnt/c/Windows/System32` and its neighbors, every
    syscall crosses drvfs, and the count is in the tens of thousands — none of them
    ever asked about.

    None keeps the whole index, because a default that silently answered a narrower
    question would trap the next caller.
    """
    found: dict[str, list[str]] = {}
    seen: dict[str, set[str]] = {}
    excluded = str(checkout)

    for directory in (os.environ.get('PATH', '') if search is None else search).split(os.pathsep):
        if not directory or directory == excluded or directory.startswith(f'{excluded}{os.sep}'):
            continue
        try:
            entries = sorted(os.scandir(directory), key=lambda entry: entry.name)
        except OSError:
            continue
        for entry in entries:
            if wanted is not None and entry.name not in wanted:
                continue
            # Per entry as well as per directory. macOS ships `/usr/sbin/weakpass_edit`
            # as a symlink into SIP-protected `authserver/`, and `is_file` follows it
            # and is denied — which took the whole `packages` resource down as "could
            # not be examined" on every macOS box, while no Linux box has ever seen it.
            try:
                if not entry.is_file() or not os.access(entry.path, os.X_OK):
                    continue
            except OSError:
                continue
            real = str(Path(entry.path).resolve())
            if real in seen.setdefault(entry.name, set()):
                continue
            seen[entry.name].add(real)
            found.setdefault(entry.name, []).append(entry.path)

    return {name: tuple(paths_) for name, paths_ in found.items()}


QUERIES: dict[str, list[str]] = {
    'pacman': ['pacman', '-Qq'],
    'apt': ['dpkg-query', '-W', '-f=${Package}\n'],
    'brew': ['brew', 'list', '--formula', '-1'],
    'cask': ['brew', 'list', '--cask', '-1'],
    'flatpak': ['flatpak', 'list', '--app', '--columns=application'],
    'mas': ['mas', 'list'],
}
"""The unprivileged read behind each privileged write.

Every one of these answers without sudo, which is what lets `observe` never
escalate — and what lets the container harnesses run without a passwordless-sudo
carve-out.
"""

INSTALLER_QUERIES = {
    'apt': 'apt',
    'pacman': 'pacman',
    'aur': 'pacman',
    'brew': 'brew',
    'cask': 'cask',
    'flatpak': 'flatpak',
    'mas': 'mas',
    'winget': '',
}
"""Which query answers for an installer.

`aur` shares pacman's, because an AUR package is a pacman package once it is
installed. Every installer needs an entry here rather than a `.get` default: a
missing key and an unqueryable one would look the same, and `flatpak` was exactly
that, reporting UNKNOWN on a machine where the query works and both apps are
installed.

`winget` answers with the empty string, which names the second state that table
has to be able to hold: an installer with no inventory query at all. Every name
`QUERIES` carries is a manager that lists what the *machine* has; winget lists
what winget installed, and the row it would answer for is a `.exe` copied out of
a version-stamped package directory onto PATH — so PATH is the evidence and
`registry.WingetProvider.measure` is what reads it. Written out rather than left
out for the reason the paragraph above gives: absent and empty must not look the
same, and `coordinates.INSTALLER_FAMILIES` makes `winget` a name a manifest can
select. `diagnose.package_owning` holds the same empty entry for the same
manager.
"""


def by_command(item: DesiredItem) -> Evidence:
    """The default: a binary on PATH named by the entry."""
    if not item.executable:
        return Evidence(Verdict.UNKNOWN, 'installs no binary and declares no path, so nothing here can measure it')
    found = shutil.which(item.executable)
    if not found:
        return Evidence(Verdict.MISSING, f'{item.executable} is not on PATH')
    return Evidence(Verdict.MATCHED, found, binary=Path(found))


def in_provider_dir(item: DesiredItem, directory: Path) -> Evidence:
    """The binary in the directory this provider installs into, not any of that name.

    `by_command` answers "is a syncthing installed", which differs from "is the
    syncthing this declaration asks for installed" wherever another manager ships
    the same tool — and then `brew uninstall` takes the tool off a machine every
    verb calls converged.

    **Narrow on purpose**: the claim is that a binary sits in a directory this
    provider owns. Nothing reads a receipt, so a copy placed there by hand counts —
    the same trust `by_command` puts in PATH, moved to one directory.

    `directory` comes from whichever module installs into it, so a provider moving
    its directory moves this with it.

    The other copy is named where there is one, or a row reading "not installed" on
    a machine whose `syncthing --version` answers sends somebody hunting a broken
    installer.
    """
    if not item.executable:
        return Evidence(Verdict.UNKNOWN, 'installs no binary and declares no path, so nothing here can measure it')
    placed = directory / item.executable
    if placed.exists():
        return Evidence(Verdict.MATCHED, str(placed), binary=placed)
    elsewhere = shutil.which(item.executable)
    if elsewhere:
        return Evidence(Verdict.MISSING, f'{placed} does not exist; the {item.executable} on PATH is {elsewhere}')
    return Evidence(Verdict.MISSING, f'{placed} does not exist')


def by_npm_lock(item: DesiredItem, entry: catalog.NpmGlobal, lockfile_dir: Path) -> Evidence:
    """A locked npm row's command, linked out of its own tree and installed from the lock committed now.

    `~/.local/bin` is shared, so a file there of that name proves nothing until it
    resolves into the row's tree. A lock that moved since the install reads
    `STALE`, which `apply` installs again.
    """
    link = bin_dir() / item.executable
    tree = npm.locked_home(entry)
    if not link.exists():
        return Evidence(Verdict.MISSING, f'{link} does not exist')
    if not link.resolve().is_relative_to(tree.resolve()):
        return Evidence(Verdict.MISSING, f'{link} resolves to {link.resolve()}, outside {tree}')
    committed = npm.lock_digest(lockfile_dir)
    installed = npm.installed_lock(entry)
    if installed != committed:
        found = f'installed from lock {installed[:12]}' if installed else 'no install from a lock finished'
        return Evidence(Verdict.STALE, f'{found}, and the committed lock is {committed[:12]}', binary=link)
    return Evidence(Verdict.MATCHED, str(link), binary=link)


def by_release(item: DesiredItem) -> Evidence:
    """A release binary, in the directory `ghrelease` puts one."""
    return in_provider_dir(item, ghrelease.bin_dir())


def by_path(item: DesiredItem) -> Evidence:
    """A declared `installed_path`, for an entry that puts nothing on PATH.

    `bashselfupdate` is a sourced library: the checkout is the only evidence.
    """
    target = Path(item.evidence_path).expanduser()
    return Evidence(Verdict.MATCHED if target.exists() else Verdict.MISSING, str(target))


def by_uv_tool(item: DesiredItem) -> Evidence:
    """uv installs a tool per directory, and some are libraries with no script.

    numpy is pulled in for the Jupyter stack and has nothing for `which` to find,
    so asking PATH about it answers "missing" forever.
    """
    directory = paths.uv_tool_dir() / item.name
    if directory.is_dir():
        return Evidence(Verdict.MATCHED, str(directory))
    if item.executable:
        return by_command(item)
    return Evidence(Verdict.MISSING, f'no tool directory at {directory}')


def by_app_bundle(item: DesiredItem) -> Evidence:
    """A cask. Its CLI, where it has one, is a second question."""
    bundle = macos_app(item.name)
    if bundle:
        return Evidence(Verdict.MATCHED, str(bundle))
    if item.executable:
        return by_command(item)
    return Evidence(Verdict.MISSING, f'no {item.name}.app in /Applications')


def by_app_store(item: DesiredItem, installed: Inventory) -> Evidence:
    """An App Store app: its bundle first, then what `mas` says it installed.

    Two sources because neither alone is the truth. The bundle catches an app
    restored by Migration Assistant — present and working, and absent from `mas
    list` because mas never installed it here. `mas` catches an app whose bundle
    name is not its store title, which no name-derived path can find: 446243721
    is `Disk Space Analyzer` in the store and `Disk Inspector.app` on disk.

    What was here before asked the bundle and then fell through to `by_command`,
    which is `shutil.which`. A GUI app is never on PATH, so every app the bundle
    name missed was permanently MISSING — and `apply` re-ran `mas install` for it
    on every run, which is the unconditional re-run standing in for a measurement
    that this engine is built to not have.
    """
    bundle = macos_app(item.name)
    if bundle:
        return Evidence(Verdict.MATCHED, str(bundle))

    identifier = item.entry.id if isinstance(item.entry, catalog.MasApp) else None
    inventory = installed.get(INSTALLER_QUERIES['mas'])
    if inventory is None:
        return Evidence(Verdict.UNKNOWN, f'no {item.name}.app in /Applications, and mas could not be asked')
    if identifier is not None and str(identifier) in inventory:
        return Evidence(Verdict.MATCHED, f'mas: {identifier}')
    return Evidence(Verdict.MISSING, f'no {item.name}.app in /Applications, and mas has not installed {identifier}')


OUTDATED_PREFIX = 'outdated:'
"""What turns an inventory key into a currency question: `outdated:pacman`.

A prefix on the same `get` rather than a second method on the protocol, because
the protocol's whole value is that a test can hand in a plain dict of the answers
it wants. A second method makes a dict stop being an Inventory, and every test
that measures a package would need a fake instead.
"""

REQUESTED_PREFIX = 'requested:'
"""What turns an inventory key into "which of these did somebody choose":
`requested:brew`.

The same device as `OUTDATED_PREFIX` and for the same reason. It is also why the
answer is cached beside the inventory it is compared against: both come from one
`Inventories`, so the two sets a machine is judged on were read in one pass
rather than either side of whatever else the run did.
"""

DERIVED_PREFIXES: tuple[str, ...] = (OUTDATED_PREFIX, REQUESTED_PREFIX)
"""The keys that ask a manager something other than what it has installed.

`asked` is what vouches for the package inventory, so each of these has to stay
out of it: a manager that answered `requested:` while its `brew list` failed
vouched for nothing. Named here rather than spelled at the one call site, because
a third prefix added without touching `asked` would silently start counting as an
inventory answer.
"""


def query(name: str, *, refresh: bool = False) -> frozenset[str] | None:
    """What one manager says, or None when it cannot answer or was not asked.

    Two questions through one door: what is installed, and what is installed and
    behind. The second is prefixed, and the networked ones among them are the only
    reads `refresh` gates. A declined run has no answer for any of them rather than
    a cheap one, and for two different reasons: Flathub, the App Store and the AUR
    have no offline catalog at all, while pacman and apt have one that is as old
    as the last sync and so answers the question wrong.

    Every read verb passes `refresh=True`, so declining is something a caller asked
    for with `--cached` or `--offline`.
    """
    if name.startswith(OUTDATED_PREFIX):
        manager = name.removeprefix(OUTDATED_PREFIX)
        return None if manager in syspkg.NETWORKED and not refresh else syspkg.outdated(manager)

    # Ungated by `refresh`: which packages were asked for by name is local
    # bookkeeping the manager already holds, so `--cached` and `--offline` have
    # nothing to decline here.
    if name.startswith(REQUESTED_PREFIX):
        return syspkg.requested(name.removeprefix(REQUESTED_PREFIX))

    command = QUERIES.get(name)
    if command is None or not shutil.which(command[0]):
        return None
    result = run(command, output=Output.QUIET)
    if not result.ok:
        return None
    lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    if name == 'mas':
        # `mas list` prints `<id>  <Name>  (<version>)`, and the id is the only
        # field an entry can be matched on: the App Store title and the bundle
        # name are free to differ, and for 446243721 they do — the store calls it
        # `Disk Space Analyzer` and it installs as `Disk Inspector.app`.
        return frozenset(line.split()[0] for line in lines)
    return frozenset(lines)


class Inventory(Protocol):
    """Whatever can answer "what does this manager have installed".

    A protocol rather than the concrete `Inventories`, so a test hands in a plain
    dict of the answers it wants and never reaches a subprocess. That is the
    whole reason the lookup is `.get(name)` — it is `Mapping.get`'s shape.
    """

    def get(self, name: str) -> frozenset[str] | None: ...


class Unmeasured(enum.StrEnum):
    """Why a currency row has no answer, as a value rather than a sentence.

    Three causes with three different repairs — install the manager, install its
    reader, drop the flag — and a reader who is handed the wrong one goes and does
    the wrong thing. A test can assert the member; asserting the sentence pins
    wording that exists to be rewritten, and pinned wording is what let
    `MANAGER_ABSENT` be reported for `READER_ABSENT` on every Arch box.
    """

    MANAGER_ABSENT = 'manager-absent'
    """The manager itself is not on this machine, so there is nothing to ask."""

    READER_ABSENT = 'reader-absent'
    """The manager is here and the program that answers its currency is not.

    Only pacman today: `checkupdates` ships in `pacman-contrib`, which this repo
    declares, so the window is between a machine having pacman and having had an
    apply. Every other manager answers its own currency and cannot reach this.
    """

    DECLINED = 'declined'
    """The caller said not to spend the network, with `--cached` or `--offline`."""


UNMEASURED_DETAIL = {
    Unmeasured.MANAGER_ABSENT: 'no {name} on this machine to ask what is behind',
    Unmeasured.READER_ABSENT: '{name} is here but {reader} is not, so nothing can say what it is behind — install {package}',
    Unmeasured.DECLINED: 'nothing asked {name} what is behind — a network call, which `--cached` and `--offline` both decline',
}
"""One sentence per cause, in one place, so a reword is not a test change."""

READER_PACKAGE = {'checkupdates': 'pacman-contrib'}
"""Which package ships a currency reader that is not its own manager.

Named rather than derived: `packages.yml` is the declaration and this is the
sentence a person reads, and working the second out of the first would mean
`evidence` loading the catalog to write a hint.
"""


def unmeasured_currency(manager: str) -> Evidence:
    """The cause, and the sentence rendered from it."""
    reader = syspkg.OUTDATED[manager][0]
    if not shutil.which(syspkg.INSTALL[manager][0]):
        reason = Unmeasured.MANAGER_ABSENT
    elif not shutil.which(reader):
        reason = Unmeasured.READER_ABSENT
    else:
        reason = Unmeasured.DECLINED
    detail = UNMEASURED_DETAIL[reason].format(name=manager, reader=reader, package=READER_PACKAGE.get(reader, reader))
    return Evidence(Verdict.UNKNOWN, detail, unmeasured=reason)


def by_currency(item: DesiredItem, installed: Inventory) -> Evidence:
    """Whether one package manager has anything installed and behind.

    STALE rather than MISSING: the manager is there and doing its job, and
    `Change.actionable` covers STALE so `apply` repairs it.

    A named sample rather than a bare count, since the first few names tell a
    routine sync from a kernel bump.

    UNKNOWN's three causes take different repairs, so each is an `Unmeasured`
    member. A failure mode gets a name callers can branch on.

    **The manager and its reader are two questions.** `INSTALL[name][0]` is the
    manager and `OUTDATED[name][0]` is whatever answers its currency, which since
    `checkupdates` is a different program. Reading the second as the first tells an
    Arch box `no pacman on this machine` until an apply lands `pacman-contrib`.
    """
    behind = installed.get(f'{OUTDATED_PREFIX}{item.name}')
    if behind is None:
        return unmeasured_currency(item.name)
    if not behind:
        return Evidence(Verdict.MATCHED, f'{item.name} has nothing to upgrade')
    named = ', '.join(sorted(behind)[:3])
    more = f' and {len(behind) - 3} more' if len(behind) > 3 else ''
    return Evidence(Verdict.STALE, f'{len(behind)} {item.name} package(s) behind: {named}{more}')


def by_registry(item: DesiredItem, installed: Inventory) -> Evidence:
    """Whether any name this entry declares appears in its manager's inventory.

    Per declared name rather than per entry name: the entry is `7zip` and the
    package is `p7zip-full` on apt and `7zip` on pacman.
    """
    for installer, names in declared_names(item).items():
        inventory = installed.get(INSTALLER_QUERIES[installer])
        if inventory is None:
            continue
        for name in names:
            if name in inventory:
                return Evidence(Verdict.MATCHED, f'{installer}: {name}')

    answered = [installer for installer in declared_names(item) if installed.get(INSTALLER_QUERIES[installer]) is not None]
    if not answered:
        return Evidence(Verdict.UNKNOWN, 'no package manager on this machine could be asked')
    found = blocker(item, installed, answered, under_force='')
    return Evidence(Verdict.MISSING, f'not installed by {", ".join(answered)}', blocked_by=found)


DISPLACE = 'dotfiles packages apply --package {name} --force'
"""How a release entry says it will take over from the package still holding its name.

Narrowed to the one entry rather than spelled `packages apply --force`, because the
flag reaches everything the run covers and a reader pasting the wider form authorizes
a removal per superseded entry on the machine. An error is the help screen for the
failure in hand, which is what makes it a command rather than a mention of the flag.
"""


def superseded(item: DesiredItem, installed: Inventory) -> Blocker | None:
    """A package this release took over from, still installed under any manager.

    A release entry declares no installer of its own, so the question goes to every
    manager that answered. `syspkg.REMOVE` leaves out `mas`, which has no uninstall
    command to report.
    """
    answered = [installer for installer in syspkg.REMOVE if installed.get(INSTALLER_QUERIES[installer]) is not None]
    return blocker(item, installed, answered, under_force=DISPLACE.format(name=item.name))


def blocker(item: DesiredItem, installed: Inventory, answered: Sequence[str], *, under_force: str) -> Blocker | None:
    """A package this entry supersedes that the machine still has, or None.

    Only over the installers that answered. An entry superseded on Arch says
    nothing about the same entry on a Mac, and a manager that could not be asked
    has not thereby reported the old package absent — reading silence as "gone"
    would clear a blocker on the strength of a query that failed.

    Asked only where the item is already `MISSING`. A package that is installed
    has nothing standing in its way by definition, and the superseded name being
    present beside it is then a fact about the machine that no longer decides
    anything.

    `under_force` has no default, because failing fast beats defaulting here: both
    answers are live, and a site that did not say which would
    silently answer for whichever caller was written first.
    """
    # A prefixed row names a copy removed once this entry is installed, and never
    # one that blocks it.
    taken_over = [package for prefix, package in map(catalog.superseded_row, getattr(item.entry, 'supersedes', ())) if not prefix]
    for installer in answered:
        inventory = installed.get(INSTALLER_QUERIES[installer]) or frozenset()
        for name in taken_over:
            if name in inventory:
                return Blocker(name, f'{syspkg.REMOVE[installer]} {name}', manager=installer, under_force=under_force)
    return None


def entry_names(entry: catalog.Entry | None) -> dict[str, list[str]]:
    """The names one declaration entry goes by, per installer.

    Split out from `declared_names` so a caller holding an `Entry` can ask the same
    question as one holding a `DesiredItem`. `system.undeclared_packages` is that
    caller: it compares a manager's inventory against the plan and then against the
    whole catalog, and the catalog side has entries and no items. It derived the
    catalog half from `entry.name` alone, which disagreed with the plan half about
    every entry whose package name differs from it — `7zip` installs as `sevenzip`
    on brew, and the two halves of one comparison reached opposite answers.

    Empty for an entry no package manager installs. A release, a Go tool and a
    cargo crate are all answered by PATH, so no installer has a name for them.
    """
    if isinstance(entry, catalog.SystemPackage):
        return {installer: [name] for installer in catalog.SystemPackage.MANAGERS if (name := entry.package_for(installer))}
    if isinstance(entry, catalog.FlatpakApp):
        return {'flatpak': [entry.flatpak_id]}
    if isinstance(entry, catalog.MacosCask):
        return {'cask': [entry.name]}
    return {}


def declared_names(item: DesiredItem) -> dict[str, list[str]]:
    """The names this item goes by, per installer."""
    return entry_names(item.entry)


class Inventories:
    """What each package manager says it has, asked at most once per manager.

    Per manager, not per package: the check this replaced asked the world once per
    entry, which is 195 subprocesses to answer one question.

    Lazy per manager rather than computed up front from the plan, which is the
    shape it had while it belonged to one resource. Nothing under `packages` names
    a registry package — a release, a go tool and a cargo crate are all answered by
    PATH — so building the dict eagerly would spend `pacman -Qq` on behalf of a
    verb that never reads it. `system` asks for the two or three its own items
    name, and a whole-machine run asks for each of those exactly once.

    A manager that cannot answer caches its `None`, so a machine without flatpak
    is not re-asked once per flatpak app.
    """

    def __init__(self, *, refresh: bool = False, not_yet_bootstrapped: frozenset[str] = frozenset()) -> None:
        self._answers: dict[str, frozenset[str] | None] = {}
        self._refresh = refresh
        """Permission to spend the network on a currency question. See `query`."""
        self._not_yet_bootstrapped = frozenset(INSTALLER_QUERIES[installer] for installer in not_yet_bootstrapped)
        """Inventories that a bootstrap has yet to supply, which hold nothing rather than going unasked."""

    def get(self, name: str) -> frozenset[str] | None:
        if name not in self._answers:
            self._answers[name] = frozenset() if name in self._not_yet_bootstrapped else query(name, refresh=self._refresh)
        return self._answers[name]

    @property
    def asked(self) -> frozenset[str]:
        """Which managers answered *what they have installed*, for a summary that
        would otherwise be a shrug.

        Currency keys are excluded rather than stripped to their manager: this
        names who vouched for the package inventory, and a manager that answered
        `outdated:` while its `pacman -Qq` failed vouched for nothing.
        """
        return frozenset(name for name, answer in self._answers.items() if answer is not None and not name.startswith(DERIVED_PREFIXES))


VERSION_PROBES = ('--version', 'version')
"""How to ask a binary what it is, in the order worth trying.

Two rather than one because `helm` takes the subcommand and rejects the
flag, and two rather than a per-tool field because a field carrying one
exception for 23 tools is a field nobody maintains. Both spellings are reads on
every CLI that has either.

Which is exactly the assumption `reports_version` on the entry exists to let a
declaration retract: a bare `version` is a read on a CLI and a *URL* to
`webviewrs`, whose first positional argument is what it opens.
"""

PROBE_SECONDS = 10.0
"""Long enough for a cold binary on a loaded machine, short enough that a tool
which is not going to answer does not hold the run.

The bound is here rather than left to the caller because the binary being run is
whatever a declaration names, and the failure it prevents is silent: a GUI blocks
on its event loop until a person closes a window, and the scheduled
`dotfiles check` has no person.
"""

PROBE_ENVIRONMENT = {'GOTOOLCHAIN': 'local'}
"""What every version probe runs under, so a probe reports the binary it asked.

Under Go's default `GOTOOLCHAIN=auto`, `go version` run inside a module whose
go.mod names a newer `toolchain` downloads and runs that one instead. A check run
from a Go repo would report the repo's toolchain as installed while the desk's own
Go sits behind its pin. Only the go command reads the variable.
"""


LOADER_REFUSALS = re.compile(
    r'error while loading shared libraries: '
    r"|: version `[^']+' not found \(required by "
    r'|symbol lookup error: '
    r'|Library not loaded: '
    r'|Symbol not found: '
    r'|Error loading shared library '
    r'|Error relocating '
)
"""The dynamic loader's own diagnostics: glibc's `ld.so`, macOS's `dyld`, and musl's."""


@dc.dataclass(frozen=True, slots=True)
class Reported:
    """What a version probe learned about one binary."""

    version: str | None

    refusal: str = ''
    """The loader's line where it would not start the binary, so the probe never reached it."""


def loader_refusal(transcript: str) -> str:
    """The first line of a failed probe that the dynamic loader wrote, or ''."""
    return next((line.strip() for line in transcript.splitlines() if LOADER_REFUSALS.search(line)), '')


def reported_version(executable: str) -> str | None:
    """`probe_version` for a caller that needs the version and not why it is absent."""
    return probe_version(executable).version


def probe_version(executable: str) -> Reported:
    """What a binary says its version is, or why it said nothing.

    `executable` is a name looked up on PATH, or a path asked directly.

    **A loader refusal ends the probe.** The binary never ran, so a second spelling
    reaches the same loader and gets the same line.

    **A non-zero exit is None, never "whatever it printed".** A tool that does not
    recognize the probe prints usage, which is full of numbers `versions.parse`
    reads as a version and reports as behind.

    A `go install`-ed binary is asked its toolchain first and its own banner only
    where the toolchain resolved a commit. Asking the banner first and falling back
    on a parse failure is detecting a dev build from a version string, which never
    works: `0.0.0` parses, so it wins, and the tool reports permanently behind.

    **Neither record is authoritative, and preferring the module unconditionally
    moves the fault.** `go install` never passes the `-ldflags -X` a release build
    stamps, so a banner is a hardcoded placeholder — but it also resolves a *commit*
    where no tag matches, and the pseudo-version then reads `(0, 0, 0)` while the
    banner is correct. Only the module's failure announces itself, which
    `gotool.tagged` reads.

    **Three answers from the toolchain, not two.** A tag is the answer. A
    pseudo-version leaves the banner as the only record. Silence leaves no second
    record to weigh a placeholder against, so the banner is not promoted by being
    the only string available and `by_currency` answers UNKNOWN.
    """
    found = shutil.which(executable)
    if not found:
        return Reported(None)
    if Path(found).resolve().parent == gotool.gobin().resolve():
        module = gotool.module_version(Path(found))
        if module is None:
            return Reported(None)
        if gotool.tagged(module):
            return Reported(module)
    for probe in VERSION_PROBES:
        result = run([found, probe], env=PROBE_ENVIRONMENT, output=Output.QUIET, timeout=PROBE_SECONDS)
        if result.ok and result.stdout.strip():
            return Reported(result.stdout.strip())
        if not result.ok and (refusal := loader_refusal(result.transcript)):
            return Reported(None, refusal)
    return Reported(None)


def checkout_tag(checkout: Path) -> Reported:
    """The release tag a git checkout sits on, or None where it sits on no tag."""
    result = run(['git', '-C', str(checkout), 'describe', '--tags', '--exact-match', 'HEAD'], output=Output.QUIET, timeout=PROBE_SECONDS)
    return Reported(result.stdout.strip() or None) if result.ok else Reported(None)


def have_github_credentials() -> bool:
    """Whether a credential exists at all, asked once so a check and the installs
    it gates cannot disagree about whether reaching GitHub is worth trying."""
    return bool(os.environ.get('GITHUB_TOKEN')) or run(['gh', 'auth', 'token'], output=Output.QUIET).ok


AMD_KFD = Path('/dev/kfd')
"""The kernel driver node ROCm talks to, and what a container has none of.

The same shape as `bootstrap.SYSTEM_BUS`, and for the same reason: ask the real
precondition rather than whether this is a test. A container without `--device`
has no `/dev/kfd`, and so does a machine with an Nvidia card or no discrete GPU
at all — one probe, right in all three cases, where `DOTFILES_DOCKER_TEST` would
be a test harness telling production code it is being tested.

`lspci` was the alternative and is worse: it answers "an AMD device exists"
rather than "the compute stack can reach it", and it is one more binary to
require on a machine deciding whether to install 12 GiB.
"""


def have_amd_gpu() -> bool:
    return AMD_KFD.exists()


def met(precondition: Precondition) -> bool:
    """Whether this machine meets one precondition now, asked live.

    Every member is named, so mypy refuses a member with no probe.
    """
    match precondition:
        case Precondition.NONE:
            return True
        case Precondition.GITHUB_AUTH:
            return have_github_credentials()
        case Precondition.AMD_GPU:
            return have_amd_gpu()
        case _ as unreachable:
            assert_never(unreachable)


def measured_preconditions() -> Preconditions:
    """Every precondition, answered once for the whole observation.

    Measured here rather than once per resource, because a machine's credentials
    and its GPU do not vary between two entries asking about them, and the `gh`
    call is a subprocess.
    """
    return Preconditions(frozenset(precondition for precondition in Precondition if met(precondition)))
