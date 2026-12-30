"""Where `tmuxctl` puts a pane, decided without a tmux server anywhere near it.

`place()` is a pure function over window dimensions, the panes already there, and
what is being placed. That is the whole reason the module is arranged this way:
the size rule, pair adjacency and which window a worker may join are the behavior
worth pinning, and every one of them is reachable here for the cost of building a
dataclass.

The windows these tests build carry the arithmetic tmux itself performs. The
widths were checked against a live server and are config-independent: two columns
of a 377-wide window are 188 wide at lefts 0 and 189, and three are 125 wide.
How many rows a column has is not -- `pane-border-status` takes one per pane --
so `layout()` models a client that spends a row on the border, and the
real-server cases assert relationships rather than row counts.

Three layers are covered, because the pure one alone was not enough. `place()` and
its helpers are exercised directly. `execute()` and the command functions run
against a recorded `subprocess.run`, so the argv is the subject. And the cases at
the end drive a real tmux server started for the test, because a stub proves the
decisions and cannot prove what tmux does with them -- every defect that reached
review lived in that gap.

Run with: pytest tests/apps/test_tmuxctl.py
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import time
from itertools import chain
from pathlib import Path
from typing import Any

import pytest

WINDOW = 377
HEIGHT = 81
"""The measured window this whole layout was derived from. Every expected number
below is computed from these two rather than restated, so a test says which rule
produced it."""

needs_tmux = pytest.mark.interpreter('tmux')
"""A real tmux, declared rather than skipped by hand.

A plain `skipif` is silently skipped on a runner without tmux, which is the exact
failure `--require-interpreters` exists to stop."""


def layout(
    module,
    window_id: str,
    columns,
    width: int = WINDOW,
    height: int = HEIGHT,
    session: str = 'system',
    dedicated: bool = False,
    name: str = '',
    opener: str = '',
    capacity: int = 0,
    arrivals: tuple[str, ...] = (),
):
    """A window laid out the way tmux lays one out.

    `columns` is a list of columns, each a list of `(pane_id, role)` or
    `(pane_id, role, pair)`. `opener`, `capacity` and `arrivals` are the seating
    marks a window opened for a worker carries.

    The two axes hand their remainder to opposite ends, and that is tmux's own
    behavior rather than an inconsistency here. Columns are reflowed left to
    right by `resize-pane -x`, so the rightmost absorbs what is left over. A row
    is made by `split-window -v -l <n>`, which gives the new *bottom* pane that
    many rows and leaves the rest on the pane above -- so a worker is the taller
    half of its pair. A helper that got that backwards would build every fixture
    with the pair inverted, and the readability boundary is one row wide.

    The row total models a client spending one row on a pane border, which is one
    configuration among several. What the fixture has to be is internally
    consistent -- the heights and the dividers add up to the column -- because
    the module only ever divides the height it is handed.
    """
    count = len(columns)
    share = (width - (count - 1)) // count
    panes = []
    left = 0
    for index, column in enumerate(columns):
        column_width = share if index < count - 1 else width - left
        rows = len(column)
        lower = (height - 1 - (rows - 1)) // rows
        heights = [height - 1 - (lower + 1) * (rows - 1)] + [lower] * (rows - 1)
        top = 0
        for row, spec in enumerate(column):
            pane_id, role = spec[0], spec[1]
            pair = spec[2] if len(spec) > 2 else ''
            panes.append(
                module.Pane(
                    pane_id=pane_id,
                    left=left,
                    top=top,
                    width=column_width,
                    height=heights[row],
                    role=module.Role(role),
                    pair=pair,
                )
            )
            top += heights[row] + 1
        left += column_width + 1
    return module.Window(
        window_id=window_id,
        width=width,
        height=height,
        session=session,
        dedicated=dedicated,
        panes=tuple(panes),
        name=name,
        opener=opener,
        capacity=capacity,
        arrivals=arrivals,
    )


@pytest.fixture
def build(tmuxctl):
    """`layout` with the module already bound, so a test names only its panes."""

    def make(window_id, columns, **kwargs):
        return layout(tmuxctl, window_id, columns, **kwargs)

    return make


@pytest.fixture
def worker_request(tmuxctl):
    def make(caller='%1', **kwargs):
        return tmuxctl.Request(role=tmuxctl.Role.WORKER, caller=caller, **kwargs)

    return make


@pytest.fixture
def reviewer_request(tmuxctl):
    def make(partner, caller='%1', **kwargs):
        return tmuxctl.Request(role=tmuxctl.Role.REVIEWER, caller=caller, partner=partner, **kwargs)

    return make


def every_pane(tmuxctl) -> list:
    """Every pane on the server, flattened out of the windows holding them."""
    found = []
    for window in tmuxctl.read_workspace():
        found.extend(window.panes)
    return found


def refusal(tmuxctl, raised) -> str:
    """The refusal a raised `Usage` carries, as a value rather than its wording."""
    assert isinstance(raised.value, tmuxctl.Usage)
    return raised.value.refusal


# --- the helper this file's fixtures are built on ---


def test_the_helper_reproduces_the_column_widths_a_real_tmux_produces(build):
    # Measured on a live 377x81 server before any of these fixtures were written.
    # A wrong helper would make every test below agree with a wrong module.
    one = build('@1', [[('%0', 'coordinator')]])
    assert [(pane.left, pane.width) for pane in one.panes] == [(0, 377)]

    two = build('@2', [[('%0', 'coordinator')], [('%1', 'worker')]])
    assert [(pane.left, pane.width) for pane in two.panes] == [(0, 188), (189, 188)]

    three = build('@3', [[('%0', 'coordinator')], [('%1', 'worker')], [('%2', 'worker')]])
    assert [(pane.left, pane.width) for pane in three.panes] == [(0, 125), (126, 125), (252, 125)]


def test_the_helper_puts_the_taller_half_of_a_pair_on_the_worker(build):
    # `split-window -v -l <n>` gives the new bottom pane n rows and leaves the
    # rest on the pane above, so the worker is never the shorter half.
    window = build('@1', [[('%1', 'worker'), ('%2', 'reviewer', '%1')]])
    worker, reviewer = window.panes
    assert (worker.height, reviewer.height) == (40, 39)
    assert worker.top == 0
    assert reviewer.top == 41


def test_the_helper_stays_correct_at_the_readability_boundary(tmuxctl, build):
    # A window gives one row to the pane border before anything is split, so 72
    # rows is the smallest that stacks two readable panes and 71 is one short.
    # The fixture has to agree with the real thing on exactly that row, because
    # it is the row the verdict turns on.
    fits = build('@1', [[('%1', 'worker'), ('%2', 'reviewer', '%1')]], height=2 * tmuxctl.MIN_ROWS + 2)
    assert [pane.height for pane in fits.panes] == [tmuxctl.MIN_ROWS, tmuxctl.MIN_ROWS]

    short = build('@2', [[('%1', 'worker'), ('%2', 'reviewer', '%1')]], height=2 * tmuxctl.MIN_ROWS + 1)
    assert [pane.height for pane in short.panes] == [tmuxctl.MIN_ROWS, tmuxctl.MIN_ROWS - 1]


# --- the size rule, which every other number here is derived from ---


def test_the_measured_window_holds_three_columns_and_two_rows(tmuxctl):
    assert tmuxctl.fits_across(WINDOW) == 3
    assert tmuxctl.fits_down(HEIGHT) == 2


def test_a_column_count_leaves_room_for_the_divider_between_columns(tmuxctl):
    # Two 120-wide panes need 241 columns, not 240: the border between them is a
    # column of its own. A plain floor division answers two at 240 and is wrong.
    assert tmuxctl.fits_across(2 * tmuxctl.MIN_COLUMNS) == 1
    assert tmuxctl.fits_across(2 * tmuxctl.MIN_COLUMNS + 1) == 2


def test_a_narrower_client_holds_fewer_columns(tmuxctl):
    assert tmuxctl.fits_across(250) == 2
    assert tmuxctl.fits_across(130) == 1
    assert tmuxctl.fits_across(100) == 0


def test_a_shorter_client_cannot_stack_a_pair(tmuxctl):
    # One row short of the column rule, and the asymmetry is tmux's: a pane gives
    # a row to its own border and no column to it. Two 35-row panes need 72 rows,
    # and at 71 the split really does produce a 34-row pane.
    assert tmuxctl.fits_down(2 * tmuxctl.MIN_ROWS + 1) == 1
    assert tmuxctl.fits_down(2 * tmuxctl.MIN_ROWS + 2) == 2
    assert tmuxctl.fits_down(HEIGHT) == 2


def test_an_even_share_matches_what_tmux_divides_a_window_into(tmuxctl):
    assert tmuxctl.even_share(WINDOW, 1) == WINDOW
    assert tmuxctl.even_share(WINDOW, 2) == 188
    assert tmuxctl.even_share(WINDOW, 3) == 125


def test_one_predicate_decides_readable_on_both_axes(tmuxctl):
    assert tmuxctl.readable(tmuxctl.MIN_COLUMNS, tmuxctl.MIN_ROWS)
    assert not tmuxctl.readable(tmuxctl.MIN_COLUMNS - 1, tmuxctl.MIN_ROWS)
    assert not tmuxctl.readable(tmuxctl.MIN_COLUMNS, tmuxctl.MIN_ROWS - 1)


# --- the target layout, built one placement at a time ---


def coordinator_window(build):
    """A coordinator as `coordinator claim` leaves it: alone with its monitor, in a window it claimed."""
    return build('@1', [[('%1', 'coordinator')], [('%9', 'monitor')]], dedicated=True, name='billing')


def seated(build, columns, window_id='@2', arrivals=None, capacity=2, opener='%1', **kwargs):
    """A window opened for `opener`'s workers, by default with every worker in it arrived and still there."""
    if arrivals is None:
        specs = chain.from_iterable(columns)
        arrivals = tuple(spec[0] for spec in specs if spec[1] == 'worker')
    return build(window_id, columns, opener=opener, capacity=capacity, arrivals=arrivals, **kwargs)


