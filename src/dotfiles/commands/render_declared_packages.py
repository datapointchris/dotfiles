"""The text form of the declared packages, for the leaves that browse them.

`declaration.py` answers what `packages.yml` declares. Each `render_*` function here
turns one of its answers into the text a leaf hands `output.emit_text`. `--json` goes
round this module, through each record's own `as_dict`.

The colors are ANSI constants rather than Rich styles. Rich wraps a line at the
terminal's width and reads square brackets as markup, and `packages search` prints
tags as `[git, tui]`.
"""

from __future__ import annotations

import dataclasses as dc
import os
import shutil
import sys
import textwrap
from collections.abc import Iterable
from collections.abc import Sequence
from enum import Enum

from dotfiles.declaration import LIST_EVERY_PACKAGE
from dotfiles.declaration import METADATA_FIELDS
from dotfiles.declaration import Counts
from dotfiles.declaration import InstallStatus
from dotfiles.declaration import Listed
from dotfiles.declaration import Shown


class Color(Enum):
    """ANSI color codes."""

    RESET = '\033[0m'
    CYAN = '\033[0;36m'
    GREEN = '\033[0;32m'
    YELLOW = '\033[0;33m'
    BRIGHT_CYAN = '\033[0;96m'
    BRIGHT_BLACK = '\033[0;90m'


def use_color() -> bool:
    """Preference, then override, then detection.

    NO_COLOR is the user saying they do not want color and wins outright.
    FORCE_COLOR answers the different question "is this a terminal", for a caller
    that knows the detection is wrong. Treating them as one chain lets a
    FORCE_COLOR inherited from a CI image overrule a user who asked for none.

    The same order as `colors.sh` `color_enabled`, which is the shell half of
    this and the reason both spellings agree.
    """
    if os.environ.get('NO_COLOR'):
        return False
    if os.environ.get('FORCE_COLOR'):
        return True
    return sys.stdout.isatty() and os.environ.get('TERM', '') != 'dumb'


def colorize(text: str, color: Color) -> str:
    """The text in this color where color is wanted, and unchanged where it is not."""
    return f'{color.value}{text}{Color.RESET.value}' if use_color() else text


def joined(lines: Iterable[str]) -> str:
    """The lines as one text, each with its own newline, so no lines are the empty string."""
    return ''.join(f'{line}\n' for line in lines)


def column_width(values: Iterable[object], cap: int | None = None) -> int:
    """The column these values fit, measured to the widest and capped where asked.

    No values measures the same as one empty value, so a caller's own check for an
    empty result decides only the wording it prints for one.
    """
    width = max((len(str(value)) for value in values), default=0) + 2
    return width if cap is None else min(width, cap)


NAME_CEILING = 30
"""The widest the name column of a listing grows, whatever the longest name is."""

DESCRIPTION_FLOOR = 20
"""The fewest columns a listing's description wraps into beside the names.
A terminal leaving less puts each description under its name instead."""

DESCRIPTION_UNDER = '  '
"""What a description printed under its name is indented by."""


def listed_rows(name: str, description: str, name_width: int, width: int) -> list[str]:
    """The lines a listing prints for one package, on a terminal `width` columns wide.

    A description left to the terminal wraps back to column 0, under the names, so
    the list stops reading as two columns. It wraps inside its own column instead.
    Words stay whole, because a URL or a package name broken across lines is not
    the one declared.
    """
    column = name_width + 1

    def wrapped(room: int) -> list[str]:
        return textwrap.wrap(description, max(room, 1), break_long_words=False, break_on_hyphens=False)

    if width - column >= DESCRIPTION_FLOOR:
        first, *rest = wrapped(width - column) or ['']
        return [f'{name:<{name_width}} {first}'.rstrip(), *(f'{"":<{column}}{line}' for line in rest)]
    return [name, *(f'{DESCRIPTION_UNDER}{line}' for line in wrapped(width - len(DESCRIPTION_UNDER)))]


def render_listed(packages: Sequence[Listed]) -> str:
    """Each package's name beside its description."""
    if not packages:
        return joined(['No packages found'])

    name_width = column_width((package.name for package in packages), cap=NAME_CEILING)
    width = shutil.get_terminal_size().columns
    return joined(line for package in packages for line in listed_rows(package.name, package.description, name_width, width))


