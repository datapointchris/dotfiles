"""The four system-configuration types: what each one reads, and what it writes.

Every observation is unprivileged, which is the whole reason this subsystem can be
*checked* at all. The reads are `getent group docker`, `systemctl is-enabled`,
`systemctl --user is-enabled`, `grep -q autologin` — none needs root. Interleaving
them with the writes would mean a password just to see the plan.

The `--user` read is the one that can fail to happen at all rather than answer.
It goes over the session bus, so a shell without one — non-interactive SSH is the
live case — cannot reach the manager, and that is reported UNKNOWN rather than as
drift.

Nothing here says `sudo`. A privileged write takes an authorized `Escalates` and
refuses without one, so a machine with no root still converges everything else and
says what it could not do.

**Whether a repair escalates is the row's own declaration.** `needs_root` is read
once, in `apply`, and it picks the `Escalation` the repair runs through — so the
number `plan` prints and the write it is a promise about come from one field
rather than from a field and a habit.
"""

from __future__ import annotations

import dataclasses as dc
import grp
import os
import pwd
import shutil
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

from dotfiles import catalog
from dotfiles.privilege import Escalates
from dotfiles.privilege import PrivilegeUnavailable
from dotfiles.privilege import refusal
from dotfiles.processes import Completed
from dotfiles.processes import Output
from dotfiles.processes import run
from dotfiles.providers import Kind
from dotfiles.providers import Result
from dotfiles.resources import Repair
from dotfiles.resources import Verdict

SYSTEMD_RUNTIME = Path('/run/systemd/system')
"""A running systemd, which `enable` does not need and `start` does.

`enable` and `is-enabled` only manage symlinks, so they answer correctly inside a
container. Anything about a unit *running* does not, and asserting it there would
report drift on every harness that has nothing wrong with it.
"""


@dc.dataclass(frozen=True, slots=True)
class State:
    """What one row turned out to be, and what a reader should be told about it."""

    verdict: Verdict
    detail: str = ''
    repair: Repair = Repair.AUTOMATIC
    # The command a reader runs, which a `Repair.BY_HAND` row must carry.
    advice: str = ''


def current_user() -> str:
    """Whose account this is, from the uid rather than from `$USER`.

    `$USER` is unset in every context without a login shell — `docker exec`, a
    systemd unit, cron — where `chsh -s zsh ""` then fails with `user "" does not
    exist`, which is how this was found.
    """
    return pwd.getpwuid(os.getuid()).pw_name


class Escalation(Protocol):
    """How one row's repairs reach the machine: as root, or as whoever asked.

    Two operations rather than one, because a file is the case where the two
    answers are not the same command with `sudo` dropped — see `AsThisUser.write`.
    The four repairs below take one of these and none of them asks which it got:
    that question is settled where `needs_root` is read, so the count `plan`
    publishes and the write itself cannot disagree.
    """

    def run(self, command: Sequence[str], *, reason: str) -> Completed: ...

    def write(self, path: Path, content: str, mode: str) -> Result: ...


@dc.dataclass(frozen=True, slots=True)
class AsRoot:
    """The repairs of a row declaring it needs root, through one authorization."""

    privilege: Escalates

    def run(self, command: Sequence[str], *, reason: str) -> Completed:
        return self.privilege.run(list(command), reason=reason)

    def write(self, path: Path, content: str, mode: str) -> Result:
        """Staged as this user, then installed as root.

        `install -D` rather than `mkdir` plus a redirect: it creates the parent
        directory, copies the content and sets the mode in one privileged call, so
        there is no shell for the content to be quoted through and no window where
        the file exists with the wrong mode. The bash it replaces needed `sudo
        mkdir` and `sudo tee` and a heredoc whose backslashes had to survive two
        levels of expansion.
        """
        staged = Path(tempfile.mkstemp(prefix='dotfiles-managed-')[1])
        try:
            staged.write_text(content)
            installed = self.privilege.run(['install', '-D', '-m', mode, str(staged), str(path)], reason=f'write {path}')
        finally:
            staged.unlink(missing_ok=True)

        if not installed.ok:
            return Result(False, f'could not write {path}: {installed.transcript.strip()}', kind=Kind.WRITE_FAILED)
        return Result(True, f'{path} written', kind=Kind.APPLIED)


