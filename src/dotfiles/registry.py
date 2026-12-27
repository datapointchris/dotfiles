"""Every mechanism that installs something, as one object each.

One class per mechanism. A section named in no provider resolves to nothing and
installs nothing, silently, which is what `UNPROVIDED` exists to make declarable.

**Planning is two-pass, and the signature says so.** `plan` is handed what the
providers before it planned, because the second pass genuinely depends on the
first: the docker group applies to a machine whose plan installs docker, which is
not knowable until the packages have resolved. That ordering is the protocol
rather than an argument threaded into one private function in `resolve.py`, so a
third pass needs no new plumbing.

**Only `plan` is handed the Catalog.** `evidence` and `install` take a resolved
`DesiredItem` and cannot reach back for a fact the item does not carry, which
turns `plan.py`'s "a `DesiredItem` is complete" from a prose invariant into
something the signatures enforce.

**`install` is the only method handed an `Escalates`.** `plan`, `evidence` and the
observation behind them are not, so "the read-only verbs never escalate" is a
property of the signatures rather than a promise about the bodies.

The mechanisms are imported here rather than reached lazily: together they cost a
few milliseconds on top of this module's own import, which is not worth a local
import inside every method and the explanation each would need.
"""

from __future__ import annotations

import dataclasses as dc
import shutil
from collections.abc import Callable
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING
from typing import ClassVar

from dotfiles import catalog as catalogs
from dotfiles import coordinates
from dotfiles import evidence as ev
from dotfiles import machine as machines
from dotfiles import paths
from dotfiles import plan as planning
from dotfiles import providers
from dotfiles import routing
from dotfiles.plan import DesiredItem
from dotfiles.plan import Reason
from dotfiles.plan import Stage
from dotfiles.privilege import Escalates
from dotfiles.providers import Kind
from dotfiles.providers import Result
from dotfiles.providers import bootstrap
from dotfiles.providers import cargo
from dotfiles.providers import clone
from dotfiles.providers import custom
from dotfiles.providers import dock
from dotfiles.providers import ghrelease
from dotfiles.providers import gotool
from dotfiles.providers import macdefaults
from dotfiles.providers import npm
from dotfiles.providers import pluginsync
from dotfiles.providers import steps
from dotfiles.providers import sysconfig
from dotfiles.providers import syspkg
from dotfiles.providers import timers
from dotfiles.providers import toolchain
from dotfiles.providers import user_services
from dotfiles.providers import uvtool
from dotfiles.providers import winget
from dotfiles.resources import Change
from dotfiles.resources import Outcome
from dotfiles.resources import OutcomeStatus
from dotfiles.resources import Verdict
from dotfiles.symlinks import core as symlink_trees

if TYPE_CHECKING:
    from dotfiles.context import MachineContext


def entry_as[EntryT: catalogs.Entry](entry: catalogs.Entry | None, kind: type[EntryT]) -> EntryT:
    """A planned item's entry, as the class its provider's section holds.

    `PROVIDERS` pairs each provider with one section, and the catalog builds one
    class per section, so any other entry is a fault in this package. `engine`
    turns the exception into a `Refusal`.
    """
    if not isinstance(entry, kind):
        raise TypeError(f'{entry!r} is not a {kind.__name__} entry')
    return entry


@dc.dataclass(frozen=True, slots=True)
class Provider:
    """One way of installing things, and everything that is true of all of them.

    `plan` and `measure` have defaults because a provider can legitimately want
    neither. `install` has none: a provider that plans items and cannot repair
    them is a mechanism the walk would silently decline to run, so it has to be a
    loud failure rather than an inherited no-op.
    """

    name: str
    """What `--skip`, `profile show` and the run record call it."""

    resource: str
    """The CLI noun that groups it.

    A grouping, not an owner: `packages` gathers seven mechanisms that have
    nothing in common but where a reader looks for them. Ordering, evidence and
    installation are the provider's; only the help text and the folded row are the
    resource's.
    """

    stage: Stage

    section: str = ''
    """The declaration section it plans from, or '' for one that subscribes to none.

    A toolchain is the second kind: nothing declares Go, and a machine has it
    because it declared `go_tools`. So the section is what a *subscription* names,
    and `BY_SECTION` indexes only the providers that have one.
    """

    writes_tool_home_readers: ClassVar[bool] = False
    """Whether this provider writes a file that names a tool home, such as a unit's
    `ExecStart`, a launchd job's `PATH` or the Go env file's GOPATH.

    `reconcile.retires_the_links` keeps the links the move left until a walk has run
    every such provider, so a new writer says so here.
    """

    ownable: bool = True
    """Whether an owner can be traced for this provider's items.

    A provider that cannot is skipped whole under `--owner` rather than filtered
    by it: a group membership belongs to nobody on GitHub, so every row would
    answer `owner is None` and be dropped for the wrong reason. `--mine` means
    "just my tools", usually right after releasing one, and it must not turn into
    a password prompt for a system reconfiguration nobody asked for.
    """

    @property
    def stages(self) -> tuple[Stage, ...]:
        """Every stage this provider's rows may sit at, which is its own alone unless a row names another."""
        return (self.stage,)

    def browses(self) -> str:
        """The declaration section a reader looks this provider's items up under.

        The section it plans from, wherever a manifest subscribes to one — and a
        separate question rather than the same one, because `section` answers what
        a *subscription* names. `ToolchainProvider` has no subscription and still
        has rows a reader can list, so a `list` built on `section` would answer
        emptily for the noun those rows belong to.
        """
        return self.section

    def plan(self, machine: machines.Machine, declaration: catalogs.Catalog, planned: tuple[DesiredItem, ...]) -> tuple[DesiredItem, ...]:
        """What this machine should have from this provider, fully resolved.

        `planned` is what every earlier provider resolved, which is what makes the
        two passes one loop instead of a special case.
        """
        return ()

    def evidence(self, item: DesiredItem, installed: ev.Inventory) -> ev.Evidence:
        """Whether one of this provider's items is present.

        A declared `installed_path` beats any rule about the provider, because an
        entry saying where it lands is more specific than a rule about how its
        neighbors are usually found. That override is here rather than in each
        `measure` so it cannot be forgotten by one of them.
        """
        return ev.by_path(item) if item.evidence_path else self.measure(item, installed)

    def measure(self, item: DesiredItem, installed: ev.Inventory) -> ev.Evidence:
        """The provider's own rule. A binary on PATH, unless it says otherwise."""
        return ev.by_command(item)

    def hosts(self, item: DesiredItem, target: coordinates.Target) -> routing.ItemHosts:
        """The hosts this item's version check asks, and the hosts its download fetches from.

        The one answer both the routing and `dotfiles network check` read. Empty for
        a provider that reaches no network of its own.
        """
        return routing.NONE

    def needs_root(self, item: DesiredItem, machine: machines.Machine) -> bool:
        """Whether repairing this item escalates on this machine, known before anything runs.

        A system package's answer is per machine: the same entry is a pacman install
        on Arch and a brew install on a Mac, and only the first runs through sudo.
        """
        return False

    def install(self, session: MachineContext, change: Change, item: DesiredItem, privilege: Escalates) -> Outcome:
        """Repair one item, re-checking live that it is still the right thing to do.

        Raising rather than returning a refusal: a provider reaching this has
        planned items nothing can act on, so the run is misconfigured rather than
        blocked, and `engine.act` turns the exception into a `Refusal` naming it.
        """
        raise NotImplementedError(f'{self.name} plans items and cannot install them')

    def install_all(self, session: MachineContext, changes: Sequence[Change], privilege: Escalates) -> list[Outcome]:
        """Repair several of this provider's items, one Outcome each in order.

        One at a time by default, which is what every provider but the package
        managers wants: a release download, a clone and a `defaults write` cost
        the same alone as in company.
        """
        return [install_one(self, session, change, privilege) for change in changes]


@dc.dataclass(frozen=True, slots=True)
class CatalogProvider(Provider):
    """A `packages.yml` section a manifest subscribes to.

    Subscription and availability are different questions and both are asked: a
    machine can decline flatpak, and a Mac simply cannot have it. Collapsing them
    would make `check` report a correctly-installed machine as broken.

    The planned item carries the entry as `Subscription.resolved` gives it, so a
    manifest's version constraints reach every reader of `item.entry` — the
    release lookup, the comparison and the installer — without any of them
    knowing a manifest exists.
    """

    def plan(self, machine: machines.Machine, declaration: catalogs.Catalog, planned: tuple[DesiredItem, ...]) -> tuple[DesiredItem, ...]:
        subscription = machine.subscription(self.section)
        target = coordinates.target_for(machine.coordinates)
        return tuple(
            DesiredItem(
                section=self.section,
                provider=self.name,
                resource=self.resource,
                stage=self.stage,
                name=entry.name,
                executable=executable_of(entry),
                evidence_path=custom.installed_path(getattr(entry, 'installed_path', ''), target),
                precondition=precondition_of(entry),
                entry=subscription.resolved(entry),
                reason=Reason(self.section, selector_of(self.section, machine, entry.name)),
            )
            for entry in declaration.section(self.section)
            if subscription.wants(entry) and planning.available(entry, machine.coordinates)
        )


@dc.dataclass(frozen=True, slots=True)
class VendoredProvider(CatalogProvider):
    """A tool this package fetches and unpacks itself: a release, or a vendor's
    own installer driven through `providers/`.

    The distinction that earns the base class: these two fetch an asset this
    package names, so they own the download, the checksum and the unpack. A
    manager-backed provider hands all three to `go install` or `npm i -g`.
    """

    def install(self, session: MachineContext, change: Change, item: DesiredItem, privilege: Escalates) -> Outcome:
        if arrived := self._arrived(change, item):
            return arrived
        result = self.fetch(session, item)
        return Outcome.from_result(change, result)

    def fetch(self, session: MachineContext, item: DesiredItem) -> providers.Result:
        raise NotImplementedError

    def _arrived(self, change: Change, item: DesiredItem) -> Outcome | None:
        """The item installed itself between `observe` and here, so leave it alone.

        Not defensive padding. `observe` ran before the report was printed and
        before anything upstream in the stage order installed a toolchain, so a
        MISSING item may have arrived since — and installing over it would replace
        a binary nobody asked about with whatever upstream calls latest now. A
        STALE one is deliberately *not* re-checked this way: being behind is what
        this repairs.
        """
        if change.verdict is Verdict.MISSING and self.evidence(item, {}).verdict is Verdict.MATCHED:
            return Outcome(change, OutcomeStatus.SKIPPED, f'{item.executable} arrived before this ran')
        return None