def test_a_worker_never_opens_beside_its_caller(tmuxctl, build, worker_request):
    # Whatever the caller is. A coordinator's window has room for two more
    # columns here, and an unmarked shell's window as much, and neither is split.
    for caller in (coordinator_window(build), build('@1', [[('%1', 'unknown')]])):
        placement = tmuxctl.place([caller], worker_request())

        assert placement.opens_window
        assert placement.near == '@1', 'the window opens beside the caller, so it lands in its session'
        assert placement.seating == tmuxctl.Seating(opener='%1', capacity=tmuxctl.PER_WINDOW)


def test_a_new_column_splits_the_rightmost_pane_this_tool_placed(tmuxctl, build, worker_request):
    window = seated(build, [[('%2', 'worker'), ('%3', 'reviewer', '%2')]])
    placement = tmuxctl.place([coordinator_window(build), window], worker_request())

    # The worker, not its reviewer: a column is split at its top pane so the new
    # column arrives beside the whole pair rather than beside its lower half.
    assert placement.target == '%2'


def test_a_reviewer_sits_directly_below_its_worker(tmuxctl, build, reviewer_request):
    window = build('@1', [[('%1', 'coordinator')], [('%2', 'worker')]])
    placement = tmuxctl.place([window], reviewer_request('%2'))

    assert placement.window == '@1'
    assert placement.target == '%2'
    assert placement.direction is tmuxctl.Direction.BELOW
    assert placement.pair == '%2'
    assert placement.readable


def test_a_pair_splits_the_measured_window_into_the_two_readable_halves(tmuxctl, build, reviewer_request):
    window = build('@1', [[('%1', 'coordinator')], [('%2', 'worker')]])
    placement = tmuxctl.place([window], reviewer_request('%2'))

    # 39 to the new reviewer, 40 left on the worker, which is what tmux produced
    # on the window this was measured on. Both are over the 35-row minimum.
    assert placement.size == 39
    assert tmuxctl.readable(125, placement.size)
    assert tmuxctl.readable(125, HEIGHT - 1 - 1 - placement.size)


def test_a_reviewer_never_moves_to_another_window_to_find_room(tmuxctl, build, reviewer_request):
    # A pair is a unit, so a client too short to stack one has no answer that
    # separates them. The placement stands and reports that it is under the size.
    short = build('@1', [[('%1', 'coordinator')], [('%2', 'worker')]], height=40)
    placement = tmuxctl.place([short], reviewer_request('%2'))

    assert placement.window == '@1'
    assert placement.target == '%2'
    assert not placement.readable


def test_the_readability_boundary_for_a_pair_is_where_fits_down_puts_it(tmuxctl, build, reviewer_request):
    # The two have to agree, which is why `beneath` asks `readable` rather than
    # comparing against the minimums a second time.
    tall = build('@1', [[('%2', 'worker')]], height=2 * tmuxctl.MIN_ROWS + 2)
    short = build('@1', [[('%2', 'worker')]], height=2 * tmuxctl.MIN_ROWS + 1)

    assert tmuxctl.place([tall], reviewer_request('%2', caller='%2')).readable
    assert not tmuxctl.place([short], reviewer_request('%2', caller='%2')).readable


# --- which window a worker joins, and which it never does ---


def test_a_window_that_lost_a_worker_takes_no_other(tmuxctl, build, worker_request):
    # Reached with `--per-window 3`: three seats and one worker present, so only
    # the loss refuses. A window refilled after a close would carry a name listing
    # work that is gone.
    window = seated(build, [[('%2', 'worker')]], arrivals=('%2', '%4'), capacity=3)
    placement = tmuxctl.place([coordinator_window(build), window], worker_request(per_window=3))

    assert window.lost_a_worker
    assert tmuxctl.free_columns(window) > 0
    assert placement.opens_window


def test_per_window_one_is_a_window_of_its_own_from_both_sides(tmuxctl, build, worker_request):
    # A window opened to seat one takes nobody else, and a request for one joins nobody.
    alone = seated(build, [[('%2', 'worker')]], capacity=1)
    roomy = seated(build, [[('%4', 'worker')]], window_id='@3')

    assert tmuxctl.place([coordinator_window(build), alone], worker_request()).opens_window
    assert tmuxctl.place([coordinator_window(build), roomy], worker_request(per_window=1)).opens_window
    assert not tmuxctl.place([coordinator_window(build), roomy], worker_request()).opens_window


def test_a_seat_is_never_taken_where_the_column_would_be_unreadable(tmuxctl, build, worker_request):
    # Three seats asked for, and a 250-column client holds two readable columns.
    wide = seated(build, [[('%2', 'worker')], [('%4', 'worker')]], capacity=3)
    narrow = seated(build, [[('%2', 'worker')], [('%4', 'worker')]], capacity=3, width=250)

    joined = tmuxctl.place([coordinator_window(build), wide], worker_request(per_window=3))
    assert joined.window == '@2'
    assert joined.size == tmuxctl.even_share(WINDOW, 3)
    assert tmuxctl.place([coordinator_window(build), narrow], worker_request(per_window=3)).opens_window


def test_another_callers_worker_window_is_never_joined(tmuxctl, build, worker_request):
    # Two coordinators in one tmux session keep their work apart.
    theirs = seated(build, [[('%2', 'worker')]], opener='%8')
    placement = tmuxctl.place([coordinator_window(build), theirs], worker_request())

    assert placement.opens_window


def test_a_per_window_under_one_refuses(tmuxctl, build, worker_request):
    with pytest.raises(tmuxctl.Usage) as raised:
        tmuxctl.place([coordinator_window(build)], worker_request(per_window=0))
    assert refusal(tmuxctl, raised) is tmuxctl.Refusal.BAD_PER_WINDOW


def test_a_claimed_window_is_never_placed_into_even_with_no_monitor_in_it(tmuxctl, build):
    # The monitor is best effort, so it cannot be what marks the window. A machine
    # without the binary still gets a window no worker lands in.
    with_monitor = build('@2', [[('%1', 'coordinator')], [('%9', 'monitor')]], dedicated=True)
    without_monitor = build('@2', [[('%1', 'coordinator')]], dedicated=True)

    assert not tmuxctl.eligible(with_monitor)
    assert not tmuxctl.eligible(without_monitor)
    # And the same window without the mark would have been a target, which is what
    # makes the mark the thing doing the work here.
    assert tmuxctl.eligible(build('@2', [[('%1', 'coordinator')]]))


# --- a window is named for the work in it, once, when a worker lands ---


def test_a_worker_that_opens_a_window_names_it_with_its_work(tmuxctl, build, worker_request):
    placement = tmuxctl.place([coordinator_window(build)], worker_request(window_name='alpha'))

    assert placement.opens_window
    assert placement.title == 'alpha'


def test_a_window_opened_for_a_worker_with_no_name_is_called_the_default(tmuxctl, build, worker_request):
    placement = tmuxctl.place([coordinator_window(build)], worker_request())

    assert placement.opens_window
    assert placement.title == tmuxctl.WINDOW_NAME


def test_a_worker_joining_a_window_appends_its_name(tmuxctl, build, worker_request):
    alpha = seated(build, [[('%2', 'worker')]], name='alpha')
    placement = tmuxctl.place([coordinator_window(build), alpha], worker_request(window_name='beta'))

    assert placement.window == '@2'
    assert placement.title == 'alpha · beta'


def test_a_worker_with_no_name_leaves_an_existing_window_as_it_is(tmuxctl, build, worker_request):
    alpha = seated(build, [[('%2', 'worker')]], name='alpha')
    placement = tmuxctl.place([coordinator_window(build), alpha], worker_request())

    assert placement.window == '@2'
    assert placement.title is None


def test_a_name_the_window_already_carries_is_not_added_again(tmuxctl, build, worker_request):
    alpha = seated(build, [[('%2', 'worker')]], name='alpha')
    placement = tmuxctl.place([coordinator_window(build), alpha], worker_request(window_name='alpha'))

    assert placement.window == '@2'
    assert placement.title is None


def test_a_reviewer_leaves_its_workers_window_name_alone(tmuxctl, build, reviewer_request):
    alpha = seated(build, [[('%2', 'worker')]], name='alpha')
    placement = tmuxctl.place([coordinator_window(build), alpha], reviewer_request('%2', window_name='beta'))

    assert placement.title is None


# --- density is a ceiling, not a target ---


def test_a_partly_full_window_is_filled_before_an_emptier_one(tmuxctl, build, worker_request):
    fuller = seated(build, [[('%2', 'worker')], [('%4', 'worker')]], window_id='@3', capacity=3)
    emptier = seated(build, [[('%6', 'worker')]], window_id='@2', capacity=3)
    placement = tmuxctl.place([coordinator_window(build), emptier, fuller], worker_request(per_window=3))

    assert placement.window == '@3'


def test_windows_are_ordered_numerically_so_at_two_comes_before_at_eleven(tmuxctl):
    assert tmuxctl.window_order('@2') < tmuxctl.window_order('@11')


# --- the caller's own session ---


def test_a_worker_never_lands_in_another_tmux_session(tmuxctl, build, worker_request):
    # A window the caller opened, from a session it has since left, is a pane it
    # cannot see, in a window it did not mean to touch.
    elsewhere = seated(build, [[('%2', 'worker')]], session='alpha')
    home = build('@1', [[('%1', 'coordinator')]], session='beta', dedicated=True)
    placement = tmuxctl.place([elsewhere, home], worker_request(caller='%1'))

    assert placement.opens_window
    assert placement.near == '@1'


# --- a pane this tool did not place ---


def test_an_unmarked_pane_is_unknown_rather_than_one_of_ours(tmuxctl, build):
    window = build('@1', [[('%1', 'coordinator')], [('%9', 'unknown')]])
    assert not tmuxctl.ours(window.columns[1])
    assert tmuxctl.ours(window.columns[0])


def test_a_window_holding_a_hand_made_pane_is_never_placed_into(tmuxctl, build, worker_request):
    # Adding a column reflows every column in the window, so there is no way to
    # place beside somebody's pane without resizing it. Opening a window costs
    # nothing; losing a pane opened by hand is not recoverable.
    shared = seated(build, [[('%2', 'worker')], [('%8', 'unknown')]], width=500)
    assert tmuxctl.free_columns(shared) > 0, 'the window has room, so eligibility is what refuses'
    assert not tmuxctl.eligible(shared)

    placement = tmuxctl.place([coordinator_window(build), shared], worker_request())
    assert placement.opens_window


