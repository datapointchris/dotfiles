"""The bootstrap installs the CLI and hands over; it never drives it.

`install.sh` ended in `exec dotfiles apply` for as long as it existed, so a bare
`./install.sh` on a machine whose `~/.env` already named it went straight into a
half-hour networked run nobody had asked to start — and behind the work firewall
that run hung mid-download with no plan ever having been shown.

Nothing else catches a return to that. The e2e machine tier runs the bootstrap
and an `apply` as one chain, and `apply` is idempotent, so a bootstrap that had
quietly converged the machine first would leave every assertion there green.
Reading the script is the only cheap place the property is visible at all, which
is why this asserts on its text.
"""

from __future__ import annotations

import os
import re
import stat
import subprocess
import sys
from fnmatch import fnmatch
from pathlib import Path

import pytest
from shells import REPO

from dotfiles import coordinates
from dotfiles import installed_engine
from dotfiles import profile as profiles
from dotfiles import uv_lock
from dotfiles.providers import toolchain

BOOTSTRAP = REPO / 'install.sh'

INVOCATION = re.compile(r'^\s*(?:exec\s+)?dotfiles\b.*$', re.MULTILINE)
"""A line that *runs* the CLI, as against one that prints its name."""


def test_the_bootstrap_never_runs_the_cli_it_installs() -> None:
    running = [line.strip() for line in INVOCATION.findall(BOOTSTRAP.read_text())]
    assert not running, f'install.sh invokes the CLI it installs: {running}'


def test_the_bootstrap_says_what_to_run_next() -> None:
    """The other half of the same property: converging has to be one command
    away, and a tail deleted rather than replaced satisfies the test above on
    its own."""
    text = BOOTSTRAP.read_text()
    assert 'dotfiles plan' in text
    assert 'dotfiles apply' in text


SHELL_CASE = re.compile(r'^\s*([A-Z*|\s]+)\)\s*UV=uv\.exe', re.MULTILINE)
"""The `case` arm that decides the uv filename, as its glob patterns."""

GIT_BASH_UNAMES = ('MINGW64_NT-10.0-26100', 'MSYS_NT-10.0-26100', 'CYGWIN_NT-10.0-26100')
"""What `uname -s` answers under each POSIX emulation layer on Windows."""