def format_status(status: InstallStatus, path: str | None) -> str | None:
    """Format installation status for display."""
    if status == InstallStatus.INSTALLED:
        return colorize(f'✓ {path}', Color.GREEN)
    if status == InstallStatus.APP_ONLY:
        return colorize(f'⚠ app exists but CLI not in PATH: {path}', Color.YELLOW)
    if status == InstallStatus.NOT_AVAILABLE:
        return None
    return colorize('✗ not installed', Color.BRIGHT_BLACK)


@dc.dataclass(frozen=True, slots=True)
class Row:
    """One `label: value` line of a `show` block."""

    label: str
    value: str
    indent: int = 0
    opens: str | None = None
    """A blank line before this row, and this heading under it where non-empty.

    None where the row continues the group above it.
    """


def platform_rows(package: Shown) -> list[Row]:
    """The indented per-manager names, the first of them opening the group."""
    return [
        Row(manager, str(name), indent=2, opens='Platform Packages:' if index == 0 else None)
        for index, (manager, name) in enumerate(package.platforms.items())
    ]


def show_rows(package: Shown) -> list[Row]:
    """Every row `show` prints for one entry, in the order it prints them.

    The one description of the block. `value_column` measures it and `shown_block`
    renders it, so a row lands on the same column as its neighbors by being the
    object they were measured from. A row printed from anywhere else would be
    padded against a width that never saw it.
    """
    rows = [
        Row('Description', str(package.description or 'N/A')),
        Row('Section', package.section),
        Row('Tags', ', '.join(package.tags) or 'none'),
        *platform_rows(package),
        *(Row(label, str(package.metadata[field])) for field, label in METADATA_FIELDS if field in package.metadata),
    ]
    status = format_status(package.status, package.path)
    return [*rows, Row('Status', status, opens='')] if status else rows


def value_column(rows: list[Row]) -> int:
    """Where every value in one block starts, counted from the front of the line.

    Measured off the rows themselves, so a label added to `show_rows` widens the
    block rather than overrunning it. An indented row spends part of the column
    on its indent and lands its value with the rest.
    """
    return max(row.indent + len(row.label) for row in rows) + 2


def render_row(row: Row, column: int) -> str:
    """One rendered line, its value starting at `column`."""
    return f'{" " * row.indent}{f"{row.label}:":<{column - row.indent}}{row.value}'


def shown_block(package: Shown) -> list[str]:
    """The lines `show` prints for one entry."""
    rows = show_rows(package)
    column = value_column(rows)
    lines = ['', colorize(f'Package: {package.name}', Color.CYAN), '━' * 40, '']
    for row in rows:
        if row.opens is not None:
            lines.append('')
            if row.opens:
                lines.append(row.opens)
        lines.append(render_row(row, column))
    return [*lines, '']


def render_shown(packages: Sequence[Shown]) -> str:
    """One block per entry, in the order given."""
    return joined(line for package in packages for line in shown_block(package))


def render_matching(query: str, packages: Sequence[Shown]) -> str:
    """Each entry the query matched, or how to list them all where it matched none."""
    if not packages:
        return joined([f"no package matches '{query}' — list every package with: {LIST_EVERY_PACKAGE}"])

    name_width = column_width(package.name for package in packages)
    section_width = column_width(package.section for package in packages)
    lines = []
    for package in packages:
        tags = f'[{", ".join(package.tags)}]' if package.tags else ''
        lines.append(f'{package.name:<{name_width}} {package.section:<{section_width}} {tags}')
        lines.append(f'  {package.description}')
        if status := format_status(package.status, package.path):
            lines.append(f'  {status}')
        lines.append('')
    return joined(lines)


def counted_table(heading: str, counts: dict[str, int]) -> list[str]:
    """One heading over a name and its count per line."""
    return [f'{heading:<24} {"Count":>5}', '─' * 32, *(f'{name:<24} {count:5d}' for name, count in counts.items())]


def render_counted(counts: Counts) -> str:
    """The count per section with their total, then the count per tag."""
    title = 'Package Statistics'
    underline = ('─' if use_color() else '-') * (len(title) + 15)
    tags = counted_table('Tag', counts.tags) if counts.tags else ['No tags declared. An entry carries them as `tags: [gui, terminal]`.']
    return joined(
        [
            '',
            title,
            colorize(underline, Color.BRIGHT_CYAN),
            '',
            *counted_table('Section', counts.sections),
            '─' * 32,
            f'{"Total":<24} {counts.total:5d}',
            '',
            *tags,
        ]
    )