@dc.dataclass(frozen=True, slots=True)
class ReleaseProvider(VendoredProvider):
    """A binary published as a GitHub release asset, and the files that ship beside it."""

    def hosts(self, item: DesiredItem, target: coordinates.Target) -> routing.ItemHosts:
        return routing.ItemHosts(version=frozenset({routing.GITHUB_API}), download=routing.RELEASE_DOWNLOAD)

    def measure(self, item: DesiredItem, installed: ev.Inventory) -> ev.Evidence:
        """The binary at the path this provider chose, and what still holds its name.

        `ev.by_release` is the provenance half. The blocker is asked only where that
        answered `MISSING`, per `ev.blocker`'s own rule: a release already installed
        has nothing standing in its way, and the superseded package beside it is then
        a duplicate on PATH, which `packages.shadowing` reports.
        """
        found = ev.by_release(item)
        if found.verdict is not Verdict.MISSING:
            return found
        blocking = ev.superseded(item, installed)
        return dc.replace(found, blocked_by=blocking) if blocking else found

    def evidence(self, item: DesiredItem, installed: ev.Inventory) -> ev.Evidence:
        """The binary, then whatever the release does not publish, then its daemon.

        A companion is a separate file under `~/.local/bin`, so a present and
        current binary says nothing about whether it is still there — and a
        machine missing one is not converged, however current the binary is. A
        LaunchAgent is the same shape one directory over: an entry `releases.AGENTS`
        names is a daemon, and a daemon launchd has not been given is a tool that is
        installed and not doing its job.

        Reported as `MISSING` because that is what it is and what makes it
        actionable — the detail carries which file, so a row naming the tool never
        reads as the tool itself being absent.
        """
        # Named explicitly, not `super()`: `@dc.dataclass(slots=True)` rebuilds the
        # class, so the `__class__` cell a zero-argument `super()` closes over
        # points at the class that was replaced and it raises at the first call.
        found = Provider.evidence(self, item, installed)
        if found.verdict is not Verdict.MATCHED:
            return found
        absent = ghrelease.missing_companions(item.name)
        if absent:
            return ev.Evidence(Verdict.MISSING, f'{item.executable} is installed, but {", ".join(absent)} is not beside it')
        owed = ghrelease.unsupervised(item.name, item.executable)
        if owed:
            return ev.Evidence(Verdict.MISSING, owed)
        return found

    def install(self, session: MachineContext, change: Change, item: DesiredItem, privilege: Escalates) -> Outcome:
        """Displace whatever holds this entry's name, then install it.

        One act rather than two, and the ordering inside it is the reason. The
        replacement is downloaded and verified *first*, and `_displace` runs from
        inside `ghrelease.install` once the bytes are on disk — because the machine
        being displaced is the one that has the tool, and every step before the write
        can fail: an unresolvable tag, a refused download, a checksum that does not
        match. Removing first and failing there leaves the box with no syncthing at
        all and the fleet's file sync stopped.

        The old supervisor still goes before the new binary lands, which is what
        `supersedes` exists to prevent — two daemons over one config directory and
        one port.

        A run that is not authorized to remove the package never reaches the removal —
        the blocker `measure` attaches makes the change `BY_HAND`.
        """
        if arrived := self._arrived(change, item):
            return arrived
        if supervision := self._supervision_only(session, change, item):
            return Outcome.from_result(change, supervision)
        return Outcome.from_result(change, self.fetch(session, item, privilege=privilege))

    def _supervision_only(self, session: MachineContext, change: Change, item: DesiredItem) -> providers.Result | None:
        """Give a present, current binary its supervisor, without fetching it again.

        `evidence` reports an unsupervised daemon as MISSING, which is what it is; the
        repair for it is not a reinstall. Without this the row falls through to
        `fetch`, which spends a tag resolution, a download and a checksum on a state
        no download changes — every apply, for as long as the supervisor will not load.
        """
        if change.verdict is not Verdict.MISSING or ev.by_release(item).verdict is not Verdict.MATCHED:
            return None
        if ghrelease.missing_companions(item.name):
            return None
        if not ghrelease.unsupervised(item.name, item.executable):
            return None
        entry = entry_as(item.entry, catalogs.GithubRelease)
        return ghrelease.supervise(entry, coordinates.target_for(session.machine.coordinates))

    def _displace(self, session: MachineContext, item: DesiredItem, privilege: Escalates) -> providers.Result:
        """Remove the superseded package where this run authorized it.

        Measured against `session.inventories`, which is the same reading `observe`
        decided from — so what `apply` removes is what `check` named, rather than a
        second opinion taken between the report and the write. `_arrived` above is
        the live re-check, and it is about the binary, which is the half that moves.

        Stopping the old supervisor is part of the removal rather than a step beside
        it. Neither `brew uninstall` nor `pacman -R` stops a running daemon, so the
        process outlives its own package and holds the ports and the config directory
        the replacement is about to be pointed at.
        """
        if not session.force:
            return providers.Result(True, '', kind=providers.Kind.UNCHANGED)
        blocking = ev.superseded(item, session.inventories)
        if blocking is None:
            return providers.Result(True, '', kind=providers.Kind.UNCHANGED)
        syspkg.stop_service(blocking.manager, blocking.package, ghrelease.declared_unit(item.name))
        return syspkg.uninstall(blocking.manager, [blocking.package], privilege)

    def fetch(self, session: MachineContext, item: DesiredItem, *, privilege: Escalates | None = None) -> providers.Result:
        entry = entry_as(item.entry, catalogs.GithubRelease)
        before_place = None if privilege is None else lambda: self._displace(session, item, privilege)
        return ghrelease.install(
            entry,
            coordinates.target_for(session.machine.coordinates),
            offline=route(session, item).bundled,
            before_place=before_place,
        )


@dc.dataclass(frozen=True, slots=True)
class CustomProvider(VendoredProvider):
    """A vendor that ships its own installer, and whatever else that installer places."""

    def hosts(self, item: DesiredItem, target: coordinates.Target) -> routing.ItemHosts:
        return custom.hosts(entry_as(item.entry, catalogs.CustomInstaller), target)

    def evidence(self, item: DesiredItem, installed: ev.Inventory) -> ev.Evidence:
        """The binary, and then the pieces beside it that are not binaries.

        `bats` is the case: it is on PATH and current while `~/.local/lib/bats-assert`
        is gone, which shows up as a failing `load` line in a suite rather than in
        any verdict. Same shape as `ReleaseProvider` above, and named explicitly
        rather than through `super()` for the same slotted-dataclass reason.

        A binary on PATH can also be too old for what runs it. Debian's git is the case.
        """
        found = Provider.evidence(self, item, installed)
        if found.verdict is not Verdict.MATCHED:
            return found
        entry = entry_as(item.entry, catalogs.CustomInstaller)
        if short := custom.falls_short(entry):
            return ev.Evidence(Verdict.MISSING, short)
        absent = custom.missing_parts(entry)
        if not absent:
            return found
        return ev.Evidence(Verdict.MISSING, f'{item.name} is installed, but {", ".join(absent)} is not')

    def needs_root(self, item: DesiredItem, machine: machines.Machine) -> bool:
        return item.name in custom.ESCALATES

    def install(self, session: MachineContext, change: Change, item: DesiredItem, privilege: Escalates) -> Outcome:
        if arrived := self._arrived(change, item):
            return arrived
        return Outcome.from_result(change, self.fetch(session, item, privilege=privilege))

    def fetch(self, session: MachineContext, item: DesiredItem, *, privilege: Escalates | None = None) -> providers.Result:
        entry = entry_as(item.entry, catalogs.CustomInstaller)
        return custom.install(entry, coordinates.target_for(session.machine.coordinates), routes=session.routes, privilege=privilege)


@dc.dataclass(frozen=True, slots=True)
class WingetProvider(VendoredProvider):
    """A Windows CLI from the Microsoft Store client, copied onto `~/.local/bin`.

    A `VendoredProvider` rather than a manager-backed one, which is the opposite
    call to `CargoProvider` beside it and is decided by the same test: winget
    resolves and unpacks the package, but it leaves the binary in a version-stamped
    directory nothing puts on PATH, so this package owns the last step and has to
    re-measure whether it happened. `_arrived` matters here for the ordinary
    reason it matters for a release — `observe` ran before the report was printed,
    and installing over a binary that turned up since would replace it with
    whatever the Store calls current now.
    """

    def measure(self, item: DesiredItem, installed: ev.Inventory) -> ev.Evidence:
        """PATH, asked under both spellings of the name.

        `shutil.which` appends `PATHEXT` only where `os.name` is `nt`, and the
        interpreter running this is not necessarily that one — Git Bash ships an
        MSYS2 Python whose `os.name` is `posix`, and under it a bare `rg` finds
        nothing on a machine that has `rg.exe`. Every row here would report missing
        on a fully installed box, and `apply` would reinstall all eight on every
        run.

        The suffixed spelling second rather than only, because the same eight rows
        are measured by the native interpreter too, where `rg` is the answer and
        the one this reports.
        """
        found = ev.by_command(item)
        if found.verdict is Verdict.MATCHED or not item.executable:
            return found
        return ev.by_command(dc.replace(item, executable=f'{item.executable}.exe'))

    def fetch(self, session: MachineContext, item: DesiredItem) -> providers.Result:
        entry = entry_as(item.entry, catalogs.WingetPackage)
        return winget.install(entry, providers.bin_dir(), offline=route(session, item).bundled)


def version_floor(session: MachineContext, change: Change) -> str:
    """What a staged bundle has to beat before an online fallback installs from it.

    `change.observed` is the installed version on every `STALE` row and empty on a
    `MISSING` one, so a missing tool sets no floor. `--reinstall` sets none either,
    because a floor at the installed version would decline the reinstall.
    """
    return '' if session.reinstall else change.observed


@dc.dataclass(frozen=True, slots=True)
class CargoProvider(CatalogProvider):
    """A Rust CLI installed by `cargo binstall`, or restored from a bundle.

    Not a `VendoredProvider`: the asset this package names reaches binstall as a
    URL, and binstall owns the download, the unpack and the fall back to another
    source. It resolves the crate's version and places the binary.
    """

    def hosts(self, item: DesiredItem, target: coordinates.Target) -> routing.ItemHosts:
        return routing.ItemHosts(version=frozenset({routing.CRATES_IO}), download=routing.RELEASE_DOWNLOAD)

    def measure(self, item: DesiredItem, installed: ev.Inventory) -> ev.Evidence:
        return ev.in_provider_dir(item, cargo.cargo_bin())

    def install(self, session: MachineContext, change: Change, item: DesiredItem, privilege: Escalates) -> Outcome:
        entry = entry_as(item.entry, catalogs.CargoPackage)
        result = cargo.install(
            entry,
            coordinates.target_for(session.machine.coordinates),
            offline=route(session, item).bundled,
            floor=version_floor(session, change),
            reinstall=session.reinstall,
        )
        return Outcome.from_result(change, result)