@pytest.mark.parametrize('reported', GIT_BASH_UNAMES)
def test_the_bootstrap_and_the_cli_agree_on_what_windows_looks_like(reported: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """One fact written at two sites, so a test holds them together.

    `install.sh` imports nothing — that is the whole reason it is POSIX sh and
    readable before running it — so it cannot ask `coordinates` which unames mean
    Windows and has to carry the list itself. Two sites deriving one fact is how
    four of this repo's pinned faults happened, and the only site that would find
    out here is a Windows box nobody else in the fleet can reach.

    Asserted through both implementations rather than by comparing the two lists
    as text: `case` takes globs and `os_family` takes prefixes, so equal strings
    were never the property. Whether each answers *Windows* is.
    """
    patterns = SHELL_CASE.search(BOOTSTRAP.read_text())
    assert patterns, 'install.sh no longer decides the uv filename from `uname -s`'
    globs = [glob.strip() for glob in patterns.group(1).split('|')]

    monkeypatch.setattr(coordinates.platform, 'system', lambda: reported)

    assert any(fnmatch(reported, glob) for glob in globs), f'install.sh calls {reported} unix'
    assert coordinates.detect().os_family is coordinates.OSFamily.WINDOWS, f'the CLI calls {reported} linux'


UNAMES = {
    ('Linux', 'x86_64'): coordinates.Target(coordinates.OSFamily.LINUX, coordinates.Arch.X86_64),
    ('Linux', 'aarch64'): coordinates.Target(coordinates.OSFamily.LINUX, coordinates.Arch.ARM64),
    ('Darwin', 'x86_64'): coordinates.Target(coordinates.OSFamily.DARWIN, coordinates.Arch.X86_64),
    ('Darwin', 'arm64'): coordinates.Target(coordinates.OSFamily.DARWIN, coordinates.Arch.ARM64),
    ('MINGW64_NT-10.0-26100', 'x86_64'): coordinates.Target(coordinates.OSFamily.WINDOWS, coordinates.Arch.X86_64),
    ('MINGW64_NT-10.0-26100', 'aarch64'): coordinates.Target(coordinates.OSFamily.WINDOWS, coordinates.Arch.ARM64),
}


@pytest.mark.parametrize(('system', 'machine'), list(UNAMES))
def test_the_bootstrap_fetches_the_uv_archive_the_cli_names(system: str, machine: str, tmp_path: Path) -> None:
    """The asset name is written in the shell and in `toolchain.uv_archive`, and the
    two have to agree, or a bootstrap fetches an archive astral never published."""
    shim = tmp_path / 'uname'
    shim.write_text(f'#!/bin/sh\ncase "$1" in -s) echo {system} ;; -m) echo {machine} ;; esac\n')
    shim.chmod(0o755)
    archive = re.search(r'^uv_archive\(\) \{\n.*?^\}\n', BOOTSTRAP.read_text(), re.MULTILINE | re.DOTALL)
    assert archive, 'install.sh no longer names the uv archive in a uv_archive function'
    uv = 'uv.exe' if UNAMES[system, machine].os_family is coordinates.OSFamily.WINDOWS else 'uv'

    named = subprocess.run(
        ['sh', '-c', f'UV={uv}\n{archive.group(0)}uv_archive'],
        env={**os.environ, 'PATH': f'{tmp_path}:{os.environ["PATH"]}'},
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()

    assert named == toolchain.uv_archive(UNAMES[system, machine])


# ─────────────────────────────────────────────────────────────────────────────
# Running it, with uv shadowed so nothing is really installed
# ─────────────────────────────────────────────────────────────────────────────

LOCKING_UV = """#!{python}
import os, pathlib, sys
argv = sys.argv[1:]
lines = [' '.join(argv)]
for at, flag in enumerate(argv[:-1]):
    if flag in ('--constraints', '--overrides'):
        lines.append(f'{{flag}}=' + pathlib.Path(argv[at + 1]).read_text().replace('\\n', '|'))
    if flag == '--force':
        stamp = pathlib.Path(argv[at + 1]) / 'src' / 'dotfiles' / 'built_from.txt'
        lines.append('stamp=' + stamp.read_text().strip())
pathlib.Path(os.environ['UV_ARGV']).open('a').write('\\n'.join(lines) + '\\n')
if argv[:1] == ['export']:
    sys.stdout.write('typer==0.20.0\\nhelper @ git+https://example.invalid/helper@abc123\\n')
"""
"""uv, answering `export` with two lock lines and logging what each install's files held.

The files are read while uv runs, because the bootstrap deletes them on exit.
"""


def run_bootstrap(tmp_path: Path) -> tuple[subprocess.CompletedProcess[str], Path]:
    """`install.sh` against this checkout, with uv shadowed and `$HOME` sandboxed."""
    home = tmp_path / 'home'
    fake_bin = tmp_path / 'bin'
    (home / '.local' / 'bin').mkdir(parents=True)
    fake_bin.mkdir()
    argv_log = tmp_path / 'uv-argv'

    shadow = fake_bin / 'uv'
    shadow.write_text(LOCKING_UV.format(python=sys.executable))
    shadow.chmod(shadow.stat().st_mode | stat.S_IEXEC)

    # What a real `uv tool install` would have left behind, because the script's
    # closing check is that the CLI it installed answers on PATH.
    installed = home / '.local' / 'bin' / 'dotfiles'
    installed.write_text('#!/bin/sh\nexit 0\n')
    installed.chmod(installed.stat().st_mode | stat.S_IEXEC)

    environment = {
        **os.environ,
        'HOME': str(home),
        'UV_ARGV': str(argv_log),
        'PATH': f'{fake_bin}{os.pathsep}/usr/bin{os.pathsep}/bin',
    }
    ran = subprocess.run(['sh', str(BOOTSTRAP)], cwd=tmp_path, env=environment, capture_output=True, text=True, check=False)
    return ran, argv_log


def test_the_bootstrap_installs_head_held_to_its_lock(tmp_path: Path) -> None:
    """Run rather than read: the split is two greps, and a test of the text would
    pass a pair that sends the git pin to the constraints file. The build also
    has to carry the stamp naming HEAD, which `update` compares against."""
    ran, argv_log = run_bootstrap(tmp_path)
    logged = argv_log.read_text().splitlines()
    exports = [line.split() for line in logged if line.startswith('export ')]
    head = subprocess.run(['git', '-C', str(REPO), 'rev-parse', 'HEAD'], capture_output=True, text=True, check=True).stdout.strip()

    assert ran.returncode == 0, ran.stderr
    assert len(exports) == 1
    assert set(uv_lock.EXPORT[2:]) <= set(exports[0])
    assert '--constraints=typer==0.20.0|' in logged
    assert '--overrides=helper @ git+https://example.invalid/helper@abc123|' in logged
    assert f'stamp={head}' in logged


def test_the_bootstrap_spells_each_name_it_repeats_as_its_python_owner_does(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """install.sh runs before the package exists, so it repeats these names, and each repeat is pinned to its owner."""
    config = tmp_path.resolve() / 'config'
    monkeypatch.setenv('XDG_CONFIG_HOME', str(config))
    text = BOOTSTRAP.read_text()

    assert f'${{XDG_CONFIG_HOME:-$HOME/.config}}/{profiles.default_path().relative_to(config).as_posix()}' in text
    assert f'src/dotfiles/{installed_engine.STAMP}' in text
