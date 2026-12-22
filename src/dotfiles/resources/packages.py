"""Everything installed from a registry or a release: the tools.

What the machine *should* have is `resolve.py`, and whether it has it is
`evidence.py`. What is left here is the resource: which of the plan's items are
this one's, and what a difference means.

`perform` is provider by provider, and there is one path through it: every
provider installs through `providers/`, in the order `Stage` declares, so the noun
form and the composite verb cannot install one tool differently. The PATH each
provider needs is `providers/toolchain.put_on_path`, called as each runtime lands
rather than assembled by whatever drives the run.

Acting on `STALE` is what the `Change` buys. "Behind" is a verdict measured
against the release cache, so repairing it needs the item that carries the
verdict — which is why a layer that returns a bool can only ever install what is
absent.
"""

from __future__ import annotations

import dataclasses as dc
import datetime as dt
from collections.abc import Iterable
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import as_completed
from pathlib import Path

from dotfiles import catalog
from dotfiles import diagnose
from dotfiles import evidence as ev
from dotfiles import installed_engine
from dotfiles import logging
from dotfiles import paths
from dotfiles import python_index
from dotfiles import registry
from dotfiles import releases
from dotfiles import routing
from dotfiles import versions
from dotfiles.coordinates import PackageManager
from dotfiles.plan import DesiredItem
from dotfiles.plan import Plan
from dotfiles.plan import Preconditions
from dotfiles.plan import Stage
from dotfiles.privilege import Escalates
from dotfiles.providers import bundle
from dotfiles.providers import cargo
from dotfiles.providers import custom
from dotfiles.providers import ghrelease
from dotfiles.providers import gotool
from dotfiles.providers import superseded
from dotfiles.providers import syspkg
from dotfiles.providers import toolchain
from dotfiles.resources import Change
from dotfiles.resources import Examined
from dotfiles.resources import Outcome
from dotfiles.resources import OutcomeStatus
from dotfiles.resources import Repair
from dotfiles.resources import Resource
from dotfiles.resources import Verdict
from dotfiles.resources import advice_for
from dotfiles.resources import repair_for
from dotfiles.session import Session

NAME = 'packages'

log = logging.get_logger(NAME)

CURRENCY = (catalog.GithubRelease, catalog.GoTool, catalog.CargoPackage, catalog.CustomInstaller, catalog.GitUvTool, catalog.UvTool)
"""The entries whose currency is a question with an upstream answer.

Each installs from an upstream this declaration names, so "what should be
installed" is decided there rather than by anyone else's schedule. For most that
is a repo's tag. A cargo package is the exception, measured against crates.io for
the reason `crates_io` records. A Go tool that names no release is the other. It
is measured against the module proxy, which is where `go install @latest`
resolves. `go install @latest` and `cargo binstall` *are* the upgrade, because
nothing sits underneath a Go tool or a Rust CLI deciding when it moves.

A uv tool is asked only where it names an index. That index is one this
declaration publishes to, so nothing else upgrades what it serves. A uv tool from
PyPI names no upstream and drops out in `has_currency`.

Everything else here defers to a registry that upgrades on its own: asking apt or
npm whether a package is the newest one is asking a question the machine's own
manager already owns.

`CustomInstaller` belongs with them because a vendor that ships its own installer
still publishes releases somewhere, and the entry names where: the repo is a
declarative fact even when the bytes come from an S3 bucket or a HashiCorp mirror,
and `custom.version_file` is the vendor's own file where no repo answers.
The engine acts on verdicts, so a section with no verdict for "behind" is a section
that silently never upgrades.

Which entries cannot be asked is `has_currency`'s answer rather than a list here —
an entry naming no upstream, reporting no version, or installing no binary drops
out there, and `dotfiles profile show --json` is what enumerates them.
"""


@dc.dataclass(frozen=True, slots=True)
class Stray:
    """A copy of a declared binary that nothing this machine declares explains."""

    path: str
    runs_first: bool
    """Whether PATH reaches it before the declared copy, which makes it the one that runs."""


@dc.dataclass(frozen=True, slots=True)
class Observed:
    evidence: dict[str, ev.Evidence]
    met: Preconditions
    """Which declared preconditions this machine meets, measured once for the walk."""

    reported: dict[str, str] = dc.field(default_factory=dict)
    """Address → the version string an installed release binary printed."""

    refused: dict[str, str] = dc.field(default_factory=dict)
    """Address → the loader's line, for an installed binary it would not start."""

    shadowed: dict[str, tuple[Stray, ...]] = dc.field(default_factory=dict)
    """Address → the copies of its binary that nothing this machine declares explains.

    Only populated for an item that has more than one copy on PATH, so the common
    case carries an empty dict and costs nothing to fold.
    """

    undeclared_uv: dict[str, str] = dc.field(default_factory=dict)
    """uv tool name → where its receipt says it came from, for an own tool this machine does not take."""

    undeclared: dict[str, str] = dc.field(default_factory=dict)
    """Binary name → the module it was built from, for an own tool nothing declares.

    Separate from `shadowed`, which is about a *declared* item having a second
    copy. This is the item that is not declared at all, and the two cannot be
    folded: one is keyed by address and the other has no address to be keyed by.
    """

    retired: tuple[diagnose.Removal, ...] = ()
    """The removal for each `retired` row in `packages.yml` whose copy is still on this machine."""

    latest: dict[str, releases.Cached] = dc.field(default_factory=dict)
    """Cache key → the newest upstream release, for entries still inside the TTL."""

    consulted_network: bool = False
    unanswered: dict[str, str] = dc.field(default_factory=dict)
    """Release key → why upstream named no version this run, for each key the refresh asked and lost."""

    from_bundle: frozenset[str] = frozenset()
    """The addresses whose `latest` came from a staged bundle rather than the release cache.

    An item lands here where its version host is blocked. Carried so an
    unanswerable row can say which upstream had nothing to say. The two are
    different findings on a machine that cannot reach GitHub: a cache with no
    entry means nobody has asked, while a bundle with no row for a tool means the
    bundle does not carry it and never will until a newer one is built.
    """

    routes: Mapping[str, routing.Route] = dc.field(default_factory=dict)
    """Address → where that item takes its version and its bytes from on this run."""

    in_bundle: Mapping[str, str] = dc.field(default_factory=dict)
    """Address → the version the staged bundle carries, for each bundle-routed item it carries.

    '' where the bundle carries the item and records no version for it. An item
    absent here is one no staged bundle carries.
    """

    unstaged: Mapping[str, str] = dc.field(default_factory=dict)
    """Address → why the newest staged bundle that tried could not stage it, for bundle-routed items."""

    home: Path = dc.field(default_factory=Path.home)
    """The home whose bin directories a stray copy is located against.

    Carried rather than read in `diff`, so a run measuring another home is not
    answered about the home of the process doing the measuring.
    """

    force: bool = False
    """Whether this run may clear a blocker by removing what holds it.

    Carried for `reinstall`'s reason — `diff` is handed the plan and the observation
    and nothing else — and it decides something narrower than the flag's name
    suggests. Only a blocker carrying a `under_force` command is cleared, which is a
    superseded *release*; a superseded system package is refused whatever this says,
    because the manager is the thing refusing and authorizing this repo to overwrite
    what it did not create says nothing to pacman.
    """

    reinstall: bool = False
    """Whether this run was told to install its items again whatever their state.

    A session fact carried into the observation because `diff` is handed the plan
    and the observation and nothing else — the same route `from_bundle` takes. It
    is the one input here that is not a measurement, which is why it produces a
    Change with its own detail rather than being folded into a verdict.

    A boolean rather than the entry names: which entries is `--entry`'s question,
    and by the time a plan reaches here it has already been answered. The plan holds
    what the run covers, so a name test here would be the narrowing decided a second
    time and free to disagree with the first.
    """

    def route(self, item: DesiredItem) -> routing.Route:
        return self.routes.get(item.address, routing.NETWORK)

    def bundled_figure(self, item: DesiredItem) -> bool:
        """Whether this item's `latest` is what a staged bundle carries."""
        return item.address in self.from_bundle

    def measured_upstream(self, item: DesiredItem) -> bool:
        """Whether this item's `latest` was established this run rather than read from a cache.

        A refresh asked GitHub just now and a staged bundle holds the bytes a
        fresh install would use; both are current by construction. The plain cache
        read is the one that is *allowed* to be behind reality, and that is the
        whole of the difference — it decides whether an installed version newer
        than `latest` is drift or just an answer nobody has refreshed.
        """
        return self.consulted_network or self.bundled_figure(item)

    @property
    def summary(self) -> str:
        """What the row says when nothing drifted, counted through the verdict
        `diff` reads for the same row.

        It read `all N declared packages are installed` — a count of the
        declaration with the word `installed` attached, so a machine missing four
        tools said every one of them was there. A second predicate here would be
        free to disagree with the rows it is summarizing.

        Lives here rather than in the walk because it is a sentence about *this*
        observation: the walk reaching into `evidence` to count it is the walk
        knowing a field it has no other reason to know.
        """
        installed = sum(1 for found in self.evidence.values() if found.verdict is Verdict.MATCHED)
        return f'{installed} of {len(self.evidence)} declared packages installed'

    @property
    def inventory(self) -> tuple[Examined, ...]:
        """Every declared entry, addressed as `diff` addresses one.

        The reported version where a release binary printed one, and what the
        evidence found otherwise — which for a registry package is the manager
        that answered for it. `reconcile.sift` drops whatever produced a finding,
        so this is the installed set on a converged machine.
        """
        return tuple(Examined(address, self.reported.get(address) or found.detail) for address, found in sorted(self.evidence.items()))


