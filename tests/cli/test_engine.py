"""The one walk: what it yields, and what it does when a resource cannot answer.

The isolation property is the reason the engine owns the `try` rather than the
generator owning it. A resource that raises must not end the stream, because the
readers downstream — the run record especially — would then record a partial walk
as a whole one, and "one checker crashed" would be indistinguishable from "there
was nothing after this".

What a selector does to a run is `tests/matrix/test_composite.py`, through the CLI.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from dotfiles import engine
from dotfiles import registry
from dotfiles.event import Event
from dotfiles.event import Refusal
from dotfiles.event import Summary
from dotfiles.plan import Stage
from dotfiles.privilege import Privilege
from dotfiles.resources import Change
from dotfiles.resources import Outcome
from dotfiles.resources import Repair
from dotfiles.resources import Verdict
from dotfiles.session import Session


def change(item: str, resource: str = 'packages', stage: Stage = Stage.TOOLS) -> Change:
    return Change(resource, stage, item, Verdict.MISSING, repair=Repair.AUTOMATIC, detail='not installed')


@pytest.fixture
def session(tmp_path: Path) -> Session:
    """A desk with every system package and the development tool set, so each stage has rows."""
    profile = tmp_path / 'profile.yml'
    profile.write_text('schema_version: 1\nmachine: box\nplatform: archlinux\nsystem_packages: true\ntool_sets: [software-development]\n')
    return Session(profile_path=profile)


def test_no_two_resources_share_a_stage() -> None:
    """The precondition for sorting a walk on the stage alone.

    Two resources at one stage would make the order between them a tie-break
    nobody declared, decided by whichever happened to be measured first. Stage
    numbers exist to state that order rather than let it fall out of the walk.
    """
    owners: dict[Stage, set[str]] = {}
    for provider in registry.PROVIDERS:
        for stage in provider.stages:
            owners.setdefault(stage, set()).add(provider.resource)

    for resource, stage in engine.UNPROVIDED_STAGES.items():
        owners.setdefault(stage, set()).add(resource)

    shared = {stage: sorted(names) for stage, names in owners.items() if len(names) > 1}
    assert not shared, f'these stages are claimed by more than one resource: {shared}'


def test_the_walk_announces_each_resource_and_outlives_one_it_cannot_measure(session: Session, fake_resource: Callable[..., Any]) -> None:
    """Announced before the measurement, so a long silence and a crash both have a
    name on them. Without the `try` the stream ends at the first failure, and every
    resource after it vanishes from the report."""
    fake_resource('packages', raises=RuntimeError('pacman is not installed'))
    fake_resource('symlinks', change('~/.zshrc', 'symlinks', Stage.SYMLINKS))

    events = list(engine.assess(session, engine.Selection.of('packages', 'symlinks')))

    assert [(event.resource, type(event.payload).__name__) for event in events] == [
        ('packages', 'Started'),
        ('packages', 'Refusal'),
        ('symlinks', 'Started'),
        ('symlinks', 'Change'),
        ('symlinks', 'Summary'),
    ]
    assert events[1].payload == Refusal('packages could not be examined: pacman is not installed')
    assert events[-1].payload == Summary('symlinks examined')


# ─────────────────────────────────────────────────────────────────────────────
# Acting on what was decided
# ─────────────────────────────────────────────────────────────────────────────


def test_work_happens_in_stage_order_rather_than_in_walk_order() -> None:
    """The two orders differ, and the difference is a real dependency chain.

    `assess` groups by resource because that is how the rows are read. The node
    toolchain is therefore measured with the rest of `toolchains`, and has to be
    *installed* between the cargo packages that ship fnm and the npm globals
    resolved against what it pins — which is a position no ordering of resource
    names can give it.
    """
    walked = [
        change('fnm', 'packages', Stage.TOOLS),
        change('typescript-language-server', 'packages', Stage.NODE_TOOLS),
        change('node', 'toolchains', Stage.NODE),
    ]

    groups = engine.batches(Event(one.resource, one) for one in walked)

    assert [[event.item for event in group] for group in groups] == [['fnm'], ['node'], ['typescript-language-server']]


def test_one_item_failing_does_not_abandon_the_rest(session: Session, fake_resource: Callable[..., Any]) -> None:
    """Isolation belongs to the engine here too. Without it a run stops silently
    part-way and the record says nothing about the half that never ran."""
    packages = fake_resource('packages', change('a'), change('boom'), change('c'), fails_on='boom')
    planned = list(engine.assess(session, engine.Selection.of('packages')))

    payloads = [event.payload for event in engine.execute(session, planned, Privilege(offer=False))]

    assert packages.performed == ['a', 'c']
    assert [type(payload) for payload in payloads] == [Outcome, Refusal, Outcome]


def test_a_batched_resource_repairs_its_run_in_one_transaction(session: Session, fake_resource: Callable[..., Any]) -> None:
    """94 declared packages is one `pacman -S`, one dependency resolution and one
    authorization. `pacman -S a b c` either happens or it does not, so a refused
    transaction takes its whole group, and one duration covers it. A lone change
    keeps the per-item path."""
    env = fake_resource('env', change('~/.env', 'env', Stage.ENVIRONMENT), batched=True)
    system = fake_resource('system', *(change(item, 'system', Stage.SYSTEM) for item in 'abc'), batched=True)
    plugins = fake_resource('plugins', *(change(item, 'plugins', Stage.TMUX_PLUGINS) for item in 'xy'), batched=True, fails_on='y')
    planned = list(engine.assess(session, engine.Selection.of('env', 'system', 'plugins')))

    acted = list(engine.execute(session, planned, Privilege(offer=False)))

    assert (env.performed, env.transactions) == (['~/.env'], [])
    assert (system.performed, system.transactions) == ([], [['a', 'b', 'c']])
    assert [event.timing is not None for event in acted if event.resource == 'system'] == [True, False, False]
    assert [event.payload for event in acted if event.resource == 'plugins'] == [
        Refusal('x: the transaction was refused'),
        Refusal('y: the transaction was refused'),
    ]
    assert plugins.performed == []


def test_measuring_again_returns_only_new_work_at_its_own_stage(session: Session, fake_resource: Callable[..., Any]) -> None:
    """Additive: a finding `apply` cannot act on stays as the first measurement left
    it, rather than being re-decided by a read that skipped the network. A stage
    whose rows were all planned is not measured, because `perform` re-checks each
    one live and a fresh machine plans nearly every row it declares."""
    packages = fake_resource(
        'packages',
        change('now-missing'),
        change('planned'),
        Change('packages', Stage.TOOLS, 'by-hand', Verdict.MISSING, repair=Repair.BY_HAND, advice='install it by hand'),
        change('later', stage=Stage.NODE_TOOLS),
    )
    everything = engine.Selection.everything()

    again = engine.remeasure(session, everything, Stage.TOOLS, [Event('packages', change('planned'))])

    assert [event.item for event in again] == ['now-missing']
    assert packages.measured == 1

    rows = [Event('packages', change(item.address)) for item in session.plan.for_stage(Stage.TOOLS)]
    assert rows
    assert engine.remeasure(session, everything, Stage.TOOLS, rows) == []
    assert packages.measured == 1


# ─────────────────────────────────────────────────────────────────────────────
# Selection: an address is a provider, not only a resource
# ─────────────────────────────────────────────────────────────────────────────


def test_narrowing_one_resource_leaves_every_other_resources_items_alone(session: Session) -> None:
    """The subtlety that makes this per-resource. `toolchains` decides it needs the
    Go runtime because the plan contains `go_tools` items, so narrowing the plan
    globally by `--skip packages/go` would silently stop planning Go — a resource
    the caller never named."""
    narrowed = engine.Selection.excluding(['packages/go']).plan_for('plugins', session.plan)

    assert narrowed.for_section('go_tools') == session.plan.for_section('go_tools')


def test_a_skip_a_ceiling_and_an_owner_all_hold_at_once() -> None:
    """They arrive from three flags and answer different questions, so a caller
    giving all three means the intersection. A narrowing that rebuilds the
    selection drops whatever it was not written to know about, and
    `--owner X --through Y` then converges the whole machine."""
    skipped = engine.Selection.excluding(['packages', 'plugins/tpm'])

    narrowed = skipped.capped_at(Stage.SYMLINKS).narrowed_to(frozenset({'go', 'tpm', 'shell-plugin'}))

    assert narrowed.resources == ('plugins',)
    assert narrowed.providers is not None
    assert 'tpm' not in narrowed.providers
    assert 'shell-plugin' in narrowed.providers
    assert narrowed.through is Stage.SYMLINKS


def test_every_stage_is_spellable_by_the_name_that_gets_printed() -> None:
    """`profile show` groups by `stage.name.lower()` and the run records store it,
    so the names were an output vocabulary with nothing accepting one."""
    for stage in Stage:
        assert engine.stage_named(stage.name.lower()) is stage
        assert engine.stage_named(stage.name.upper()) is stage