@dc.dataclass(frozen=True, slots=True)
class AsThisUser:
    """The repairs of a row declaring it needs none, run as the account that asked.

    `reason` names the password a privileged run would ask for, and is taken and
    dropped: nothing here asks anybody for anything.
    """

    def run(self, command: Sequence[str], *, reason: str) -> Completed:
        return run(list(command), output=Output.QUIET)

    def write(self, path: Path, content: str, mode: str) -> Result:
        """The file itself, with no `install` in between.

        `install -D` is there to carry content across the privilege boundary, and
        a row declaring `needs_root: false` has none to cross — so a subprocess
        would be one more thing to be absent, and one more transcript to report a
        failure through.
        """
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
            path.chmod(int(mode, 8))
        except (OSError, ValueError) as problem:
            return Result(False, f'could not write {path}: {problem}', kind=Kind.WRITE_FAILED)
        return Result(True, f'{path} written', kind=Kind.APPLIED)


def observe(entry: catalog.SystemConfig) -> State:
    if isinstance(entry, catalog.GroupMembership):
        return observe_group(entry)
    if isinstance(entry, catalog.SystemdUnit):
        return observe_unit(entry)
    if isinstance(entry, catalog.ManagedFile):
        return observe_file(entry)
    assert isinstance(entry, catalog.LoginShell)
    return observe_login_shell(entry)


def apply(entry: catalog.SystemConfig, privilege: Escalates) -> Result:
    """Repair one row, escalating where and only where the row declares it must.

    `needs_root` is read on both sides of a run or on neither. `plan` counts it to
    say how many writes will stop for a password, so a repair that escalated
    regardless made that promise false: a row declaring `false` was planned as
    costing nothing and then refused outright on a machine that will not give root.
    """
    escalation: Escalation = AsRoot(privilege) if entry.needs_root else AsThisUser()
    try:
        if isinstance(entry, catalog.GroupMembership):
            return apply_group(entry, escalation)
        if isinstance(entry, catalog.SystemdUnit):
            return apply_unit(entry, escalation)
        if isinstance(entry, catalog.ManagedFile):
            return apply_file(entry, escalation)
        assert isinstance(entry, catalog.LoginShell)
        return apply_login_shell(entry, escalation)
    except PrivilegeUnavailable:
        return Result(False, refusal(privilege.state), kind=Kind.PRIVILEGE_UNAVAILABLE)


# ─────────────────────────────────────────────────────────────────────────────
# Group membership
# ─────────────────────────────────────────────────────────────────────────────


def observe_group(entry: catalog.GroupMembership) -> State:
    """The group database, not `id -nG`.

    `id` reports the groups of the *running session*, which do not change until
    the next login. A check built on it reports drift forever on a machine that is
    already correct, and an apply re-runs `usermod` every time.
    """
    user = current_user()
    try:
        group = grp.getgrnam(entry.name)
    except KeyError:
        if entry.create_group:
            return State(Verdict.MISSING, f'no {entry.name} group on this machine')
        return State(Verdict.MISSING, f'no {entry.name} group, and nothing here creates one', repair=Repair.NONE)

    if user in group.gr_mem or pwd.getpwnam(user).pw_gid == group.gr_gid:
        return State(Verdict.MATCHED)
    return State(Verdict.STALE, f'{user} is not in {entry.name}')


def apply_group(entry: catalog.GroupMembership, escalation: Escalation) -> Result:
    user = current_user()
    try:
        grp.getgrnam(entry.name)
    except KeyError:
        if not entry.create_group:
            return Result(False, f'no {entry.name} group, and this entry does not create one', kind=Kind.PREREQUISITE_MISSING)
        created = escalation.run(['groupadd', entry.name], reason=f'create the {entry.name} group')
        if not created.ok:
            return Result(False, f'groupadd {entry.name} failed: {created.transcript.strip()}', kind=Kind.COMMAND_FAILED)

    added = escalation.run(['usermod', '-aG', entry.name, user], reason=f'add {user} to the {entry.name} group')
    if not added.ok:
        return Result(False, f'usermod failed: {added.transcript.strip()}', kind=Kind.COMMAND_FAILED)
    return Result(True, f'{user} added to {entry.name} (effective at next login)', kind=Kind.APPLIED)


