"""What `identity show` says of the files git assembles a machine's configuration from.

Each test writes git's own config files and lets the real git resolve them.
`tests/matrix/test_env_identity.py` holds the plain chain, the masking
`~/.gitconfig` and a git that will not answer.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from dotfiles.main import app
from dotfiles.vocabulary import ExitCode

ENTRY = """\
[core]
	pager = delta
	pager = bat
	editor = nvim
[merge]
	tool = first
	tool = second
[credential]
	helper = /usr/bin/true
	useHttpPath = true
[alias]
	multi = "!f() {\\n  echo hi\\n}; f"
[include]
	path = leaf.cfg
[include]
	path = empty.cfg
[include]
	path = never-deployed.cfg
[includeIf "gitdir:/nowhere/that/exists/"]
	path = elsewhere.cfg
[includeIf "hasconfig:remote.*.url:https://example.invalid/**"]
	path = personal.cfg
"""
LEAF = """\
[core]
	pager = less
	editor = nvim
[credential]
	helper = !helper
	useHttpPath = false
[credential "https://Example.invalid"]
	helper = /usr/bin/true
[alias]
	multi = one line
[include]
	path = ~/scoped.cfg
"""


@pytest.fixture
def layered(home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An entry point and one file for each state an include can be in."""
    monkeypatch.setenv('PATH', '/usr/bin:/bin', prepend=':')
    entry = home / '.config' / 'git' / 'config'
    entry.parent.mkdir(parents=True)
    entry.write_text(ENTRY)
    (entry.parent / 'leaf.cfg').write_text(LEAF)
    (entry.parent / 'empty.cfg').write_text('')
    for conditional in ('elsewhere.cfg', 'personal.cfg'):
        (entry.parent / conditional).write_text('[user]\n\tname = Someone\n')
    (home / 'scoped.cfg').write_text('[credential "https://Example.invalid"]\n\thelper = !helper\n')
    return entry


def test_the_document_says_which_includes_were_taken_and_what_each_file_said_last(layered: Path, home: Path) -> None:
    """A key that git accumulates, one that files agree on and one repeated in a single file are no conflict."""
    ran = CliRunner().invoke(app, ['identity', 'show', '--json'])

    assert ran.exit_code == ExitCode.ISSUE, ran.output
    document = json.loads(ran.stdout)
    beside, leaf = layered.parent, str(layered.parent / 'leaf.cfg')
    assert document['files'] == [str(layered), leaf, str(home / 'scoped.cfg')]
    assert [(one['source'], one['target'], one['condition'], one['taken'], one['undecided']) for one in document['includes']] == [
        (str(layered), leaf, '', True, False),
        (leaf, str(home / 'scoped.cfg'), '', True, False),
        (str(layered), str(beside / 'empty.cfg'), '', False, False),
        (str(layered), str(beside / 'never-deployed.cfg'), '', False, False),
        (str(layered), str(beside / 'elsewhere.cfg'), 'gitdir:/nowhere/that/exists/', False, False),
        (str(layered), str(beside / 'personal.cfg'), 'hasconfig:remote.*.url:https://example.invalid/**', False, True),
    ]
    assert document['conflicts'] == [
        {'key': key, 'files': 2, 'winner': {'origin': leaf, 'value': won}, 'losers': [{'origin': str(layered), 'value': lost}]}
        for key, won, lost in (
            ('core.pager', 'less', 'bat'),
            ('credential.usehttppath', 'false', 'true'),
            ('alias.multi', 'one line', '!f() {\n  echo hi\n}; f'),
        )
    ]

    layered.write_text('[core')
    unparsed = CliRunner().invoke(app, ['identity', 'show', '--json'])
    assert (unparsed.exit_code, unparsed.stdout) == (ExitCode.ISSUE, '')
    assert 'bad config line' in unparsed.stderr


def test_the_tree_tells_every_state_of_an_included_file_apart_and_shows_each_side_of_a_conflict(layered: Path) -> None:
    ran = CliRunner().invoke(app, ['identity', 'show'], env={'COLUMNS': '200'})

    tree, _, conflicts = ran.stdout.partition('\n\n')
    rows = dict(line.split('─ ', 1)[1].split('  ', 1) for line in tree.splitlines()[1:])
    assert list(rows) == ['leaf.cfg', 'scoped.cfg', 'empty.cfg', 'never-deployed.cfg', 'elsewhere.cfg', 'personal.cfg']
    states = {
        row.replace('  if gitdir:/nowhere/that/exists/', '').replace('  if hasconfig:remote.*.url:https://example.invalid/**', '')
        for row in rows.values()
    }
    assert len(states) == len(rows)
    assert [line.split()[:2] for line in conflicts.splitlines() if '.cfg' in line or 'config' in line] == [
        ['config', "'bat'"],
        ['leaf.cfg', "'less'"],
        ['config', "'true'"],
        ['leaf.cfg', "'false'"],
        ['config', "'!f()"],
        ['leaf.cfg', "'one"],
    ]
