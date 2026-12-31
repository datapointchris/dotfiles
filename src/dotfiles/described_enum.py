"""A string enum whose every member carries what it says.

A run record leaves the box, and its reader holds the words a run wrote and nothing
that says what they mean. So each word a record can carry is declared with its
wording, as `MATCHED = 'matched', 'present, and as the declaration asks'`, and the
record carries the wording beside the words. A member declared without a
description fails when its enum is created, so a new word cannot ship unworded.
"""

from __future__ import annotations

import enum
from typing import Self


class DescribedEnum(enum.StrEnum):
    description: str

    def __new__(cls, value: str, description: str) -> Self:
        member = str.__new__(cls, value)
        member._value_ = value
        member.description = description
        return member


def wording(*vocabularies: type[DescribedEnum]) -> dict[str, str]:
    """Each word of these enums with its description, refusing one word spelled in two of them."""
    worded: dict[str, str] = {}
    for vocabulary in vocabularies:
        for member in vocabulary:
            if member.value in worded:
                raise ValueError(f'{member.value!r} is a word of two vocabularies, so one description would hide the other')
            worded[member.value] = member.description
    return worded
