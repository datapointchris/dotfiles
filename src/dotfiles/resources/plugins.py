"""Plugins: the ones this repo clones, and the two managers that clone their own.

The clones are the zsh plugins, tmux's plugin manager and yazi's. All three are
the same shape — a repo, a directory, and the question of whether the directory is
there — which is what makes them one resource rather than three readers of
`packages.yml`.

The yazi plugins are here rather than in the yazi install because they are
plugins, not part of a binary. Running `ya pkg add` inside the release installer
puts it six stages before the symlink pass, writing yazi's own state file to a
path this repo deploys a file to — two writers on one path, and every fresh
install fails the symlink phase. Splitting the plugins out is what makes that a
question about plugins; moving the whole yazi install after the symlinks would
only have reordered the collision.

**The other kind is a manager handed a list this repo does not declare.** TPM
installs what `tmux.conf` names and lazy.nvim installs what its lua names, so
there is no per-item declaration for the resolver to plan and each is one
synthetic row. The row is measured before it is acted on, rather than running each
manager unconditionally and reporting whatever it printed. What each can honestly
be asked, and why the two answers differ, is `providers/pluginsync.py`.
"""

from __future__ import annotations

import dataclasses as dc
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from dotfiles import registry
from dotfiles.plan import DesiredItem
from dotfiles.plan import Plan
from dotfiles.plan import Preconditions
from dotfiles.privilege import Escalates
from dotfiles.providers import clone
from dotfiles.registry import PluginSyncProvider
from dotfiles.registry import Provider
from dotfiles.resources import Change
from dotfiles.resources import Examined
from dotfiles.resources import Outcome
from dotfiles.resources import Repair
from dotfiles.resources import Resource
from dotfiles.resources import Verdict
from dotfiles.resources import advice_for
from dotfiles.resources import repair_for
from dotfiles.session import Session

NAME = 'plugins'


