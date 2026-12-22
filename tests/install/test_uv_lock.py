"""Turning a `uv.lock` into what `uv tool install` takes.

`tests/install/test_uvtool.py` drives real uv over a real lock. These hold the
decisions under it: which line is a constraint, which an override, which neither, and
which extras an override carries.
"""

from __future__ import annotations

from dotfiles import uv_lock

EXPORTED = """\
click==8.3.1
colorama==0.4.6 ; sys_platform == 'win32'
gitdep @ git+https://example.test/gitdep@abc123 ; sys_platform == 'linux'
toon-format @ git+https://github.com/toon-format/toon-python@8dfb593ed1c2b1442f1dd161406e1f7b8ae16573
./packages/helper

typer==0.20.0
"""


def test_a_registry_pin_constrains_and_a_git_pin_overrides_with_the_extras_asked_of_it() -> None:
    """A marker keeps a win32-only pin from constraining anything on linux. A path
    requirement is neither, because it is inside the commit being installed."""
    assert uv_lock.parse(EXPORTED, {'gitdep': frozenset({'yaml', 'cli'})}) == uv_lock.Pins(
        constraints=('click==8.3.1', "colorama==0.4.6 ; sys_platform == 'win32'", 'typer==0.20.0'),
        overrides=(
            "gitdep[cli,yaml] @ git+https://example.test/gitdep@abc123 ; sys_platform == 'linux'",
            'toon-format @ git+https://github.com/toon-format/toon-python@8dfb593ed1c2b1442f1dd161406e1f7b8ae16573',
        ),
    )


def test_extras_are_gathered_from_every_edge_of_the_runtime_closure_and_no_other() -> None:
    """`helper[fast]` activates helper's own optional edge, which asks gitdep for `yaml`;
    the project asks it for `cli` directly. The export runs with `--no-default-groups`
    and no `--extra`, so a dev group and the project's own extras are outside it."""
    lock = {
        'package': [
            {
                'name': 'tool',
                'source': {'editable': '.'},
                'dependencies': [{'name': 'helper', 'extra': ['fast']}, {'name': 'gitdep', 'extra': ['cli']}],
                'optional-dependencies': {'all': [{'name': 'gitdep', 'extra': ['unasked']}]},
                'dev-dependencies': {'dev': [{'name': 'gitdep', 'extra': ['test']}]},
            },
            {'name': 'helper', 'optional-dependencies': {'fast': [{'name': 'gitdep', 'extra': ['yaml']}]}},
            {'name': 'gitdep', 'source': {'git': 'https://example.test/gitdep#abc123'}},
        ]
    }

    assert uv_lock.requested_extras(lock) == {'helper': {'fast'}, 'gitdep': {'cli', 'yaml'}}
