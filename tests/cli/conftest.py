"""What the tests in this directory share: a runs directory to read, and fake resources to walk.

`runs.latest_event_log` narrows on `paths.machine_id()` and `runlogs.stream` files
under `runlogs.MACHINE`, so a lookup finds nothing unless the two agree. The
files that need them get both from one place rather than each answering half.
"""

from __future__ import annotations

import socket
import sys
import time
from collections.abc import Callable
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from runlogs import MACHINE

from dotfiles import engine
from dotfiles import paths
from dotfiles import vocabulary
from dotfiles.plan import Plan
from dotfiles.resources import Change
from dotfiles.resources import Outcome
from dotfiles.resources import OutcomeStatus
from dotfiles.session import Session


@pytest.fixture
def runs_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Where `$XDG_STATE_HOME` puts run records, with the hostname answered.

    The variable and the hostname are the two inputs that `paths` derives the runs
    directory and the status file from, so setting them moves both.
    """
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'state'))
    monkeypatch.setattr(socket, 'gethostname', lambda: MACHINE)
    paths.runs_dir().mkdir(parents=True)
    return paths.runs_dir()


class FakeResource:
    """A resource that finds the changes a test gives it, and keeps what the real walk asked of it."""

    def __init__(
        self,
        address: str,
        *changes: Change,
        later: tuple[Change, ...] | None = None,
        raises: Exception | None = None,
        takes: float = 0.0,
        status: OutcomeStatus = OutcomeStatus.DONE,
        fails_on: str = '',
        says: str = '',
    ) -> None:
        self.help = address
        self.measured = 0
        self.performed: list[str] = []
        self.address = address
        self.changes = changes
        self.later = changes if later is None else later
        self.raises = raises
        self.takes = takes
        self.status = status
        self.fails_on = fails_on
        self.says = says

    def observe(self, session: Session, plan: Plan) -> SimpleNamespace:
        self.measured += 1
        time.sleep(self.takes)
        if self.raises is not None:
            raise self.raises
        return SimpleNamespace(summary=f'{self.address} examined', inventory=())

    def diff(self, plan: Plan, observed: object) -> tuple[Change, ...]:
        return self.changes if self.measured == 1 else self.later

    def perform(self, session: Session, change: Change, privilege: object) -> Outcome:
        if change.item == self.fails_on:
            raise RuntimeError('the disk went away')
        if self.says:
            print(self.says, file=sys.stderr)
        self.performed.append(change.item)
        return Outcome(change, self.status, f'{self.status} {change.item}')


class FakeBatchedResource(FakeResource):
    """The same, declaring itself `Batched`, with each transaction's items kept together."""

    def __init__(self, address: str, *changes: Change, **behavior: Any) -> None:
        super().__init__(address, *changes, **behavior)
        self.transactions: list[list[str]] = []

    def perform_batch(self, session: Session, changes: Sequence[Change], privilege: object) -> list[Outcome]:
        self.transactions.append([change.item for change in changes])
        if self.fails_on in self.transactions[-1]:
            raise RuntimeError('the transaction was refused')
        return [Outcome(change, self.status, f'{self.status} {change.item}') for change in changes]


@pytest.fixture
def fake_resource(monkeypatch: pytest.MonkeyPatch) -> Callable[..., Any]:
    """Put a fake at one address, `fake_resource('packages', change)`, and get it back to read.

    Every address holds a converged fake until a test names it, so the real walk
    runs end to end and measures nothing on this machine. `later` is what each
    measurement after the first finds, and `batched=True` declares it `Batched`.
    """
    walked = {address: FakeResource(address) for address in vocabulary.RESOURCES}
    monkeypatch.setattr(engine, 'resources', lambda: walked)

    def stand_in(address: str, *changes: Change, batched: bool = False, **behavior: Any) -> FakeResource:
        walked[address] = (FakeBatchedResource if batched else FakeResource)(address, *changes, **behavior)
        return walked[address]

    return stand_in