def test_a_hand_made_pane_takes_its_width_out_of_what_a_window_reports(tmuxctl, build):
    # Nothing places by this count any more, but reporting three free columns in
    # a window with room for one would be wrong on screen as well as in a decision.
    shared = build('@1', [[('%1', 'coordinator')], [('%9', 'unknown')]])
    assert tmuxctl.free_columns(shared) == 0

    alone = build('@2', [[('%1', 'coordinator')]])
    assert tmuxctl.free_columns(alone) == 2


def test_a_window_too_small_for_one_readable_pane_reports_no_room(tmuxctl, build):
    assert tmuxctl.free_columns(build('@1', [[('%1', 'coordinator')]], height=20)) == 0


# --- a coordinator, made only by claiming ---


def test_a_claim_names_the_window_it_stands_in_and_starts_a_monitor_only_where_alone(tmuxctl, build):
    shared = build('@1', [[('%1', 'unknown')], [('%8', 'unknown')]])
    alone = build('@1', [[('%1', 'unknown')]])

    beside = tmuxctl.claim([shared], '%1', 'billing')
    kept = tmuxctl.claim([alone], '%1', 'billing')

    assert (beside.window, beside.window_name) == ('@1', 'billing')
    assert beside.monitor == ''
    assert (kept.window, kept.window_name) == ('@1', 'billing')
    assert kept.monitor == tmuxctl.MONITOR_COMMAND


def test_a_claim_from_a_half_screen_terminal_keeps_the_coordinator_whole_and_starts_no_monitor(tmuxctl, build):
    half = tmuxctl.claim([build('@1', [[('%1', 'unknown')]], width=188)], '%1', 'billing')
    narrow = tmuxctl.claim([build('@1', [[('%1', 'unknown')]], width=100)], '%1', 'billing')

    assert half.cramped
    assert half.monitor == ''
    assert half.width == 188
    assert half.readable
    assert narrow.monitor == ''
    assert not narrow.readable


def test_a_subject_that_cannot_be_a_window_name_refuses(tmuxctl, build):
    for subject in ('', 'two words', '-flag'):
        with pytest.raises(tmuxctl.Usage) as raised:
            tmuxctl.claim([build('@1', [[('%1', 'unknown')]])], '%1', subject)
        assert refusal(tmuxctl, raised) is tmuxctl.Refusal.BAD_SUBJECT


# --- what refuses, and why ---


def test_a_reviewer_for_a_pane_that_is_not_there_refuses(tmuxctl, build, reviewer_request):
    window = build('@1', [[('%1', 'coordinator')]])
    with pytest.raises(tmuxctl.Usage) as raised:
        tmuxctl.place([window], reviewer_request('%404'))
    assert refusal(tmuxctl, raised) is tmuxctl.Refusal.NO_SUCH_PANE


def test_a_reviewer_with_no_worker_named_refuses(tmuxctl, build, reviewer_request):
    window = build('@1', [[('%1', 'coordinator')]])
    with pytest.raises(tmuxctl.Usage) as raised:
        tmuxctl.place([window], reviewer_request(''))
    assert refusal(tmuxctl, raised) is tmuxctl.Refusal.NO_PARTNER


def test_a_second_reviewer_for_one_worker_refuses(tmuxctl, build, reviewer_request):
    window = build('@1', [[('%1', 'coordinator')], [('%2', 'worker'), ('%3', 'reviewer', '%2')]])
    with pytest.raises(tmuxctl.Usage) as raised:
        tmuxctl.place([window], reviewer_request('%2'))
    assert refusal(tmuxctl, raised) is tmuxctl.Refusal.REVIEWER_TAKEN


def test_a_reviewer_moved_to_another_window_still_holds_its_workers_place(tmuxctl, build, reviewer_request):
    # The marks were kept precisely because they survive `break-pane`, so a guard
    # scoped to one window would be disarmed by the one operation they outlive.
    home = build('@1', [[('%1', 'coordinator')], [('%2', 'worker')]])
    moved = build('@2', [[('%3', 'reviewer', '%2')]])
    with pytest.raises(tmuxctl.Usage) as raised:
        tmuxctl.place([home, moved], reviewer_request('%2'))
    assert refusal(tmuxctl, raised) is tmuxctl.Refusal.REVIEWER_TAKEN


def test_a_reviewer_under_something_that_is_not_a_worker_refuses(tmuxctl, build, reviewer_request):
    window = build('@1', [[('%1', 'coordinator')]])
    with pytest.raises(tmuxctl.Usage) as raised:
        tmuxctl.place([window], reviewer_request('%1'))
    assert refusal(tmuxctl, raised) is tmuxctl.Refusal.NOT_A_WORKER


def test_a_worker_given_a_partner_refuses_rather_than_ignoring_it(tmuxctl, build, worker_request):
    window = build('@1', [[('%1', 'coordinator')]])
    with pytest.raises(tmuxctl.Usage) as raised:
        tmuxctl.place([window], worker_request(partner='%2'))
    assert refusal(tmuxctl, raised) is tmuxctl.Refusal.STRAY_PARTNER


def test_a_caller_that_is_not_on_this_server_refuses_on_both_paths(tmuxctl, build, worker_request, reviewer_request):
    # Reachable from a nested tmux or another socket. The worker path used to
    # invent a window and report `0 columns` as an ordinary success.
    window = build('@1', [[('%9', 'unknown')]])
    for request in (worker_request(caller='%404'), reviewer_request('%9', caller='%404')):
        with pytest.raises(tmuxctl.Usage) as raised:
            tmuxctl.place([window], request)
        assert refusal(tmuxctl, raised) is tmuxctl.Refusal.UNKNOWN_CALLER


def test_a_role_that_is_not_placed_refuses(tmuxctl, build):
    window = build('@1', [[('%1', 'coordinator')]])
    request = tmuxctl.Request(role=tmuxctl.Role.MONITOR, caller='%1')
    with pytest.raises(tmuxctl.Usage) as raised:
        tmuxctl.place([window], request)
    assert refusal(tmuxctl, raised) is tmuxctl.Refusal.UNPLACEABLE


def test_every_refusal_has_wording_and_every_wording_has_a_refusal(tmuxctl):
    # The enum is what a caller branches on and the table is what a reader sees.
    # A member with no entry raises KeyError at the moment it is needed most.
    assert set(tmuxctl.REFUSALS) == set(tmuxctl.Refusal)


# --- what tmux says about a window, and what it renders ---


def test_a_never_displayed_windows_stale_size_is_corrected_from_its_panes(tmuxctl):
    # Observed on a live server: tmux reported a window as 80x24 while it held a
    # 377x81 pane. Believing the window would place one column where three fit.
    pane = tmuxctl.Pane('%2', left=0, top=0, width=377, height=81)
    assert tmuxctl.reconcile(80, 24, [pane]) == (377, 81)


def test_a_window_that_agrees_with_its_panes_is_left_as_tmux_reports_it(tmuxctl):
    panes = [
        tmuxctl.Pane('%0', left=0, top=0, width=188, height=80),
        tmuxctl.Pane('%1', left=189, top=0, width=188, height=80),
    ]
    assert tmuxctl.reconcile(WINDOW, HEIGHT, panes) == (WINDOW, HEIGHT)


def test_an_empty_window_keeps_the_only_reading_there_is(tmuxctl):
    assert tmuxctl.reconcile(80, 24, []) == (80, 24)


# --- the format strings, where a session name with a space gets in ---


def test_a_session_name_with_a_space_in_it_parses_whole(tmuxctl):
    # A tmux session name can hold a space. A field after it would be shifted by
    # its contents, so it is last and the split stops before it.
    assert tmuxctl.parse_window('@1\t377\t81\t\t\t\t\ttwo words').session == 'two words'
    assert tmuxctl.WINDOW_FIELDS.endswith('#{session_name}')


def test_a_tab_inside_a_session_name_cannot_shift_a_column(tmuxctl):
    window = tmuxctl.parse_window('@1\t377\t81\t\t\t\t\tde\tinitiative')
    assert (window.width, window.height, window.session) == (377, 81, 'de\tinitiative')


def test_the_window_marks_are_read_off_their_own_options(tmuxctl):
    assert tmuxctl.parse_window('@1\t377\t81\tcoordinator\t\t\t\tsystem').dedicated
    bare = tmuxctl.parse_window('@1\t377\t81\t\t\t\t\tsystem')
    assert (bare.dedicated, bare.opener, bare.capacity, bare.arrivals) == (False, '', 0, ())

    seated = tmuxctl.parse_window('@2\t377\t81\t\t%1\t2\t%3 %5\tsystem')
    assert (seated.opener, seated.capacity, seated.arrivals) == ('%1', 2, ('%3', '%5'))


def test_only_one_free_text_field_is_ever_asked_for(tmuxctl):
    # The window name would be a second one, and two of them cannot both be last.
    assert '#{window_name}' not in tmuxctl.WINDOW_FIELDS
    assert tmuxctl.WINDOW_FIELDS.count('#{session_name}') == 1


def test_a_pane_with_no_marks_parses_the_same_as_one_carrying_all_three(tmuxctl):
    # An unset user option renders as an empty field rather than being dropped,
    # so the row always has nine fields and an unmarked pane is not a parse
    # failure -- it is a pane this tool did not place.
    assert tmuxctl.PANE_FIELDS.count('\t') == 8

    window_id, bare = tmuxctl.parse_pane('@1\t%2\t0\t0\t377\t80\t\t\t')
    assert window_id == '@1'
    assert bare == tmuxctl.Pane('%2', left=0, top=0, width=377, height=80, role=tmuxctl.Role.UNKNOWN, pair='', handle='')

    _, marked = tmuxctl.parse_pane('@1\t%3\t126\t41\t125\t39\treviewer\t%2\tphase-3-review')
    assert marked.handle == 'phase-3-review'
    assert marked.role is tmuxctl.Role.REVIEWER
    assert marked.pair == '%2'


def test_a_role_tmux_hands_back_that_is_not_one_of_ours_reads_as_unknown(tmuxctl):
    assert tmuxctl.read_role('something-else') is tmuxctl.Role.UNKNOWN
    assert tmuxctl.read_role('worker') is tmuxctl.Role.WORKER


# --- the tmux layer, where addressing goes wrong ---


BALANCE_READBACK = '%1\t0\n%99\t126\n%4\t252\n'
"""What `list-panes` answers the reflow with: one row per pane, id and left edge.

Three distinct lefts, so two get resized and the rightmost absorbs the remainder."""


