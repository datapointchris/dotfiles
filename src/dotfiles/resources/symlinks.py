"""`~` linked through one generation of base and each overlay that the profile names.

`generations.py` decides what a generation holds and how `~` switches to one. This
resource turns its plan rows into findings and its apply into outcomes, so `check`,
`plan` and `apply` give one answer. `docs/architecture/generations.md` holds why a
generation is whole and why one rename flips it.

Each plan row lands as one of three things:

- `change` and `partly applied` are work that apply does, as one generation.
- `drift` and `foreign` wait on a person, who answers with `--discard-drift` or
  `--force`.
- `replace` and `shadowed` describe what the stack holds. They are listed and fail
  nothing.

A stack that cannot be built is refused whole: an absent overlay, two files at one
path within a tree, or a template whose value nothing sets. Nothing past it can be
measured, so the resource is unexamined rather than converged.

It also prunes a broken link into base or an overlay that nothing deploys. An
engine before generations linked `~` straight into those trees, and a file removed
from one since leaves a link that no generation's record names. A box that deploys
by copy has no such links, so it prunes nothing.
"""

from __future__ import annotations

import dataclasses as dc
from collections.abc import Collection
from collections.abc import Iterable
from collections.abc import Mapping
from collections.abc import Sequence
from pathlib import Path

from dotfiles import envfile
from dotfiles import generations
from dotfiles import paths
from dotfiles import settings
from dotfiles.plan import Plan
from dotfiles.plan import Stage
from dotfiles.privilege import Escalates
from dotfiles.refusal import Refusal
from dotfiles.resources import Change
from dotfiles.resources import Examined
from dotfiles.resources import Outcome
from dotfiles.resources import OutcomeStatus
from dotfiles.resources import Repair
from dotfiles.resources import Resource
from dotfiles.resources import Verdict
from dotfiles.session import Session
from dotfiles.symlinks import core
from dotfiles.symlinks import template

NAME = 'symlinks'

GENERATION_ITEM = 'generation'
"""The one item that stands for writing a generation and switching `~` to it."""

DEPLOY_BY_COPY = 'deploy_by_copy'
"""The profile boolean that copies the generation into `~` rather than linking it."""

FOREIGN_ADVICE = 'overwrite with: dotfiles symlinks apply --force'
MOVE_ASIDE_ADVICE = 'move it aside, then run: dotfiles symlinks apply'
DRIFT_ADVICE = 'copy the edit into its source and apply again, or run: dotfiles symlinks apply --discard-drift'


@dc.dataclass(frozen=True, slots=True)
class Observed:
    rows: tuple[generations.PlanRow, ...]
    deployed: Mapping[str, generations.Placed]
    """Each target the stack deploys, and which tree supplies its file."""

    differing: frozenset[str]
    """Each deployed target that applying would place again."""

    copying: bool
    force: bool
    discard_drift: bool = False
    orphans: tuple[Path, ...] = ()
    leaving: tuple[str, ...] = ()
    """Each target an earlier generation placed that the stack no longer deploys, which applying removes."""

    switching: tuple[int, int | None] | None = None
    """The kept generation `--generation` names and the current one, where the two differ."""

    unreadable: tuple[core.Unreadable, ...] = ()
    home: Path = dc.field(default_factory=Path.home)

    @property
    def summary(self) -> str:
        noun = 'copies' if self.copying else 'links'
        trees = len({placed.overlay for placed in self.deployed.values()})
        in_place = len(self.deployed) - len(self.differing & self.deployed.keys())
        return f'{in_place} of {len(self.deployed)} {noun} in place, from {trees} tree{"" if trees == 1 else "s"}'

    @property
    def inventory(self) -> tuple[Examined, ...]:
        stacked = tuple(
            Examined(row.subject, str(row.row), group=str(row.row))
            for row in self.rows
            if row.row in (generations.Row.REPLACE, generations.Row.SHADOWED)
        )
        each = tuple(Examined(f'~/{target}', f'from {placed.overlay}', group='deployed') for target, placed in self.deployed.items())
        return (*stacked, *each)


def box(session: Session, values: Mapping[str, str] | None = None) -> generations.Box:
    """This session's box, withholding each program's config where the plan does not install the program."""
    return generations.Box(
        session.profile,
        session.repo,
        session.home,
        generations.default_root(),
        values or {},
        withheld=withheld_config(session),
    )


def withheld_config(session: Session) -> frozenset[str]:
    """Each `config:` path of a program that no row in this box's plan installs.

    A program is matched by name, so a row in another section installing it, such as
    winget's `bat` beside cargo's, keeps its config deployed.
    """
    installed = {item.name for item in session.plan_before_entry_narrowing.items}
    return frozenset(
        path
        for rows in session.catalog.entries.values()
        for entry in rows
        if entry.config and entry.name not in installed
        for path in entry.config
    )