@dc.dataclass(frozen=True, slots=True)
class GoToolProvider(CatalogProvider):
    """A Go module installed by the toolchain that built it.

    Not a `VendoredProvider`: nothing here fetches an asset this package names.
    `go install` resolves the module, builds it and places the binary, and the
    only alternative source is the prebuilt binary an offline bundle carries.
    """

    def hosts(self, item: DesiredItem, target: coordinates.Target) -> routing.ItemHosts:
        version = routing.GITHUB_API if entry_as(item.entry, catalogs.GoTool).github_repo else routing.GO_PROXY
        return routing.ItemHosts(version=frozenset({version}), download=frozenset({routing.GO_PROXY}))

    def measure(self, item: DesiredItem, installed: ev.Inventory) -> ev.Evidence:
        return ev.in_provider_dir(item, gotool.gobin())

    def install(self, session: MachineContext, change: Change, item: DesiredItem, privilege: Escalates) -> Outcome:
        entry = entry_as(item.entry, catalogs.GoTool)
        result = gotool.install(entry, offline=route(session, item).bundled, floor=version_floor(session, change))
        return Outcome.from_result(change, result)


@dc.dataclass(frozen=True, slots=True)
class NpmProvider(CatalogProvider):
    """A global package from the npm registry.

    No currency, unlike the go and cargo providers beside it. `npm update -g`
    upgrades every global in one call and the registry owns what latest means, so
    asking per package whether it is behind is asking a question npm already
    answers for itself — which is what `resources/packages.CURRENCY` says.

    A row naming a lockfile has no currency either. Its lock is the version, so
    a lock that moved reads `STALE` from `measure`.
    """

    def hosts(self, item: DesiredItem, target: coordinates.Target) -> routing.ItemHosts:
        return routing.ItemHosts(download=frozenset({routing.NPM_REGISTRY}))

    def measure(self, item: DesiredItem, installed: ev.Inventory) -> ev.Evidence:
        entry = entry_as(item.entry, catalogs.NpmGlobal)
        if entry.lockfile_dir is not None:
            return ev.by_npm_lock(item, entry, entry.lockfile_dir)
        return ev.in_provider_dir(item, npm.prefix() / 'bin')

    def install(self, session: MachineContext, change: Change, item: DesiredItem, privilege: Escalates) -> Outcome:
        entry = entry_as(item.entry, catalogs.NpmGlobal)
        result = npm.install(entry, offline=route(session, item).bundled)
        return Outcome.from_result(change, result)


@dc.dataclass(frozen=True, slots=True)
class RegistryProvider(CatalogProvider):
    """A provider whose items only its own package manager can answer for.

    A package name is not a binary name: `p7zip-full` installs `7zz`, and
    `build-essential` and `ca-certificates` install no executable at all. Asking
    PATH about them reports every one of them missing on a fully-installed
    machine, which is why the check that predated this skipped these sections
    rather than getting them wrong.
    """

    def measure(self, item: DesiredItem, installed: ev.Inventory) -> ev.Evidence:
        return ev.by_registry(item, installed)


@dc.dataclass(frozen=True, slots=True)
class SystemPackageProvider(RegistryProvider):
    """apt, pacman, the AUR and Homebrew formulae, which is one provider.

    The manager is a coordinate this provider reads rather than a provider of its
    own: three classes differing only in which binary they shell out to would be
    three copies of one apply loop, and the entry already declares a name per
    manager.
    """

    def plan(self, machine: machines.Machine, declaration: catalogs.Catalog, planned: tuple[DesiredItem, ...]) -> tuple[DesiredItem, ...]:
        """Each item names the manager `manager_for` picks here. brew stays on a MacPorts
        Mac for its casks, so its formulae must not answer for a row that port installs."""
        installers = machine.coordinates.installers
        return tuple(
            dc.replace(item, installer=manager_for(item, installers)) for item in CatalogProvider.plan(self, machine, declaration, planned)
        )

    def needs_root(self, item: DesiredItem, machine: machines.Machine) -> bool:
        """Whether the manager that installs it on this machine runs through sudo.

        `by_manager` makes the same choice at apply and `syspkg.install` escalates
        on the same set, so `plan`'s count and `apply`'s prompt read one answer.
        """
        return manager_for(item, machine.coordinates.installers) in syspkg.ESCALATES

    def install(self, session: MachineContext, change: Change, item: DesiredItem, privilege: Escalates) -> Outcome:
        return self.install_all(session, [change], privilege)[0]

    def install_all(self, session: MachineContext, changes: Sequence[Change], privilege: Escalates) -> list[Outcome]:
        """One transaction per manager, and one bootstrap and refresh before each.

        Grouped by manager rather than done in the order given, because the order
        given is the plan's and the transaction is the manager's. A machine has one
        of apt/pacman/brew, so this is usually one group — plus the AUR's, which is
        genuinely a second manager and a second transaction.
        """
        outcomes: dict[str, Outcome] = {}
        for manager, wanted in by_manager(session, changes).items():
            ready = bootstrap_manager(manager, session, privilege)
            if not ready.ok:
                outcomes |= {change.item: Outcome(change, OutcomeStatus.REFUSED, ready.detail, ready.kind) for change, _ in wanted}
                continue
            outcomes |= transact(manager, wanted, privilege)
        unreachable = 'no package manager on this machine installs it'
        return [outcomes.get(change.item, Outcome(change, OutcomeStatus.REFUSED, unreachable)) for change in changes]


@dc.dataclass(frozen=True, slots=True)
class UvToolProvider(CatalogProvider):
    """uv installs a tool per directory, and some are libraries with no script.

    `STALE` is what asks uv to install again rather than `session.reinstall`,
    though `--reinstall` is the reason this is needed at all. The Change already
    carries that decision — `packages.diff` gives a named entry the `STALE`
    verdict — so reading the session for a second copy of it would let the two
    disagree. It also reaches the git tool that measured stale while its pin did
    not move, which is the one uv would otherwise decline to repair forever.
    """

    def hosts(self, item: DesiredItem, target: coordinates.Target) -> routing.ItemHosts:
        index = entry_as(item.entry, catalogs.UvTool).index_url
        if index:
            # github.com is the clone of the tag whose uv.lock the install is held to.
            served = frozenset({routing.host_of(index)})
            return routing.ItemHosts(version=served, download=served | routing.PYPI | {routing.GITHUB})
        return routing.ItemHosts(download=routing.PYPI)

    def measure(self, item: DesiredItem, installed: ev.Inventory) -> ev.Evidence:
        return ev.by_uv_tool(item)

    def install(self, session: MachineContext, change: Change, item: DesiredItem, privilege: Escalates) -> Outcome:
        entry = entry_as(item.entry, catalogs.UvTool)
        result = uvtool.install(entry, offline=route(session, item).bundled, again=change.verdict is Verdict.STALE)
        return Outcome.from_result(change, result)


@dc.dataclass(frozen=True, slots=True)
class GitUvToolProvider(UvToolProvider):
    """The same mechanism, pointed at a git repo and pinned to its newest release.

    A subclass rather than a flag, because only the requirement differs and the
    evidence does not: uv puts a git-installed tool in the same per-tool directory
    as a PyPI one.
    """

    def hosts(self, item: DesiredItem, target: coordinates.Target) -> routing.ItemHosts:
        return routing.ItemHosts(version=frozenset({routing.GITHUB_API}), download=frozenset({routing.GITHUB}) | routing.PYPI)

    def install(self, session: MachineContext, change: Change, item: DesiredItem, privilege: Escalates) -> Outcome:
        entry = entry_as(item.entry, catalogs.GitUvTool)
        result = uvtool.install_git(entry, offline=route(session, item).bundled, again=change.verdict is Verdict.STALE)
        return Outcome.from_result(change, result)


@dc.dataclass(frozen=True, slots=True)
class CaskProvider(RegistryProvider):
    """A GUI application Homebrew installs, which is one manager away from a formula.

    Its own provider rather than a `SystemPackage` with a fifth manager column,
    because a cask is not an alternative spelling of anything: `macos_casks` is a
    separate section a manifest subscribes to separately, and an entry there names
    an app rather than a package that happens to be graphical.
    """

    def install(self, session: MachineContext, change: Change, item: DesiredItem, privilege: Escalates) -> Outcome:
        return self.install_all(session, [change], privilege)[0]

    def install_all(self, session: MachineContext, changes: Sequence[Change], privilege: Escalates) -> list[Outcome]:
        return through('cask', session, changes, privilege, lambda item: item.name)


@dc.dataclass(frozen=True, slots=True)
class AppStoreProvider(CatalogProvider):
    """An App Store app, judged by its bundle and then by `mas list`.

    The bundle first, because the two answer different questions: an app
    installed from the store on another machine and restored by Migration
    Assistant is present and is not in `mas list`. `mas` second, because a store
    title and a bundle name are free to differ, and the bundle check alone cannot
    see an app that renamed itself.
    """

    def plan(self, machine: machines.Machine, declaration: catalogs.Catalog, planned: tuple[DesiredItem, ...]) -> tuple[DesiredItem, ...]:
        """Every App Store row this Mac can have, less each `opt_in: true` row that nothing it composes names."""
        return tuple(
            item
            for item in CatalogProvider.plan(self, machine, declaration, planned)
            if planning.opted_into(entry_as(item.entry, catalogs.MasApp), machine)
        )

    def measure(self, item: DesiredItem, installed: ev.Inventory) -> ev.Evidence:
        return ev.by_app_store(item, installed)

    def needs_root(self, item: DesiredItem, machine: machines.Machine) -> bool:
        return 'mas' in syspkg.NEEDS_ROOT

    def install(self, session: MachineContext, change: Change, item: DesiredItem, privilege: Escalates) -> Outcome:
        return self.install_all(session, [change], privilege)[0]

    def install_all(self, session: MachineContext, changes: Sequence[Change], privilege: Escalates) -> list[Outcome]:
        """`mas install`, which needs an App Store this process cannot sign into.

        mas 7 dropped `account` and offers no way to ask whether anyone is signed
        in, so there is nothing to gate on — the install is attempted and a
        sign-in failure is reported as the failure it is. `mas-apps.sh` said the
        same thing in a comment and then printed advice on every failure; the
        advice is here, once, on the outcome that earns it.
        """
        return through('mas', session, changes, privilege, app_id)


def app_id(item: DesiredItem) -> str:
    """An App Store app is addressed by number, and only by number."""
    return str(entry_as(item.entry, catalogs.MasApp).id)


@dc.dataclass(frozen=True, slots=True)
class FlatpakProvider(RegistryProvider):
    """A Flathub app, addressed by its reverse-DNS id rather than its name."""

    def install(self, session: MachineContext, change: Change, item: DesiredItem, privilege: Escalates) -> Outcome:
        return self.install_all(session, [change], privilege)[0]

    def install_all(self, session: MachineContext, changes: Sequence[Change], privilege: Escalates) -> list[Outcome]:
        return through('flatpak', session, changes, privilege, flatpak_id)


def flatpak_id(item: DesiredItem) -> str:
    return entry_as(item.entry, catalogs.FlatpakApp).flatpak_id