@pytest.fixture
def recorded(tmuxctl, monkeypatch):
    """Run the module against a recorded `subprocess.run` and hand back every argv.

    Answers per verb rather than with one canned string. `-P -F '#{pane_id}'` wants
    a pane id back, the reflow wants a pane listing, and the read-back wants a
    size -- a fake returning the same thing to all three would have the module
    parse a pane id as a layout.
    """
    calls: list[list[str]] = []

    class Completed:
        def __init__(self, stdout: str) -> None:
            self.returncode = 0
            self.stdout = stdout
            self.stderr = ''

    def answer(argv: list[str]) -> str:
        if 'list-panes' in argv:
            return BALANCE_READBACK
        if 'display-message' in argv:
            return '125\t80\n'
        return '%99\n'

    def record(command: Any, *_args: Any, **_kwargs: Any) -> Completed:
        argv = list(command)
        calls.append(argv)
        return Completed(answer(argv))

    monkeypatch.setattr(tmuxctl.subprocess, 'run', record)
    monkeypatch.setattr(tmuxctl.shutil, 'which', lambda name: f'/usr/bin/{name}')

    class Recorded:
        def __init__(self) -> None:
            self.calls = calls

        def __call__(self, placement, command=('claude', 'go'), cwd='/tmp/work'):
            tmuxctl.execute(placement, command, cwd)
            return calls

    return Recorded()


def joining(build, columns=None, name=''):
    """A coordinator and one window of its workers with a seat left, so a worker placed now splits."""
    return [coordinator_window(build), seated(build, columns or [[('%2', 'worker')]], name=name)]


def test_every_target_is_a_pane_or_window_id_and_never_an_index(tmuxctl, build, worker_request, recorded):
    # Indices renumber on every split, so an index read before one names a
    # different pane after it. Measured while the geometry for this was taken:
    # splitting index 2 and then targeting index 3 hit the first column's lower
    # half rather than the second column.
    calls = recorded(tmuxctl.place(joining(build), worker_request()))

    targets = [call[call.index('-t') + 1] for call in calls if '-t' in call]
    assert targets, 'nothing was targeted at all, so this proves nothing'
    assert all(target.startswith(('%', '@')) for target in targets), targets


def test_the_new_pane_is_named_by_tmux_rather_than_matched_back_afterwards(tmuxctl, build, worker_request, recorded):
    calls = recorded(tmuxctl.place(joining(build), worker_request()))

    split = next(call for call in calls if 'split-window' in call)
    assert '-P' in split
    assert split[split.index('-F') + 1] == '#{pane_id}'
    listings = [call for call in calls if 'list-panes' in call]
    assert all(call[call.index('-F') + 1] == tmuxctl.COLUMN_FIELDS for call in listings)


def test_the_placed_pane_carries_its_role_on_itself(tmuxctl, build, reviewer_request, recorded):
    window = build('@1', [[('%1', 'coordinator')], [('%2', 'worker')]])
    calls = recorded(tmuxctl.place([window], reviewer_request('%2')))

    marks = [call for call in calls if 'set-option' in call and '-p' in call]
    assert [f'@{tmuxctl.PANE_ROLE}', 'reviewer'] == marks[0][-2:]
    assert [f'@{tmuxctl.PANE_PAIR}', '%2'] == marks[1][-2:]


def test_a_new_column_is_split_without_a_size_and_reflowed_afterwards(tmuxctl, build, worker_request, recorded):
    # Asking tmux for a column wider than the pane being split is refused
    # outright, and a reflow would overwrite the requested size anyway.
    calls = recorded(tmuxctl.place(joining(build), worker_request()))

    split = next(call for call in calls if 'split-window' in call)
    assert '-l' not in split
    resizes = [call for call in calls if 'resize-pane' in call]
    assert resizes, 'a new column that is never reflowed keeps the half tmux gave it'
    assert all(call[call.index('-x') + 1] == '188' for call in resizes)


def test_a_stacked_split_carries_its_size_because_nothing_reflows_it(tmuxctl, build, reviewer_request, recorded):
    window = build('@2', [[('%1', 'coordinator')], [('%2', 'worker')]])
    calls = recorded(tmuxctl.place([window], reviewer_request('%2')))

    split = next(call for call in calls if 'split-window' in call)
    assert split[split.index('-l') + 1] == '39'
    assert not [call for call in calls if 'resize-pane' in call]


def test_a_new_column_spans_the_full_window_height(tmuxctl, build, worker_request, recorded):
    # Without `-f`, `split-window -h` splits the pane rather than the window, and
    # the top pane of a stacked pair owns only the upper half of its column. A
    # second pair placed that way measured 125x20 beside a 251-wide reviewer.
    calls = recorded(tmuxctl.place(joining(build, [[('%2', 'worker'), ('%3', 'reviewer', '%2')]]), worker_request()))

    assert '-f' in next(call for call in calls if 'split-window' in call)


def test_a_reviewer_is_never_spanned_across_the_window(tmuxctl, build, reviewer_request, recorded):
    # `-f` on a stacked split spans the window's full width, which would lift the
    # reviewer out of its worker's column and break the pair.
    window = build('@1', [[('%1', 'coordinator')], [('%2', 'worker')]])
    calls = recorded(tmuxctl.place([window], reviewer_request('%2')))

    assert '-f' not in next(call for call in calls if 'split-window' in call)


def test_a_claim_dedicates_its_window_before_it_starts_the_monitor(tmuxctl, build, recorded):
    tmuxctl.perform_claim(tmuxctl.claim([build('@1', [[('%1', 'unknown')]])], '%1', 'billing'))
    calls = recorded.calls

    verbs = [call[1] for call in calls]
    assert 'break-pane' not in verbs
    assert verbs.index('rename-window') < verbs.index('split-window')

    dedication = next(call for call in calls if 'set-option' in call and '-w' in call)
    assert dedication[-2:] == [f'@{tmuxctl.WINDOW_ROLE}', 'coordinator']
    assert calls.index(dedication) < verbs.index('split-window')


def test_a_monitor_command_with_an_argument_is_resolved_by_its_first_word(tmuxctl, build, monkeypatch, recorded):
    # `shutil.which` takes a binary name, so a value carrying an argument came
    # back missing while the shell tmux runs it through would have found it.
    seen: list[str] = []

    def which(name):
        seen.append(name)
        # tmux itself still has to resolve, or the run refuses before it can
        # reach the question this test is about.
        return f'/usr/bin/{name}' if name in ('btop', 'tmux') else None

    monkeypatch.setattr(tmuxctl.shutil, 'which', which)
    tmuxctl.perform_claim(tmuxctl.claim([build('@1', [[('%1', 'unknown')]])], '%1', 'billing', 'btop --utf-force'))

    assert 'btop' in seen
    monitor = [call for call in recorded.calls if 'split-window' in call and 'btop --utf-force' in call]
    assert monitor, 'the monitor never started, so a command with a flag cannot carry one'


def test_a_new_window_opens_beside_the_caller_so_it_lands_in_that_session(tmuxctl, build, worker_request, recorded):
    calls = recorded(tmuxctl.place([coordinator_window(build)], worker_request()))

    opened = next(call for call in calls if 'new-window' in call)
    assert opened[opened.index('-t') + 1] == '@1'
    assert '-a' in opened


def test_a_joined_window_is_renamed_and_seated_only_once_the_command_is_running(tmuxctl, build, worker_request, recorded):
    # Written before the split, a refused split would leave the window naming,
    # and counting, a worker that never arrived.
    calls = recorded(tmuxctl.place(joining(build, name='alpha'), worker_request(window_name='beta')))

    verbs = [call[1] for call in calls]
    assert calls[verbs.index('rename-window')][2:] == ['-t', '@2', 'alpha · beta']
    assert verbs.index('split-window') < verbs.index('rename-window')

    arrivals = next(call for call in calls if f'@{tmuxctl.WINDOW_ARRIVALS}' in call)
    assert arrivals[-1] == '%2 %99', 'the pane tmux just made is added to the window it joined'
    assert verbs.index('split-window') < calls.index(arrivals)


def test_the_command_reaches_the_pane_as_its_own_arguments_under_the_shell_wrapper(tmuxctl, build, worker_request, recorded):
    calls = recorded(tmuxctl.place([coordinator_window(build)], worker_request()), command=('claude', 'read the brief'))

    opened = next(call for call in calls if 'new-window' in call)
    assert opened[-6:] == ['sh', '-c', tmuxctl.SHELL_AFTER_EXIT, 'sh', 'claude', 'read the brief']
    assert opened[opened.index('-c') + 1] == '/tmp/work'
    assert not any('remain-on-exit' in call for call in calls)


def test_the_pane_is_read_back_and_compared_against_what_was_announced(tmuxctl, build, worker_request, monkeypatch):
    # `place()` announces a size and nothing below it was held to that number.
    # The read-back is what makes a mismatch reportable rather than invisible.
    placement = tmuxctl.place(joining(build), worker_request())

    class Completed:
        def __init__(self, stdout):
            self.returncode = 0
            self.stdout = stdout
            self.stderr = ''

    def record(command, *_args, **_kwargs):
        argv = list(command)
        if 'list-panes' in argv:
            return Completed(BALANCE_READBACK)
        if 'display-message' in argv:
            return Completed('93\t80\n')
        return Completed('%99\n')

    monkeypatch.setattr(tmuxctl.subprocess, 'run', record)
    monkeypatch.setattr(tmuxctl.shutil, 'which', lambda name: f'/usr/bin/{name}')

    landed = tmuxctl.execute(placement, ('claude',), '')
    assert landed.width == 93
    assert not landed.as_planned, 'tmux gave 93 where the plan said 188'
    assert not landed.readable


def test_a_failed_reflow_is_reported_rather_than_discarded(tmuxctl, monkeypatch, capsys):
    # A reflow that fails leaves the column at the half-width the split gave it,
    # which is the outcome the whole tool exists to prevent, and nothing on
    # screen would have distinguished it from a balanced window.
    class Completed:
        def __init__(self, stdout, returncode=0, stderr=''):
            self.returncode = returncode
            self.stdout = stdout
            self.stderr = stderr

    def record(command, *_args, **_kwargs):
        argv = list(command)
        if 'list-panes' in argv:
            return Completed(BALANCE_READBACK)
        return Completed('', returncode=1, stderr='no space for new pane')

    monkeypatch.setattr(tmuxctl.subprocess, 'run', record)
    monkeypatch.setattr(tmuxctl.shutil, 'which', lambda name: f'/usr/bin/{name}')

    tmuxctl.balance_columns('@1', 125)
    assert 'no space for new pane' in capsys.readouterr().err