# ─────────────────────────────────────────────────────────────────────────────
# systemd units
# ─────────────────────────────────────────────────────────────────────────────


def systemctl(entry: catalog.SystemdUnit) -> list[str]:
    """The manager that owns this row. Each is blind to the other's units."""
    return ['systemctl', '--user'] if entry.scope == 'user' else ['systemctl']


def manager_answered(reading: Completed) -> bool:
    """Whether the reply came from a manager rather than from a failure to reach one.

    `systemctl --user` talks over the session bus, and with no bus it exits 1 with
    `Failed to connect to user scope bus` on stderr — indistinguishable by exit
    code from a unit that is simply disabled. A manager that answered always puts
    a word on stdout: `enabled`, `disabled`, `static`, `not-found`. A bus failure
    leaves stdout empty, which is the discriminator.

    Measured 2026-08-16: a directory check cannot do this. `/run/user/<uid>/systemd`
    exists on this box while `env -u XDG_RUNTIME_DIR -u DBUS_SESSION_BUS_ADDRESS
    systemctl --user is-enabled` still fails — reachability belongs to the calling
    process's environment, not to a path. Non-interactive SSH is the live case.
    """
    return bool(reading.stdout.strip())


def observe_unit(entry: catalog.SystemdUnit) -> State:
    if shutil.which('systemctl') is None:
        return State(Verdict.UNKNOWN, 'no systemctl on this machine', repair=Repair.NONE)

    reading = run([*systemctl(entry), 'is-enabled', entry.name], output=Output.QUIET)
    if entry.scope == 'user' and not manager_answered(reading):
        return State(Verdict.UNKNOWN, f"no user manager answered, so {entry.name}'s enablement is unmeasurable", repair=Repair.NONE)

    if reading.ok is not entry.enabled:
        wanted = 'enabled' if entry.enabled else 'disabled'
        return State(Verdict.STALE, f'{entry.name} should be {wanted}')

    # A unit file this repo deploys changes at Stage.SYMLINKS, and the manager
    # goes on running the copy it read at boot until something reloads it. Ask
    # systemd rather than diffing the file: it already tracks whether what is on
    # disk is newer than what is loaded, and a deployed symlink's content always
    # matches the repo by construction, so a diff would answer the wrong question.
    if needs_reload(entry):
        return State(Verdict.STALE, f'{entry.name} on disk is newer than the manager has loaded')

    if not (entry.enabled and entry.active):
        return State(Verdict.MATCHED)
    if not SYSTEMD_RUNTIME.is_dir():
        return State(Verdict.MATCHED, f'{entry.name} is enabled; whether it is running is unmeasurable without a running systemd')
    if run([*systemctl(entry), 'is-active', entry.name], output=Output.QUIET).ok:
        return State(Verdict.MATCHED)
    return State(Verdict.STALE, f'{entry.name} is enabled but not running')


def needs_reload(entry: catalog.SystemdUnit) -> bool:
    """Whether the manager is still running an older copy of this unit's file.

    Only asked of user scope, because that is the only scope whose unit *file*
    this repo deploys. The system units here are the OS's own — this repo enables
    `docker.socket` and disables `gdm` and writes neither — so there is no edit of
    ours for the system manager to have missed.
    """
    if entry.scope != 'user' or not entry.enabled:
        return False
    reading = run([*systemctl(entry), 'show', '-p', 'NeedDaemonReload', '--value', entry.name], output=Output.QUIET)
    return reading.stdout.strip() == 'yes'