@dc.dataclass(frozen=True, slots=True)
class CloneProvider(CatalogProvider):
    """A plugin whose evidence is a checkout under `$HOME`.

    It deliberately does not override `measure`. Where the checkout belongs is a
    path relative to a home directory, and `evidence` is handed neither — so the
    plugins resource observes these itself rather than this class answering with
    a `which` that would be wrong for every one of them. `PluginSyncProvider`
    beside it takes the session-shaped route instead, because two managers answer
    that question two different ways; here one rule covers all three clones and
    the resource applying it is not yet worth a second protocol.
    """

    def hosts(self, item: DesiredItem, target: coordinates.Target) -> routing.ItemHosts:
        served = frozenset({clone_host(item)})
        return routing.ItemHosts(version=served, download=served)

    def install(self, session: MachineContext, change: Change, item: DesiredItem, privilege: Escalates) -> Outcome:
        """Clone what is missing, pull what is behind, and reach no blocked host.

        Two repairs behind one verb because the verdict already separates them,
        and the alternative was `update.sh` pulling every plugin on every run to
        find out whether any of them had moved.

        Both repairs are a git transfer and the bundle stages no checkout, so a run
        whose git host is blocked refuses rather than attempting one.
        """
        landed = clone.destination(item, session.home)
        if change.verdict is not Verdict.STALE and landed.is_dir():
            return Outcome(change, OutcomeStatus.SKIPPED, f'{landed} appeared since the check')
        routed = route(session, item)
        if routed.bundled:
            unstaged = f'{item.name} is a checkout of {clone.repository(item)}; {routed.because}, and no bundle stages a plugin'
            return Outcome(change, OutcomeStatus.REFUSED, unstaged)
        result = clone.pull(item, session.home) if change.verdict is Verdict.STALE else clone.clone(item, session.home)
        return Outcome.from_result(change, result)


@dc.dataclass(frozen=True, slots=True)
class PluginSyncProvider(Provider):
    """An external plugin manager, handed control of a list this repo cannot read.

    One synthetic row rather than one per plugin, because there is nothing to plan
    per plugin: TPM's list is `@plugin` lines in `tmux.conf` and lazy's is lua, so
    neither has a `packages.yml` section for the resolver to walk. What the row
    stands for is the *invocation*.

    The row is measured rather than performed unconditionally. Running each manager
    on every apply and reporting whatever it printed is the alternative, and it
    cannot say whether anything needed doing. `providers/pluginsync.py` says what
    each can honestly be asked.
    """

    manager: str = ''
    """What the row is called, which is the manager rather than the program: `tpm`
    and `lazy` are what own the lists, and the addresses read `tmux-sync/tpm` and
    `nvim-sync/lazy`."""

    needs: str = ''
    """A catalog section whose items must be planned first. Empty means ungated by
    one.

    The tmux sync is the case: TPM installs the plugins, and TPM is the
    `tmux_plugins` clone. So the manifest gate on the clone gates the sync too,
    rather than the sync reading the same boolean a second time.
    """

    feature: str = ''
    """A manifest feature that gates it, for the sync with no section behind it.

    `nvim_plugins` is in `machine.FEATURES` precisely because lazy bootstraps
    itself and there is nothing in `packages.yml` to subscribe to.
    """

    ownable: bool = False
    """A plugin manager's list belongs to nobody here, so `--owner` skips these
    whole rather than dropping them for answering `owner is None`."""

    def plan(self, machine: machines.Machine, declaration: catalogs.Catalog, planned: tuple[DesiredItem, ...]) -> tuple[DesiredItem, ...]:
        if self.needs and not any(item.section == self.needs for item in planned):
            return ()
        if self.feature and not machine.wants(self.feature):
            return ()
        return (
            DesiredItem(
                section='',
                provider=self.name,
                resource=self.resource,
                stage=self.stage,
                name=self.manager,
                executable='',
                evidence_path='',
                precondition=planning.Precondition.NONE,
                entry=None,
                reason=Reason('plugins', f'section:{self.needs}' if self.needs else f'feature:{self.feature}'),
            ),
        )

    def hosts(self, item: DesiredItem, target: coordinates.Target) -> routing.ItemHosts:
        return routing.ItemHosts(download=frozenset({routing.GITHUB}))

    def unreachable(self, session: MachineContext, change: Change, item: DesiredItem, what: str) -> Outcome | None:
        """A refusal where this run cannot reach the host the manager clones from."""
        routed = route(session, item)
        if not routed.bundled:
            return None
        return Outcome(change, OutcomeStatus.REFUSED, f'{what}; {routed.because}, and no bundle stages a plugin')

    def pending(self, session: MachineContext) -> str:
        """What still needs this manager run, or '' where nothing does.

        Handed the run, unlike `evidence`, and this is the class that forced it:
        what a plugin manager installed is a path under a home directory, and
        `evidence` is handed neither a home nor a plan. `CloneProvider` names the
        same gap and leaves the answer to the plugins resource; these two cannot,
        because they answer it two different ways and a resource branching on the
        provider name would be the table this registry exists to delete.
        """
        return ''


@dc.dataclass(frozen=True, slots=True)
class TmuxSyncProvider(PluginSyncProvider):
    """TPM, told where to install and given a server that is not the user's."""

    def pending(self, session: MachineContext) -> str:
        """What TPM has left to do, counting "cannot be asked yet" as work.

        A precondition TPM is missing is supplied by an earlier stage of this same
        run, so it makes the row a change rather than an unanswerable question —
        `pluginsync.blocked` carries the reasoning and `install` re-reads it live.
        """
        directory = tmux_plugins_dir(session)
        if directory is None:
            return ''
        if reason := pluginsync.blocked(session.home, directory):
            return reason
        declared = pluginsync.declared(session.home)
        missing = pluginsync.uninstalled(declared, directory)
        stray = pluginsync.undeclared(declared, directory)
        swapped = pluginsync.replaced(session.home, directory)
        moved = tuple(name for name in pluginsync.off_pin(session.home, directory) if name not in swapped)
        said = []
        if missing:
            said.append(f'{len(missing)} of the {len(declared)} plugins tmux.conf declares are not installed: {pluginsync.listed(missing)}')
        if swapped:
            said.append(
                f'{len(swapped)} plugin checkouts came from another repository or branch than tmux.conf names: {pluginsync.listed(swapped)}'
            )
        if moved:
            said.append(f'{len(moved)} plugin checkouts are not at the commit tmux.conf pins: {pluginsync.listed(moved)}')
        if stray:
            said.append(f'{len(stray)} plugin checkouts tmux.conf no longer declares are still on disk: {pluginsync.listed(stray)}')
        return '; '.join(said)

    def install(self, session: MachineContext, change: Change, item: DesiredItem, privilege: Escalates) -> Outcome:
        directory = tmux_plugins_dir(session)
        if directory is None:
            return Outcome(change, OutcomeStatus.REFUSED, 'nothing declares TPM, so there is nowhere to install its plugins')
        # Ahead of `blocked`, which names a precondition an earlier stage of this
        # run could still supply. A blocked host is settled for the run.
        if refused := self.unreachable(session, change, item, 'TPM clones the plugins tmux.conf declares'):
            return refused
        if reason := pluginsync.blocked(session.home, directory):
            return Outcome(change, OutcomeStatus.REFUSED, f'{reason}, and the stage that supplies it has not')
        result = pluginsync.sync_tmux(session.home, directory)
        return Outcome.from_result(change, result)


@dc.dataclass(frozen=True, slots=True)
class NvimSyncProvider(PluginSyncProvider):
    """lazy.nvim, run headless once so the first real `nvim` is not a clone storm."""

    def pending(self, session: MachineContext) -> str:
        """Whether lazy has installed what it last recorded — not what the spec says.

        The spec is lua, and the only reader of it is nvim, whose startup installs
        what it finds missing. So a plugin *added* to the spec and not yet cloned
        is invisible here, deliberately: that case is lazy's, it repairs itself the
        next time the editor opens, and claiming to have checked it would be worse
        than the row saying what it actually looked at.

        What is left is the case the sync exists for, and it is the one this
        answers exactly — a machine where lazy has never run, whose first `nvim`
        would otherwise clone fifty repositories before drawing a window.
        """
        if pluginsync.recorded(session.home) is None:
            return 'lazy has not synced on this machine, so nothing is installed ahead of the first nvim'
        gone = pluginsync.unsynced(session.home)
        return f'{len(gone)} plugins lazy recorded installing are not on disk: {pluginsync.listed(gone)}' if gone else ''

    def install(self, session: MachineContext, change: Change, item: DesiredItem, privilege: Escalates) -> Outcome:
        """Refused rather than failed where nvim is absent, because it is a package
        an earlier stage of this same run installs — and refused where github.com is
        blocked, because a sync is lazy cloning from GitHub and no bundle stages a
        plugin."""
        if not shutil.which('nvim'):
            return Outcome(change, OutcomeStatus.REFUSED, 'neovim is not installed, and the stage that installs it has not')
        if refused := self.unreachable(session, change, item, 'lazy clones the plugins the Neovim config declares'):
            return refused
        result = pluginsync.sync_nvim()
        return Outcome.from_result(change, result)


def tmux_plugins_dir(session: MachineContext) -> Path | None:
    """Where TPM's plugins belong, or None where nothing declares TPM.

    That is the parent of TPM's own clone. It is read from `session.plan` rather than
    the narrowed plan a resource is handed, so `--skip plugins/tpm` does not change it.
    """
    planned = session.plan.for_provider('tpm')
    return clone.destination(planned[0], session.home).parent if planned else None