class PackagesResource:
    name = NAME
    help = 'everything installed from a package manager or a release'

    def observe(self, session: Session, plan: Plan) -> Observed:
        mine = plan.for_resource(NAME)
        evidence = {item.address: registry.evidence_for(item, session.inventories) for item in mine}
        routes = {item.address: registry.route(session, item, installed=evidence[item.address].verdict is Verdict.MATCHED) for item in mine}

        present = tuple(
            item
            for item in mine
            if evidence[item.address].verdict is Verdict.MATCHED and has_currency(item, offline=not routes[item.address].measured)
        )
        latest, consulted, from_bundle, unanswered = upstream(session, present, routes)
        probed = reported_versions(present, evidence)
        bundled = [item for item in mine if routes[item.address].bundled]
        described = bundle.descriptions() if bundled else ()

        return Observed(
            evidence=evidence,
            met=session.preconditions,
            reported={address: answer.version for address, answer in probed.items() if answer.version},
            refused={address: answer.refusal for address, answer in probed.items() if answer.refusal},
            shadowed=shadowing(mine, evidence, plan, session.repo),
            # The whole declaration, because a `--source` run's plan holds one section's rows.
            undeclared=undeclared_own_tools(session, session.plan),
            undeclared_uv=undeclared_own_uv_tools(session, session.plan),
            retired=retired_copies(session),
            latest=latest,
            consulted_network=consulted,
            unanswered=unanswered,
            from_bundle=from_bundle,
            routes=routes,
            in_bundle=carried(bundled),
            unstaged={item.address: reason for item in bundled if (reason := bundle.unstaged_in(described, item.name))},
            home=session.home,
            force=session.force,
            reinstall=session.reinstall,
        )

    def diff(self, plan: Plan, observed: Observed) -> tuple[Change, ...]:
        """An installed item is left alone unless something says otherwise, and
        `--reinstall` is that something even when nothing was measurable.

        It is checked ahead of currency rather than after, because the tools worth
        reinstalling are the ones currency cannot speak for: a half-written binary,
        a version string nobody can parse, an entry whose section is not asked
        about upstream at all. Running the comparison first would answer "current"
        and drop the item the caller explicitly asked for.

        It reaches every item the plan still holds, which is the whole of what
        `--reinstall` covers: `--entry` has already narrowed that plan, so this
        asks nothing about scope.
        """
        changes = []
        for item in plan.for_resource(NAME):
            evidence = observed.evidence[item.address]
            route = observed.route(item)
            if evidence.verdict is not Verdict.MATCHED:
                blocking = evidence.blocked_by.standing(observed.force) if evidence.blocked_by else None
                repair = repair_for(item, evidence.verdict, observed.met, blocking)
                missing = Change(
                    NAME,
                    item.stage,
                    item.address,
                    evidence.verdict,
                    repair=repair,
                    detail=evidence.detail,
                    advice=advice_for(item, repair, blocking),
                    desired=item,
                )
                changes.append(through_bundle(missing, item, observed))
            elif observed.reinstall:
                repair = repair_for(item, Verdict.STALE, observed.met)
                changes.append(
                    Change(
                        NAME,
                        item.stage,
                        item.address,
                        Verdict.STALE,
                        repair=repair,
                        detail='--reinstall, so it is installed again whatever it reports',
                        advice=advice_for(item, repair),
                        desired=item,
                        observed=observed.reported.get(item.address, ''),
                    )
                )
            elif not route.bundled and (elsewhere := installed_elsewhere(item, observed)) is not None:
                changes.append(elsewhere)
            elif has_currency(item, offline=not route.measured):
                changes.extend(through_bundle(change, item, observed) for change in currency_of(item, observed))

            changes.extend(
                stray_change(item, stray, observed, plan.machine.coordinates.package_manager)
                for stray in observed.shadowed.get(item.address, ())
            )
            if evidence.verdict is Verdict.MATCHED:
                changes.extend(placed_change(item, removal, observed) for removal in placed_beside(item))

        for binary, module in sorted(observed.undeclared.items()):
            where = paths.under_home(observed.home / toolchain.GO_BIN / binary, observed.home)
            changes.append(
                Change(
                    NAME,
                    Stage.TOOLS,
                    binary,
                    Verdict.UNDECLARED,
                    repair=Repair.BY_HAND,
                    detail=f'found: {where}, built from {module}',
                    advice=f"undeclared: this machine's profiles do not take it -> rm {where}",
                )
            )
        for tool, source in sorted(observed.undeclared_uv.items()):
            where = paths.under_home(paths.uv_tool_dir() / tool, observed.home)
            changes.append(
                Change(
                    NAME,
                    Stage.TOOLS,
                    tool,
                    Verdict.UNDECLARED,
                    repair=Repair.BY_HAND,
                    detail=f'found: {where}, installed from {source}',
                    advice=f"undeclared: this machine's profiles do not take it -> uv tool uninstall {tool}",
                )
            )
        changes.extend(retired_change(removal, observed) for removal in observed.retired)
        return tuple(changes)

    def perform(self, session: Session, change: Change, privilege: Escalates) -> Outcome:
        """Whichever provider planned it repairs it, or says why it cannot. A
        superseded copy goes to the installer that put it there.

        An install is followed by removing the copies its `supersedes` names. A
        removal that fails fails the row, so the run is not reported clean, and the
        next `check` lists the copy as an automatic removal.
        """
        if change.removes is not None:
            return Outcome.from_result(change, superseded.remove(change.removes, privilege))
        installed = registry.install(session, change, privilege)
        if installed.status is not OutcomeStatus.DONE or change.desired is None:
            return installed
        removed = [superseded.remove(removal, privilege) for removal in left_beside(session, change.desired)]
        said = '; '.join(filter(None, (installed.message, *(result.detail for result in removed))))
        status = installed.status if all(result.ok for result in removed) else OutcomeStatus.FAILED
        return dc.replace(installed, status=status, message=said)


