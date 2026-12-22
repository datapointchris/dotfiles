"""Two seams an apply runs through that the suite otherwise drives only from above.

A group of items whose provider answers nothing looks like a converged machine. A `df` whose
output shape moved stops naming the mount, and reports the sentence it would have reported
anyway.
"""

from __future__ import annotations

import dataclasses as dc
from pathlib import Path

import pytest
from spies import install_spy

from dotfiles import diagnose
from dotfiles import registry
from dotfiles.context import MachineContext
from dotfiles.plan import DesiredItem
from dotfiles.plan import Precondition
from dotfiles.plan import Reason
from dotfiles.plan import Stage
from dotfiles.privilege import Escalates
from dotfiles.privilege import Privilege
from dotfiles.resources import Change
from dotfiles.resources import Outcome
from dotfiles.resources import OutcomeStatus
from dotfiles.resources import Repair
from dotfiles.resources import Verdict
from dotfiles.session import Session

# ─────────────────────────────────────────────────────────────────────────────
# registry: the default install path, which every non-batching provider takes
# ─────────────────────────────────────────────────────────────────────────────


@dc.dataclass(frozen=True)
class Recording(registry.Provider):
    """A provider that installs nothing and remembers which items reached it.

    A subclass, so it inherits the `install_all` under test instead of standing in for it.
    """

    seen: list[str] = dc.field(default_factory=list)

    def install(self, session: MachineContext, change: Change, item: DesiredItem, privilege: Escalates) -> Outcome:
        self.seen.append(item.name)
        return Outcome(change, OutcomeStatus.DONE, '')


def wanted(name: str, *, provider: str = 'stub', declared: bool = True) -> Change:
    """A change to install `name`. An undeclared one carries no item, as the plan leaves it."""
    item = DesiredItem(
        section='system_packages',
        provider=provider,
        resource='packages',
        stage=Stage.SYSTEM,
        name=name,
        executable='',
        evidence_path='',
        precondition=Precondition.NONE,
        entry=None,
        reason=Reason('system_packages', 'test'),
    )
    desired = item if declared else None
    return Change('packages', Stage.SYSTEM, item.address, Verdict.MISSING, repair=Repair.AUTOMATIC, desired=desired)


def test_a_group_is_installed_in_order_past_an_item_nothing_declares_any_more(unprivileged: Privilege) -> None:
    """The engine pairs outcomes with changes by position, so an answer out of order names the
    wrong item in every row. Installing the retracted one would put a package back on a
    machine that just stopped asking for it."""
    provider = Recording(name='stub', resource='packages', stage=Stage.SYSTEM)
    changes = [wanted('ripgrep'), wanted('retracted', declared=False), wanted('bat')]

    outcomes = provider.install_all(Session(), changes, unprivileged)

    assert provider.seen == ['ripgrep', 'bat']
    assert [outcome.change for outcome in outcomes] == changes
    assert [outcome.status for outcome in outcomes] == [OutcomeStatus.DONE, OutcomeStatus.REFUSED, OutcomeStatus.DONE]


def test_a_provider_that_plans_items_and_cannot_repair_them_raises(unprivileged: Privilege) -> None:
    """A mechanism the walk would silently decline to run has to be a loud failure, which
    `engine._act` turns into a Refusal naming the provider."""
    described = registry.Provider(name='described', resource='packages', stage=Stage.SYSTEM)

    with pytest.raises(NotImplementedError):
        registry.install_one(described, Session(), wanted('ripgrep', provider='described'), unprivileged)


def test_a_group_the_registry_cannot_route_is_answered_per_change(unprivileged: Privilege) -> None:
    """The provider is read off the first change, so a group that has none, one retracted, or
    one this checkout does not carry is an index or a lookup away from ending the walk."""
    changes = [wanted('retracted', declared=False), wanted('ripgrep', provider='no-such-provider')]

    for group in (changes, changes[1:], []):
        outcomes = registry.install_all(Session(), group, unprivileged)

        assert [(outcome.change, outcome.status) for outcome in outcomes] == [(change, OutcomeStatus.REFUSED) for change in group]


# ─────────────────────────────────────────────────────────────────────────────
# diagnose: a full filesystem, and which one is the useful half
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ('said', 'code', 'could_not_ask'),
    [
        pytest.param('Mounted on Avail\n/mnt/data 12K\n', 0, '', id='as-asked'),
        pytest.param('Filesystem Size Avail Use% Mounted on\n/dev/sda2 100G 12K 100% /mnt/data\n', 0, 'size', id='its-own-table'),
        pytest.param('', 0, 'size', id='nothing'),
        pytest.param('df: unrecognized option\n', 1, 'exited 1', id='refused'),
        pytest.param(None, 0, 'installed here', id='no-df'),
    ],
)
def test_a_full_filesystem_is_named_when_df_answers_in_the_shape_it_was_asked_for(
    home: Path, fake_bin: Path, tmp_path: Path, said: str | None, code: int, could_not_ask: str
) -> None:
    """Which filesystem filled up is the actionable half, since `~`, `/nix` and a Docker volume
    are cleared in different ways. A busybox `df` ignores `--output` and exits clean, and the
    cause then reads word for word as it does where `df` failed. `unavailable` is what says that
    nothing was measured."""
    if said is not None:
        install_spy(fake_bin, tmp_path / 'argv', name='df', said=said, code=code)

    found = diagnose.no_space(tmp_path / 'ntfy')

    assert found.cause
    assert ('/mnt/data' in found.cause, '12K' in found.cause) == (not could_not_ask, not could_not_ask)
    assert len(found.unavailable) == bool(could_not_ask)
    assert all('df' in asked and asked.rstrip().endswith(could_not_ask) for asked in found.unavailable)
