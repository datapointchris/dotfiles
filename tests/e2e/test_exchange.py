"""The exchange through the bundle service, at the rung below a machine install.

`test_machine.py` runs the whole trip and costs half an hour. Everything here
costs minutes and answers the questions that trip depends on: that the builder
serves the reference bundle service, that it refuses an unsigned call, and that one
`bundle request` rides a real `bundle serve` build to a staged bundle.

That split is the same one `test_container.py` exists for. A rig fault found
after a full install is a rig fault found forty minutes late.
"""

from __future__ import annotations

import json

import exchange
import pytest
from harness import Machine

pytestmark = pytest.mark.docker


def test_the_builder_has_what_it_needs_to_build(builder: Machine) -> None:
    """uv and the repo, which is all a build needs. Nothing installs here."""
    assert builder.succeeds('command -v uv')
    assert builder.succeeds(f'test -f {builder.environment.home}/dotfiles/install/packages.yml')


def test_the_builder_has_a_network(builder: Machine) -> None:
    """The half the offline machine cannot do for itself, and the reason there are
    two containers rather than one."""
    assert builder.succeeds('curl -sSf -o /dev/null https://api.github.com')


def test_the_service_refuses_a_call_that_carries_no_signature(builder: Machine) -> None:
    answered = builder.read(f"curl -s -o /dev/null -w '%{{http_code}}' {exchange.service_url(builder)}")

    assert answered == '401'


def test_network_check_reads_the_service_as_accepting_this_machine(builder: Machine) -> None:
    ran = builder.exec(f'{exchange.REPO_CLI} network check --json')
    reported = json.loads(ran.stdout or '{}')

    assert reported['bundle_service']['state'] == 'accepted', ran.stdout or ran.stderr


def test_a_request_rides_a_real_build_to_a_staged_bundle(builder: Machine) -> None:
    """One container plays both ends: its `bundle request` asks its own service,
    whose pod runs `bundle serve` and builds against the status the request carried."""
    answered = builder.exec(f'{exchange.REPO_CLI} bundle request --entry fzf')

    assert answered.returncode == 0, answered.stderr[-4000:]
    said = ' '.join(answered.stderr.split())
    assert 'the bundle service accepted request' in said
    assert 'and told the service' in said
    assert 'staged at' in said