@dc.dataclass(frozen=True, slots=True)
class ManagerProvider(Provider):
    """Whether each package manager on this machine is behind, and the upgrade.

    One synthetic row per manager, subscribed to by nothing — the shape a
    toolchain has, and for the same reason: a machine has pacman because of what
    its manifest asked pacman for, not because it named pacman.

    This is what `update.sh`'s `update_system_packages` was, and it is here rather
    than in a second front door because the question is measurable. That script
    ran `pacman -Syu`, `brew upgrade`, `mas upgrade` and `flatpak update`
    unconditionally and reported whatever they printed; a row that reads the
    manager's outdated list first can say *what* is behind before it moves, and
    say nothing on a machine that is current.

    The whole manager rather than the declared packages, deliberately. Arch does
    not support partial upgrades at all, and everywhere else a declared package's
    dependencies are as much this repo's business as the package — `pacman -S
    <one>` leaves a machine in a combination nobody tests.
    """

    ownable: bool = False
    """A package manager belongs to nobody, so `--owner` skips these whole rather
    than dropping them for answering `owner is None`."""

    def plan(self, machine: machines.Machine, declaration: catalogs.Catalog, planned: tuple[DesiredItem, ...]) -> tuple[DesiredItem, ...]:
        """One row per manager this machine actually installs something through.

        Read off what the earlier providers resolved rather than off the
        coordinates, which is the two-pass signature doing its job: a Mac
        subscribing to no casks has nothing for `brew upgrade --cask` to move, and
        a machine with no flatpak apps should not be told its flatpak is behind.
        """
        return tuple(
            DesiredItem(
                section='',
                provider=self.name,
                resource=self.resource,
                stage=self.stage,
                name=manager,
                executable='',
                evidence_path='',
                precondition=planning.Precondition.NONE,
                entry=None,
                reason=Reason('managers', f'installs {provider}'),
            )
            for manager, provider in managers_in_use(machine, planned)
        )

    def evidence(self, item: DesiredItem, installed: ev.Inventory) -> ev.Evidence:
        """Behind, current, or unmeasured — never guessed.

        The networked managers report UNKNOWN rather than MATCHED when nothing
        asked them, because a `check` that says "current" having asked nobody is
        the measured-looking wrong answer this resource exists to stop.
        """
        return ev.by_currency(item, installed)

    def needs_root(self, item: DesiredItem, machine: machines.Machine) -> bool:
        return item.name in syspkg.NEEDS_ROOT

    def install(self, session: MachineContext, change: Change, item: DesiredItem, privilege: Escalates) -> Outcome:
        ready = bootstrap_manager(item.name, session, privilege)
        if not ready.ok:
            return Outcome(change, OutcomeStatus.REFUSED, ready.detail, ready.kind)
        result = syspkg.upgrade(item.name, privilege)
        # `mas upgrade` can bring a new Xcode, whose license the compilers in later stages wait on.
        if result.ok and item.name == 'mas' and (accepted := steps.accept_pending_xcode_license(privilege)) and not accepted.ok:
            result = Result(False, f'mas upgraded, and the new Xcode license was not accepted: {accepted.detail}', kind=accepted.kind)
        return Outcome.from_result(change, result)


def managers_in_use(machine: machines.Machine, planned: tuple[DesiredItem, ...]) -> tuple[tuple[str, str], ...]:
    """Which managers this machine's plan reaches, each with the provider that reached it.

    Keyed on the provider that planned an item rather than on the machine's
    installer family, which is a superset: `brew` brings `cask` and `mas` with it,
    and a Mac subscribing to no casks has nothing for `brew upgrade --cask` to
    move. `flatpak` is in no family at all — it is opt-in per machine rather than
    something a package manager carries — so it appears here only when flatpak
    apps were planned, which is exactly when its runtime exists. winget has no
    `upgrade` in its record, so it gets no row.
    """
    reached = {item.provider for item in planned}
    found: list[tuple[str, str]] = []
    for manager, record in syspkg.MANAGERS.items():
        provider = 'system' if manager in syspkg.PREFERENCE else manager
        if record.upgrade and provider in reached and (provider != 'system' or manager in machine.coordinates.installers):
            found.append((manager, provider))
    return tuple(found)


@dc.dataclass(frozen=True, slots=True)
class ToolchainProvider(Provider):
    """A language runtime, in the plan because the tools that need it are, or because the box names it.

    A machine gets Go because it declared `go_tools`, so a box names a runtime
    under `runtimes` only where no tool list says it: Rust, which only a box that
    writes Rust or compiles a crate needs. A Rust CLI installs without it.

    That derivation is what the two-pass signature exists for, so this is the
    provider it was written for rather than a special case beside it: `planned`
    carries what the tool providers resolved, and reading it is the whole of what
    `resources/toolchains.py` would otherwise keep as a table of its own.
    """

    runtime: str = ''
    """What the row is called: `rust`, where the provider is `rust-toolchain`.

    The provider name has to be unique across the whole registry — `packages`
    already has a `go` and a `uv` — while this is what a person reads, and
    `dotfiles toolchains plan` has printed these four words since it existed. It
    is also the `runtimes` key, so a floor declared for it starts being honored
    without anything here changing.
    """

    executable: str = ''
    """The binary that answers for it, which is not always its name: Rust is
    measured through `rustc`."""

    needed_by: str = ''
    """The catalog section whose presence requires it, and what a run narrowed to that section keeps.

    Empty means every machine, unless the provider's own `needed_because` says otherwise.
    """

    installed_at: str = ''
    """Where this runtime must live, for one that is installed to a fixed path.

    Empty for a runtime whose own installer chooses where it goes. A `~` is
    expanded when the row is planned.

    `which` answers for whatever PATH the caller runs under, and a service unit's
    PATH need not name a fixed home.

    It exists because `which` answers a different question than the declaration
    asks. A container picked up Arch's `go` package transitively, `which go` found
    `/usr/sbin/go`, and the toolchain reported itself installed while the repo's
    own Go did not exist — so every Go tool built against a runtime this repo did
    not put there.

    That is not container-only: an Arch shell that never sourced `.zshrc` resolves
    the pacman `/usr/bin/go` while the repo's Go sits unused at its fixed home.
    `toolchain.go_command` is this same rule applied to the Go *tools*.
    """

    ownable: bool = False
    """A runtime belongs to nobody, so `--owner` skips these whole.

    Filtering instead would drop every one of them for answering `owner is None`,
    which is the wrong reason: the answer would be right and the question wrong,
    and a later entry gaining an owner would silently change what `--owner`
    covers.
    """

    def browses(self) -> str:
        """`runtimes`, which nothing subscribes to and every runtime is declared in.

        Taken from the catalog rather than spelled again, so the section these
        rows carry and the section `toolchains list` and `toolchains show` read
        cannot come apart.
        """
        return catalogs.Runtime.section

    def plan(self, machine: machines.Machine, declaration: catalogs.Catalog, planned: tuple[DesiredItem, ...]) -> tuple[DesiredItem, ...]:
        because = self.needed_because(machine, planned)
        return (self.runtime_row(machine, declaration, because),) if because else ()

    def needed_because(self, machine: machines.Machine, planned: tuple[DesiredItem, ...]) -> str:
        """What puts this runtime on the box, as `profile show` prints it, or '' where nothing does."""
        if named := self.named_by(machine):
            return named
        if not self.needed_by:
            return 'every machine'
        return f'section:{self.needed_by}' if any(item.section == self.needed_by for item in planned) else ''

    def named_by(self, machine: machines.Machine) -> str:
        """The file naming this runtime under `runtimes`, as `profile show` prints it, or '' where none does."""
        if self.runtime not in machine.subscription(self.browses()).names:
            return ''
        return selector_of(self.browses(), machine, self.runtime)

    def runtime_row(self, machine: machines.Machine, declaration: catalogs.Catalog, because: str) -> DesiredItem:
        """The runtime's row, carrying its `runtimes` entry with any constraint the box names for it."""
        entry = declared_runtime(declaration, self.runtime)
        return DesiredItem(
            section=self.browses(),
            provider=self.name,
            resource=self.resource,
            stage=self.stage,
            name=self.runtime,
            executable=self.executable,
            evidence_path=str(Path(self.installed_at).expanduser()) if self.installed_at else '',
            precondition=planning.Precondition.NONE,
            entry=machine.subscription(self.browses()).resolved(entry) if entry else None,
            reason=Reason(self.browses(), because),
        )

    def routed(self, session: MachineContext) -> routing.Route:
        """Where this runtime installs from on this run, read off its own planned row."""
        planned = session.plan.for_provider(self.name)
        return route(session, planned[0]) if planned else session.routes.route(routing.NONE)

    def located(self, item: DesiredItem, session: MachineContext) -> ev.Evidence:
        """Where this run finds the runtime.

        Takes the run, as `converge` does, because what a run may accept can
        depend on what that run could install. `NodeToolchain` is the one whose
        answer differs offline.
        """
        return self.evidence(item, session.inventories)

    def install(self, session: MachineContext, change: Change, item: DesiredItem, privilege: Escalates) -> Outcome:
        result = self.converge(session, privilege)
        return Outcome.from_result(change, result)

    def converge(self, session: MachineContext, privilege: Escalates) -> providers.Result:
        """Put this runtime on the machine, by whatever means it has.

        Abstract, unlike the base `Provider.install`, because there is no honest
        default: a runtime with no mechanism is not a faithful description of
        anything, it is a missing subclass.
        """
        raise NotImplementedError


@dc.dataclass(frozen=True, slots=True)
class UvToolchain(ToolchainProvider):
    """uv at the release the session's uv-pre-commit hook pins, then the default interpreter it manages."""

    def hosts(self, item: DesiredItem, target: coordinates.Target) -> routing.ItemHosts:
        return routing.ItemHosts(download=routing.hosts_of([toolchain.UV_RELEASES]))

    def converge(self, session: MachineContext, privilege: Escalates) -> providers.Result:
        return toolchain.install_uv(
            session.repo / paths.pre_commit_config().name,
            coordinates.target_for(session.machine.coordinates),
            offline=self.routed(session).bundled,
        )


@dc.dataclass(frozen=True, slots=True)
class RustToolchain(ToolchainProvider):
    """rustup, which brings `rustc` and `cargo` together, on a box that names `rust` under `runtimes`.

    A Rust CLI needs none of it, because `cargo.from_binstall` installs one with no
    toolchain on the box. A planned `rust-analyzer` plans rustup too, because it is a
    component of rustup's stable toolchain.

    Every other box plans `toolchain.RUST_LEFT_BEHIND` instead. Its install removes the
    toolchain an earlier apply put in this repo's tool homes. A row rather than a
    finding of the resource's own, so `--skip`, `--entry`, `--owner` and a stage
    ceiling each leave it alone as they leave any row.
    """

    COMPONENTS: ClassVar[frozenset[str]] = frozenset({'rust-analyzer'})
    """The `custom_installers` rows that rustup adds to its stable toolchain."""

    def plan(self, machine: machines.Machine, declaration: catalogs.Catalog, planned: tuple[DesiredItem, ...]) -> tuple[DesiredItem, ...]:
        if because := self.needed_because(machine, planned):
            return (self.runtime_row(machine, declaration, because),)
        row = self.runtime_row(machine, declaration, 'no tool set or profile names rust under runtimes')
        return (dc.replace(row, name=toolchain.RUST_LEFT_BEHIND, executable='', evidence_path='', entry=None),)

    def needed_because(self, machine: machines.Machine, planned: tuple[DesiredItem, ...]) -> str:
        if named := self.named_by(machine):
            return named
        component = next((item for item in planned if item.section == 'custom_installers' and item.name in self.COMPONENTS), None)
        return f'{component.section}:{component.name}' if component else ''

    def hosts(self, item: DesiredItem, target: coordinates.Target) -> routing.ItemHosts:
        if item.name == toolchain.RUST_LEFT_BEHIND:
            return routing.NONE
        return routing.ItemHosts(download=routing.hosts_of([toolchain.RUSTUP_URL]) | {routing.RUST_DIST})

    def located(self, item: DesiredItem, session: MachineContext) -> ev.Evidence:
        """`STALE`, naming what is there, where the left-behind row finds a toolchain to remove.

        `STALE` as a declined check schedule is, because `apply` repairs the row by removing it.
        """
        if item.name != toolchain.RUST_LEFT_BEHIND:
            return ToolchainProvider.located(self, item, session)
        left = toolchain.rust_left_behind()
        if not left:
            return ev.Evidence(Verdict.MATCHED, 'no rustup in this repo’s tool homes')
        return ev.Evidence(Verdict.STALE, toolchain.rust_left_said(left))

    def install(self, session: MachineContext, change: Change, item: DesiredItem, privilege: Escalates) -> Outcome:
        if item.name == toolchain.RUST_LEFT_BEHIND:
            return Outcome.from_result(change, toolchain.remove_rust())
        return ToolchainProvider.install(self, session, change, item, privilege)

    def converge(self, session: MachineContext, privilege: Escalates) -> providers.Result:
        return toolchain.install_rust(offline=self.routed(session).bundled)