def left_beside(session: Session, item: DesiredItem) -> list[diagnose.Removal]:
    """The copies an item's `supersedes` names that are still on PATH beside it.

    Measured after the install rather than planned beside it. A removal planned
    before the install lands takes the only copy if the install then fails.
    `engine.remeasure` never asks again about an item it acted on, so without this
    the run reports the machine converged with the old copy still first on PATH.
    """
    if not getattr(item.entry, 'supersedes', ()):
        return []
    evidence = {item.address: registry.evidence_for(item, session.inventories)}
    manager = session.plan.machine.coordinates.package_manager
    return [
        *(
            removal
            for stray in shadowing((item,), evidence, session.plan, session.repo).get(item.address, ())
            if supersedes(item, removal := diagnose.removal_of(Path(stray.path), manager, session.home))
        ),
        *placed_beside(item),
    ]


def placed_beside(item: DesiredItem) -> list[diagnose.Removal]:
    """The copies the item's `go:`, `release:` and `uv:` rows name that are still here.

    Looked up by name rather than found by `shadowing`, because a replacement
    under a new name is no second copy of anything: jactionlint's install never
    puts a second `actionlint` on PATH. A row whose removal would delete the
    item's own executable names nothing.
    """
    return [
        removal
        for installer, name in map(catalog.superseded_row, getattr(item.entry, 'supersedes', ()))
        if (removal := superseded.under_former_name(installer, name, keep=item.executable))
    ]


def named_by_supersedes(plan: Plan, installer: str) -> set[str]:
    """What the plan's `supersedes` rows name under one installer."""
    return {
        name
        for item in plan.items
        for prefix, name in map(catalog.superseded_row, getattr(item.entry, 'supersedes', ()))
        if prefix == installer
    }


def placed_change(item: DesiredItem, removal: diagnose.Removal, observed: Observed) -> Change:
    """One row for a file an installed item's `supersedes` names, which `apply` deletes."""
    return Change(
        NAME,
        item.stage,
        removal.package,
        Verdict.UNDECLARED,
        repair=Repair.AUTOMATIC,
        detail=f'found: {paths.under_home(Path(removal.path), observed.home)}, left by {removal.mechanism} beside {item.address}',
        advice=f'superseded by {item.address} -> apply runs {superseded.command_line(removal)}',
        removes=removal,
    )


def retired_copies(session: Session) -> tuple[diagnose.Removal, ...]:
    """The removal for each `retired` row whose copy is still here.

    A whole-machine run only, as `undeclared_own_tools` is: `--entry` narrows the
    run to the entries it names, and a retired row is none of them.
    """
    if session.entries:
        return ()
    return tuple(
        removal
        for installer, name in map(catalog.superseded_row, session.catalog.retired)
        if (removal := superseded.under_former_name(installer, name))
    )


def named_by_retired(session: Session, installer: str) -> set[str]:
    """The names listed in `retired` under one installer."""
    return {name for prefix, name in map(catalog.superseded_row, session.catalog.retired) if prefix == installer}


def retired_change(removal: diagnose.Removal, observed: Observed) -> Change:
    """One row for a retired copy still on the machine, which `apply` removes."""
    return Change(
        NAME,
        Stage.TOOLS,
        removal.package,
        Verdict.UNDECLARED,
        repair=Repair.AUTOMATIC,
        detail=f'found: {paths.under_home(Path(removal.path), observed.home)}, which packages.yml retires',
        advice=f'retired -> apply runs {superseded.command_line(removal)}',
        removes=removal,
    )


def undeclared_own_tools(session: Session, plan: Plan) -> dict[str, str]:
    """Go binaries built from an owner this machine declares tools from, and does
    not declare.

    The mirror of `shadowing`, and the direction nothing else here looks. Every
    other measurement reads down from the declaration and asks whether the
    machine matches it; this one reads up from the machine and asks whether the
    declaration explains what is there. `fleet` sat installed on two workstations
    with no entry in `packages.yml` at all, and no verb could have said so —
    every one of them was looking the other way.

    `go version -m` reads the module out of the binary itself, so "this is one of
    ours" is measured rather than guessed from a name, which would report every
    coincidence. `undeclared_own_uv_tools` measures the same from a uv tool's receipt.

    Scoped to owners the plan already names, because that is the whole of this
    repo's basis for calling a module ours. A machine declaring nothing of an
    owner's reports nothing of theirs, which is correct and not merely cautious.

    A whole-machine run only, because the question is whether the *declaration*
    explains the machine and `--entry` narrows the declaration to one entry.
    Everything else that owner published then falls outside the declared set:
    `packages apply --package forge` advised removing fleet, ifiles and projects,
    and `~/go/bin` holds the only copy of each. `--owner` narrows to one
    owner's whole set, which still answers.

    A `go:` row explains the binary it names, because `placed_beside` or `retired_copies` reports that binary as a removal.
    """
    if session.entries:
        return {}
    owners = {owner for item in plan.items if item.entry and (owner := item.entry.owner)}
    if not owners:
        return {}
    declared = (
        {item.executable for item in plan.items if item.executable} | named_by_supersedes(plan, 'go') | named_by_retired(session, 'go')
    )
    return {
        binary: module
        for binary, module in gotool.installed_modules(session.home / toolchain.GO_BIN).items()
        if binary not in declared and catalog.owner_of(module) in owners
    }