def valued_box(session: Session) -> tuple[generations.Box, generations.Stack]:
    """The box with a value for each name a deployed template fills, and its stack."""
    unvalued = box(session)
    built = generations.stack(unvalued)
    names: set[str] = set()
    for placed in built.deployed.values():
        if placed.rendered:
            try:
                names.update(template.placeholders(built.overlay(placed.overlay).path / placed.source))
            except OSError:
                continue
    return dc.replace(unvalued, values=machine_values(session, names, deploying=deployed_config(built))), built


CONFIG_TARGET = '.config/dotfiles/config.toml'


def deployed_config(built: generations.Stack) -> Path | None:
    """The `config.toml` this stack links into home, or None where no tree carries one."""
    placed = built.deployed.get(CONFIG_TARGET)
    return built.overlay(placed.overlay).path / placed.source if placed else None


def machine_values(session: Session, names: Iterable[str], *, deploying: Path | None = None) -> dict[str, str]:
    """This machine's answer to each name, from `~/.env` the way `env`'s check reads it, and never from this process's environment.

    A shared path's config rung reads the deployed `config.toml` first, because it
    is the machine's own. A fresh box has none until this stage links one. So on
    its first apply this stage reads `deploying`, which is the copy it will link
    there.
    """
    wanted = set(names)
    on_file = envfile.read(session.env_file)
    shared = [name for name in wanted if name in settings.SHARED_PATHS]
    resolved = settings.Resolved({})
    if shared:
        own = settings.config_file().is_file() or deploying is None
        resolved = settings.resolve_all(shared, settings.read_config(None if own else deploying))
    return {name: settings.answer(name, on_file, resolved) for name in wanted}


def orphaned_links(home: Path, trees: Sequence[Path], deployed: Collection[str]) -> core.Scan:
    """Broken links in `home` into base or an overlay, at a path that nothing deploys."""
    home = home.resolve()
    roots = [tree.resolve() for tree in trees]
    scanned = core.find_symlinks(home)
    found = []
    for link in scanned.found:
        if link.exists() or link.relative_to(home).as_posix() in deployed:
            continue
        target = core.resolve_broken_symlink(link)
        if target and any(target.is_relative_to(root) for root in roots):
            found.append(link)
    return core.Scan(tuple(found), scanned.skipped)


class SymlinksResource:
    name = NAME
    help = 'deployed config: base and each overlay, linked into $HOME through one generation'

    def observe(self, session: Session, plan: Plan) -> Observed:
        try:
            boxed, built = valued_box(session)
            rows = generations.plan(boxed, built)
            differing = generations.differing(boxed, built)
            record = generations.current_record(boxed.root)
            leaving = generations.dropped(boxed, record, generations.held_in_home(boxed, record), built.deployed.keys())
            now = generations.current(boxed.root)
            switching = (session.generation, now) if session.generation is not None and session.generation != now else None
        except Refusal as refused:
            raise Refusal(f'{refused}; {refused.advice}' if refused.advice else str(refused), code=refused.code) from refused
        copying = boxed.copying
        scanned = (
            core.Scan((), ()) if copying else orphaned_links(session.home, [overlay.path for overlay in built.overlays], built.deployed)
        )
        return Observed(
            rows=rows,
            deployed=built.deployed,
            differing=frozenset(differing),
            copying=copying,
            force=session.force,
            discard_drift=session.discard_drift,
            orphans=scanned.found,
            leaving=tuple(leaving),
            switching=switching,
            unreadable=scanned.skipped,
            home=session.home.resolve(),
        )

    def diff(self, plan: Plan, observed: Observed) -> tuple[Change, ...]:
        changes = [change for row in observed.rows if (change := row_change(row, observed)) is not None]
        if observed.switching is not None and all(change.item != GENERATION_ITEM for change in changes):
            wanted, now = observed.switching
            changes.append(
                Change(
                    NAME,
                    Stage.SYMLINKS,
                    GENERATION_ITEM,
                    Verdict.STALE,
                    repair=Repair.AUTOMATIC,
                    detail=f'switch ~ to generation {wanted}, from {now}',
                )
            )
        changes.extend(
            Change(
                NAME,
                Stage.SYMLINKS,
                str(path),
                Verdict.STALE,
                repair=Repair.AUTOMATIC,
                detail='points into base or an overlay at a file that no longer exists',
            )
            for path in observed.orphans
        )
        # `UNKNOWN` with `Repair.NONE`, which `Change.unmeasured` reads as no
        # evidence either way, because the orphan scan could not read these directories.
        changes.extend(
            Change(
                NAME,
                Stage.SYMLINKS,
                str(paths.under_home(unread.path)),
                Verdict.UNKNOWN,
                repair=Repair.NONE,
                detail=f'not scanned for orphans ({unread.strerror})',
            )
            for unread in observed.unreadable
        )
        return tuple(changes)

    def perform(self, session: Session, change: Change, privilege: Escalates) -> Outcome:
        return self.perform_batch(session, [change], privilege)[0]

    def perform_batch(self, session: Session, changes: Sequence[Change], privilege: Escalates) -> list[Outcome]:
        """Write one generation and switch `~` to it for every change but an orphan, then prune each orphan.

        The orphans go after the switch, so a link that the new generation now
        deploys is the generation's rather than a removal.
        """
        switching = [change for change in changes if not orphan(change)]
        outcomes: dict[int, Outcome] = {}
        if switching:
            outcomes.update(zip(map(id, switching), switched(session, switching), strict=True))
        for change in changes:
            if orphan(change):
                outcomes[id(change)] = prune(change, Path(change.item))
        return [outcomes[id(change)] for change in changes]