@dc.dataclass(frozen=True, slots=True)
class SwiftToolchain(ToolchainProvider):
    """swift.org's toolchain: on a Mac that builds a Swift package newer than its command line tools can, or a Linux box that names it.

    `installed_at` is the Mac's. A Linux box measures the tree `toolchain.SWIFT_LINUX_ROOT` holds.
    """

    BUILT_WITH: ClassVar[frozenset[str]] = frozenset({'mas'})
    """The `custom_installers` rows built with this toolchain."""

    def needed_because(self, machine: machines.Machine, planned: tuple[DesiredItem, ...]) -> str:
        if named := self.named_by(machine):
            return named
        built = next((item for item in planned if item.section == 'custom_installers' and item.name in self.BUILT_WITH), None)
        return f'{built.section}:{built.name}' if built else ''

    def runtime_row(self, machine: machines.Machine, declaration: catalogs.Catalog, because: str) -> DesiredItem:
        row = ToolchainProvider.runtime_row(self, machine, declaration, because)
        if machine.coordinates.os_family is coordinates.OSFamily.DARWIN:
            return row
        return dc.replace(row, evidence_path=str(toolchain.swift_linux_root() / 'usr' / 'bin' / 'swift'))

    def hosts(self, item: DesiredItem, target: coordinates.Target) -> routing.ItemHosts:
        return routing.ItemHosts(download=routing.hosts_of([toolchain.SWIFT_DOWNLOAD_URL]))

    def converge(self, session: MachineContext, privilege: Escalates) -> providers.Result:
        planned = session.plan.for_provider(self.name)
        declared = planned[0].entry if planned else None
        return toolchain.install_swift(
            coordinates.target_for(session.machine.coordinates),
            offline=self.routed(session).bundled,
            version=declared.version if isinstance(declared, catalogs.Runtime) else '',
        )


@dc.dataclass(frozen=True, slots=True)
class GoToolchain(ToolchainProvider):
    """A tarball unpacked into `toolchain.go_root()`, under the home like every other runtime.

    So no runtime needs root, and an apply with no terminal for sudo raises Go on a
    pin move as it raises the rest.
    """

    writes_tool_home_readers = True

    def hosts(self, item: DesiredItem, target: coordinates.Target) -> routing.ItemHosts:
        return routing.ItemHosts(
            version=routing.hosts_of([toolchain.GO_VERSION_URL]),
            download=routing.hosts_of([toolchain.GO_DOWNLOAD_URL]) | {routing.GO_DOWNLOADS},
        )

    def converge(self, session: MachineContext, privilege: Escalates) -> providers.Result:
        planned = session.plan.for_provider(self.name)
        declared = planned[0].entry if planned else None
        return toolchain.install_go(
            coordinates.target_for(session.machine.coordinates),
            offline=self.routed(session).bundled,
            module_env=toolchain.gonosumdb(session.catalog),
            version=declared.version if isinstance(declared, catalogs.Runtime) else '',
        )


PACKAGED_NODE: dict[coordinates.PackageManager, tuple[Path, ...]] = {
    coordinates.PackageManager.PACMAN: (Path('/usr/bin/node'),),
    coordinates.PackageManager.APT: (Path('/usr/bin/node'),),
    coordinates.PackageManager.BREW: tuple(prefix / 'node' for prefix in bootstrap.BREW_PREFIXES),
    coordinates.PackageManager.MACPORTS: (coordinates.MACPORTS_PORT.parent / 'node',),
}
"""Where the `nodejs` system package puts `node`, by package manager.

winget has no row, so a machine on it with no fnm alias reads node missing.
"""


@dc.dataclass(frozen=True, slots=True)
class NodeToolchain(ToolchainProvider):
    """fnm's default alias, which is what a bare `node` resolves to.

    A run that cannot reach nodejs.org also accepts the system package's `node`
    where fnm has linked no default. fnm downloads Node from there and no bundle
    stages it, so the system package's is the only Node such a machine can run.

    A run that reaches it accepts the alias alone. A machine with the system
    package and no alias has never had fnm's Node, and that run installs it.
    Accepting the system copy there would leave every non-interactive shell on
    whatever Node the package manager last upgraded to, with this row reading clean.
    """

    def hosts(self, item: DesiredItem, target: coordinates.Target) -> routing.ItemHosts:
        return routing.ItemHosts(download=frozenset({routing.NODEJS}))

    def located(self, item: DesiredItem, session: MachineContext) -> ev.Evidence:
        # Named explicitly: `slots=True` rebuilds the class, so a bare `super()` raises.
        found = ToolchainProvider.located(self, item, session)
        if found.verdict is Verdict.MATCHED:
            return found
        homes = PACKAGED_NODE.get(session.machine.coordinates.package_manager, ())
        packaged = next((home for home in homes if home.is_file()), None)
        if packaged is None:
            return found
        if self.routed(session).bundled:
            return ev.Evidence(Verdict.MATCHED, str(packaged), binary=packaged)
        return ev.Evidence(
            Verdict.MISSING,
            f"{item.evidence_path} does not exist; {packaged} is the system package's, accepted only where nodejs.org is blocked",
        )

    def converge(self, session: MachineContext, privilege: Escalates) -> providers.Result:
        return toolchain.install_node(session.home, offline=self.routed(session).bundled)


def declared_runtime(declaration: catalogs.Catalog, name: str) -> catalogs.Runtime | None:
    """The `runtimes` row carrying a toolchain's version floor, or None.

    Tolerant rather than `Catalog.find`, which raises. Two of the four toolchains
    have no row at all, and the two that do declare a floor optionally — rust names
    an install method and no version, so any rustc satisfies it. An absent row
    means "no floor", which is a legitimate state and not a broken plan.
    """
    for entry in declaration.section(catalogs.Runtime.section):
        if entry.name == name and isinstance(entry, catalogs.Runtime):
            return entry
    return None


@dc.dataclass(frozen=True, slots=True)
class SystemConfigProvider(Provider):
    """A `system.yml` section, resolved against what the first pass planned.

    These cannot be `CatalogProvider`s: that class asks the manifest what it
    subscribes to, and no manifest subscribes to a group membership. What decides
    one of these rows instead is a coordinate, a feature, or the result of the
    first pass.
    """

    ownable: bool = False

    def plan(self, machine: machines.Machine, declaration: catalogs.Catalog, planned: tuple[DesiredItem, ...]) -> tuple[DesiredItem, ...]:
        installed = {item.name for item in planned if item.section == 'system_packages'}
        return tuple(
            DesiredItem(
                section=self.section,
                provider=self.name,
                resource=self.resource,
                stage=self.placed_at(entry),
                name=entry.name,
                executable='',
                evidence_path='',
                precondition=planning.Precondition.NONE,
                entry=entry,
                reason=Reason(self.section, decided_by(entry)),
            )
            for entry in declaration.section(self.section)
            if isinstance(entry, catalogs.SystemConfig)
            and planning.available(entry, machine.coordinates)
            and planning.configures(entry, machine, installed)
        )

    def placed_at(self, entry: catalogs.SystemConfig) -> Stage:
        """The stage one row runs at, which is the provider's own unless the row can name another."""
        return self.stage

    def needs_root(self, item: DesiredItem, machine: machines.Machine) -> bool:
        return isinstance(item.entry, catalogs.SystemConfig) and item.entry.needs_root

    def states(self, items: Sequence[DesiredItem], session: MachineContext) -> dict[str, sysconfig.State]:
        """Every row's state, batching what this provider knows how to batch.

        A dict per provider rather than one function branching on the entry class:
        the batch hook below is the whole reason such a dispatch would exist, and it
        belongs to the one provider that needs it.

        The run is handed to every row so a step can read its manifest while
        measuring. The planned item carries the catalog row and not the manifest.
        """
        stores = self.stores([entry for item in items if isinstance(entry := item.entry, catalogs.SystemConfig)])
        return {item.address: self.state(entry_as(item.entry, catalogs.SystemConfig), stores, session) for item in items}

    def stores(self, entries: Sequence[catalogs.SystemConfig]) -> dict[macdefaults.Domain, dict[str, object] | None]:
        """A bulk read this provider can do once for all its rows. Usually none."""
        return {}

    def state(
        self, entry: catalogs.SystemConfig, stores: dict[macdefaults.Domain, dict[str, object] | None], session: MachineContext
    ) -> sysconfig.State:
        return sysconfig.observe(entry)

    def repair(self, entry: catalogs.SystemConfig, privilege: Escalates, session: MachineContext) -> Result:
        return sysconfig.apply(entry, privilege)

    def install(self, session: MachineContext, change: Change, item: DesiredItem, privilege: Escalates) -> Outcome:
        entry = entry_as(item.entry, catalogs.SystemConfig)

        # Re-read rather than trusting the diff: `observe` ran before the report
        # was printed, and an earlier change in this same batch — the docker
        # package, zsh itself — may have made this one unnecessary or possible.
        if self.state(entry, self.stores([entry]), session).verdict is Verdict.MATCHED:
            return Outcome(change, OutcomeStatus.SKIPPED, 'already configured')

        return Outcome.from_result(change, self.repair(entry, privilege, session))


@dc.dataclass(frozen=True, slots=True)
class MacDefaultProvider(SystemConfigProvider):
    """macOS preferences, which are the one section with a batched read.

    Seventy-four keys live in about fifteen domains, and `defaults export <domain>`
    answers a whole domain at once — so this is the provider `stores` exists for.
    """

    def stores(self, entries: Sequence[catalogs.SystemConfig]) -> dict[macdefaults.Domain, dict[str, object] | None]:
        return macdefaults.domains([entry for entry in entries if isinstance(entry, catalogs.MacosDefault)])

    def state(
        self, entry: catalogs.SystemConfig, stores: dict[macdefaults.Domain, dict[str, object] | None], session: MachineContext
    ) -> sysconfig.State:
        return macdefaults.observe_default(entry_as(entry, catalogs.MacosDefault), stores)

    def repair(self, entry: catalogs.SystemConfig, privilege: Escalates, session: MachineContext) -> Result:
        return macdefaults.apply_default(entry_as(entry, catalogs.MacosDefault))


