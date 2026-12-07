"""Everything a command needs about this run, built once and passed down.

The declaration is read once per process here rather than once per question. The
files it reads are loaded lazily, because most invocations — `--help`,
`report latest`, `repo path` — never ask about a machine at all, and parsing
`packages.yml` costs 78ms of a run that was going to print one line.

Interactivity is a field rather than a probe, so terminal detection is injected and
never monkeypatched: a test that wants a non-interactive run builds
a Session that says so.
"""

from __future__ import annotations

import dataclasses as dc
import functools
import os
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING

from dotfiles import catalog as catalogs
from dotfiles import checkout
from dotfiles import envfile
from dotfiles import evidence
from dotfiles import generations
from dotfiles import machine as machines
from dotfiles import paths
from dotfiles import plan as planning
from dotfiles import profile as profiles
from dotfiles import resolve as resolver
from dotfiles import routing
from dotfiles.output import warn
from dotfiles.refusal import Refusal
from dotfiles.vocabulary import ExitCode

if TYPE_CHECKING:
    from dotfiles import evidence


class RetirementStep(StrEnum):
    """The step a `MachineRetired` refusal prints, which depends on whether the profile is written yet."""

    WRITE_THE_PROFILE = 'write-the-profile'
    REMOVE_THE_EXPORT = 'remove-the-export'


class MachineRetired(Refusal):
    """`MACHINE` is still set, in the environment or `~/.env`, while a profile is what says what the box is.

    Refused rather than ignored, per `configuration.md` § "A retired environment
    variable that picked a target is refused while it is still set": a box still
    setting it was configured for the manifest it named, and an engine reading
    the profile instead would change what the box converges to without a word.
    """

    code = ExitCode.USAGE

    def __init__(self, message: str, *, advice: str, step: RetirementStep) -> None:
        super().__init__(message, advice=advice)
        self.step = step


LAST_MANIFESTS_FALLBACK = '<the last commit holding install/manifests/>'


def declared_machine(home: Path | None = None) -> str:
    """What `~/.env` says `MACHINE` is, or '' where it says nothing.

    The file, not only the environment: a systemd timer and a bare `docker exec`
    inherit no `~/.env`, and the refusal has to reach them too.
    """
    try:
        return envfile.read((home or Path.home()) / '.env').get('MACHINE', '')
    except OSError:
        return ''


def last_manifests_commit(repo: Path) -> str:
    """The last commit that holds `install/manifests/`, read from the checkout's history, or a placeholder where it has none."""
    removed = checkout.git(repo, 'rev-list', '-1', 'HEAD', '--', 'install/manifests')
    if removed.returncode != 0 or not removed.stdout.strip():
        return LAST_MANIFESTS_FALLBACK
    held = checkout.git(repo, 'rev-parse', '--short=12', f'{removed.stdout.strip()}^')
    return held.stdout.strip() if held.returncode == 0 and held.stdout.strip() else LAST_MANIFESTS_FALLBACK


def refuse_retired_machine(profile_path: Path, repo: Path, home: Path | None = None) -> None:
    """Refuse while `MACHINE` is set, printing the step that ends it.

    With no profile yet, the step writes one from the manifest `MACHINE` names, as
    the last commit holding the manifests has it, with the box's local overlay.
    With a profile already written, the shell still exports the old value from
    `~/.env`, and rewriting the profile there would be wrong.

    A value only inherited from a parent, such as a tmux server started before
    `~/.env` dropped it, warns instead where it names the profile's own machine.
    Ignoring it then sends the run nowhere the profile would not.
    """
    exported = declared_machine(home)
    named = os.environ.get('MACHINE') or exported
    if not named:
        return
    where = 'the environment' if os.environ.get('MACHINE') else '~/.env'
    end_it = _how_to_end_machine(exported)
    if profile_path.is_file():
        if not exported and named == _profile_machine(profile_path):
            warn(f'MACHINE={named} is inherited and matches {paths.under_home(profile_path)}, so this run goes on. To clear it: {end_it}')
            return
        raise MachineRetired(
            f'MACHINE={named} is set in {where}, and {paths.under_home(profile_path)} now says what this box is',
            advice=end_it,
            step=RetirementStep.REMOVE_THE_EXPORT,
        )
    commit = last_manifests_commit(repo)
    shown = paths.under_home(repo)
    raise MachineRetired(
        f'MACHINE={named} is set in {where}, and dotfiles reads what this box is from {paths.under_home(profile_path)}, which is absent',
        advice=(
            f'write the profile from the manifest MACHINE names: git -C {shown} show {commit}:install/manifests/{named}.yml '
            f'| dotfiles profile init --from-manifest - --local-overlay-from {commit}. Then {end_it}'
        ),
        step=RetirementStep.WRITE_THE_PROFILE,
    )


