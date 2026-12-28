"""The door every process leaves through, apart from the one `timer_reports.run` starts.

A chokepoint on purpose. A resource that reaches the world some other way cannot
be tested without the world, so ruff's `TID251` refuses a child started elsewhere
in this package.

Which is also why each command is written to the debug event stream from here. The
question asked after a slow install is which step was slow, and it is answered one
level *below* the run record — the record says an item took nine seconds, and only
these lines say which command behind it did. Instrumenting the walk instead would
restate the record in a second format.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import NoReturn

from dotfiles import logging
from dotfiles import tool_homes
from dotfiles.redaction import redacted
from dotfiles.redaction import yields_credential

log = logging.get_logger('processes')


class Output(StrEnum):
    """Where a child's output goes, which is a different question per caller."""

    STREAM = 'stream'
    """Merged and echoed to our stderr as it arrives, and kept. The default.

    Streamed, because a buffered install looks hung. Merged, because TPM prints the
    cause of a failure on stdout. Echoed to *our* stderr, which keeps `--json`
    parseable while an installer is talking.
    """

    DATA = 'data'
    """Streams inherited, nothing kept: the child's stdout is the caller's.

    For a child whose output is meant to be parsed or piped (`env show`), where
    routing it to stderr would break the pipeline it exists to feed.
    """

    QUIET = 'quiet'
    """Kept, echoed nowhere. For a probe whose output is evidence, not a message.

    `git config --get user.email` answers a question; printing its answer as
    though it were progress is noise in the middle of a check.
    """


ANSWER_LIMIT = 200
"""How much of a successful command's stdout the run log keeps.

Long enough for the answers whose whole content is the answer — a version
string, a resolved path, a one-line status — and far short of an install
transcript. The cut is by length rather than by naming which commands count,
because the caller that would have to declare it is every provider.

A credential is short, so the length cut is exactly what lets one through.
`redacted` and `yields_credential` are the gates that stop it.
"""

SLOW_SECONDS = 5.0
"""How long a single command may take before the run says so unasked.

Every command is written to the run's event stream at debug. One over this
threshold is an `info` record as well, which reaches the console at the default
level.

Five seconds sits above the slowest *legitimate* probe, `aws --version` at about
0.5s, and below anything a person would call a stall.

Deliberately applied to `Output.QUIET` alone. A streaming command is an install,
minutes are its normal cost, and it is already narrating itself on screen. An
`Output.DATA` child holds the terminal, so its time includes a person answering
it, such as `sudo -v` waiting on a password.
"""

NOT_FOUND = 127
"""A command that does not exist, as a shell reports it rather than as a crash."""

TIMED_OUT = 124
"""What `timeout(1)` exits with, so a bounded probe reports what the shell would."""

GITHUB_TOKEN_HELPER = '!f() { test "$1" = get && echo username=x-access-token && echo "password=$GITHUB_TOKEN"; }; f'
"""A git credential helper answering from `$GITHUB_TOKEN`, which git's shell expands only when asked."""


def with_github_token_for_git(environment: dict[str, str]) -> dict[str, str]:
    """`environment` with a GitHub credential helper added to git's config wherever `GITHUB_TOKEN` is set.

    Git reads no variable, so without this a private `go install` or `uv` git
    install on a box with only the token has no credential to offer. Command-line
    scope is read after every config file, so a working `gh auth git-credential`
    still answers first. A count git cannot parse is one git refuses anyway, so
    the helper replaces it rather than stopping every child.
    """
    if not environment.get('GITHUB_TOKEN'):
        return environment
    declared = environment.get('GIT_CONFIG_COUNT', '')
    count = int(declared) if declared.isdigit() else 0
    return {
        **environment,
        'GIT_CONFIG_COUNT': str(count + 1),
        f'GIT_CONFIG_KEY_{count}': 'credential.https://github.com.helper',
        f'GIT_CONFIG_VALUE_{count}': GITHUB_TOKEN_HELPER,
    }


@dataclass(frozen=True)
class Completed:
    """What a subprocess did. `transcript` is empty when output was not captured."""

    command: tuple[str, ...]
    returncode: int
    transcript: str

    stdout: str = ''
    """The answer alone. Parse this; `transcript` is for reading, not for parsing.

    `transcript` is stdout and stderr concatenated. brew's auto-update writes a `✔︎`
    progress line to stderr, so reading `brew outdated` out of `transcript` would
    count that line as a package.

    Only `Output.QUIET` separates the two. `Output.STREAM` merges stderr into the
    stdout pipe, so this stays empty there.
    """

    @property
    def ok(self) -> bool:
        return self.returncode == 0