# --- exit codes, and what a caller is told to retry ---


def test_a_failed_tmux_call_is_not_reported_as_a_usage_error(tmuxctl, monkeypatch):
    # Nothing about the arguments is wrong and there are no different ones to try.
    # A caller told to retry a usage error would retry forever.
    class Completed:
        returncode = 1
        stdout = ''
        stderr = 'error connecting to /tmp/tmux-1000/nosuch (No such file or directory)'

    monkeypatch.setattr(tmuxctl.subprocess, 'run', lambda *a, **k: Completed())
    monkeypatch.setattr(tmuxctl.shutil, 'which', lambda name: f'/usr/bin/{name}')

    with pytest.raises(tmuxctl.TmuxFailed) as raised:
        tmuxctl.tmux('list-windows', '-a', '-F', tmuxctl.WINDOW_FIELDS)
    assert not isinstance(raised.value, tmuxctl.Usage)
    assert tmuxctl.FAILURE == 1
    assert tmuxctl.USAGE_ERROR == 2


def test_a_tmux_failure_names_the_subcommand_and_not_the_whole_argv(tmuxctl, monkeypatch):
    # Interpolating the argv put a tab-separated format string in front of a
    # reader who needed the one line tmux wrote.
    class Completed:
        returncode = 1
        stdout = ''
        stderr = 'error connecting to /tmp/tmux-1000/nosuch'

    monkeypatch.setattr(tmuxctl.subprocess, 'run', lambda *a, **k: Completed())
    monkeypatch.setattr(tmuxctl.shutil, 'which', lambda name: f'/usr/bin/{name}')

    with pytest.raises(tmuxctl.TmuxFailed) as raised:
        tmuxctl.tmux('list-windows', '-a', '-F', tmuxctl.WINDOW_FIELDS)
    message = str(raised.value)
    assert message == 'tmux list-windows: error connecting to /tmp/tmux-1000/nosuch'
    assert '#{' not in message


def test_a_machine_without_tmux_refuses_on_every_path_including_list(tmuxctl, monkeypatch):
    # `list` read the server directly and gave an eleven-frame traceback, because
    # the guard lived at an entry point only two of the three verbs reached.
    monkeypatch.setattr(tmuxctl.shutil, 'which', lambda _name: None)

    with pytest.raises(tmuxctl.Usage) as raised:
        tmuxctl.read_workspace()
    assert refusal(tmuxctl, raised) is tmuxctl.Refusal.NO_TMUX

    with pytest.raises(tmuxctl.Usage) as caller:
        tmuxctl.caller_pane()
    assert refusal(tmuxctl, caller) is tmuxctl.Refusal.NO_TMUX


def test_running_outside_tmux_refuses_with_its_own_reason(tmuxctl, monkeypatch):
    monkeypatch.setattr(tmuxctl.shutil, 'which', lambda name: f'/usr/bin/{name}')
    monkeypatch.delenv('TMUX', raising=False)
    monkeypatch.delenv('TMUX_PANE', raising=False)

    with pytest.raises(tmuxctl.Usage) as raised:
        tmuxctl.caller_pane()
    assert refusal(tmuxctl, raised) is tmuxctl.Refusal.OUTSIDE_TMUX


# --- the command surface ---


def test_the_bare_command_and_each_bare_resource_print_what_is_under_them(tmuxctl, monkeypatch, capsys):
    # Through `main()`, so a broken branch there fails here and not only argparse.
    under: dict[tuple[str, ...], Any] = {
        (): ('pane', 'coordinator'),
        ('pane',): tmuxctl.PANE_VERBS,
        ('coordinator',): tmuxctl.COORDINATOR_VERBS,
    }
    for argv, names in under.items():
        monkeypatch.setattr('sys.argv', ['tmuxctl', *argv])
        try:
            code = tmuxctl.main()
        except SystemExit as stopped:
            code = stopped.code
        assert code == 0, f'tmuxctl {" ".join(argv)} exited {code}'
        printed = capsys.readouterr().out
        assert [name for name in names if name not in printed] == []


def test_the_window_name_flag_defaults_to_no_name(tmuxctl):
    # Defaulting to the fallback would make every worker joining a window append `agents` to it.
    parsed = tmuxctl.build_parser().parse_args(['pane', 'plan', 'worker'])
    assert parsed.window_name == ''


def test_the_set_is_listed_and_never_shown(tmuxctl):
    # `list` owns the set and `show` owns a single instance. This verb prints
    # every window on the server.
    parser = tmuxctl.build_parser()
    assert parser.parse_args(['pane', 'list']).pane_verb == 'list'
    with pytest.raises(SystemExit):
        parser.parse_args(['pane', 'show'])


# --- the marks, from writing to retiring ---


def test_a_refused_open_leaves_no_mark_behind(tmuxctl, build, monkeypatch):
    # Nothing ever cleared a mark, so a pane marked before a refusal stayed a
    # coordinator for the server's life and its window kept reading as a target.
    calls: list[list[str]] = []

    class Completed:
        returncode = 0
        stdout = '%99\n'
        stderr = ''

    def record(command, *_args, **_kwargs):
        calls.append(list(command))
        return Completed()

    monkeypatch.setattr(tmuxctl.subprocess, 'run', record)
    monkeypatch.setattr(tmuxctl.shutil, 'which', lambda name: f'/usr/bin/{name}')

    window = build('@1', [[('%0', 'unknown')]])
    with pytest.raises(tmuxctl.Usage):
        tmuxctl.place([window], tmuxctl.Request(role=tmuxctl.Role.REVIEWER, caller='%0', partner='%404'))
    assert not [call for call in calls if 'set-option' in call]


def test_release_drops_the_marks_and_the_window_dedication(tmuxctl, monkeypatch):
    calls: list[list[str]] = []

    class Completed:
        def __init__(self, stdout):
            self.returncode = 0
            self.stdout = stdout
            self.stderr = ''

    def record(command, *_args, **_kwargs):
        argv = list(command)
        calls.append(argv)
        if 'list-panes' in argv:
            return Completed('@1\t%1\t0\t0\t377\t80\tcoordinator\t\t\n@1\t%9\t0\t0\t377\t80\t\t\t\n')
        if 'list-windows' in argv:
            return Completed('@1\t377\t81\tcoordinator\t\t\t\tsystem\n@2\t377\t81\t\t%1\t2\t%4\tsystem\n@3\t377\t81\t\t\t\t\tsystem\n')
        return Completed('')

    monkeypatch.setattr(tmuxctl.subprocess, 'run', record)
    monkeypatch.setattr(tmuxctl.shutil, 'which', lambda name: f'/usr/bin/{name}')

    assert tmuxctl.release([]) == 3, 'one pane and two windows carried a mark'

    unsets = [call for call in calls if 'set-option' in call]
    assert any('-pu' in call and call[-1] == f'@{tmuxctl.PANE_ROLE}' for call in unsets)
    assert any('-wu' in call and call[-1] == f'@{tmuxctl.WINDOW_ROLE}' for call in unsets)
    seating = {f'@{tmuxctl.WINDOW_OPENER}', f'@{tmuxctl.WINDOW_CAPACITY}', f'@{tmuxctl.WINDOW_ARRIVALS}'}
    assert seating <= {call[-1] for call in unsets if '@2' in call}
    assert not any('@3' in call for call in unsets), 'a window with no mark is left alone'
    # The unmarked pane is left alone, which is the same rule the placement obeys.
    assert not any('%9' in call for call in unsets)


def test_release_can_be_pointed_at_one_pane(tmuxctl, monkeypatch):
    calls: list[list[str]] = []

    class Completed:
        def __init__(self, stdout):
            self.returncode = 0
            self.stdout = stdout
            self.stderr = ''

    def record(command, *_args, **_kwargs):
        argv = list(command)
        calls.append(argv)
        if 'list-panes' in argv:
            return Completed('@1\t%1\t0\t0\t188\t80\tcoordinator\t\t\n@1\t%2\t189\t0\t188\t80\tworker\t\tphase-3\n')
        return Completed('')

    monkeypatch.setattr(tmuxctl.subprocess, 'run', record)
    monkeypatch.setattr(tmuxctl.shutil, 'which', lambda name: f'/usr/bin/{name}')

    assert tmuxctl.release(['%2']) == 1
    assert not any('%1' in call for call in calls if 'set-option' in call)
    assert not [call for call in calls if 'list-windows' in call], 'a named pane is not a reason to clear every window'


# --- against a real tmux server ---