UNRELOADED = ', though the manager did not reload, so it is enabled for the next login rather than loaded now: {cause}'
"""The caveat on a unit that was enabled while its manager would not answer.

`enable` writes a symlink and `daemon-reload` needs a session bus, so an account
can have the second unavailable and the first working — which is not the same
machine `manager_answered` describes. There, `is-enabled` could not answer at all;
here it answers off the disk while the bus is missing.

Measured 2026-08-22 in the Arch e2e container: `systemctl --user is-enabled`
returned `enabled`, `systemctl --user enable` wrote the symlink, and
`daemon-reload` failed with `Failed to connect to user scope bus`. Treating that as
fatal meant `apply` reported `systemd/ntfy-client.service` did not converge having
attempted nothing, and the machine kept neither the reload nor the symlink.

`{cause}` carries what the reload actually said, because failing fast beats
defaulting: a fallback taken silently is one nobody can diagnose. A
unit file systemd will not parse and a polkit refusal both fail this call, and
without the transcript they read identically to the missing bus this exists for.

Not decided by a directory check. `manager_answered` records the 2026-08-16
measurement that one cannot: `/run/user/<uid>/systemd` exists on a box where
`systemctl --user` still fails, because reachability belongs to the calling
process's environment rather than to a path. Attempting the call is what answers.

`providers/systemd.py` `enable` is the same sequence for a unit a release shipped,
and it discards the reload's result instead. Its docstring carries why the two are
apart, and a change to this policy is a change to both.
"""


def unit_applied(done: str, unreloaded: str) -> Result:
    """One place the caveat is rendered and the condition becomes a value.

    Both success returns below go through here, so a third added later cannot
    forget the caveat — and `Kind` is what a test asserts to prove which of the two
    ran. `Kind`'s own docstring names the alternative as the fault: "A test
    asserting a substring to prove which branch ran is a test pinned to wording
    that exists to be rewritten."
    """
    return Result(True, f'{done}{unreloaded}', kind=Kind.PARTIALLY_APPLIED if unreloaded else Kind.APPLIED)


def apply_unit(entry: catalog.SystemdUnit, escalation: Escalation) -> Result:
    # Through the escalation like every other write here, rather than reading
    # first and deciding: a read issued before the privilege gate runs on a
    # machine that has already refused the repair.
    unreloaded = ''
    if entry.scope == 'user':
        reloaded = escalation.run([*systemctl(entry), 'daemon-reload'], reason=f'reload the manager before enabling {entry.name}')
        if not reloaded.ok:
            # A manager that answers `NeedDaemonReload` is a manager that is
            # reachable and holding an older copy of this file, which is the case
            # the fatal branch was written for and still the right answer: enabling
            # against a definition it has not read leaves the service on the old
            # one. Answering nothing means there is no loaded copy to be stale, and
            # refusing there wrote nothing at all.
            #
            # This also keeps `apply` and `observe` agreeing. `observe_unit` turns
            # the same `yes` into STALE, so a tolerated failure here would report
            # `ok=True` about a row the next `check` calls drift — on a machine
            # whose bus is not coming back, that is every run, forever.
            if needs_reload(entry):
                return Result(False, f'systemctl daemon-reload failed: {reloaded.transcript.strip()}', kind=Kind.COMMAND_FAILED)
            unreloaded = UNRELOADED.format(cause=reloaded.transcript.strip())

    verb = 'enable' if entry.enabled else 'disable'
    changed = escalation.run([*systemctl(entry), verb, entry.name], reason=f'{verb} {entry.name}')
    if not changed.ok:
        return Result(False, f'systemctl {verb} {entry.name} failed: {changed.transcript.strip()}', kind=Kind.COMMAND_FAILED)

    # `unreloaded` gates the start as well, and this is the half a reader has to
    # get right: `SYSTEMD_RUNTIME` is `/run/systemd/system`, which answers for the
    # *system* manager, while `systemctl --user restart` goes to this account's.
    # A host whose system manager runs and whose user bus does not opens that gate
    # and then fails on the same bus the reload could not reach — and
    # `install/system.yml` declares the repo's only user unit `active: true`, so
    # that is the shape that ships. The reload is the reachability probe; a start
    # after it failed cannot work.
    if unreloaded or not (entry.enabled and entry.active and SYSTEMD_RUNTIME.is_dir()):
        return unit_applied(f'{entry.name} {verb}d', unreloaded)

    # `restart` rather than `start`: a reload replaces the definition without
    # touching the running process, so a unit that was already up would keep the
    # old one and `start` on a running unit does nothing.
    started = escalation.run([*systemctl(entry), 'restart', entry.name], reason=f'restart {entry.name}')
    if not started.ok:
        return Result(False, f'systemctl restart {entry.name} failed: {started.transcript.strip()}', kind=Kind.COMMAND_FAILED)
    return unit_applied(f'{entry.name} enabled and started', unreloaded)