def run(
    command: list[str] | tuple[str, ...],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    unset: tuple[str, ...] = (),
    output: Output = Output.STREAM,
    show: Callable[[str], str | None] | None = None,
    timeout: float | None = None,
    stdin_text: str | None = None,
) -> Completed:
    """Run a command. See `Output` for where its output goes and why.

    `unset` removes a variable, which `env` can only blank. `$TMUX` needs it, because
    it outranks the `TMUX_TMPDIR` a caller sets. A plugin install started inside a
    session would otherwise drive the user's real tmux.

    `show` filters what reaches the terminal. Returning None swallows a line, and the
    transcript is whole either way.

    `timeout` is for a probe. A version probe runs whatever binary a declaration
    names, and a GUI blocks until a person closes its window, which on a scheduled
    check is never.

    `stdin_text` is the one way to send a child anything. A git credential helper
    takes its request on stdin alone.

    **Every other child's stdin is closed rather than inherited.** `yay --noconfirm`
    still opens a menu when a name has several AUR providers, and that menu reads
    stdin. Closed, the read is EOF and the menu takes its default. sudo's password
    prompt opens `/dev/tty`, so it still works.

    A missing binary is exit 127, not an exception, because a machine may
    legitimately lack one, such as `hyprctl` on a box with no compositor.

    **A child gets each tool home this repo declares, where the environment sets none.**
    A launchd job or a bare `ssh` command reads no file that sets them. Without them
    `go install` writes to `~/go/bin`, where no provider looks. A value the launching
    shell exported still wins. A shell older than the move names an old home, and
    the link `tool_homes` leaves there reaches the new one.
    """
    argv = tuple(command)
    environment = with_github_token_for_git({**tool_homes.environment(), **os.environ, **(env or {})})
    for name in unset:
        environment.pop(name, None)
    directory = str(cwd) if cwd else None

    if timeout is not None and output is Output.STREAM:
        raise ValueError('a streaming command has no deadline: its reader loop cannot observe one, and installs legitimately take minutes')
    if show is not None and output is not Output.STREAM:
        raise ValueError('only a streaming command echoes anything, so there is nothing for `show` to filter')
    if stdin_text is not None and output is not Output.QUIET:
        raise ValueError('writing to a child is only worth it where its answer is captured, which is QUIET alone')

    began = time.perf_counter()

    def answered(completed: Completed) -> Completed:
        """Every command, on the way out, whichever of the five exits it took.

        The transcript only when the command failed, because a successful `apt-get
        install` is thousands of lines. A *short* successful answer is kept up to
        `ANSWER_LIMIT`, because the line a version probe prints is what explains an
        item that stays stale.
        """
        seconds = round(time.perf_counter() - began, 3)
        fields = {
            'argv': [redacted(part) for part in argv],
            'returncode': completed.returncode,
            'seconds': seconds,
            'cwd': directory,
        }
        if not completed.ok:
            fields['transcript'] = redacted(completed.transcript)
        elif not yields_credential(argv) and (answer := redacted(completed.stdout.strip())) and len(answer) <= ANSWER_LIMIT:
            fields['answer'] = answer
        log.debug('ran', **fields)

        # A second record rather than the first one promoted, so the debug stream
        # keeps one line per command whatever its duration and nothing reading it
        # has to know that slow commands are spelled differently.
        if seconds >= SLOW_SECONDS and output is Output.QUIET:
            log.info('slow command', command=redacted(' '.join(argv)), seconds=seconds)
        return completed

    def missing(problem: OSError) -> Completed:
        """A command the kernel would not start, reported as a shell reports one.

        Every `OSError`, because `Exec format error` is a bare one, such as
        `win32yank` in a WSL container with no Windows under it. One that escaped
        would take a whole resource's measurement with it.
        """
        return answered(Completed(command=argv, returncode=NOT_FOUND, transcript=f'{argv[0]}: {problem.strerror}'))

    def expired(problem: subprocess.TimeoutExpired) -> Completed:
        """A timeout is a non-answer, in the shape every caller already handles.

        `subprocess.run` has already killed the child by the time this raises, so
        nothing is left running behind the report.
        """
        return answered(Completed(command=argv, returncode=TIMED_OUT, transcript=f'{argv[0]} did not answer within {problem.timeout:g}s'))

    if output is Output.DATA:
        try:
            completed = subprocess.run(argv, cwd=directory, env=environment, check=False, timeout=timeout, stdin=subprocess.DEVNULL)
        except OSError as problem:
            return missing(problem)
        except subprocess.TimeoutExpired as problem:
            return expired(problem)
        return answered(Completed(command=argv, returncode=completed.returncode, transcript=''))

    if output is Output.QUIET:
        try:
            captured = subprocess.run(
                argv,
                cwd=directory,
                env=environment,
                check=False,
                capture_output=True,
                text=True,
                timeout=timeout,
                **({'input': stdin_text} if stdin_text is not None else {'stdin': subprocess.DEVNULL}),
            )
        except OSError as problem:
            return missing(problem)
        except subprocess.TimeoutExpired as problem:
            return expired(problem)
        return answered(
            Completed(
                command=argv,
                returncode=captured.returncode,
                transcript=captured.stdout + captured.stderr,
                stdout=captured.stdout,
            )
        )

    lines: list[str] = []
    try:
        with subprocess.Popen(
            argv,
            cwd=directory,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        ) as process:
            # `process.stdout` is not Optional in practice given stdout=PIPE, but the
            # stub says otherwise and the walrus keeps mypy from needing an assert.
            if stream := process.stdout:
                for line in stream:
                    lines.append(line)
                    if show is None:
                        sys.stderr.write(line)
                    elif (visible := show(line)) is not None:
                        sys.stderr.write(visible)
    except OSError as problem:
        return missing(problem)

    return answered(Completed(command=argv, returncode=process.returncode, transcript=''.join(lines)))


FALLBACK_EDITOR = 'vi'
"""The editor opened where neither variable names one, because every Unix box has it."""


def editor_command() -> list[str]:
    """The person's editor as an argv: `$VISUAL`, then `$EDITOR`, then `vi`.

    A blank variable is skipped, because it names no program. The value is split
    on whitespace, so `code --wait` opens with its flag, and no shell ever reads
    it.
    """
    for variable in ('VISUAL', 'EDITOR'):
        if words := os.environ.get(variable, '').split():
            return words
    return [FALLBACK_EDITOR]


def open_editor(path: Path) -> NoReturn:
    """Hand this process to the editor on `path`.

    An exec rather than a child, so the editor owns the terminal and its exit is
    the command's exit.
    """
    argv = [*editor_command(), str(path)]
    log.debug('exec', command=argv)
    os.execvp(argv[0], argv)