@dc.dataclass(frozen=True, slots=True)
class Observed:
    present: frozenset[str]
    """Addresses whose checkout is on disk."""

    met: Preconditions
    """Which declared preconditions this machine meets, measured once for the walk.

    Required rather than defaulted, following `packages.Observed`: a default is
    the pessimistic reading, and a walk that measured nothing would report every
    gated plugin `BY_HAND` as though it had asked.

    Carried at all because a plugin entry can declare one. `CloneProvider`
    inherits `CatalogProvider.plan`, which sets `precondition=precondition_of(entry)`
    from `requires_github_auth` / `requires_amd_gpu` on the base `Entry` — so a
    private-repo plugin is planned gated whether or not this resource looks.
    """

    behind: frozenset[str] = frozenset()
    """Addresses whose checkout is behind the branch it tracks.

    Empty on a run that declined the network, which is not the same as "none are
    behind" — measuring it costs a `git fetch` per plugin, and `--cached` says not
    to spend it.
    """

    unaskable: frozenset[str] = frozenset()
    """Addresses whose remote could not be reached, so nothing knows either way.

    `clone.behind` answers `bool | None` and the None is this: a `git fetch` that
    failed, an upstream that is not configured, a checkout that is not one. Folding
    it into `behind`'s absence would report a plugin *current* on the strength of a
    fetch nobody completed — the same measured-looking wrong answer `by_currency`
    refuses to give a package manager, and the reason it gives one an UNKNOWN row.

    Its reach is what makes it matter now. The fetch was opt-in behind `--refresh`
    and is what `plan`, `check`, both `plugins` doors and the daily unattended run
    all do, so a machine with no route out reported nine current plugins rather
    than nine it could not ask about.
    """

    managers: tuple[tuple[str, str], ...] = ()
    """The plugin managers this run examined, each as (address, name).

    Both, because the two readers want different halves. The summary sentence
    names them the way anybody talks about them — lazy, tpm — while a row has to
    be keyed the way `diff` keys one, or a manager with something outstanding and
    one without would appear under two different spellings in the same section.
    """

    unsynced: tuple[tuple[str, str], ...] = ()
    """The managers with something outstanding, each with what was measured."""

    declared: int = 0
    """How many plugins the plan declares as clones, so the summary counts against it."""

    unmanaged: dict[str, str] = dc.field(default_factory=dict)
    """Address → the directory it has, for a plugin declared as a clone with no `.git`.

    Present, working, and outside this repo's reach: `clone.behind` needs a
    checkout to fetch, so it answers None and the plugin reads as current forever.
    `ya pkg add` leaves a directory of read-only files and no repository, where
    `packages.yml` declares the same plugin a plain clone.

    Distinct from a subdirectory plugin, which also has no `.git` and is not a
    fault: `clone.py` copies one out of a shallow checkout it then deletes, so
    there was never going to be one. `clone.tracked` answers None for both, which
    is why the two are told apart here rather than there.
    """

    origins: dict[str, str] = dc.field(default_factory=dict)
    """Address → where its directory came from, in the words that are true of it.

    Measured rather than read off the declaration. Saying `cloned` because the
    entry declares a clone is restating an intention as a finding, which is the
    error this whole row exists to correct.
    """

    @property
    def summary(self) -> str:
        """Says *declared* rather than *cloned*, and counts the managers separately.

        The two are different questions with different confidence. These were
        declared here and looked at one by one; the managers' lists are theirs, and
        only TPM's could be read — `pluginsync` explains why lazy's could not be.
        That distinction is what the sentence is for, and `cloned` was the wrong
        word to carry it: a subdirectory plugin is copied out of a checkout that is
        then deleted, so two of the nine never were clones.
        """
        if not self.declared:
            present = 'this machine declares no plugins'
        elif len(self.present) == self.declared:
            present = f'all {self.declared} declared plugins are present'
        else:
            present = f'{len(self.present)} of {self.declared} declared plugins are present'
        pending = dict(self.unsynced)
        named = sorted(name for address, name in self.managers if address not in pending)
        if not named:
            return present
        return f'{present}, and {" and ".join(named)} {"has" if len(named) == 1 else "have"} nothing pending'

    @property
    def inventory(self) -> tuple[Examined, ...]:
        """Each plugin with where it came from, then the managers with nothing outstanding.

        A checkout that is behind is left out, because `diff` already gives it a
        row of its own — and so is one nothing could ask about, for the same
        reason. Both sets are empty on a run that declined the network, so this is
        every present plugin there.
        """
        pending = {address for address, _ in self.unsynced}
        answered = self.present - self.behind - self.unaskable
        found = tuple(Examined(address, self.origins.get(address, '')) for address in sorted(answered))
        managers = tuple(Examined(address, 'nothing pending') for address, _ in sorted(self.managers) if address not in pending)
        return found + managers


FETCH_WORKERS = 8
"""How many clones are asked at once whether they are behind.

Bounded rather than one thread per clone: the list grows with the declaration, and
what is being overlapped is a git fetch against a handful of hosts.

The same figure `releases.WORKERS` carries and deliberately not imported from it.
That one is bounded by GitHub's tolerance for concurrent API requests and this one
by a git host's for concurrent fetches; they agree today, and neither moving should
drag the other with it.
"""


def fetched(present: tuple[DesiredItem, ...], home: Path) -> tuple[frozenset[str], frozenset[str]]:
    """Which of these clones is behind its branch, and which could not be asked.

    `clone.behind` is a `git fetch` — a read that shares nothing with the next one,
    so running them together turns the sum of every round trip into the slowest
    single one. That is the same argument `docs/learnings/finding-where-a-slow-run-went.md`
    makes about the version probes, reaching a second serial loop it did not cover.

    Measured 2026-08-22: nine clones cost 2.9s in series, which was more than a
    third of what a refreshing `plan` spent on the network — and none of it the
    release lookup anyone would think to look at first.

    **Both sets, because `clone.behind` has three answers and a boolean has two.**
    Its None is a fetch that failed or an upstream that is not there, and reading
    that as False reports a plugin current on the strength of a call nobody
    completed. Sets rather than an order, so nothing depends on which finishes
    first.
    """
    if not present:
        return frozenset(), frozenset()
    with ThreadPoolExecutor(max_workers=min(FETCH_WORKERS, len(present))) as pool:
        answered = list(pool.map(lambda item: (item.address, clone.behind(item, home)), present))
    return (
        frozenset(address for address, is_behind in answered if is_behind),
        frozenset(address for address, is_behind in answered if is_behind is None),
    )