def undeclared_own_uv_tools(session: Session, plan: Plan) -> dict[str, str]:
    """uv tools this plan does not take, whose receipt names an index or GitHub owner the plan installs from.

    A `uv:` row takes the tool it names, because `placed_beside` or `retired_copies` reports that tool as a removal.
    """
    if session.entries:
        return {}
    indexes = {item.entry.index_url for item in plan.items if isinstance(item.entry, catalog.UvTool) and item.entry.index_url}
    owners = {owner for item in plan.items if item.entry and (owner := item.entry.owner)}
    # The engine installs from the same index as the tools it declares, and nothing declares the engine.
    declared = (
        {item.name for item in plan.items} | named_by_supersedes(plan, 'uv') | named_by_retired(session, 'uv') | {installed_engine.NAME}
    )
    found = {}
    for directory in sorted(paths.uv_tool_dir().glob('*/')):
        source = ev.uv_tool_source(directory.name)
        if directory.name in declared or source is None:
            continue
        if any(source.from_index(url) for url in indexes) or catalog.owner_of(source.direct) in owners:
            found[directory.name] = source.named
    return found


def shadowing(
    mine: tuple[DesiredItem, ...],
    evidence: dict[str, ev.Evidence],
    plan: Plan,
    checkout: Path,
) -> dict[str, tuple[Stray, ...]]:
    """Which declared tools have a copy on PATH that nothing declared put there.

    Two copies of one binary means the one that runs is decided by PATH order
    rather than by the declaration, and the loser is invisible: `apply` installs,
    `evidence` finds *a* binary, and every verb reports the machine converged
    while the tool anyone actually runs came from somewhere else.

    **A second copy is not by itself a finding**, which is the whole difficulty —
    reporting every one of them names a handful of things on a healthy machine.
    Three explanations are legitimate, and none of them is a list here:

    - the copy this item's own evidence names — whatever the provider installed —
      or a link into it, which is how a uv tool's script reaches PATH;
    - a copy an OS package manager attributes to a package *this manifest
      declares*. fnm owns node and npm while pacman's `nodejs` ships `/usr/bin/node`
      underneath it, and that second copy is the bootstrap npm the declaration asks
      for;
    - a copy owned by a package the manager installed to satisfy something else.
      Nobody chose it, so nobody can be told to remove it: yay needs a compiler,
      so pacman's Go sits under the tarball's on every machine that builds an AUR
      package.

    What is left over is a stray somebody installed by hand and then declared
    through another mechanism — `shellcheck` from pacman beside the release
    binary. `apply` removes it where the item's `supersedes` names it, and
    `stray_change` decides that. Otherwise it is `Repair.BY_HAND`, because the
    declaration says what should be there and cannot say what else is safe to
    uninstall.
    """
    # Only the names this resource can have a finding about. A second copy of
    # something nothing declares is not shadowing — there is no declared item for
    # it to shadow — so every other name on PATH is measured and then discarded.
    index = ev.executables_on_path(checkout, wanted=frozenset(item.executable for item in mine if item.executable))
    declared: set[str] = set()
    for item in plan.items:
        if isinstance(item.entry, catalog.SystemPackage):
            # Every name `owner_of` answers with. pacman answers for what yay built.
            declared.update(filter(None, (item.entry.package_for(installer) for installer in catalog.SystemPackage.MANAGERS)))

    candidates = [item for item in mine if item.executable and len(index.get(item.executable, ())) > 1]
    explained = declared | (syspkg.unchosen() if candidates else frozenset())

    shadowed: dict[str, tuple[Stray, ...]] = {}
    for item in candidates:
        if evidence[item.address].verdict is not Verdict.MATCHED:
            continue
        copies = index[item.executable]
        stray = tuple(
            Stray(path, runs_first=path == copies[0])
            for path in copies
            if not own_copy(path, evidence[item.address].detail) and syspkg.owner_of(path) not in explained
        )
        if stray:
            shadowed[item.address] = stray
    return shadowed


def own_copy(path: str, detail: str) -> bool:
    """Whether a copy on PATH is the one an item's evidence names, or resolves into it."""
    if path == detail:
        return True
    if not detail.startswith('/'):
        return False
    try:
        return Path(path).resolve().is_relative_to(Path(detail).resolve())
    except OSError:
        return False


def has_currency(item: DesiredItem, *, offline: bool) -> bool:
    """Whether this item can be compared against an upstream at all.

    Every clause has to hold, and an entry failing one is not a finding — it is a
    question nobody can answer, and an UNKNOWN row on every plan is noise. A
    binary with no version flag names an upstream and still cannot be asked:
    `triangle version` runs a triangulation, which is what `reports_version`
    exists to declare. Something that installs no binary is asked through its
    checkout instead, as `checkout` says.

    A vendor's version file is a question for an online run only. No bundle
    records what one said, and the script that would act on it downloads from
    that vendor's host. Offline, a present claude-code is left alone, which is
    what `custom._claude_code` does with it too. A package index page is the
    same, because no bundle stages a Python tool. So is the module proxy, because
    no bundle stages a Go tool that names no release.
    """
    if not (isinstance(item.entry, CURRENCY) and item.entry.reports_version and (item.executable or checkout(item))):
        return False
    wanted = wanted_release(item)
    online_only = wanted.version_file or wanted.python_project or wanted.go_package
    return bool(wanted.repo or wanted.crate) or (bool(online_only) and not offline)


PROBE_WORKERS = 8
"""How many version probes are in flight at once.

Enough to hide the latency of a process start, small enough that a machine is not
running dozens of unrelated binaries at the same moment. Every one of these is a
tool answering `--version`, so the cost is almost entirely waiting on `fork`,
`exec` and the child's own startup — which is why concurrency helps at all and why
more workers than this buys nothing.

Threads rather than processes: `subprocess.run` releases the GIL for the whole of
the wait, so the work being overlapped is exactly the part Python is not doing.
"""


def reported_versions(present: tuple[DesiredItem, ...], evidence: Mapping[str, ev.Evidence]) -> dict[str, ev.Reported]:
    """What every installed tool says it is, or the loader's refusal to start it, asked concurrently.

    The dominant cost of measuring this resource, and the one that made a `check`
    unusable on the slowest machine here: 69 probes, each its own process start,
    strictly one after another. Serial, that is 1.4s on a fast Linux box and
    minutes on WSL, where a process start costs an order of magnitude more.

    Safe to overlap because a probe is a *read* that shares nothing: each runs one
    binary the declaration names, keeps its own answer, and reaches no state this
    resource holds. `processes.run` builds its own environment per call and
    `evidence.reported_version` has no globals, so two probes cannot observe each
    other. The result is a dict keyed by address, so the order they finish in
    cannot change what is measured.

    Failures stay per item, not per batch. A probe that raises would otherwise
    surface out of the pool and take the whole resource down as unmeasurable —
    which is the opposite of what the timeout inside it exists to guarantee.

    **A dropped probe is recorded.** Degrading here is right and degrading
    silently is not: serially, a raising probe propagated and the resource
    refused, so the failure had somewhere to be read. Caught and dropped, it is
    indistinguishable from a tool that answered and reported no version — which
    is a row saying nothing is wrong. The item and the error go to the run's
    event stream, where the rest of what a probe did already is.
    """
    if not present:
        return {}

    found: dict[str, ev.Reported] = {}
    with ThreadPoolExecutor(max_workers=min(PROBE_WORKERS, len(present))) as pool:
        probes = {pool.submit(installed_version, item, evidence[item.address]): item for item in present}
        for probe in as_completed(probes):
            item = probes[probe]
            try:
                reported = probe.result()
            except Exception as failed:  # noqa: BLE001 — a probe runs whatever a declaration names
                log.debug('probe failed', address=item.address, executable=item.executable, error=str(failed))
                continue
            if reported.version:
                found[item.address] = ev.Reported(versions.written_in(reported.version) or reported.version)
            elif reported.refusal:
                found[item.address] = reported
    return found


