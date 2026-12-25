"""Executables that record the argv they were handed, shared by every test that drives one.

The question a fake cannot answer is whether the argv the caller built is the one
the program was meant to receive. A spy answers it by recording each call. It then
prints and exits as the test chose, so the caller reads a real process's output and
status.

A spy may carry the name of a program that installs something. The guard in
`tests/conftest.py` refuses that name's commands, and lets a spy run because of `MARK`.

A spy is a shell script of builtins alone, because one starts in about a millisecond
where a Python takes twenty, and so it runs under any `PATH`. Only a spy with work to do
hands over to a Python.

A plain module and not a `conftest.py`: two conftests are both the module
`conftest` to an importer, so `from conftest import ...` resolves to whichever
one the tool looked at first. `tests/shell/shells.py` is the same shape.
"""

from __future__ import annotations

import shlex
import stat
import sys
import textwrap
from pathlib import Path

MARK = '# a recording spy, which installs nothing'
"""The line every spy carries, and what tells one from the program it is named for."""

AFTER_ARGUMENT, AFTER_CALL = '\037', '\036'
"""ASCII's unit and record separators, which no argument here holds, where a newline may be in one."""

SPY = """#!/bin/sh
{mark}
{{ for argument in "$@"; do printf '%s\\037' "$argument"; done; printf '\\036'; }} >> {record}
{answer}
"""

LAUNCHD = """case "$1" in
  bootstrap) label=${{3##*/}}; printf held > {held}/"${{label%.plist}}" ;;
  bootout) : > {held}/"${{2##*/}}" ;;
  print) [ -s {held}/"${{2##*/}}" ] || exit 113 ;;
esac"""
"""A label is held while its file has content. Emptying it rather than `rm` keeps the fake to builtins."""

WORK = """
import os, sys
argv = sys.argv[1:]
{does}
sys.stdout.write({said!r})
sys.exit({code})
"""


def executable(directory: Path, name: str, script: str) -> Path:
    target = directory / name
    target.write_text(script)
    target.chmod(target.stat().st_mode | stat.S_IEXEC)
    return target


def install_spy(bin_dir: Path, record: Path, *, name: str = 'spy', code: int = 0, said: str = '', does: str = '') -> Path:
    """An executable named `name` that records its argv in `record`, prints `said` and exits `code`.

    `does` is Python run between the recording and the printing, for a fake whose caller
    reads what the real program leaves behind: `git clone` makes its destination. It holds
    `argv`, `os` and `sys`, imports whatever else it uses, and a `sys.exit` in it ends the
    spy there.
    """
    if does:
        work = WORK.format(does=textwrap.dedent(does), said=said, code=code)
        answer = f'exec {shlex.quote(sys.executable)} -IS -c {shlex.quote(work)} "$@"'
    else:
        answer = f"printf '%s' {shlex.quote(said)}\nexit {code}"
    return executable(bin_dir, name, SPY.format(mark=MARK, record=shlex.quote(str(record)), answer=answer))


def launchd(bin_dir: Path, *, refuses: str = '') -> Path:
    """A `launchctl` that holds a label from its `bootstrap` until its `bootout`, recording each argv.

    `print` answers from what it holds, as launchd does, so a caller waiting on a bootout
    sees the label leave. The verb `refuses` names exits 1.
    """
    held = bin_dir / 'launchd-held'
    held.mkdir(exist_ok=True)
    refusal = f'[ "$1" = {shlex.quote(refuses)} ] && exit 1\n' if refuses else ''
    record = bin_dir / 'launchctl.argv'
    answer = refusal + LAUNCHD.format(held=shlex.quote(str(held)))
    executable(bin_dir, 'launchctl', SPY.format(mark=MARK, record=shlex.quote(str(record)), answer=answer))
    return record


def is_spy(program: Path) -> bool:
    """Whether `install_spy` wrote `program`. Read as bytes, because a real program is a binary."""
    with program.open('rb') as opened:
        return MARK.encode() in opened.read(4096)


def recorded(record: Path) -> list[list[str]]:
    calls = record.read_text().split(AFTER_CALL)[:-1] if record.exists() else []
    return [call.split(AFTER_ARGUMENT)[:-1] for call in calls]
