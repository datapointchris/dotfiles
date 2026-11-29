"""One module per section of the help, so where a command goes is never a question.

The verbosity pair lives here rather than beside each command group because it is
the one option every reconciling leaf takes, in all three verbs and under every
resource. `--profile` lives here for the same reason. `--json` is declared per
module and that is fine — it differs in help text and in which leaves want it —
but a flag that must read identically on twenty leaves should have one definition.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from typing import Literal

import typer

from dotfiles import logging
from dotfiles.output import console
from dotfiles.output import error
from dotfiles.vocabulary import ExitCode

VerboseOption = typer.Option(
    0,
    '--verbose',
    '-v',
    count=True,
    metavar='',
    show_default=False,
    help='Every item examined, and every step; -vv adds the HTTP requests behind them',
)
QuietOption = typer.Option(False, '--quiet', '-q', help='The verdict alone, without the per-item evidence')
ProfileOption = typer.Option(
    None, '--profile', dir_okay=False, help='The profile to read, in place of ~/.config/dotfiles/profile.yml', show_default=False
)


def limit_option(what: str) -> Any:
    """`--limit`, saying which noun this verb counts.

    Here for the reason the verbosity pair is: four resources take this flag and it
    has to mean one thing on all of them. The noun is the half that differs — a
    listing counts runs, a stream counts lines — so it is a parameter, and one help
    string reading "lines" on a verb returning runs is a divergence a reader cannot
    see.

    **`None` is unbounded and `0` asks for nothing.** The caller computing its own
    bound, `--limit "$(remaining)"`, is the one that reaches zero, and it means none
    of them. `min=0` because a negative means one row to whoever typed it and slices
    from the far end to a list, and both answers exit 0.
    """
    return typer.Option(None, '--limit', '-n', min=0, help=f'The newest N {what} only')


def kept[T](items: Sequence[T], limit: int | None, *, newest_at: Literal['start', 'end']) -> list[T]:
    """The newest `limit` items, taken from whichever end holds them.

    `None` keeps every item and `0` keeps none. A falsy test cannot make that
    distinction: `items[:limit] if limit else items` answers a zero limit with
    everything, and `items[-limit:]` slices from the far end because `-0` is `0`.

    **The end is a parameter because the two sequences here are ordered
    oppositely**, and nothing else in either module states it.
    `runs.list_event_logs` and `runs.list_runs` sort newest first; a run's stream
    and a remote's shelf are written oldest first, one entry at a time. Written out
    at each site the two agree only by accident, and the accident is a sort order
    no test pins.
    """
    if limit is None:
        return list(items)
    return list(items[:limit]) if newest_at == 'start' else list(items[len(items) - limit :])


MEASURES_UPSTREAM = True
"""Every read verb measures. `--cached` is how a caller declines.

A verb was invoked because somebody wanted an answer, so it gives the current one.
`plan` and `apply` need it to be right about what a write would do, and `check`
needs it to answer "is anything here behind" at all — which is the question it was
asked. A figure up to `releases.TTL` old serves none of them.

The budget that would argue against it is not there. `check` is the verb that runs
unattended, and `schedule.INTERVAL_SECONDS` fires it once a day — one refresh a day
is not worth designing around. Conditional requests settle the rest: a revalidated
refresh bills a handful of requests rather than one per release, because GitHub does
not charge for a 304.
"""


EVERY_SOURCE = 'GitHub, the package managers and each plugin remote'
"""What a composite verb reaches. `main.plan`, `main.check` and `main.apply`."""

RELEASES_AND_MANAGERS = 'GitHub and the package managers'
"""What `packages` reaches: declared releases, and the managers holding packages back."""

THE_MANAGERS = 'the package managers'
"""What `system` reaches. It asks GitHub about nothing."""

EACH_PLUGIN_REMOTE = 'each plugin remote'
"""What `plugins` reaches. It asks no package manager."""


def refresh_flag(sources: str = EVERY_SOURCE) -> Any:
    """The currency axis, spelled one way on every verb that reads it.

    **Tri-state rather than a plain bool**, because `--offline` has to tell "not
    passed" from "passed false". Under a `True` default, `plan --offline` refuses
    itself as a contradiction for typing neither flag.

    **The default is in parentheses, never brackets.** Rich parses `[...]` in help
    text as a style tag and drops what it cannot resolve, so never write `[dim]`
    into text of your own. `show_default` cannot do it either, since the
    declared value is the tri-state `None`.

    **`sources` is a parameter because one line on eight leaves is wrong on four.**
    `system` asks GitHub about nothing and `plugins` asks no package manager. The
    spelling and default stay identical; only the sentence narrows.
    """
    return typer.Option(
        None,
        '--refresh/--cached',
        show_default=False,
        help=f'Ask {sources} what is newest, or answer from cache (default: refresh)',
    )


def currency(refresh: bool | None, *, offline: bool) -> bool:
    """Whether this run spends the network on upstream versions.

    The contradiction fires on an explicit `--refresh` alone. `--cached --offline`
    asks for the same thing twice rather than for two opposite things, and neither
    flag typed is the default, which cannot be a usage error.
    """
    if offline and refresh:
        contradiction('--offline', '--refresh')
    return MEASURES_UPSTREAM if refresh is None else refresh


def contradiction(first: str, second: str) -> None:
    """Refuse two flags that cancel each other, rather than picking one.

    Shared so the next pair does not go unguarded: `--offline --refresh` otherwise
    resolves silently to offline.

    `BadParameter`, so it exits 2 — a caller has to tell "you typed it wrong" from
    "it ran and failed", and only the first is worth retrying.
    """
    raise typer.BadParameter(f'{first} and {second} contradict each other; pass one')


def verbosity(verbose: int, quiet: bool) -> None:
    """Point the console sink at what the flags asked for, before anything logs.

    Counted `-v` with a `-q` beside it, as uv, ruff, cargo, rsync and curl all
    ship. The two together are a usage error rather than a precedence rule: either
    resolution is defensible, which is the tell that the caller meant neither.

    The file sink is untouched by both, because the questions asked after a failed
    install are only answerable if the detail was recorded while nobody wanted it.

    **Reconfigured here rather than left to the next `configure`.** Only the three
    recording verbs call `sinks.open_log`, so on a verb that opens no log `-v`
    would record a choice nothing reads. Nothing has opened the file sink this
    early, so rebuilding the console here drops no handler.
    """
    if verbose and quiet:
        raise typer.BadParameter('--verbose and --quiet ask for opposite things; pass one')
    logging.choose_console(verbose, quiet)
    logging.configure()