@dc.dataclass(frozen=True, slots=True)
class DockProvider(SystemConfigProvider):
    """The Dock's apps, read and written whole as one row."""

    def state(
        self, entry: catalogs.SystemConfig, stores: dict[macdefaults.Domain, dict[str, object] | None], session: MachineContext
    ) -> sysconfig.State:
        return dock.observe(entry_as(entry, catalogs.MacosDock))

    def repair(self, entry: catalogs.SystemConfig, privilege: Escalates, session: MachineContext) -> Result:
        return dock.apply(entry_as(entry, catalogs.MacosDock))


STEP_STAGES: tuple[Stage, ...] = tuple(Stage[name.upper()] for name in catalogs.Step.STAGES)
"""Each stage a `steps` row may name. Looked up as this module loads, so a name `Stage` lacks fails every command."""


@dc.dataclass(frozen=True, slots=True)
class StepProvider(SystemConfigProvider):
    """The rows with no shared mechanism, each a pair of functions in `steps.py`."""

    @property
    def stages(self) -> tuple[Stage, ...]:
        return STEP_STAGES

    def placed_at(self, entry: catalogs.SystemConfig) -> Stage:
        return Stage[entry.stage.upper()] if isinstance(entry, catalogs.Step) and entry.stage else self.stage

    def state(
        self, entry: catalogs.SystemConfig, stores: dict[macdefaults.Domain, dict[str, object] | None], session: MachineContext
    ) -> sysconfig.State:
        return steps.observe(entry.name, session)

    def repair(self, entry: catalogs.SystemConfig, privilege: Escalates, session: MachineContext) -> Result:
        return steps.apply(entry.name, privilege, session)


@dc.dataclass(frozen=True, slots=True)
class UserTimerProvider(SystemConfigProvider):
    """The `user_timers` rows, each a systemd user timer or a LaunchAgent."""

    writes_tool_home_readers = True

    def state(
        self, entry: catalogs.SystemConfig, stores: dict[macdefaults.Domain, dict[str, object] | None], session: MachineContext
    ) -> sysconfig.State:
        return timers.observe(entry_as(entry, catalogs.UserTimer))

    def repair(self, entry: catalogs.SystemConfig, privilege: Escalates, session: MachineContext) -> Result:
        return timers.apply(entry_as(entry, catalogs.UserTimer))


@dc.dataclass(frozen=True, slots=True)
class UserServiceProvider(SystemConfigProvider):
    """The `user_services` rows, each a systemd user service or a LaunchAgent."""

    writes_tool_home_readers = True

    def plan(self, machine: machines.Machine, declaration: catalogs.Catalog, planned: tuple[DesiredItem, ...]) -> tuple[DesiredItem, ...]:
        """The rows whose program the first pass installs or an apps tree links, and no others."""
        programs = {item.executable or item.name for item in planned} | symlink_trees.script_apps(
            (paths.repo_root(), *machine.overlays), machine.coordinates
        )
        return tuple(
            item
            for item in SystemConfigProvider.plan(self, machine, declaration, planned)
            if isinstance(item.entry, catalogs.UserService) and item.entry.argv[0] in programs
        )

    def state(
        self, entry: catalogs.SystemConfig, stores: dict[macdefaults.Domain, dict[str, object] | None], session: MachineContext
    ) -> sysconfig.State:
        return user_services.observe(entry_as(entry, catalogs.UserService))

    def repair(self, entry: catalogs.SystemConfig, privilege: Escalates, session: MachineContext) -> Result:
        return user_services.apply(entry_as(entry, catalogs.UserService))


PROVIDERS: tuple[Provider, ...] = (
    SystemPackageProvider('system', 'system', Stage.SYSTEM, 'system_packages'),
    CaskProvider('cask', 'system', Stage.SYSTEM_APPS, 'macos_casks'),
    AppStoreProvider('mas', 'system', Stage.SYSTEM_APPS, 'mas_apps'),
    FlatpakProvider('flatpak', 'system', Stage.SYSTEM_APPS, 'flatpak_apps'),
    ManagerProvider('manager', 'system', Stage.SYSTEM_UPGRADE),
    ReleaseProvider('ghrelease', 'packages', Stage.TOOLS, 'github_releases'),
    CustomProvider('custom', 'packages', Stage.TOOLS, 'custom_installers'),
    CargoProvider('cargo', 'packages', Stage.TOOLS, 'cargo_packages'),
    WingetProvider('winget', 'packages', Stage.TOOLS, 'winget_packages'),
    GoToolProvider('go', 'packages', Stage.TOOLS, 'go_tools'),
    NpmProvider('npm', 'packages', Stage.NODE_TOOLS, 'npm_globals'),
    UvToolProvider('uv', 'packages', Stage.PYTHON_TOOLS, 'uv_tools'),
    GitUvToolProvider('uv-git', 'packages', Stage.PYTHON_TOOLS, 'git_uv_tools'),
    CloneProvider('shell-plugin', 'plugins', Stage.SHELL_PLUGINS, 'shell_plugins'),
    CloneProvider('tpm', 'plugins', Stage.TMUX_PLUGINS, 'tmux_plugins'),
    TmuxSyncProvider('tmux-sync', 'plugins', Stage.TMUX_PLUGIN_SYNC, manager='tpm', needs='tmux_plugins'),
    CloneProvider('yazi-plugin', 'plugins', Stage.YAZI_PLUGINS, 'yazi_plugins'),
    NvimSyncProvider('nvim-sync', 'plugins', Stage.NVIM_PLUGIN_SYNC, manager='lazy', feature='nvim_plugins'),
    UvToolchain('uv-toolchain', 'toolchains', Stage.TOOLCHAIN, runtime='uv', executable='uv'),
    GoToolchain(
        'go-toolchain',
        'toolchains',
        Stage.TOOLCHAIN,
        runtime='go',
        executable='go',
        needed_by='go_tools',
        installed_at=str(Path('~') / toolchain.GO_ROOT_HOME / 'bin' / 'go'),
    ),
    RustToolchain(
        'rust-toolchain',
        'toolchains',
        Stage.TOOLCHAIN,
        runtime='rust',
        executable='rustc',
        installed_at=str(Path('~') / toolchain.CARGO_BIN / 'rustc'),
    ),
    SwiftToolchain(
        'swift-toolchain',
        'toolchains',
        Stage.TOOLCHAIN,
        runtime='swift',
        executable='swift',
        installed_at=str(toolchain.SWIFT_LATEST / 'usr' / 'bin' / 'swift'),
    ),
    NodeToolchain(
        'node-toolchain',
        'toolchains',
        Stage.NODE,
        runtime='node',
        executable='node',
        needed_by='npm_globals',
        installed_at=str(Path('~') / toolchain.FNM_HOME / toolchain.FNM_ALIAS_BIN / 'node'),
    ),
    SystemConfigProvider('group', 'system', Stage.SYSTEM_CONFIG, 'group_memberships'),
    SystemConfigProvider('systemd', 'system', Stage.SYSTEM_CONFIG, 'systemd_units'),
    SystemConfigProvider('file', 'system', Stage.SYSTEM_CONFIG, 'managed_files'),
    SystemConfigProvider('login-shell', 'system', Stage.SYSTEM_CONFIG, 'login_shell'),
    MacDefaultProvider('macos-default', 'system', Stage.SYSTEM_CONFIG, 'macos_defaults'),
    DockProvider('macos-dock', 'system', Stage.SYSTEM_CONFIG, 'macos_dock'),
    StepProvider('step', 'system', Stage.SYSTEM_CONFIG, 'steps'),
    UserTimerProvider('user-timer', 'system', Stage.SYSTEM_CONFIG, 'user_timers'),
    UserServiceProvider('user-service', 'system', Stage.SYSTEM_CONFIG, 'user_services'),
)
"""The registry, in planning order — which is the two passes.

Every provider that reads what an earlier one resolved sits after it: the
toolchains after the tool sections that pull them in, and every `system.yml`
provider after every `packages.yml` one. Execution order is `Stage`, not this: the
plan is sorted before it leaves the resolver, so the Go runtime installs at
TOOLCHAIN despite being planned after the tools that need it, and a provider put
in the wrong place here changes nothing about when it runs.
"""

UNPROVIDED: dict[str, str] = {
    'runtimes': 'read by the toolchain providers, which install a runtime the tools need or the box names; `toolchains apply` runs them',
}
"""Sections deliberately absent from the registry, each with the reason.

A section in neither is a section silently installing nothing, which is the
failure `runtimes` sat in for months — declared, validated by nothing, resolved by
nothing. `tests/resolver/test_resolve.py` asserts the two cover every section
between them, so a new section has to answer this question to be committed.
"""

BY_NAME: dict[str, Provider] = {provider.name: provider for provider in PROVIDERS}
BY_SECTION: dict[str, Provider] = {provider.section: provider for provider in PROVIDERS if provider.section}
"""Only the providers a manifest can subscribe to.

A toolchain plans from no section, and indexing four of them under '' would make
`--source runtimes` resolve to whichever was written last.
"""


def named(name: str) -> Provider | None:
    return BY_NAME.get(name)


def hosts(item: DesiredItem, target: coordinates.Target) -> routing.ItemHosts:
    """The hosts one planned item reaches, from the provider that planned it."""
    provider = BY_NAME.get(item.provider)
    return provider.hosts(item, target) if provider else routing.NONE


def route(session: MachineContext, item: DesiredItem, *, installed: bool = False) -> routing.Route:
    """Where this item takes its version and its bytes from on this run."""
    return session.routes.route(hosts(item, coordinates.target_for(session.machine.coordinates)), installed=installed)


def clone_host(item: DesiredItem) -> str:
    """The host a plugin is cloned from: its URL's, or github.com for an `owner/name`."""
    repository = clone.repository(item)
    return routing.host_of(repository) if '://' in repository else routing.GITHUB


def for_section(section: str) -> Provider | None:
    return BY_SECTION.get(section)


def required_by(section: str) -> tuple[Provider, ...]:
    """Every provider whose items must exist before this section's can install.

    `serving` adds the section's own provider, which `--source` wants and an `--entry`
    narrowing does not.

    `''` answers nothing, because it spells two facts: a row that belongs to no
    section, such as a plugin sync, and a runtime that no section gates. Matching
    the two would have `--entry tpm` plan the uv runtime.
    """
    if not section:
        return ()
    return tuple(other for other in PROVIDERS if isinstance(other, ToolchainProvider) and other.needed_by == section)


def serving(section: str) -> tuple[Provider, ...]:
    """Every provider a run narrowed to one section needs, not only the one that installs it.

    A selection that dropped the prerequisite honored the declaration in the plan
    and ignored it in the run, so `packages apply --source go_tools` on a machine
    without Go would hand `go install` to a `go` that is not there rather than
    installing what it needed.
    """
    provider = BY_SECTION.get(section)
    return () if provider is None else (*required_by(section), provider)


def for_resource(resource: str) -> tuple[Provider, ...]:
    return tuple(provider for provider in PROVIDERS if provider.resource == resource)