@pytest.fixture
def server(tmuxctl, tmux_socket, monkeypatch):
    """A tmux server of this test's own, at the measured geometry.

    A stub proves the decisions and cannot prove what tmux does with them. Every
    defect that reached review lived in that gap, and each was one command away.

    `$TMUX` is what a bare `tmux` reads to find its socket, so pointing it here
    sends the module's own calls to this server without any of them knowing.

    Addressed by socket path rather than by `-L <name>`, so nothing has to invent a
    name that two workers might both choose. The path comes from `tmux_socket`
    rather than `tmp_path` because a socket address has a length limit that
    pytest's temp root does not fit inside; that fixture holds the measurement.
    """
    socket = str(tmux_socket)
    idle = 'bash -c "while :; do sleep 5; done"'
    # `-f /dev/null` starts the server with no configuration, so the geometry is
    # tmux's own rather than whatever the machine running the tests happens to
    # set. `pane-border-status` takes a row per pane, which is enough on its own
    # to make a desk and a CI runner disagree about the same 81-row window.
    blank = ('-f', '/dev/null')

    def control(*args: str) -> str:
        done = subprocess.run(['tmux', *blank, '-S', socket, *args], capture_output=True, text=True)
        assert done.returncode == 0, f'tmux {" ".join(args)}: {done.stderr}'
        # Newlines only. An unset user option renders as an empty trailing field,
        # and a full strip eats the tab in front of it -- so a pane with no role
        # comes back with one column fewer than a pane that has one.
        return done.stdout.rstrip('\n')

    # The shell a pane falls back to once its command exits. `sh` needs no startup
    # files, where a login shell of zsh in a home without them opens its setup wizard
    # and reads what a test types into the pane.
    monkeypatch.setenv('SHELL', '/bin/sh')

    # A session name with a space in it, because a real one can have one and the
    # format strings have to survive it.
    control('new-session', '-d', '-s', 'two words', '-x', str(WINDOW), '-y', str(HEIGHT), idle)
    monkeypatch.setenv('TMUX', f'{control("display-message", "-p", "#{socket_path}")},0,$0')
    monkeypatch.setenv('TMUX_PANE', control('list-panes', '-F', '#{pane_id}'))

    class Server:
        run = staticmethod(control)
        idle_command = ('bash', '-c', 'while :; do sleep 5; done')

        @staticmethod
        def geometry() -> dict[str, tuple[int, int, int, int, str]]:
            """Every pane on the server: width, height, left, top and role, by id.

            A mapping rather than a list, so a test names the pane it means
            instead of unpacking five positions it does not care about.
            """
            fields = ('#{pane_id}', '#{pane_width}', '#{pane_height}', '#{pane_left}', '#{pane_top}', '#{@place_role}')
            rows = control('list-panes', '-a', '-F', '\t'.join(fields))
            out = {}
            for line in rows.splitlines():
                pane_id, width, height, left, top, role = line.split('\t')
                out[pane_id] = (int(width), int(height), int(left), int(top), role)
            return out

    try:
        yield Server()
    finally:
        subprocess.run(['tmux', *blank, '-S', socket, 'kill-server'], capture_output=True, text=True)


def window_of(server, pane: str) -> tuple[str, str]:
    """The id and name of the window a pane is in, read off the server."""
    window_id, name = server.run('display-message', '-p', '-t', pane, '#{window_id}\t#{window_name}').split('\t')
    return window_id, name


@needs_tmux
def test_a_real_first_worker_opens_a_window_of_its_own(tmuxctl, server):
    caller = tmuxctl.caller_pane()
    landed = tmuxctl.execute(
        tmuxctl.place(tmuxctl.read_workspace(), tmuxctl.Request(role=tmuxctl.Role.WORKER, caller=caller)), server.idle_command, ''
    )

    assert landed.as_planned
    assert window_of(server, landed.pane)[0] != window_of(server, caller)[0]
    assert server.geometry()[caller][0] == WINDOW, 'the caller was split'
    assert landed.width == WINDOW


@needs_tmux
def test_a_real_worker_sent_to_a_session_starts_it_then_opens_after_its_windows(tmuxctl, server):
    # `issues-old` begins with the name asked for, which a bare tmux target would match.
    server.run('new-session', '-d', '-s', 'issues-old', *server.idle_command)
    caller = tmuxctl.caller_pane()

    for name in ('first', 'second'):
        request = tmuxctl.Request(role=tmuxctl.Role.WORKER, caller=caller, window_name=name, session='issues')
        landed = tmuxctl.execute(tmuxctl.place(tmuxctl.read_workspace(), request), server.idle_command, '')
        assert landed.readable, 'a session no client shows is still given the size of the caller window'

    assert server.run('list-windows', '-t', '=issues:', '-F', '#{window_name}').splitlines() == ['first', 'second']


@needs_tmux
def test_a_real_pair_divides_one_column_between_two_readable_halves(tmuxctl, server):
    """The relationships, not the row counts.

    How many rows a column has depends on the tmux configuration reading it --
    `pane-border-status` takes one per pane, so a desk with it set and a runner
    without it disagree by a row on the same 81-row window. The absolute split is
    pinned in the pure tests, where `layout()` fixes the geometry. What has to
    hold on any server is that the pair shares one column, divides it between
    them, and that both halves stay readable.
    """
    caller = tmuxctl.caller_pane()
    request = tmuxctl.Request(role=tmuxctl.Role.WORKER, caller=caller)
    worker = tmuxctl.execute(tmuxctl.place(tmuxctl.read_workspace(), request), server.idle_command, '')
    column = worker.height

    review = tmuxctl.Request(role=tmuxctl.Role.REVIEWER, caller=caller, partner=worker.pane)
    reviewer = tmuxctl.execute(tmuxctl.place(tmuxctl.read_workspace(), review), server.idle_command, '')

    sizes = server.geometry()
    above, below = sizes[worker.pane], sizes[reviewer.pane]

    width, height, left, top, _ = above
    lower_width, lower_height, lower_left, lower_top, _ = below

    assert left == lower_left, 'a reviewer shares its worker column'
    assert width == lower_width == WINDOW
    assert top < lower_top, 'the reviewer sits below its worker, never above it'
    assert height + lower_height + 1 == column, 'the pair divides the column the worker had, less a divider row'
    assert tmuxctl.readable(width, height)
    assert tmuxctl.readable(lower_width, lower_height)
    assert reviewer.as_planned


@pytest.fixture
def dispatch(tmuxctl, server):
    """Place a pane from the server's first pane, the way `pane open` does, and return what landed."""
    caller = tmuxctl.caller_pane()

    def place(role, name: str = '', partner: str = ''):
        request = tmuxctl.Request(role=role, caller=caller, partner=partner, window_name=name)
        return tmuxctl.execute(tmuxctl.place(tmuxctl.read_workspace(), request), server.idle_command, '')

    return place


@needs_tmux
def test_a_real_window_seats_two_workers_names_them_once_and_a_third_opens_another(tmuxctl, server, dispatch):
    alpha = dispatch(tmuxctl.Role.WORKER, 'alpha')
    assert window_of(server, alpha.pane)[1] == 'alpha'

    beta = dispatch(tmuxctl.Role.WORKER, 'beta')
    assert window_of(server, beta.pane) == window_of(server, alpha.pane)
    assert window_of(server, alpha.pane)[1] == 'alpha · beta'
    geometry = server.geometry()
    assert sorted((geometry[pane][2], geometry[pane][0]) for pane in (alpha.pane, beta.pane)) == [(0, 188), (189, 188)]

    dispatch(tmuxctl.Role.REVIEWER, partner=alpha.pane)
    assert window_of(server, alpha.pane)[1] == 'alpha · beta', 'a reviewer leaves the name alone'

    gamma = dispatch(tmuxctl.Role.WORKER, 'gamma')
    assert window_of(server, gamma.pane)[0] != window_of(server, alpha.pane)[0]
    assert window_of(server, gamma.pane)[1] == 'gamma'


@needs_tmux
def test_a_real_window_that_lost_a_worker_takes_no_other_and_keeps_its_name(tmuxctl, server, dispatch):
    alpha = dispatch(tmuxctl.Role.WORKER, 'alpha')
    beta = dispatch(tmuxctl.Role.WORKER, 'beta')
    tmuxctl.cmd_close(beta.pane, False)

    gamma = dispatch(tmuxctl.Role.WORKER, 'gamma')
    assert window_of(server, gamma.pane)[0] != window_of(server, alpha.pane)[0]
    assert window_of(server, alpha.pane)[1] == 'alpha · beta', 'nothing renames a window after a close'


@needs_tmux
def test_a_real_claim_stays_names_and_watches_and_a_second_claim_adds_nothing(tmuxctl, server, dispatch):
    caller = tmuxctl.caller_pane()
    before = next(found for found in tmuxctl.read_workspace() if found.holds(caller)).window_id

    window, monitor = tmuxctl.perform_claim(tmuxctl.claim(tmuxctl.read_workspace(), caller, 'billing', 'sleep 300'))
    home = next(found for found in tmuxctl.read_workspace() if found.holds(caller))
    assert home.window_id == window == before
    assert home.name == 'billing'
    assert home.dedicated
    assert {pane.pane_id: pane.role for pane in home.panes} == {caller: tmuxctl.Role.COORDINATOR, monitor: tmuxctl.Role.MONITOR}

    tmuxctl.perform_claim(tmuxctl.claim(tmuxctl.read_workspace(), caller, 'invoices', 'sleep 300'))
    again = next(found for found in tmuxctl.read_workspace() if found.holds(caller))
    assert again.name == 'invoices'
    assert len(again.panes) == 2, 'a second claim started a second monitor'

    worker = dispatch(tmuxctl.Role.WORKER, 'alpha')
    assert window_of(server, worker.pane)[0] != window


@needs_tmux
def test_a_real_reviewer_that_moved_windows_still_blocks_a_second_one(tmuxctl, server):
    caller = tmuxctl.caller_pane()
    request = tmuxctl.Request(role=tmuxctl.Role.WORKER, caller=caller)
    worker = tmuxctl.execute(tmuxctl.place(tmuxctl.read_workspace(), request), server.idle_command, '')
    review = tmuxctl.Request(role=tmuxctl.Role.REVIEWER, caller=caller, partner=worker.pane)
    reviewer = tmuxctl.execute(tmuxctl.place(tmuxctl.read_workspace(), review), server.idle_command, '')

    server.run('break-pane', '-d', '-s', reviewer.pane, '-n', 'hold')
    live = every_pane(tmuxctl)
    moved = [pane for pane in live if pane.pane_id == reviewer.pane]
    assert moved[0].pair == worker.pane, 'the mark did not survive break-pane'

    with pytest.raises(tmuxctl.Usage) as raised:
        tmuxctl.place(tmuxctl.read_workspace(), review)
    assert refusal(tmuxctl, raised) is tmuxctl.Refusal.REVIEWER_TAKEN