class PluginsResource:
    name = NAME
    help = 'shell, tmux and yazi plugins, and the managers that own their own lists'

    def observe(self, session: Session, plan: Plan) -> Observed:
        clones = tuple(item for item, provider in units(plan) if not isinstance(provider, PluginSyncProvider))
        syncs = tuple((item, provider) for item, provider in units(plan) if isinstance(provider, PluginSyncProvider))

        present = frozenset(item.address for item in clones if clone.destination(item, session.home).is_dir())
        unmanaged = {
            item.address: str(clone.destination(item, session.home))
            for item in clones
            if item.address in present and not clone.subdirectory(item) and clone.tracked(item, session.home) is None
        }
        # A subdirectory plugin is excluded because there was never a repository to
        # ask: `clone.py` copies it out of a shallow checkout it then deletes. Its
        # None is the same value an unreachable remote gives, and the difference is
        # that this one is not a fault — the same line `unmanaged` draws one field
        # up, and the reason `clone.tracked` cannot draw it.
        #
        # `unmanaged` stays in. `clone.behind` answers None for it without fetching,
        # so excluding it would save no round trip, and `diff` reaches its more
        # specific row first either way.
        asked = tuple(
            item for item in clones if item.address in present and not clone.subdirectory(item) and registry.route(session, item).measured
        )
        behind, unaskable = fetched(asked, session.home) if session.refresh else (frozenset(), frozenset())
        return Observed(
            present=present,
            met=session.preconditions,
            behind=behind,
            unaskable=unaskable,
            managers=tuple((item.address, item.name) for item, _ in syncs),
            unsynced=tuple((item.address, pending) for item, provider in syncs if (pending := provider.pending(session))),
            unmanaged=unmanaged,
            origins={item.address: origin(item, item.address in unmanaged) for item in clones},
            declared=len(clones),
        )

    def diff(self, plan: Plan, observed: Observed) -> tuple[Change, ...]:
        """One row per item that differs, in the plan's order.

        Which is stage order, and therefore repair order: TPM has to be cloned
        before the sync that runs it, and the two are adjacent rows of one resource
        rather than two phases someone sequenced by hand.
        """
        pending = dict(observed.unsynced)
        changes = []
        for item, provider in units(plan):
            if isinstance(provider, PluginSyncProvider):
                if outstanding := pending.get(item.address, ''):
                    changes.append(change(item, Verdict.MISSING, outstanding, observed.met))
            elif item.address not in observed.present:
                changes.append(change(item, Verdict.MISSING, f'not cloned from {short(clone.repository(item))}', observed.met))
            elif directory := observed.unmanaged.get(item.address, ''):
                changes.append(unmanaged(item, directory))
            elif item.address in observed.behind:
                changes.append(change(item, Verdict.STALE, f'behind {short(clone.repository(item))}', observed.met))
            elif item.address in observed.unaskable:
                changes.append(unaskable(item))
        return tuple(changes)

    def perform(self, session: Session, change: Change, privilege: Escalates) -> Outcome:
        """Whichever provider planned it clones it or syncs it, or says why it cannot."""
        return registry.install(session, change, privilege)


def origin(item: DesiredItem, unmanaged: bool) -> str:
    """Where this plugin's directory came from, said the way it actually happened.

    A subdirectory plugin is not a clone and must not claim to be. `clone.py`
    shallow-clones the repo, copies one directory out and deletes the rest, so
    there is no `.git` to pull and `clone.tracked` returns None — which is the
    same fact this sentence carries to a reader.
    """
    repository = short(clone.repository(item))
    if subdirectory := clone.subdirectory(item):
        return f'copied from {repository}/{subdirectory}'
    return f'no checkout, so {repository} cannot be pulled' if unmanaged else f'cloned from {repository}'


