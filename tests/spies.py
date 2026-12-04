"""Executables that record the argv they were handed, shared by every test that drives one.

The question a fake cannot answer is whether the argv the caller built is the one
the program was meant to receive. A spy answers it by recording each call as a
JSON line and exiting with the code the test chose.

A plain module and not a `conftest.py`: two conftests are both the module
`conftest` to an importer, so `from conftest import ...` resolves to whichever
one the tool looked at first. `tests/shell/shells.py` is the same shape.
"""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

SPY = """#!{python}
import json, pathlib, sys

pathlib.Path({record!r}).open("a").write(json.dumps(sys.argv[1:]) + "\\n")
sys.exit({code})
"""


def executable(directory: Path, name: str, script: str) -> Path:
    target = directory / name
    target.write_text(script)
    target.chmod(target.stat().st_mode | stat.S_IEXEC)
    return target


def install_spy(bin_dir: Path, record: Path, *, name: str = 'spy', code: int = 0) -> Path:
    """An executable named `name` that records its argv in `record` and exits `code`."""
    return executable(bin_dir, name, SPY.format(python=sys.executable, record=str(record), code=code))


def recorded(record: Path) -> list[list[str]]:
    return [json.loads(line) for line in record.read_text().splitlines()] if record.exists() else []