def installed_version(item: DesiredItem, found: ev.Evidence) -> ev.Reported:
    """What is actually installed, from whichever source can say it exactly.

    A git uv tool is asked through uv's receipt rather than by running it, and that
    *replaces* the probe rather than supplementing it, because the probe's answer
    for these is worse than no answer. `uv tool install` builds from a checkout
    without the `-ldflags`-equivalent stamping a release build does, so a tool that
    answers `--version` at all answers with whatever its source hardcodes — a
    plausible number, unrelated to the revision on disk, that `versions.parse` reads
    happily and compares wrongly. Item 191 records the several that cannot answer
    at all. The receipt is what uv resolved, so it is exact for both.

    A uv tool from an index is read from the `dist-info` uv installed, which is
    exact for the same reason and runs nothing.
    """
    if isinstance(item.entry, catalog.GitUvTool):
        return ev.Reported(ev.uv_tool_pin(item.name))
    if isinstance(item.entry, catalog.UvTool) and item.entry.index_url:
        return ev.Reported(ev.uv_tool_version(item.name))
    if (path := checkout(item)) is not None:
        return ev.checkout_tag(path)
    return ev.probe_version(str(found.binary or item.executable))


def checkout(item: DesiredItem) -> Path | None:
    """The git checkout an entry with no binary is installed as, where it declares one.

    `bashselfupdate` is a sourced library found by its `installed_path`. Nothing
    runs it to ask a version, so its checkout's tag is the version. Without this
    it had no verdict for "behind", and its installer, which lands on the newest
    release, never ran again after the first install.
    """
    if isinstance(item.entry, catalog.CustomInstaller) and item.entry.installed_path and not item.executable:
        return Path(item.entry.installed_path).expanduser()
    return None


def wanted_release(item: DesiredItem) -> releases.Wanted:
    entry = item.entry
    if isinstance(entry, catalog.GithubRelease | catalog.CustomInstaller):
        from_tags = entry.version_source == catalog.VERSION_FROM_TAGS
        vendor_file = custom.version_file(entry) if isinstance(entry, catalog.CustomInstaller) else ''
        return releases.Wanted(
            repo=entry.repo,
            tag_prefix=entry.release_tag_prefix,
            from_tags=from_tags,
            version_file=vendor_file,
            ceiling=entry.max_version,
        )
    if isinstance(entry, catalog.GoTool):
        # A tool naming a release is held to it, because that release is what a
        # bundle stages. One naming none is held to what `go install @latest` takes.
        if entry.github_repo:
            return releases.Wanted(repo=entry.github_repo)
        return releases.Wanted(repo='', go_package=entry.package)
    if isinstance(entry, catalog.CargoPackage):
        return cargo.wanted(entry)
    if isinstance(entry, catalog.GitUvTool):
        # Through `repo_slug_of` because this section carries a clone URL where
        # every other one carries a bare `owner/name` — uv is handed the URL
        # verbatim at install time — and the cache keys on what the API path wants.
        return releases.Wanted(repo=catalog.repo_slug_of(entry.repo), asks_lock=True)
    if isinstance(entry, catalog.UvTool) and entry.index_url:
        return releases.Wanted(repo='', python_project=python_index.project_url(entry.index_url, entry.name), lock_repo=entry.repo)
    return releases.Wanted(repo='')


def upstream(
    session: Session,
    present: tuple[DesiredItem, ...],
    routes: Mapping[str, routing.Route],
) -> tuple[dict[str, releases.Cached], bool, frozenset[str], dict[str, str]]:
    """What each present tool should be at, which tools the bundle answered for, and why each lookup that failed did.

    Each tool is asked where its version host answers. A release tool whose assets
    are blocked still answers through `api.github.com`, so it is measured against
    the newest release while its bytes come from the bundle.

    **Where the version host is blocked, the bundle is the upstream.** It has to
    be: the release cache is empty on a machine that has never reached GitHub, so
    reading it there answers `UNKNOWN` for every installed tool and leaves nothing
    repairable. The bundle records a version per staged file, which is the same
    fact `resolve_tag` reads to name a tag with no network.
    """
    asked = tuple(item for item in present if routes[item.address].measured)
    answered = tuple(item for item in present if not routes[item.address].measured)
    from_bundle = frozenset(item.address for item in answered)
    figures = staged(answered)
    bundle_keys = {wanted_release(item).key for item in answered}

    entries = {key: cached for key, cached in releases.load().items() if key not in bundle_keys}
    if not session.refresh or not asked:
        return entries | figures, False, from_bundle, {}

    now = dt.datetime.now(dt.UTC)
    refreshed = releases.refreshed(tuple({wanted_release(item) for item in asked}), releases.load(), now)
    releases.save(refreshed.entries)
    kept = {key: cached for key, cached in refreshed.entries.items() if key not in bundle_keys}
    return kept | figures, True, from_bundle, refreshed.unanswered


def staged(present: tuple[DesiredItem, ...]) -> dict[str, releases.Cached]:
    """What a staged bundle holds for each present tool, keyed as the cache is.

    Stamped now rather than with the bundle's build date, because the TTL is about
    how stale an *answer* is and this answer cannot go stale: what the bundle
    carries is what the bundle carries until a newer one is extracted.

    Deliberately not written back through `releases.save`. These versions are what
    one tarball happens to hold, not what upstream published, and persisting them
    would have the next online run read a bundle's contents as the release cache.
    """
    now = dt.datetime.now(dt.UTC)
    found = {}
    for item in present:
        # Newest bundle first, and both of its answers before the next bundle's.
        # A sparse bundle says what upstream published two ways — a row for what
        # it carried, `current` for what it measured and left out — and asking
        # every bundle for the first shape before any for the second lets an
        # older full bundle's row beat a newer measurement.
        version = ghrelease.published_version(item.name, bundle.categories_of(item.entry))
        if version:
            found[wanted_release(item).key] = releases.Cached(version=version, checked=now)
    return found


def carried(items: Iterable[DesiredItem]) -> dict[str, str]:
    """Address → the version a staged bundle carries, for each of these items it carries."""
    found = {}
    for item in items:
        row = bundle.staged(item.name, *bundle.categories_of(item.entry))
        if row is not None:
            found[item.address] = row.version
    return found


VERSIONED_IN_BUNDLE = (catalog.GithubRelease, catalog.CargoPackage, catalog.GoTool)
"""The kinds whose bundle row is the version an install from it lands.

A custom installer's row is a script. Run, `theme`'s updates over git and
claude-code's downloads the newest release, so the row's version says nothing
about what an update from it reaches.
"""


