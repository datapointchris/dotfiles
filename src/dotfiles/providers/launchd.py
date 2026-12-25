"""launchd's half of a supervised job: where the file goes, and how it is reloaded.

Three callers declare different jobs — `providers/periodic_job.py` a periodic run,
`providers/ghrelease.py` a release's daemon, `providers/user_services.py` a command
kept running — and they agree on every mechanical detail, because none of it was
any one's choice. The directory launchd reads,
plistlib on both sides of the comparison, and booting out before bootstrapping are
facts about launchd, so they are owned once rather than restated per caller.

What is *not* here is the job itself. A schedule's `StartInterval` and a daemon's
`KeepAlive` are what each caller is declaring, so each builds its own dict and hands
it to `serialize`.
"""

from __future__ import annotations

import os
import plistlib
import shutil
import time
from pathlib import Path
from typing import Any

from dotfiles import processes
from dotfiles.processes import Completed
from dotfiles.processes import Output

__all__ = ['agent_path', 'available', 'loaded', 'reload', 'serialize']

# Twice the `exit timeout = 5` that `launchctl print` reported for every dotfiles agent on macOS 27,
# 2026-12-25: launchd sends SIGKILL at five seconds, and the rest covers its teardown after.
BOOTOUT_WAIT_SECONDS = 10
POLL_SECONDS = 0.25


def available() -> bool:
    """Whether launchd can be asked, which is the platform test worth making.

    The question is never "is this a Mac" but "is there a launchd here", and a
    machine where there is not owes no agent.
    """
    return shutil.which('launchctl') is not None


def agent_path(label: str) -> Path:
    """Where launchd reads a per-user job, which is not an XDG path.

    systemd honors `XDG_CONFIG_HOME`; launchd reads this directory and nowhere
    else. Resolving the variable here would write the plist somewhere launchd
    never looks, on a Mac that happens to set it.
    """
    return Path.home() / 'Library' / 'LaunchAgents' / f'{label}.plist'


def serialize(job: dict[str, Any]) -> bytes:
    """The job as launchd reads it, serialized rather than written out as XML.

    A hand-written plist is XML to escape correctly forever, and comparing one
    means comparing text whose whitespace launchd does not care about but a diff
    does. Serializing the same dict on both sides is what makes an observation an
    exact answer.
    """
    return plistlib.dumps(job)


def loaded(label: str) -> bool:
    """Whether launchd currently holds this job."""
    return processes.run(['launchctl', 'print', f'{domain()}/{label}'], output=Output.QUIET).ok


def bootout(label: str) -> Completed:
    """Take the job out of launchd, for a machine that does not declare it.

    The caller reports a failure here. `reload` ignores one, because a bootout of a
    job that launchd does not hold is its ordinary case.
    """
    return processes.run(['launchctl', 'bootout', f'{domain()}/{label}'], output=Output.QUIET)


def reload(label: str) -> Completed:
    """Boot the job out and back in, because `bootstrap` refuses a loaded label.

    Without the bootout, a job whose plist changed keeps the definition launchd
    already holds and the command reports success — so an interval or an argument
    that moved in this repo never takes.

    `bootout` returns once it has sent SIGTERM, and launchd holds the label until the
    process exits. A `bootstrap` inside that window fails with `5: Input/output error`,
    so the wait for the label to leave sits between the two.
    """
    bootout = ['launchctl', 'bootout', f'{domain()}/{label}']
    processes.run(bootout, output=Output.QUIET)
    if not released(label):
        held = f'launchd still held {label} {BOOTOUT_WAIT_SECONDS}s after its bootout'
        return Completed(command=tuple(bootout), returncode=processes.TIMED_OUT, transcript=held)
    return processes.run(['launchctl', 'bootstrap', domain(), str(agent_path(label))], output=Output.QUIET)


def released(label: str) -> bool:
    """Whether launchd let go of the job within `BOOTOUT_WAIT_SECONDS`."""
    deadline = time.monotonic() + BOOTOUT_WAIT_SECONDS
    while loaded(label):
        if time.monotonic() >= deadline:
            return False
        time.sleep(POLL_SECONDS)
    return True


def domain() -> str:
    return f'gui/{os.getuid()}'
