"""Putting a yes-or-no question to a person, and what a run with no terminal is told instead."""

from __future__ import annotations

import sys

import typer


def asking(interactive: bool | None) -> bool:
    """Whether there is somebody to put a question to.

    Injected rather than detected, and never monkeypatched. A test patching the
    stream has it reinstalled by pytest's capture between fixture setup and the
    test body, so the gate reads the real terminal and every case passes for the
    wrong reason.

    `None` keeps the detection as the default, so no call site carries an argument
    it has no opinion about.
    """
    return sys.stdin.isatty() if interactive is None else interactive


def confirmed(question: str, would_have: str, *, yes: bool, no_input: bool, interactive: bool | None = None) -> bool:
    """Whether to go ahead, asked the way every prompt here is asked.

    **One helper for all three prompts.** Written out at each site they drift into
    three different declines, and the one that drifts furthest prints nothing at
    all — a non-zero status with no reason on screen for somebody who answered
    `n`. The caller still owns what happens next; what is shared is how the
    question is put and what a machine without a terminal is told instead.

    Default no everywhere. Two of the three are destructive, and a destructive
    operation requires an explicit flag; the third protects a transfer that is
    minutes on the network this exists for.
    """
    if yes:
        return True
    if no_input or not asking(interactive):
        raise typer.BadParameter(f'--yes is required without a terminal to ask. Would have {would_have}')
    return typer.confirm(question, default=False, err=True)