def through_bundle(change: Change, item: DesiredItem, observed: Observed) -> Change:
    """A change to an item installed from the bundle, held to what the staged bundle carries.

    An item whose download is blocked can only become what a bundle holds. Where no
    staged bundle carries it, or carries nothing newer than what is installed, apply
    has nothing to install, so the row says a bundle is needed and names the host.
    Where the bundle carries a newer build that is still behind, apply installs it
    and the row still asks for a newer bundle. An item no bundle stages asks for
    none, so it never joins a request the builder would refuse whole.
    """
    route = observed.route(item)
    if not route.bundled or not change.actionable or change.removes is not None:
        return change
    if not bundle.bundlable(item.entry):
        return dc.replace(change, repair=Repair.NONE, detail=f'{change.detail}; {route.because}, and no bundle stages it')
    version = observed.in_bundle.get(item.address)
    wanted = target_version(item, observed) if change.verdict is Verdict.STALE else ''
    if version is not None and (
        change.verdict is Verdict.MISSING or not isinstance(item.entry, VERSIONED_IN_BUNDLE) or not wanted or not version
    ):
        return change
    if version is not None and versions.at_least(version, wanted):
        return change

    holds = f'the staged bundle carries {version}' if version else 'no staged bundle carries it'
    needed = f'a bundle carrying {item.name} {wanted}'.rstrip() if wanted else f'a bundle carrying {item.name}'
    if reason := observed.unstaged.get(item.address):
        advice = f'{needed} is needed; the builder could not stage it in the last bundle: {reason}'
    else:
        advice = f'{needed} is needed; ask a builder for it: dotfiles bundle request --entry {item.name}'
    if version and change.observed and versions.exceeds(version, change.observed):
        return dc.replace(change, awaits_bundle=route.because, detail=f'{change.detail}; {holds}, and {route.because}')
    return dc.replace(
        change,
        repair=Repair.NONE,
        awaits_bundle=route.because,
        detail=f'{change.detail}; {route.because}, and {holds}',
        advice=advice,
    )


def target_version(item: DesiredItem, observed: Observed) -> str:
    """The version a behind item should reach: its pin, or the newest upstream figure."""
    entry = item.entry
    if entry is not None and 'version' in entry.honored_constraints and entry.version:
        return entry.version
    cached = releases.current(wanted_release(item), observed.latest, dt.datetime.now(dt.UTC))
    return cached.version if cached else ''


def bundle_need(changes: Iterable[Change]) -> tuple[str, ...]:
    """The entries this run installs from the bundle that no staged bundle can install as wanted.

    Each is an item whose download reaches a blocked host and whose change is one
    apply would act on, missing or behind, with no staged bundle carrying the
    version it wants. The toolchains resource marks uv the same way. Returned as
    entry names, the vocabulary `bundle create --entry` takes.
    """
    return tuple(sorted({change.desired.name for change in changes if change.awaits_bundle and change.desired is not None}))


def currency_of(item: DesiredItem, observed: Observed) -> tuple[Change, ...]:
    """Whether an installed release is the version this repo says it should be.

    Two different questions wearing one verb. A `version:` pin is answerable with
    no network at all — the declaration names the release — so a pinned tool stays
    checkable on a machine that has never reached GitHub. Everything else means
    "latest", or the newest at or below a `max_version`, and either is a fact only
    upstream holds. An installed version above the ceiling needs no upstream to be
    called drift, so that comparison runs whatever the cache holds.

    An answer that could not be measured is `UNKNOWN` with the reason, never a
    quiet `MATCHED`: a tool nobody could ask about is not a tool known to be
    current, and the whole point of the cache is that it is allowed to be out of
    date without being allowed to lie.

    **A binary the loader refused to start was measured.** It is present and
    cannot run, which is drift with a cause rather than a silence.

    **Ahead of the newest release is drift, but only against a figure measured
    this run.** A version nothing upstream publishes is not current — it is a
    machine holding bytes no declaration can reproduce, which is what a repo that
    re-versioned downwards leaves behind: `ifiles` went to 2.10 and back to 1.x,
    and `at_least` read the stranded 2.10 as comfortably current forever while it
    kept serving `get`/`put` against an API that had moved to `upload`/`download`.
    Gated on `measured_upstream` because the same comparison against a *cached*
    figure means the opposite — the tool self-updated and the cache has not caught
    up, which is the cache being behind rather than the tool being wrong.

    **Every verdict here answers through `repair_for`, the same as `diff`'s two
    branches.** A currency verdict is a verdict about an item the plan carries, so
    the preconditions that decide whether the item can be installed at all decide
    whether it can be upgraded — and they decide it in the direction the verdict is
    most likely to be true in, since a private release nobody could download is one
    nobody could upgrade either. Deciding it here instead left one entry on one
    machine with two answers: `BY_HAND` when `--reinstall` named it, `AUTOMATIC`
    when the version comparison did, and a failure recorded on every run for work
    the machine was never able to do.
    """
    reported = observed.reported.get(item.address)
    if reported is None:
        if isinstance(item.entry, catalog.GitUvTool):
            return unpinned_git(item, observed)
        if refusal := observed.refused.get(item.address):
            return (cannot_start(item, refusal),)
        return (
            Change(
                NAME,
                item.stage,
                item.address,
                Verdict.UNKNOWN,
                repair=Repair.NONE,
                detail=f'{item.executable} is installed but would not report a version',
                desired=item,
            ),
        )

    entry = item.entry
    honored = entry.honored_constraints if entry is not None else ()
    pinned = entry.version if entry is not None and 'version' in honored else ''
    if pinned:
        return compared(item, reported, pinned, versions.exactly(reported, pinned), f'pinned to {pinned}', observed.met)

    cached = releases.current(wanted_release(item), observed.latest, dt.datetime.now(dt.UTC))
    # The floor is read before the ceiling and the ahead-of rule, because both of
    # those plan an install of `cached`, and installing a release below the floor
    # is no repair.
    floor = entry.min_version if entry is not None and 'min_version' in honored else ''
    if cached is not None and floor and versions.at_least(cached.version, floor) is False:
        return (below_floor(item, reported, cached.version, floor, observed),)

    ceiling = entry.max_version if entry is not None and 'max_version' in honored else ''
    if ceiling and versions.exceeds(reported, ceiling):
        return compared(item, reported, ceiling, False, f'above the declared max_version {ceiling}', observed.met)

    if cached is None:
        return (
            Change(
                NAME,
                item.stage,
                item.address,
                Verdict.UNKNOWN,
                repair=Repair.NONE,
                detail=unmeasurable(item, observed),
                advice=unmeasurable_advice(observed, item, bundlable=bundle.bundlable(item.entry)),
                desired=item,
                observed=reported,
            ),
        )

    if observed.measured_upstream(item) and versions.exceeds(reported, cached.version):
        repair = repair_for(item, Verdict.STALE, observed.met)
        return (
            Change(
                NAME,
                item.stage,
                item.address,
                Verdict.STALE,
                repair=repair,
                detail=ahead_of(cached.version, observed, item),
                advice=advice_for(item, repair),
                desired=item,
                observed=reported,
            ),
        )

    current = versions.at_least(reported, cached.version)
    if current and installed_without_its_lock(item, reported, cached):
        repair = repair_for(item, Verdict.STALE, observed.met)
        return (
            Change(
                NAME,
                item.stage,
                item.address,
                Verdict.STALE,
                repair=repair,
                detail=f'{cached.version} was installed without its uv.lock, so its dependencies are not the versions its CI tested',
                advice=advice_for(item, repair),
                desired=item,
                observed=reported,
            ),
        )
    return compared(item, reported, cached.version, current, behind(cached.version, observed, item), observed.met)