@needs_tmux
def test_the_command_functions_run_end_to_end_against_a_real_server(tmuxctl, server, capsys):
    # The command functions are reachable from no test of `place()`, because the
    # fault they carry is in what gets handed to it and what happens to what it returns.
    parser = tmuxctl.build_parser()
    caller = tmuxctl.caller_pane()

    assert tmuxctl.cmd_plan(parser.parse_args(['pane', 'plan', 'worker', '--json'])) == 0
    assert json.loads(capsys.readouterr().out)['opened_window']

    opened = parser.parse_args(['pane', 'open', 'worker', '--window-name', 'alpha', '--', *server.idle_command])
    assert tmuxctl.cmd_open(opened) == 0
    pane = capsys.readouterr().out.strip()

    assert tmuxctl.cmd_list(True) == 0
    landed = next(window for window in json.loads(capsys.readouterr().out) if pane in window['arrivals'])
    assert landed['opener'] == caller
    assert landed['capacity'] == tmuxctl.PER_WINDOW
    assert landed['name'] == 'alpha'

    roles = {found.pane_id: found.role for found in every_pane(tmuxctl)}
    assert roles[pane] is tmuxctl.Role.WORKER
    assert roles[caller] is tmuxctl.Role.UNKNOWN, 'opening a worker made its caller a coordinator'

    # No monitor binary: the degraded path still gives the coordinator its window.
    claimed = parser.parse_args(['coordinator', 'claim', 'billing', '--monitor', 'nosuchmonitor-xyz'])
    assert tmuxctl.COORDINATOR_VERBS['claim'](claimed) == 0
    assert capsys.readouterr().out.strip() == 'billing'
    home = next(found for found in tmuxctl.read_workspace() if found.holds(caller))
    assert home.dedicated
    assert home.name == 'billing'


@needs_tmux
def test_a_real_release_clears_every_mark_it_wrote(tmuxctl, server, dispatch):
    caller = tmuxctl.caller_pane()
    dispatch(tmuxctl.Role.WORKER, 'alpha')
    tmuxctl.perform_claim(tmuxctl.claim(tmuxctl.read_workspace(), caller, 'billing', 'nosuchmonitor-xyz'))

    assert tmuxctl.release([]) >= 4
    assert {pane.role for pane in every_pane(tmuxctl)} == {tmuxctl.Role.UNKNOWN}
    marked = [window for window in tmuxctl.read_workspace() if window.dedicated or window.opener or window.arrivals]
    assert not marked


# --- handles: the address that survives what a pane's neighbors do not ---


def test_a_handle_may_not_be_spelled_like_a_pane_id(tmuxctl):
    # `resolve` tells an id from a handle by the leading `%`, so a handle that
    # could start with one would make the two indistinguishable and the lookup
    # would silently return whatever was passed in.
    assert not tmuxctl.usable_handle('%93')
    assert tmuxctl.usable_handle('phase-3-worker')
    assert tmuxctl.usable_handle('review.2')


def test_a_handle_may_not_hold_a_separator(tmuxctl):
    # It is read back out of a tab-separated `list-panes` row, so a tab shifts
    # every field after it and a newline splits the row in two.
    assert not tmuxctl.usable_handle('phase\t3')
    assert not tmuxctl.usable_handle('phase 3')
    assert not tmuxctl.usable_handle('-leading-dash')
    assert not tmuxctl.usable_handle('')


def test_the_last_column_absorbs_what_did_not_divide(tmuxctl):
    # 377 divides exactly at two and three columns, so every fixture in this file
    # is blind to the remainder. 250 is not, and the plan and the outcome differ
    # there by one column.
    assert tmuxctl.even_share(250, 2) == 124
    assert tmuxctl.final_share(250, 2) == 125
    assert tmuxctl.even_share(250, 2) + 1 + tmuxctl.final_share(250, 2) == 250

    assert tmuxctl.even_share(377, 3) == tmuxctl.final_share(377, 3) == 125
    assert tmuxctl.final_share(200, 1) == 200


def test_a_correct_placement_in_an_uneven_window_reports_as_planned(tmuxctl, build, worker_request):
    # The check exists to catch a placement tmux did not honor. Graded against
    # the share the reflow applies rather than the one the new pane receives, it
    # fired on every correct placement in a window whose width has a remainder.
    window = seated(build, [[('%2', 'worker')]], width=250, height=60)
    placement = tmuxctl.place([coordinator_window(build), window], worker_request())

    assert placement.size == tmuxctl.even_share(250, 2)
    assert placement.expect == tmuxctl.final_share(250, 2)
    assert placement.size != placement.expect, 'a window with no remainder cannot see this'


def test_a_handle_ending_in_a_newline_is_refused(tmuxctl):
    # `$` matches before a trailing newline, so an anchored pattern admits the
    # one separator that splits the record rather than shifting a field in it.
    # A mark carrying it makes every later PANE_FIELDS read raise, including the
    # read `release` walks -- so the tool could not clear its own bad input.
    assert not tmuxctl.usable_handle('w1\n')
    assert not tmuxctl.usable_handle('w1\nw2')

    with pytest.raises(tmuxctl.Usage) as raised:
        tmuxctl.wanted_handle('w1\n')
    assert refusal(tmuxctl, raised) is tmuxctl.Refusal.BAD_HANDLE


def test_a_taken_handle_is_refused_rather_than_shadowing(tmuxctl, monkeypatch):
    # Two panes answering one name makes `resolve` return whichever `list-panes`
    # reached first, so a caller would address an agent it did not mean.
    monkeypatch.setattr(tmuxctl, 'tmux', lambda *_args: '%4\tphase-3\n%7\t\n')
    with pytest.raises(tmuxctl.Usage) as raised:
        tmuxctl.wanted_handle('phase-3')
    assert refusal(tmuxctl, raised) is tmuxctl.Refusal.HANDLE_TAKEN
    assert tmuxctl.wanted_handle('phase-4') == 'phase-4'

    with pytest.raises(tmuxctl.Usage) as bad:
        tmuxctl.wanted_handle('has space')
    assert refusal(tmuxctl, bad) is tmuxctl.Refusal.BAD_HANDLE


def test_resolve_passes_an_id_through_without_asking_tmux(tmuxctl, monkeypatch):
    def refuse(*_args):
        raise AssertionError('an id was looked up instead of being used')

    monkeypatch.setattr(tmuxctl, 'tmux', refuse)
    assert tmuxctl.resolve('%93') == '%93'


def test_a_handle_nobody_holds_refuses_rather_than_returning_the_name(tmuxctl, monkeypatch):
    # Returning the name would hand it to tmux as a target, and tmux resolves an
    # unknown target to the current pane -- so the caller would act on itself.
    monkeypatch.setattr(tmuxctl, 'tmux', lambda *_args: '%4\tphase-3\n')
    assert tmuxctl.resolve('phase-3') == '%4'
    with pytest.raises(tmuxctl.Usage) as raised:
        tmuxctl.resolve('phase-9')
    assert refusal(tmuxctl, raised) is tmuxctl.Refusal.NO_SUCH_HANDLE


def test_plan_refuses_every_handle_open_would(tmuxctl, monkeypatch):
    # The read verb is the write verb's dry run, so a plan that passes is a
    # promise the open will not be refused for the name it was given.
    monkeypatch.setattr(tmuxctl, 'tmux', lambda *_args: '%4\tphase-3\n')
    args = tmuxctl.build_parser().parse_args(['pane', 'plan', 'worker', '--name', 'phase-3'])
    with pytest.raises(tmuxctl.Usage) as raised:
        tmuxctl.cmd_plan(args)
    assert refusal(tmuxctl, raised) is tmuxctl.Refusal.HANDLE_TAKEN


@needs_tmux
def test_a_handle_rides_its_pane_through_break_join_and_swap(tmuxctl, server):
    # The whole reason a caller holds a handle rather than a location. Measured
    # on 3.7c: across these three hops the pane id never changes while the index
    # and the window both do, so a caller keyed on either would be addressing
    # somebody else's pane by the end of this test.
    request = tmuxctl.Request(role=tmuxctl.Role.WORKER, caller=tmuxctl.caller_pane())
    landed = tmuxctl.execute(tmuxctl.place(tmuxctl.read_workspace(), request), server.idle_command, '', 'phase-3-worker')
    assert tmuxctl.resolve('phase-3-worker') == landed.pane

    server.run('break-pane', '-d', '-s', landed.pane)
    assert tmuxctl.resolve('phase-3-worker') == landed.pane, 'the handle did not survive break-pane'

    home = tmuxctl.caller_pane()
    server.run('join-pane', '-d', '-h', '-s', landed.pane, '-t', home)
    assert tmuxctl.resolve('phase-3-worker') == landed.pane, 'the handle did not survive join-pane'

    server.run('swap-pane', '-s', landed.pane, '-t', home)
    assert tmuxctl.resolve('phase-3-worker') == landed.pane, 'the handle did not survive swap-pane'


@needs_tmux
def test_status_tells_running_from_dead_from_gone(tmuxctl, server):
    # The three are different answers to a caller waiting on a launch: it is
    # working, it failed and here is why, and there is nothing there at all.
    request = tmuxctl.Request(role=tmuxctl.Role.WORKER, caller=tmuxctl.caller_pane())
    alive = tmuxctl.execute(tmuxctl.place(tmuxctl.read_workspace(), request), server.idle_command, '')
    assert tmuxctl.pane_state(alive.pane) == (tmuxctl.PaneState.RUNNING, None)
    assert tmuxctl.pane_process(alive.pane) is not None

    dying = tmuxctl.Request(role=tmuxctl.Role.WORKER, caller=tmuxctl.caller_pane())
    doomed = tmuxctl.execute(tmuxctl.place(tmuxctl.read_workspace(), dying), ('bash', '-c', 'exit 3'), '')
    for _ in range(60):
        state, code = tmuxctl.pane_state(doomed.pane)
        if state is tmuxctl.PaneState.DEAD:
            break
        time.sleep(0.1)
    assert (state, code) == (tmuxctl.PaneState.DEAD, 3), 'the wrapper did not record the exit status'
    assert server.run('display-message', '-p', '-t', doomed.pane, '#{pane_dead}') == '0', 'the pane did not fall back to a shell'

    # The exit mark outlives its command, as when a person resumes a session in the shell left behind.
    server.run('send-keys', '-t', doomed.pane, 'sleep 30', 'Enter')
    for _ in range(60):
        if tmuxctl.pane_state(doomed.pane)[0] is tmuxctl.PaneState.RUNNING:
            break
        time.sleep(0.1)
    assert tmuxctl.pane_state(doomed.pane) == (tmuxctl.PaneState.RUNNING, None), 'a program started in the fallback shell read as dead'

    # A pane that was never there is an answer, not a refusal, and it is read
    # without a traceback -- `display-message` exits 0 for one, so the size read
    # has to check its output rather than its status.
    assert tmuxctl.pane_state('%9999') == (tmuxctl.PaneState.GONE, None)
    assert tmuxctl.pane_size('%9999') == (0, 0)