def row_change(row: generations.PlanRow, observed: Observed) -> Change | None:
    """Turn one plan row into a finding, or into None where the row describes the stack."""
    match row.row:
        case generations.Row.CHANGE | generations.Row.PARTLY_APPLIED:
            return Change(NAME, Stage.SYMLINKS, GENERATION_ITEM, Verdict.STALE, repair=Repair.AUTOMATIC, detail=f'{row.row}: {row.subject}')
        case generations.Row.DRIFT:
            if observed.discard_drift:
                return Change(
                    NAME,
                    Stage.SYMLINKS,
                    str(row.target),
                    Verdict.STALE,
                    repair=Repair.AUTOMATIC,
                    detail=f'{row.subject}; replaced under --discard-drift',
                )
            return Change(
                NAME,
                Stage.SYMLINKS,
                str(row.target),
                Verdict.STALE,
                repair=Repair.BY_HAND,
                detail=f'{row.subject}; {row.detail}',
                advice=DRIFT_ADVICE,
            )
        case generations.Row.FOREIGN:
            forcible = row.detail != generations.DIRECTORY.why and row.detail != generations.UNRENDERED_FILE.why
            if observed.force and forcible:
                return Change(
                    NAME, Stage.SYMLINKS, str(row.target), Verdict.STALE, repair=Repair.AUTOMATIC, detail='replaced under --force'
                )
            advice = FOREIGN_ADVICE if forcible else MOVE_ASIDE_ADVICE
            return Change(NAME, Stage.SYMLINKS, str(row.target), Verdict.STALE, repair=Repair.BY_HAND, detail=row.detail, advice=advice)
        case generations.Row.REPLACE | generations.Row.SHADOWED:
            return None


def orphan(change: Change) -> bool:
    return Path(change.item).is_absolute()


def switched(session: Session, changes: Sequence[Change]) -> list[Outcome]:
    """One generation applied for every change given, each change answered by what that apply did."""
    try:
        boxed, _ = valued_box(session)
        if session.held is not None:
            applied = apply_held(session, boxed, session.held)
        else:
            with generations.apply_lock(boxed.root) as held:
                applied = apply_held(session, boxed, held)
    except generations.Drifted as drifted:
        return [Outcome(change, OutcomeStatus.REFUSED, f'{drifted}; {DRIFT_ADVICE}') for change in changes]
    except Refusal as refused:
        said = f'{refused}; {refused.advice}' if refused.advice else str(refused)
        return [Outcome(change, OutcomeStatus.FAILED, said) for change in changes]
    refused_at = dict(applied.refused)
    failed_at = dict(applied.failed)
    told = applied_sentence(applied)
    outcomes = []
    for change in changes:
        if change.item in failed_at:
            outcomes.append(Outcome(change, OutcomeStatus.FAILED, failed_at[change.item]))
        elif change.item in refused_at:
            outcomes.append(Outcome(change, OutcomeStatus.REFUSED, refused_at[change.item]))
        elif change.item == GENERATION_ITEM and applied.failed:
            outcomes.append(Outcome(change, OutcomeStatus.FAILED, f'{told}; {"; ".join(f"~/{t}: {why}" for t, why in applied.failed)}'))
        else:
            outcomes.append(Outcome(change, OutcomeStatus.DONE, told))
    return outcomes


def apply_held(session: Session, boxed: generations.Box, held: generations.HeldLock) -> generations.Applied:
    return generations.apply(boxed, held, discard_drift=session.discard_drift, force=session.force, generation=session.generation)


def applied_sentence(applied: generations.Applied) -> str:
    was = f' from {applied.previous}' if applied.previous is not None else ''
    made = 'wrote' if applied.written else 'took kept'
    said = f'{made} generation {applied.generation}, switched{was}; placed {len(applied.placed)}, removed {len(applied.removed)}'
    return said if applied.current else f'{said}; the copy pass stopped before current named it'


def prune(change: Change, target: Path) -> Outcome:
    try:
        target.unlink()
    except FileNotFoundError:
        return Outcome(change, OutcomeStatus.DONE, 'already gone')
    except OSError as problem:
        return Outcome(change, OutcomeStatus.FAILED, str(problem))
    return Outcome(change, OutcomeStatus.DONE, f'removed {target}')


RESOURCE: Resource[Session, Observed] = SymlinksResource()