def below_floor(item: DesiredItem, reported: str, resolved: str, floor: str, observed: Observed) -> Change:
    """The release an apply would install is below the declared `min_version`.

    An Issue rather than drift, so `BY_HAND`. Drift is what `apply` repairs, and
    `apply` can only install what resolves, so no run of it meets the floor. The
    remedy is a declaration edit or an upstream release.

    An installed version below the floor while the resolved one meets it is not
    this. That is ordinary drift, and the comparison against `cached` that follows
    already plans the upgrade.
    """
    return Change(
        NAME,
        item.stage,
        item.address,
        Verdict.STALE,
        repair=Repair.BY_HAND,
        detail=f'{behind(resolved, observed, item)}, below the declared min_version {floor}',
        advice=f'no release apply can install meets it; lower min_version for {item.name} in install/packages.yml, or wait for a release',
        desired=item,
        observed=reported,
    )


def installed_elsewhere(item: DesiredItem, observed: Observed) -> Change | None:
    """A uv tool whose receipt names a source other than the one its row declares.

    A tool moved from `git_uv_tools` to `uv_tools` keeps its git install until
    something replaces it. No version comparison sees that, because the git
    install carries the version the registry publishes. The receipt records where
    the tool came from, so that is what is read.

    A PyPI row is held only against a direct source such as git. uv also records
    an index a config file supplied, and a reinstall would record it again, so a
    recorded index there is no sign of another source.

    Read whether or not the row has currency, since a PyPI row has none. Never
    read offline, because the reinstall it calls for needs the network.
    """
    entry = item.entry
    if not isinstance(entry, catalog.UvTool):
        return None
    source = ev.uv_tool_source(item.name)
    if source is None:
        return None
    if entry.index_url:
        if source.from_index(entry.index_url):
            return None
        declared = f'the {entry.index} index'
    elif source.direct:
        declared = 'PyPI'
    else:
        return None
    repair = repair_for(item, Verdict.STALE, observed.met)
    return Change(
        NAME,
        item.stage,
        item.address,
        Verdict.STALE,
        repair=repair,
        detail=f'installed from {source.named}, where this machine declares {declared}',
        advice=advice_for(item, repair),
        desired=item,
    )


def installed_without_its_lock(item: DesiredItem, reported: str, cached: releases.Cached) -> bool:
    """A git or index tool at the version the cache measured, whose tag has a lock its receipt does not hold.

    `uvtool` holds every such install to its tag's lock, so this is an install it
    did not make, such as one a tool's own updater replaced. Only the exact
    version, because `locked` answers for `cached.version` and nothing else.
    """
    entry = item.entry
    return (
        (isinstance(entry, catalog.GitUvTool) or (isinstance(entry, catalog.UvTool) and bool(entry.repo)))
        and cached.locked is True
        and versions.exactly(reported, cached.version) is True
        and not ev.uv_tool_held(item.name)
    )


def cannot_start(item: DesiredItem, refusal: str) -> Change:
    """`BY_HAND`, because a reinstall writes the same build and the loader refuses it again."""
    return Change(
        NAME,
        item.stage,
        item.address,
        Verdict.STALE,
        repair=Repair.BY_HAND,
        detail=f'{item.executable} is installed and cannot start: {refusal}',
        advice=f"apply would write the same build again; install what the loader names, or drop {item.name} from this machine's manifest",
        desired=item,
    )


def ahead_of(version: str, observed: Observed, item: DesiredItem) -> str:
    """Why an installed version newer than the target is drift, in that target's terms.

    Offline the figure is what one tarball holds, so the repair is an older build
    replacing a newer one, and the row says so. A downgrade under the wording that
    calls a bundle's row the newest release reads as an ordinary repair — measured
    on a box whose bundle was a fortnight stale, where broot went 1.59.0 to 1.58.0.
    """
    if observed.bundled_figure(item):
        return f'ahead of {version}, which is what the staged bundle carries — applying installs that older build'
    return f'ahead of {version}, which is {newest_upstream(item)} and what a fresh install produces'


def behind(version: str, observed: Observed, item: DesiredItem) -> str:
    """What the installed version is being measured against, named by its source.

    A bundle's row is what its builder resolved on the day it was built, not what
    upstream publishes now, and a machine that cannot reach GitHub has no way to
    tell the two apart from the sentence alone.
    """
    if not observed.bundled_figure(item):
        return f'{version} is {newest_upstream(item)}'
    if observed.in_bundle.get(item.address) == version:
        return f'{version} is what the staged bundle carries'
    return f'{version} is the newest the staged bundle recorded'


def newest_upstream(item: DesiredItem) -> str:
    """What an online figure is, named so a crate is not read against its repo's newer tag."""
    wanted = wanted_release(item)
    if wanted.crate:
        return f'the newest {wanted.crate} on crates.io'
    if wanted.go_package:
        return f'the newest release on {routing.GO_PROXY}'
    if isinstance(item.entry, catalog.UvTool) and item.entry.index:
        return f'the newest {item.name} on the {item.entry.index} index'
    if isinstance(item.entry, catalog.GithubRelease) and item.entry.max_version:
        return f'the newest release at or below max_version {item.entry.max_version}'
    return 'the latest release'


def unpinned_git(item: DesiredItem, observed: Observed) -> tuple[Change, ...]:
    """A git tool whose receipt records no revision, so it came from a default branch.

    `catalog.GitUvTool` calls that "the degraded state rather than the flexible
    one", which makes it drift `apply` repairs by reinstalling against the newest
    release rather than a version nobody could read. Its own updater refuses to run
    in this state, so nothing else is coming to fix it either.

    Only once something has confirmed there *is* a release, though: a cold cache
    cannot tell "this repo publishes none" from "nobody asked yet", and calling the
    first drift would report a permanently unrepairable row on every plan.
    """
    cached = releases.current(wanted_release(item), observed.latest, dt.datetime.now(dt.UTC))
    if cached is None:
        return (
            Change(
                NAME,
                item.stage,
                item.address,
                Verdict.UNKNOWN,
                repair=Repair.NONE,
                detail=unmeasurable(item, observed),
                advice=unmeasurable_advice(observed, item, bundlable=bundle.bundlable(item.entry)),
                desired=item,
            ),
        )
    repair = repair_for(item, Verdict.STALE, observed.met)
    return (
        Change(
            NAME,
            item.stage,
            item.address,
            Verdict.STALE,
            repair=repair,
            detail=f'installed from the default branch, not a release; {cached.version} is the newest',
            advice=advice_for(item, repair),
            desired=item,
        ),
    )