def sections_for(resource: str) -> tuple[str, ...]:
    """Every declaration section this resource's `list` and `show` answer for.

    `browses` rather than `section`, because a toolchain subscribes to nothing and
    would be left with no section at all — see `ToolchainProvider.browses`.
    """
    browsed = (provider.browses() for provider in for_resource(resource))
    return tuple(dict.fromkeys(section for section in browsed if section))


def evidence_for(item: DesiredItem, installed: ev.Inventory) -> ev.Evidence:
    """One item's evidence, through the provider that planned it.

    An item whose provider has been retired out from under it is `UNKNOWN` rather
    than an exception: a run record from another machine can name a provider this
    checkout no longer has, and reading it must not raise.
    """
    provider = named(item.provider)
    if provider is None:
        return ev.Evidence(Verdict.UNKNOWN, f'nothing in this checkout provides {item.provider}')
    return provider.evidence(item, installed)


def toolchain_evidence(item: DesiredItem, session: MachineContext) -> ev.Evidence:
    """`evidence_for` for a runtime, asked with the run it is measured for."""
    provider = named(item.provider)
    if isinstance(provider, ToolchainProvider):
        return provider.located(item, session)
    return evidence_for(item, session.inventories)


def needs_root(item: DesiredItem, machine: machines.Machine) -> bool:
    provider = named(item.provider)
    return provider is not None and provider.needs_root(item, machine)


def manager_for(item: DesiredItem, installers: Sequence[str]) -> str:
    """Which manager installs a system package on this machine, or '' where none on it can."""
    names = ev.declared_names(item)
    return next((manager for manager in syspkg.PREFERENCE if manager in installers and manager in names), '')


def by_manager(session: MachineContext, changes: Sequence[Change]) -> dict[str, list[tuple[Change, str]]]:
    """Which manager installs each change, and under what name.

    A machine's `installers` is the family its package manager selects — pacman
    brings the AUR with it, brew brings casks and the App Store — so an entry
    declaring names under three managers is narrowed to the one or two this
    machine can actually use. `PREFERENCE` breaks the remaining tie, which is only
    ever pacman against the AUR.

    A change no manager on this machine can install is absent from the result and
    answered separately, rather than silently dropped.
    """
    usable = session.machine.coordinates.installers
    grouped: dict[str, list[tuple[Change, str]]] = {}
    for change in changes:
        if change.desired and (chosen := manager_for(change.desired, usable)):
            grouped.setdefault(chosen, []).append((change, ev.declared_names(change.desired)[chosen][0]))
    return grouped


def bootstrap_manager(manager: str, session: MachineContext, privilege: Escalates) -> Result:
    """Whatever this manager needs to exist before it can install anything.

    Routed here rather than dispatched inside `providers.bootstrap`, for the same
    reason every other route is: this module is where a provider is matched to the
    mechanism that serves it, and the mechanism modules stay ignorant of the
    session. Four of the eight managers need nothing, and saying so as a fallthrough
    keeps `apt` and `pacman` from paying for a table lookup they would never use.

    A cask registers the taps as well as a formula does, because a MacPorts Mac
    installs its casks with no brew formulas in its run, and AeroSpace's cask lives in
    a tap. On a brew Mac both groups register them, and the second pass is a no-op.
    """
    if manager in ('brew', 'cask'):
        ready = bootstrap.homebrew()
        return ready if not ready.ok else bootstrap.taps(session.catalog.macos_taps)
    if manager == 'port':
        return bootstrap.macports(privilege)
    if manager == 'aur':
        return bootstrap.aur()
    if manager == 'flatpak':
        return bootstrap.flathub(session.machine.coordinates.installers[0], privilege)
    return Result(True, '', kind=Kind.UNCHANGED)


def through(
    manager: str,
    session: MachineContext,
    changes: Sequence[Change],
    privilege: Escalates,
    name_of: Callable[[DesiredItem], str],
) -> list[Outcome]:
    """One manager's whole group, bootstrapped once and installed in one call.

    The three single-manager providers share this rather than each repeating the
    bootstrap-then-transact shape, and `SystemPackageProvider` does not because its
    group is not single-manager: it chooses between the names an entry declares,
    which is the one thing this does not have to do.
    """
    wanted = [(change, name_of(change.desired)) for change in changes if change.desired and name_of(change.desired)]
    if not wanted:
        return [Outcome(change, OutcomeStatus.REFUSED, 'nothing declares this any more') for change in changes]

    ready = bootstrap_manager(manager, session, privilege)
    if not ready.ok:
        return [Outcome(change, OutcomeStatus.REFUSED, ready.detail, ready.kind) for change in changes]

    outcomes = transact(manager, wanted, privilege)
    undeclared = 'nothing declares this any more'
    return [outcomes.get(change.item, Outcome(change, OutcomeStatus.REFUSED, undeclared)) for change in changes]


def arrived_packages(manager: str) -> frozenset[str] | None:
    """What the manager has, asked fresh after acting. `None` if it cannot say.

    A new `Inventories`, because the one that the observe pass built caches what was
    true *before* the write.
    """
    return ev.Inventories().get(ev.INSTALLER_QUERIES[manager])


def settled(manager: str, name: str, arrived: frozenset[str] | None) -> tuple[OutcomeStatus, str, Kind]:
    """What a zero exit code actually left behind.

    A manager that cannot be asked stays DONE. Not verifying is the state this
    replaced, and reporting ABSENT for it would name a fault in the declaration on
    the strength of no evidence at all.
    """
    if arrived is None or name in arrived:
        return OutcomeStatus.DONE, f'{manager}: {name}', Kind.APPLIED
    return OutcomeStatus.ABSENT, f'{manager} exited 0 for {name} and reports nothing by that name', Kind.VERIFY_FAILED


def transact(manager: str, wanted: list[tuple[Change, str]], privilege: Escalates) -> dict[str, Outcome]:
    """One manager's whole batch, falling back to one call per package on failure.

    The fallback is what lets the report name the package that broke: `brew
    install a b c` exiting 1 says nothing about which of the three is at fault, and
    the machine still wants the other two. Paid only when something is already
    wrong.

    A zero exit code is not the evidence. Both managers here exit 0 on having done
    nothing — `yay -S --needed` on "up to date -- skipping" for a name that
    resolves to no package, `brew install` on a formula renamed underneath the
    declaration — so every success is re-observed against the manager's inventory
    and one that did not arrive is ABSENT rather than DONE.
    """
    refreshed = syspkg.refresh(manager, privilege)
    if not refreshed.ok:
        reason = f'{manager} could not be refreshed: {refreshed.detail}'
        return {change.item: Outcome(change, OutcomeStatus.FAILED, reason, refreshed.kind) for change, _ in wanted}

    together = syspkg.install(manager, [name for _, name in wanted], privilege)
    if together.ok:
        arrived = arrived_packages(manager)
        return {change.item: Outcome(change, *settled(manager, name, arrived)) for change, name in wanted}

    isolated: dict[str, Outcome] = {}
    installed: list[tuple[Change, str]] = []
    for change, name in wanted:
        alone = syspkg.install(manager, [name], privilege)
        if alone.ok:
            installed.append((change, name))
        else:
            isolated[change.item] = Outcome(change, OutcomeStatus.FAILED, alone.detail, alone.kind)

    # Asked once after the loop rather than after each install: a per-package
    # query would spend one subprocess per name to answer the same question.
    arrived = arrived_packages(manager) if installed else None
    for change, name in installed:
        isolated[change.item] = Outcome(change, *settled(manager, name, arrived))
    return isolated


def install_one(provider: Provider, session: MachineContext, change: Change, privilege: Escalates) -> Outcome:
    """One change through its provider, or a refusal naming what is missing."""
    item = change.desired
    if item is None:
        return Outcome(change, OutcomeStatus.REFUSED, 'nothing declares this any more')
    return provider.install(session, change, item, privilege)


def install_all(session: MachineContext, changes: Sequence[Change], privilege: Escalates) -> list[Outcome]:
    """A group of changes through the one provider that planned them.

    The engine groups by provider before it gets here, so the group is homogeneous
    and the first change names the provider for all of them. A group that somehow
    is not answers per change, which is the same result the loop would give.
    """
    first = changes[0].desired if changes else None
    provider = named(first.provider) if first else None
    if provider is None:
        return [install(session, change, privilege) for change in changes]
    return provider.install_all(session, changes, privilege)


def install(session: MachineContext, change: Change, privilege: Escalates) -> Outcome:
    """Repair one change through whichever provider planned it.

    The three resources that group providers share this rather than each keeping a
    table of which of their providers it can repair. `packages.PERFORMED` was one
    such table and `system.py`'s entry-class dispatch was another, and between them
    they decided the same question two different ways.
    """
    item = change.desired
    if item is None:
        return Outcome(change, OutcomeStatus.REFUSED, 'nothing declares this any more')
    provider = named(item.provider)
    if provider is None:
        return Outcome(change, OutcomeStatus.REFUSED, f'nothing in this checkout provides {item.provider}')
    return provider.install(session, change, item, privilege)


def executable_of(entry: catalogs.Entry) -> str:
    """The binary to look for, or '' where the entry installs none.

    A sourced bash library and a Python package pulled in for another tool's
    benefit both put nothing on PATH, and would read as permanently missing.
    """
    if isinstance(entry, catalogs.UvTool) and entry.library_only:
        return ''
    if isinstance(entry, catalogs.CustomInstaller) and entry.installed_path and not entry.command:
        return ''
    return entry.executable


def precondition_of(entry: catalogs.Entry) -> planning.Precondition:
    """The one state that stops this entry installing, or NONE.

    One rather than a set, because no entry declares two and a set would be
    machinery for a case that does not exist. The day one does, this returns the
    set and `Preconditions.holds` takes it — both are two-line changes, and
    guessing at the shape now would be one more thing to unpick.

    The field is named for the member, and read by a `getattr` with no default. So
    a renamed field, or a member with no field on `Entry`, raises here instead of
    quietly answering NONE — and NONE is the absence of the gate, which for
    `requires_amd_gpu` is the 12 GiB it exists to stop.
    """
    for precondition in planning.Precondition:
        if precondition is not planning.Precondition.NONE and getattr(entry, f'requires_{precondition}'):
            return precondition
    return planning.Precondition.NONE


def selector_of(section: str, machine: machines.Machine, name: str) -> str:
    subscription = machine.subscription(section)
    if tool_set := machine.tool_set_declaring(section, name) or machine.tool_set_declaring(section):
        return f'tool-set:{tool_set}'
    if subscription.declared:
        return f'profile:{section}'
    return f'catalog:{section}'


def decided_by(entry: catalogs.SystemConfig) -> str:
    """What put this row in the plan, for `profile show` to print."""
    narrowings = {'package': entry.requires_package, **entry.narrowing, 'opt_in': entry.section if entry.opt_in else ''}
    named_by = ', '.join(f'{key}:{value}' for key, value in narrowings.items() if value)
    return named_by or 'every machine'
