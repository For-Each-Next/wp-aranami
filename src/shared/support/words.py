"""Count and locate weighted prose units for Chinese articles."""

from __future__ import annotations

import re
import unicodedata
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator

_CJK_CHARACTER_RE = re.compile(
    r"[\u3400-\u4DBF\u4E00-\u9FFF\uF900-\uFAFF"
    r"\u3040-\u30FF\uAC00-\uD7AF\U00020000-\U000323AF]",
)


def count_chinese_units(text: str) -> int:
    """Count CJK characters and double-weight Western words and numbers.

    Args:
        text: Extracted plain prose, without source markup.

    Returns:
        One unit per CJK letter and two per consecutive Western-letter
        word or decimal-digit block. Spaces and punctuation contribute
        zero. Combining accents remain part of their preceding word.
    """
    return sum(units for _, units in chinese_unit_positions(text))


def chinese_unit_positions(text: str) -> Iterator[tuple[int, int]]:
    """Locate each countable unit in extracted Chinese prose.

    Yields:
        Each CJK letter and the first character of each Western word or
        decimal block, with the same weights as the article count.
    """
    previous = None
    for index, character in enumerate(text):
        if character.isalpha() and _CJK_CHARACTER_RE.fullmatch(character):
            yield index, 1
            previous = None
        elif character.isalpha():
            if previous != "word":
                yield index, 2
            previous = "word"
        elif character.isdecimal():
            if previous != "number":
                yield index, 2
            previous = "number"
        elif unicodedata.category(character).startswith("M"):
            continue
        else:
            previous = None