def unmeasurable(item: DesiredItem, observed: Observed) -> str:
    """Why nothing can say whether this one is current, in the terms of the upstream
    that was asked. A bundle carrying no row for a tool and a cache nobody has
    filled are different problems with different fixes."""
    if observed.bundled_figure(item):
        # A kind no bundle is built to carry is not a gap in the staged one, so it
        # is answered before any question about which bundle. Read the other way it
        # advised extracting a newer bundle to fix something no bundle will ever
        # carry — a permanent finding against the wrong artifact.
        if not bundle.bundlable(item.entry):
            return never_bundled(item)
        # A sparse bundle explains most of what it left out, so an entry it does
        # not explain is a different finding: the declaration gained it after the
        # status the bundle was planned from was taken, and nothing has ever
        # measured it. Saying "carries no version" there sends the reader looking
        # for a bundle that is not the problem.
        # Every staged bundle, not any of them. One full bundle in the stack makes
        # an absence a gap again, so an entry missing from the *full* bundle was
        # being reported against the sparse one — the bundle that is not the
        # problem, and the wrong artifact to go and rebuild.
        described = bundle.descriptions()
        if described and all(one.sparse for one in described):
            return f'the sparse bundle neither carries {item.name} nor measured it, so it was never considered'
        because = observed.route(item).because or 'its version host is blocked'
        return f'{because}, and the staged bundle carries no version for {item.name} to compare against'
    reason = 'not refreshed this run' if not observed.consulted_network else 'upstream did not answer'
    wanted = wanted_release(item)
    if wanted.repo:
        return f'no cached release for {wanted.repo} within the TTL ({reason})'
    return f'no cached version from {wanted.key} within the TTL ({reason})'


def never_bundled(item: DesiredItem) -> str:
    """Why no bundle carries this entry, asked of the entry where the section cannot answer.

    A section is the right subject for every kind but one. `custom_installers`
    answers `bundlable` per entry — `theme` and `claude-code` declare
    `bundle_install_script` and are staged, `terraform-ls` and `mount-s3` do not —
    so a sentence blaming the section is false on a machine whose bundle carries
    five of its siblings.
    """
    if isinstance(item.entry, catalog.CustomInstaller):
        return f'{item.name} declares no bundle_install_script, so no bundle stages an installer to compare against'
    kind = item.section.replace('_', ' ').rstrip('s')
    return f'no bundle carries a {kind}, so an offline run cannot say whether {item.name} is current'


def unmeasurable_advice(observed: Observed, item: DesiredItem, *, bundlable: bool) -> str:
    """The fix for `unmeasurable`, which is not always a command.

    Four states, and only two of them have a next step.

    Every read verb measures, so a row nothing could measure means either the caller
    declined the network or upstream did not answer. The first is undone by dropping
    `--cached`. The second names what the lookup met, such as a status or a spent
    rate limit, because "refresh" there would advise the thing that just failed.
    Every row that met one GitHub refusal carries the same sentence, so the run's
    shared fix prints it once.

    Offline has no command at all: what is missing is a newer bundle, not a network
    call this run could make instead. And a kind no bundle carries has no next step
    even in principle, so it gets no sentence — advising a newer bundle there is a
    permanent instruction that never resolves, which is the state a reader reads as
    a fault in the machine.
    """
    if observed.bundled_figure(item) and not bundlable:
        return ''
    if observed.bundled_figure(item):
        return 'extract a newer offline bundle; this one has nothing to compare against'
    if not observed.consulted_network:
        return 'this run answered from cache; drop `--cached` to measure upstream'
    failure = observed.unanswered.get(wanted_release(item).key, 'upstream did not answer')
    return f'nothing here says what is newest: {failure}'


def stray_change(item: DesiredItem, stray: Stray, observed: Observed, manager: PackageManager) -> Change:
    """One row for one copy nothing declares, named by the package that owns it.

    The subject is the stray rather than the declared item, because the stray is
    what is undeclared. The declared item is matched, and a row under its address
    would read as though it were the thing nobody declared.

    The owner comes from asking the machine, since `pacman -Qo` answers it in one
    bounded call. Each stray gets its own row and its own command. Two strays for
    one tool are usually two packages, and one command covering both would be
    wrong for at least one. Changing the declaration is a repo edit rather than a
    repair of this machine, so it is not offered here.

    A copy the item's `supersedes` names is `apply`'s to remove. The row is the
    decision to replace it, and the declared copy is already installed.
    """
    shown = paths.under_home(Path(stray.path), observed.home)
    declared = paths.under_home(Path(observed.evidence[item.address].detail), observed.home)
    removal = diagnose.removal_of(Path(stray.path), manager, observed.home)
    order = 'ahead of' if stray.runs_first else 'behind'
    detail = f'found: {shown} ({removal.origin}), {order} {item.address} at {declared}'
    if supersedes(item, removal):
        return Change(
            NAME,
            item.stage,
            removal.package,
            Verdict.UNDECLARED,
            repair=Repair.AUTOMATIC,
            detail=detail,
            advice=f'superseded by {item.address} -> apply runs {superseded.command_line(removal)}',
            privileged=removal.mechanism in syspkg.REMOVES_AS_ROOT,
            removes=removal,
        )
    return Change(
        NAME,
        item.stage,
        removal.package or shown,
        Verdict.UNDECLARED,
        repair=Repair.BY_HAND,
        detail=detail,
        advice=f'undeclared: {item.address} already installs {item.executable} -> {removal.command}',
    )


def supersedes(item: DesiredItem, removal: diagnose.Removal) -> bool:
    """Whether the item's `supersedes` names the installer and package of a copy.

    A prefixed row names one installer. A bare row names a system package, under
    whichever manager this machine has.
    """
    if not superseded.removable(removal):
        return False
    return any(
        package == removal.package and (installer == removal.mechanism if installer else removal.mechanism in syspkg.UNINSTALL)
        for installer, package in map(catalog.superseded_row, getattr(item.entry, 'supersedes', ()))
    )


def compared(item: DesiredItem, reported: str, wanted: str, verdict: bool | None, because: str, met: Preconditions) -> tuple[Change, ...]:
    """One comparison's outcome, with `None` kept distinct from `False`.

    An unparseable version is not an old one. Reporting it as behind would send
    `apply` to reinstall a tool nothing established was wrong, which is the guess
    `Verdict.UNKNOWN` exists to refuse.

    `met` is carried down rather than the repair being decided by the caller,
    because the repair follows the verdict and the verdict is settled here.
    `repair_for` answers both branches: nobody's to repair for the one nothing
    could parse, and the item's own preconditions for the one `apply` would act on.
    """
    if verdict is None:
        return (
            Change(
                NAME,
                item.stage,
                item.address,
                Verdict.UNKNOWN,
                repair=repair_for(item, Verdict.UNKNOWN, met),
                detail=f'{because}, and {reported!r} has no version in it',
                desired=item,
                observed=reported,
            ),
        )
    if verdict:
        return ()
    repair = repair_for(item, Verdict.STALE, met)
    return (
        Change(
            NAME,
            item.stage,
            item.address,
            Verdict.STALE,
            repair=repair,
            detail=because,
            advice=advice_for(item, repair),
            desired=item,
            observed=reported,
        ),
    )


RESOURCE: Resource[Session, Observed] = PackagesResource()