def _profile_machine(profile_path: Path) -> str:
    """The profile's `machine:`, or '' where the profile cannot be read, so the refusal stands."""
    try:
        return profiles.load(profile_path).machine
    except profiles.ProfileError:
        return ''


def _how_to_end_machine(exported: str) -> str:
    """The step that stops `MACHINE` reaching later runs, from where this box still holds it."""
    if exported:
        return "unset MACHINE, and delete its export line from ~/.env: perl -i -ne 'print unless /^export MACHINE=/' ~/.env"
    step = 'unset MACHINE. ~/.env no longer exports it, so a process started before that edit passed it to this shell'
    if os.environ.get('TMUX'):
        step += '. Stop new tmux panes inheriting it: tmux set-environment -g -u MACHINE'
    return step


def machine_or_this_machine(named: str | None = None) -> str:
    """The name a closing line opens with: the profile's machine, or `this machine` where none can be read.

    A closing line is printed after the work, so it never refuses for want of a name.
    """
    if named:
        return named
    try:
        return profiles.load().machine
    except profiles.ProfileError:
        return 'this machine'


@dc.dataclass(frozen=True)
class Session:
    """One invocation's world.

    Not slotted, because the three lazy readers below are `functools.cached_property`
    and that needs a `__dict__` to cache into.
    """

    profile_path: Path | None = None
    """The profile this run reads, or None for `profile.default_path()`."""

    repo: Path = paths.REPO_ROOT
    home: Path = dc.field(default_factory=Path.home)
    interactive: bool = False
    as_json: bool = False
    offline: bool = False
    owner: str | None = None
    refresh: bool = False
    """Whether this run spends the network on being current.

    Every verb a person invokes sets it, since each asks a question a stale figure
    gets wrong. `--cached` reaches the False default, for a box that is rate-limited
    or has no route out; `--offline` resolves here too via `commands.currency`.

    **It buys three reads, not one**: GitHub per declared release, a fetch per
    plugin clone, and every manager in `syspkg.NETWORKED`.
    `docs/learnings/finding-where-a-slow-run-went.md` attributes a slow run between
    them.
    """

    force: bool = False
    """Authorization to destroy what this repo did not create, to converge over it.

    Not a switch between reading and writing — `check` never writes whatever this
    says. It is the deliberate answer to a refusal, and there are two:

    - a file under `$HOME` this repo did not put there, replaced by the symlink
      that belongs at its path, for adopting a machine that already had dotfiles
      of its own;
    - a **system package** a declared release supersedes, removed by its own
      manager so the release can take the name, because the two ship one daemon
      between them and a machine running both is worse than a machine running
      either.

    **The second is narrowed by declaration rather than by this flag**: only a
    `Blocker` carrying an `under_force` command is cleared, which is a superseded
    *release*. A superseded system package refuses whatever this says.
    """

    entries: frozenset[str] = frozenset()
    """Entry names this run is narrowed to, or empty for every one this machine declares.

    `--entry`, or `--package` on the `packages` noun, narrowing the plan as `owner`
    does, plus the prerequisites `resolve._named` keeps. Empty means unnarrowed,
    never a plan with nothing in it.

    Measured against the walk's `Selection` before anything runs, so a name outside
    the narrowing is a usage error rather than a converged verdict about a machine
    nothing looked at.
    """

    reinstall: bool = False
    """Install again whatever measuring concludes, for everything this run covers.

    A boolean, never a set of names: scope is `--entry`'s job, and scope is
    structural — the argument's presence selects it, never a flag.

    Bare it means everything the run covers, which is expensive rather than
    dangerous. Distinct from `force`, which authorizes destroying something
    *foreign* and decides nothing about what is installed in its place.
    """

    discard_drift: bool = False
    """Replace a generation that `~` edited through its links, keeping each edit in that generation until it is pruned."""

    generation: int | None = None
    """A kept generation to switch `~` to rather than writing one, which is the rollback."""

    remove_clone: bool = False
    """Remove `~/dotfiles` without asking once the first offline apply has switched `~`, for a run off a terminal."""

    held: generations.HeldLock | None = None
    """The apply lock, where this run writes a generation and holds the lock from measuring to the switch."""

    def holding(self, held: generations.HeldLock) -> Session:
        """This session holding the apply lock, carrying over everything it has already read."""
        fields = {field.name for field in dc.fields(self)}
        holding = dc.replace(self, held=held)
        holding.__dict__.update({name: value for name, value in self.__dict__.items() if name not in fields})
        return holding

    @classmethod
    def resolve(
        cls,
        profile_path: Path | None = None,
        owner: str | None = None,
        entries: frozenset[str] = frozenset(),
        *,
        offline: bool = False,
        refresh: bool = False,
        force: bool = False,
        reinstall: bool = False,
        discard_drift: bool = False,
        generation: int | None = None,
        remove_clone: bool = False,
    ) -> Session:
        """Read the profile that `--profile` names, else `~/.config/dotfiles/profile.yml`.

        **A set `MACHINE` is refused first**, in the environment or in `~/.env`,
        because a box still setting it was configured for a manifest.

        **The profile is read here, so a Session this returns has one.** Left
        lazy, `MachineError` surfaces from wherever the property is first touched
        — inside `survey`, past every handler, as a traceback and exit 1.

        **An offline run with no blocked hosts declared does not refresh.** Every
        host counts as blocked there, so there is no network to spend. With a
        declared list, `--offline` still refreshes, and each reader asks
        `routes` whether its own host answers. It is narrowed here rather than left
        to each caller because `refresh` reaches this door already decided:
        `commands.currency` returns the `MEASURES_UPSTREAM` default whenever nothing
        was typed. An `--offline --refresh` a person actually typed is refused by
        `commands.contradiction` long before this.

        Not in `__init__`: constructing a Session directly is the bootstrap and
        test affordance, and only the front door carries the guarantees. The four
        fields no caller passes — `repo`, `home`, `interactive`, `as_json` — are
        that affordance, and are set by naming the class.
        """
        chosen = profile_path or profiles.default_path()
        refuse_retired_machine(chosen, paths.REPO_ROOT)
        session = cls(
            profile_path=chosen,
            owner=owner,
            entries=entries,
            offline=offline,
            refresh=refresh,
            force=force,
            reinstall=reinstall,
            discard_drift=discard_drift,
            generation=generation,
            remove_clone=remove_clone,
        )
        _ = session.machine
        if refresh and session.routes.everything:
            narrowed = dc.replace(session, refresh=False)
            # `replace` builds a new instance with an empty cache. Neither the
            # profile nor the routes read from it depends on `refresh`, so both
            # carry over rather than being parsed a second time.
            narrowed.__dict__.update(profile=session.profile, machine=session.machine, routes=session.routes)
            return narrowed
        return session

    @functools.cached_property
    def catalog(self) -> catalogs.Catalog:
        return catalogs.load(self.repo / 'install' / 'packages.yml', overlays=self.overlays)

    @functools.cached_property
    def profile(self) -> profiles.Profile:
        return profiles.load(self.profile_path)

    @property
    def machine_name(self) -> str:
        """The profile's `machine:`, which names this box in its run records and bundle requests."""
        return self.profile.machine

    @functools.cached_property
    def machine(self) -> machines.Machine:
        return machines.load(self.profile, self.repo, source=self.profile_path or profiles.default_path(), home=self.home)

    @property
    def overlays(self) -> tuple[Path, ...]:
        """Each overlay the profile names, resolved, in its order."""
        return self.machine.overlays

    @functools.cached_property
    def plan(self) -> planning.Plan:
        return resolver.resolve(self.catalog, self.machine, owner=self.owner, entries=self.entries or None)

    @functools.cached_property
    def plan_before_entry_narrowing(self) -> planning.Plan:
        """The plan `--owner` leaves, which is every row a named entry could have meant.

        Resolved only to list the valid names when one is refused: `plan` has
        already dropped every row the name did not match.
        """
        if not self.entries:
            return self.plan
        return resolver.resolve(self.catalog, self.machine, owner=self.owner)

    @functools.cached_property
    def inventories(self) -> evidence.Inventories:
        """What the package managers report, shared by everything that asks.

        On the Session because more than one provider wants the same answer and
        each of them observes for itself: four providers over three managers used
        to mean four dicts built by whichever resource happened to own them.
        Asked lazily and cached per manager, so this costs nothing on a run that
        names no registry package.

        `evidence` is imported here rather than at module scope because it reaches
        the resource vocabulary, which reaches this file.
        """
        return evidence.Inventories(refresh=self.refresh)

    @functools.cached_property
    def routes(self) -> routing.Routes:
        """Which hosts this run treats as blocked, read once for every provider.

        From this machine's deployed config, or the copy its symlink stage deploys
        where the first apply has not deployed one yet.
        """
        return routing.read(offline=self.offline, declared_at=routing.stacked_copy(self.repo, self.overlays, self.machine.coordinates))

    @functools.cached_property
    def preconditions(self) -> planning.Preconditions:
        """Which preconditions this machine meets, answered once for the whole run.

        On the Session for the reason `inventories` is: more than one resource
        wants the same answer and each observes for itself. The `gh` half is the
        expensive one — `gh auth token` is 30ms against the two stats `have_amd_gpu`
        costs — and it was already being paid once per resource that asked.

        `evidence` is imported here rather than at module scope because it reaches
        the resource vocabulary, which reaches this file.
        """
        return evidence.measured_preconditions()

    @property
    def env_file(self) -> Path:
        return self.home / '.env'
