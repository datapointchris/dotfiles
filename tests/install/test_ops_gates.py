"""The two `install/ops/` sweeps, driven the way a hook drives them.

Both are gates, so the exit code is the contract and a false positive costs
whoever is committing. Each sweep is handed a corpus built here rather than the
repo's own, because a gate measured against a tree that is green today says
nothing about what it rejects.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

from dotfiles import paths

OPS = paths.install_dir() / 'ops'

FINDING = re.compile(r'^\S+:\d+  (test_\w+)$', re.MULTILINE)
"""One reported test per line, which is what a count is read off rather than the summary sentence."""

RANKED = re.compile(r'^\s*(\d+)  (.+)$', re.MULTILINE)
"""One ranked page per line. Two spaces, which the `N across M pages` trailer does not have."""

A_CRASH_WOULD_PASS = '''
def test_not_there():
    run(['tool', 'plan'])
    assert not (home / 'out.json').exists()

def test_missing_from_a_stream():
    ran = run(['tool', 'plan'])
    assert 'zk' not in ran.stdout

def test_an_empty_stream():
    ran = run(['tool', 'land'])
    assert ran.stdout == ''

def test_two_claims_in_one_assertion():
    run(['tool', 'plan'])
    assert not (home / 'a.json').exists() and not (home / 'b.json').exists()

def test_a_docstring_naming_a_status_word():
    """A config that raises on startup is the failure this catches."""
    run(['tool', 'plan'])
    assert not (home / 'out.json').exists()
'''

A_CRASH_WOULD_FAIL = """
def test_paired_with_the_exit_it_expects():
    with pytest.raises(SystemExit):
        run(['tool', 'plan'])
    assert not (home / 'out.json').exists()

def test_a_positive_claim_whose_text_carries_the_word():
    ran = cli('config', 'show')
    assert 'not present' in ran.stdout

def test_a_return_value_a_crash_never_reaches():
    assert resolve(machine) == ''
    assert not (home / 'out.json').exists()
"""


def swept(script: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(OPS / script), *args], capture_output=True, text=True)


def test_the_sweep_reports_each_test_a_crash_would_pass_and_no_other(tmp_path: Path) -> None:
    (tmp_path / 'test_subject.py').write_text(A_CRASH_WOULD_PASS + A_CRASH_WOULD_FAIL)
    found = re.findall(r'def (test_\w+)', A_CRASH_WOULD_PASS)

    gated = swept('undiscriminating-tests.py', '--tests', str(tmp_path))
    allowed = swept('undiscriminating-tests.py', '--tests', str(tmp_path), '--max', str(len(found)))

    assert (gated.returncode, FINDING.findall(gated.stdout)) == (1, found)
    assert (allowed.returncode, FINDING.findall(allowed.stdout)) == (0, found), 'raising the threshold hides nothing'


def test_the_docs_sweep_fails_on_a_page_restating_a_docstring_and_on_no_other(tmp_path: Path) -> None:
    """Its default threshold is calibrated, so what is asserted is that `--max` decides the exit code."""
    prose = 'the sweep walks every declared entry and reports the ones that did not land\n'
    code, pages = tmp_path / 'code', tmp_path / 'pages'
    code.mkdir()
    pages.mkdir()
    (code / 'module.py').write_text(f'"""{prose}"""\n')
    (pages / 'restates.md').write_text(prose)
    (pages / 'decides.md').write_text('why the axes are chosen by hand instead of guessed at\n')

    ran = swept('docs-duplication.py', '--pages', str(pages), '--code', str(code), '--max', '0')

    scores = {Path(page).name: int(score) for score, page in RANKED.findall(ran.stdout)}
    assert ran.returncode == 1
    assert scores['restates.md'] > 0
    assert scores['decides.md'] == 0
    assert 'restates.md' in ran.stderr
    assert 'decides.md' not in ran.stderr