# ─────────────────────────────────────────────────────────────────────────────
# Managed files
# ─────────────────────────────────────────────────────────────────────────────


def target_path(entry: catalog.ManagedFile) -> Path:
    """Where this file goes on *this* machine. See `ManagedFile.alternate_path`."""
    alternate = Path(entry.alternate_path) if entry.alternate_path else None
    if alternate is not None and alternate.parent.is_dir():
        return alternate
    return Path(entry.path)


def rendered(entry: catalog.ManagedFile) -> str:
    """The content with the one placeholder filled in.

    `str.replace`, not `str.format`: a unit file is full of `%I` and `$TERM` and
    would grow braces the day one of these manages a JSON or systemd drop-in that
    has them, at which point `format` raises on content nobody meant as a
    template.
    """
    return entry.content.replace('{user}', current_user())


def observe_file(entry: catalog.ManagedFile) -> State:
    path = target_path(entry)
    if not path.is_file():
        return State(Verdict.MISSING, f'{path} does not exist')

    try:
        present = path.read_text()
    except OSError as unreadable:
        return State(Verdict.UNKNOWN, f'{path} cannot be read: {unreadable.strerror}', repair=Repair.NONE)

    if entry.append_line:
        if entry.append_line in present.splitlines():
            return State(Verdict.MATCHED)
        return State(Verdict.STALE, f'{path} does not carry {entry.append_line}')

    if present == rendered(entry):
        return State(Verdict.MATCHED)
    return State(Verdict.STALE, f'{path} differs from what this repo declares')


def apply_file(entry: catalog.ManagedFile, escalation: Escalation) -> Result:
    """The declared content at the declared path, however this row is written.

    Which of the two ways is the escalation's, not this function's: a root-owned
    file is staged and installed, and one this account owns is simply written.
    """
    path = target_path(entry)
    return escalation.write(path, wanted_content(entry, path), entry.mode)


def wanted_content(entry: catalog.ManagedFile, path: Path) -> str:
    if not entry.append_line:
        return rendered(entry)
    existing = path.read_text() if path.is_file() else ''
    if existing and not existing.endswith('\n'):
        existing += '\n'
    return f'{existing}{entry.append_line}\n'


# ─────────────────────────────────────────────────────────────────────────────
# Login shell
# ─────────────────────────────────────────────────────────────────────────────


def observe_login_shell(entry: catalog.LoginShell) -> State:
    """Which shell the passwd entry names, and nothing about whether it exists yet.

    Deliberately not asked here. zsh is a system package at `SYSTEM` and this row
    is decided at `SYSTEM_CONFIG` of the same run, so "not installed" measured at
    plan time is a fact about the machine before the run — and answering it as a
    verdict makes the login shell unrepairable on every fresh machine. Whether
    the shell has arrived is the repair's question, asked when the answer is
    final.
    """
    current = pwd.getpwuid(os.getuid()).pw_shell
    if Path(current).name == entry.name:
        return State(Verdict.MATCHED)
    return State(Verdict.STALE, f'login shell is {current or "unset"}')


def apply_login_shell(entry: catalog.LoginShell, escalation: Escalation) -> Result:
    shell = shutil.which(entry.name)
    if shell is None:
        return Result(
            False, f'{entry.name} is not installed, and the stage that supplies it has not', kind=Kind.PREREQUISITE_MISSING, refused=True
        )

    changed = escalation.run(['chsh', '-s', shell, current_user()], reason=f'make {shell} the login shell')
    if not changed.ok:
        return Result(False, f'chsh failed: {changed.transcript.strip()}', kind=Kind.COMMAND_FAILED)
    return Result(True, f'login shell changed to {shell} (effective at next login)', kind=Kind.APPLIED)
