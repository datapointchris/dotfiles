"""The masthead, asserted on what makes it decoration rather than output.

Each failure is silent. Art printed through Rich's markup parser comes back subtly
wrong: a row ending in `\\` escapes the closing tag after it. A banner on stdout
corrupts a `--json` parse. A font wider than the terminal is cut off beside one that
would have fitted. And a banner written off a terminal lands in the journal, where
the scheduled `check` writes.
"""

from __future__ import annotations

import random

import pytest
from rich.text import Text
from typer.testing import CliRunner

from dotfiles import banner
from dotfiles.main import app


@pytest.fixture
def terminal(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """A stderr that Rich takes for a wide terminal. It reads each of these at every print."""
    monkeypatch.delenv('NO_COLOR', raising=False)
    monkeypatch.setenv('FORCE_COLOR', '1')
    monkeypatch.setenv('TERM', 'xterm')
    monkeypatch.setenv('COLUMNS', '200')
    return monkeypatch


def rows(printed: str) -> tuple[str, ...]:
    return tuple(line.rstrip() for line in Text.from_ansi(printed).plain.splitlines() if line.strip())


@pytest.mark.parametrize('width', [200, 61, 20])
def test_a_terminal_is_shown_every_font_it_has_room_for_or_the_narrowest_cropped(
    width: int, terminal: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """Seeded, so the sixty draws reach every font that fits on every run."""
    terminal.setenv('COLUMNS', str(width))
    fonts = [art for art in banner.FONTS if banner.widest(art) <= width] or [min(banner.FONTS, key=banner.widest)]

    shown = set()
    for seed in range(60):
        random.seed(seed)
        banner.show()
        written = capsys.readouterr()
        assert written.out == ''
        shown.add(rows(written.err))

    assert shown == {rows('\n'.join(line[:width] for line in art)) for art in fonts}


@pytest.mark.parametrize(('variable', 'value'), [('FORCE_COLOR', ''), ('DOTFILES_LOG_LEVEL', 'warning')], ids=['off a terminal', '-q'])
def test_the_banner_is_silent_where_nobody_asked_for_it(
    variable: str, value: str, terminal: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    terminal.setenv(variable, value)

    banner.show()

    assert capsys.readouterr().err == ''


def test_every_ramp_colors_the_shortest_font_end_to_end() -> None:
    """The ramp is spread across the rows rather than indexed by row number, so a
    three-row font shows all three colors instead of losing the last one."""
    shortest = min(banner.FONTS, key=len)

    for ramp in banner.RAMPS:
        assert set(banner.styles(shortest, ramp)) == set(ramp)


def test_the_help_screen_opens_with_the_banner(terminal: pytest.MonkeyPatch) -> None:
    """`--help` exits during parsing and never reaches the root callback, so the banner
    there hangs on the root group's class."""
    printed = rows(CliRunner().invoke(app, ['--help']).stderr)

    assert printed in {rows('\n'.join(art)) for art in banner.FONTS}