def test_a_live_sibling_is_not_read_in_place_of_the_pane_asked_about(tmuxctl, monkeypatch):
    # `list-panes` answers for a whole window, so the row has to be found by id. A
    # caller's own healthy pane sits in the same answer as the dead one being asked
    # about, and reading the first row would report whichever tmux listed first.
    monkeypatch.setattr(tmuxctl, 'tmux_read', lambda *_args: '%0\t0\t\t\t4242\t\n%1\t1\t127\t\t4242\t\n')

    assert tmuxctl.pane_state('%1') == (tmuxctl.PaneState.DEAD, 127)
    assert tmuxctl.pane_state('%0') == (tmuxctl.PaneState.RUNNING, None)


def test_a_pane_killed_by_a_signal_is_dead_with_no_exit_status(tmuxctl, monkeypatch):
    # A signal leaves no exit status to report, and not having one is not a reason
    # to call a dead pane healthy. tmux prints the signal by number on Linux.
    monkeypatch.setattr(tmuxctl, 'tmux_read', lambda *_args: '%1\t1\t\t1\t4242\t\n')

    assert tmuxctl.pane_state('%1') == (tmuxctl.PaneState.DEAD, None)


def test_a_pane_tmux_has_not_reaped_is_still_running(tmuxctl, monkeypatch):
    # What tmux before 3.7 prints between closing a pane's terminal and reaping its
    # command. The live test reproduces it only on such a tmux, so this pins the
    # reading on every machine.
    monkeypatch.setattr(tmuxctl, 'tmux_read', lambda *_args: '%1\t1\t\t\t4242\t\n')
    monkeypatch.setattr(tmuxctl.os, 'kill', lambda *_args: None)

    assert tmuxctl.pane_state('%1') == (tmuxctl.PaneState.RUNNING, None)


def test_a_pane_tmux_has_not_reaped_sends_the_server_the_sigchld_it_may_have_lost(tmuxctl, monkeypatch):
    # tmux before 3.6 built with utempter can discard the SIGCHLD of a command that
    # exits while the pane's utmp record is removed, and then reaps it only when
    # another of its children exits. A caller polling a launch would wait forever.
    sent = []
    monkeypatch.setattr(tmuxctl, 'tmux_read', lambda *_args: '%1\t1\t\t\t4242\t\n')
    monkeypatch.setattr(tmuxctl.os, 'kill', lambda pid, sig: sent.append((pid, sig)))

    tmuxctl.pane_state('%1')

    assert sent == [(4242, tmuxctl.signal.SIGCHLD)]


def test_a_pane_with_a_status_sends_the_server_nothing(tmuxctl, monkeypatch):
    sent = []
    monkeypatch.setattr(tmuxctl, 'tmux_read', lambda *_args: '%0\t0\t\t\t4242\t\n%1\t1\t3\t\t4242\t\n')
    monkeypatch.setattr(tmuxctl.os, 'kill', lambda pid, sig: sent.append((pid, sig)))

    tmuxctl.pane_state('%0')
    tmuxctl.pane_state('%1')

    assert sent == []


@needs_tmux
def test_close_drops_the_marks_before_it_kills_the_pane(tmuxctl, server, monkeypatch):
    # `release` walks live panes, so a mark on a pane tmux has already destroyed
    # is unreachable and nothing would ever clear it.
    #
    # Asserted on the order. tmux destroys a pane's options with the pane, so
    # "no handles remain" holds whether or not release ran, and a check that
    # something else satisfies is not evidence about its subject.
    request = tmuxctl.Request(role=tmuxctl.Role.WORKER, caller=tmuxctl.caller_pane())
    landed = tmuxctl.execute(tmuxctl.place(tmuxctl.read_workspace(), request), server.idle_command, '', 'phase-3-worker')

    order: list[str] = []
    released, killed = tmuxctl.release, tmuxctl.tmux_soft

    def release(panes):
        order.append('release')
        return released(panes)

    def tmux_soft(*args):
        order.append(args[0])
        return killed(*args)

    monkeypatch.setattr(tmuxctl, 'release', release)
    monkeypatch.setattr(tmuxctl, 'tmux_soft', tmux_soft)

    assert tmuxctl.cmd_close('phase-3-worker', False) == 0
    assert 'kill-pane' in order, 'the pane was never killed'
    assert order.index('release') < order.index('kill-pane'), f'killed before the marks were cleared: {order}'
    assert tmuxctl.pane_state(landed.pane)[0] is tmuxctl.PaneState.GONE


@needs_tmux
def test_closing_a_pane_that_is_already_gone_is_a_success(tmuxctl, server):
    # A caller closing a pane wants it gone, and it is. Refusing there loses the
    # diagnosis that caller was carrying about why the pane went.
    assert tmuxctl.cmd_close('%9999', False) == 0


@needs_tmux
def test_release_clears_a_handle_as_well_as_a_role(tmuxctl, server):
    # A pane carrying only a handle is still one this tool marked, so a release
    # that tested the role alone would walk straight past it.
    caller = tmuxctl.caller_pane()
    tmuxctl.mark(caller, tmuxctl.Role.UNKNOWN, handle='left-behind')
    assert tmuxctl.release([caller]) == 1
    live = every_pane(tmuxctl)
    assert not any(pane.handle for pane in live)


# --- paste: text typed into a pane the way a person pastes it ---


RECORDER = """
import os, sys, tty
record = os.open(sys.argv[1], os.O_WRONLY | os.O_CREAT | os.O_APPEND)
tty.setraw(0)
os.write(1, b'\\x1b[?2004hready')
while data := os.read(0, 4096):
    os.write(record, data)
"""
"""A program that turns bracketed paste on, as Claude Code does, and keeps every byte it is sent.

Raw mode, so the terminal hands over a carriage return as itself rather than
translating it to a line feed.

It prints `ready` after the mode sequence. tmux parses a pane's output in
order, so `ready` on screen means the mode is on. `#{bracket_paste_flag}`
would say so directly, and tmux before 3.7 prints it empty.
"""


def until(check, seconds: float = 5.0):
    """Poll `check` until it returns something truthy or the deadline passes, and return its last answer."""
    deadline = time.monotonic() + seconds
    while not (answer := check()) and time.monotonic() < deadline:
        time.sleep(0.05)
    return answer


@needs_tmux
def test_a_paste_arrives_inside_one_bracket_and_one_enter_follows_it(tmuxctl, server, tmp_path):
    # Two lines that reached the program as keys would submit a Claude Code turn
    # at the first. Inside the markers they are one message, and the Enter after
    # the closing marker submits it.
    recorder, received = tmp_path / 'recorder.py', tmp_path / 'received'
    recorder.write_text(RECORDER)
    command = shlex.join([sys.executable, str(recorder), str(received)])
    pane = server.run('new-window', '-d', '-P', '-F', '#{pane_id}', command)
    assert until(lambda: 'ready' in server.run('capture-pane', '-p', '-t', pane)), 'the recorder never started'

    assert tmuxctl.cmd_paste(pane, 'first line\nsecond line\n', False) == 0

    expected = b'\x1b[200~first line\rsecond line\x1b[201~\r'
    assert until(lambda: received.exists() and received.read_bytes() == expected), received.read_bytes()


@needs_tmux
def test_a_pane_scrolled_back_in_copy_mode_is_refused_and_sent_nothing(tmuxctl, server, tmp_path):
    # tmux writes a paste past copy mode, but the Enter after it only leaves the
    # mode, so the text would sit in the program's prompt unsent. Driven through
    # muxctl, as every caller drives it, so the exit code and the refusal key are
    # the ones a caller reads.
    recorder, received = tmp_path / 'recorder.py', tmp_path / 'received'
    recorder.write_text(RECORDER)
    command = shlex.join([sys.executable, str(recorder), str(received)])
    pane = server.run('new-window', '-d', '-P', '-F', '#{pane_id}', command)
    assert until(lambda: 'ready' in server.run('capture-pane', '-p', '-t', pane)), 'the recorder never started'
    adapter = Path(tmuxctl.__file__)
    environment = {**os.environ, 'MUXCTL_ADAPTER': str(adapter)}

    def paste() -> subprocess.CompletedProcess[str]:
        argv = [str(adapter.with_name('muxctl')), 'pane', 'paste', pane]
        return subprocess.run(argv, input='hello', capture_output=True, text=True, env=environment, timeout=60)

    server.run('copy-mode', '-t', pane)
    refused = paste()
    assert refused.returncode == tmuxctl.USAGE_ERROR, refused.stderr
    assert json.loads(refused.stderr.splitlines()[-1])['refusal'] == tmuxctl.Refusal.PANE_IN_MODE
    assert server.run('display-message', '-p', '-t', pane, '#{pane_in_mode}') == '1'
    assert not received.exists() or received.read_bytes() == b''

    server.run('send-keys', '-t', pane, '-X', 'cancel')
    pasted = paste()
    assert pasted.returncode == 0, pasted.stderr
    expected = b'\x1b[200~hello\x1b[201~\r'
    assert until(lambda: received.exists() and received.read_bytes() == expected), received.read_bytes()


@needs_tmux
def test_a_paste_is_refused_where_no_program_would_read_it_as_one(tmuxctl, server):
    # The caller pane runs a bash loop, which never turns bracketed paste on.
    # Only tmux 3.7 and later report the flag, so only they refuse that pane.
    idle = tmuxctl.caller_pane()
    dying = tmuxctl.Request(role=tmuxctl.Role.WORKER, caller=idle)
    exited = tmuxctl.execute(tmuxctl.place(tmuxctl.read_workspace(), dying), ('bash', '-c', 'exit 3'), '')
    assert until(lambda: tmuxctl.pane_state(exited.pane)[0] is tmuxctl.PaneState.DEAD)
    reports_flag = server.run('display-message', '-p', '-t', idle, '#{bracket_paste_flag}') == '0'

    for address, text, why in (
        ('%9999', 'hello', tmuxctl.Refusal.NO_SUCH_PANE),
        (exited.pane, 'hello', tmuxctl.Refusal.PANE_DEAD),
        (idle, '\n\n', tmuxctl.Refusal.NOTHING_TO_PASTE),
        *([(idle, 'hello', tmuxctl.Refusal.NO_BRACKETED_PASTE)] if reports_flag else []),
    ):
        with pytest.raises(tmuxctl.Usage) as raised:
            tmuxctl.cmd_paste(address, text, False)
        assert refusal(tmuxctl, raised) is why