def short(repo: str) -> str:
    """`wfxr/forgit`, from the URL the declaration carries.

    The host is the same on every entry and costs nineteen characters a row in the
    column that has to align. Stripped by prefix rather than by taking the last two
    segments, so a repo somewhere other than GitHub keeps the part that says where
    it is.
    """
    return repo.removeprefix('https://github.com/').removesuffix('.git')


def unaskable(item: DesiredItem) -> Change:
    """A checkout whose remote did not answer, so nothing knows whether it is behind.

    UNKNOWN rather than MATCHED, which is the same call `evidence.by_currency`
    makes for a package manager nobody could ask: a fetch that failed says nothing
    about the clone, and reporting it current is a measured-looking wrong answer.

    `Repair.NONE`, so `apply` does not try to pull it. Whatever stopped the fetch —
    no route, a private repo, a remote that has moved — stops the pull as well, and
    a run that attempted it would fail the row rather than report it.
    """
    return Change(
        NAME,
        item.stage,
        item.address,
        Verdict.UNKNOWN,
        repair=Repair.NONE,
        detail=f'{short(clone.repository(item))} did not answer, so nothing knows whether this is behind',
        advice='check the route to the remote, or that this account can read it',
        desired=item,
    )


def unmanaged(item: DesiredItem, directory: str) -> Change:
    """A declared plugin that is there and is not a checkout of what declares it.

    `BY_HAND`, because the repair is a deletion. `clone.install` runs `git clone`
    into the path, which fails against a directory that already exists, and doing
    it properly means removing whatever is there — which on a plugin somebody
    installed by another route may be the only copy of a local edit. Same
    judgment `symlinks` makes about a foreign target, for the same reason.

    Reported rather than tolerated because the alternative is silence: without a
    checkout `clone.behind` cannot fetch, so it answers None, and the plugin reads
    as current on every run for as long as it exists.
    """
    return Change(
        NAME,
        item.stage,
        item.address,
        Verdict.STALE,
        repair=Repair.BY_HAND,
        detail='present, but not a git checkout, so nothing here can update it',
        advice=f'remove {directory} and re-run to clone it, or drop the entry if another tool owns this plugin',
        desired=item,
    )


def change(item: DesiredItem, verdict: Verdict, detail: str, met: Preconditions) -> Change:
    """A finding about a planned item, so `repair_for` decides who can fix it.

    `Repair.AUTOMATIC` is the right answer for every plugin declared today, and
    right by accident: no clone section in `packages.yml` declares a precondition.
    `CloneProvider` inherits `CatalogProvider.plan`, so the first one that does is
    planned `Precondition.GITHUB_AUTH` — and a literal would report it repairable,
    sending `apply` at an unauthenticated clone that exits non-zero for something
    the machine was never able to have. That is the case `repair_for` exists to
    end, and a literal is exactly what cannot see it.

    `advice_for` beside it because an unmet precondition answers `BY_HAND`, and a
    `BY_HAND` change with nothing to do about it is refused by the constructor.
    """
    repair = repair_for(item, verdict, met)
    return Change(NAME, item.stage, item.address, verdict, repair=repair, detail=detail, advice=advice_for(item, repair), desired=item)


def units(plan: Plan) -> tuple[tuple[DesiredItem, Provider], ...]:
    """Every planned item with the provider that planned it, in plan order.

    Paired here rather than sorted into two lists by name, because which kind an
    item is is a fact about its provider's class and not about a table this file
    would have to keep in step with the registry.
    """
    pairs = ((item, registry.named(item.provider)) for item in plan.for_resource(NAME))
    return tuple((item, provider) for item, provider in pairs if provider is not None)


RESOURCE: Resource[Session, Observed] = PluginsResource()
