"""Compose concise English edit summaries within a UTF-8 byte budget.

Lead with actions and retain dates and totals, then shorten clauses at
article boundaries so multibyte titles and wiki links stay intact.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Self

import mwparserfromhell
from mwparserfromhell.nodes import HTMLEntity, Text, Wikilink

if TYPE_CHECKING:
    from collections.abc import Sequence

MAX_EDIT_SUMMARY_BYTES = 255
_ATTRIBUTION_SUFFIX = " [[toolforge:aranami|🌊]]"
_USERSCRIPT_ATTRIBUTION_SUFFIX = " [[toolforge:aranami|🌀]]"
_TRAILING_ATTRIBUTION = re.compile(
    rf"(?:(?:{re.escape(_ATTRIBUTION_SUFFIX.lstrip())}|"
    rf"{re.escape(_USERSCRIPT_ATTRIBUTION_SUFFIX.lstrip())}|"
    r"\(\[\[toolforge:aranami\|Aranami\]\]\))\.?\s*)+\Z",
)
_MONTHS = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)


def _current_year() -> int:
    """Read the UTC year used to disambiguate historical report dates.

    Returns:
        Current UTC calendar year.
    """
    return dt.datetime.now(dt.UTC).year


def format_summary_number(value: int) -> str:
    """Group an edit-summary count with narrow no-break spaces.

    Args:
        value: Integer count or signed change, excluding dates and IDs.

    Returns:
        Decimal digits grouped by U+202F, preserving a negative sign.

    Raises:
        TypeError: The supplied value is not an integer count.
    """
    if type(value) is not int:
        message = "Edit-summary counts must be integers."
        raise TypeError(message)
    return f"{value:,}".replace(",", "\u202f")


def summary_change(added: int, removed: int) -> str:
    """Append observed additions and removals beside a current total.

    Args:
        added: Known number of additions to the reported population.
        removed: Known number of departures from that population.

    Returns:
        A spaced ``(+n/-n)`` suffix, omitting zero sides or the whole
        suffix when neither side changed. Counts use narrow spaces.

    Raises:
        ValueError: Either change count is negative.
        TypeError: Either change count is not an integer.
    """  # ruff: ignore[docstring-extraneous-exception]
    positive, negative = (
        format_summary_number(added),
        format_summary_number(
            removed,
        ),
    )
    if added < 0 or removed < 0:
        message = "Summary additions and removals cannot be negative."
        raise ValueError(message)
    changes = [
        text
        for count, text in ((added, f"+{positive}"), (removed, f"-{negative}"))
        if count
    ]
    return f" ({'/'.join(changes)})" if changes else ""


def article_mention(
    title: str,
    *,
    interwiki: str | None = None,
    companion: str | None = None,
) -> str:
    """Quote a linked primary title with an optional companion link.

    Args:
        title: Full article title, including disambiguation parentheses.
        interwiki: Optional language code for the primary article.
        companion: Local counterpart title enclosed in square brackets.

    Returns:
        A guillemet-enclosed primary link and an unquoted companion,
        For example, ``«[[:en:Game]]» &#91;[[遊戲]]&#93;`` uses entities
        to keep companion brackets distinct from wiki link syntax.
    """
    target = f":{interwiki}:{title}" if interwiki else title
    primary = f"«{Wikilink(target)}»"
    return (
        f"{primary} &#91;{Wikilink(companion)}&#93;" if companion else primary
    )


@dataclass(slots=True)
class _SummaryPart:
    """Hold complete clause alternatives or a group of mentions."""

    alternatives: tuple[str, ...] = ()
    prefix: str = ""
    items: tuple[str, ...] = ()
    collapse_priority: int = 0

    def can_shorten(self, included: int) -> bool:
        """Return whether a shorter complete form is available."""
        return included > (0 if self.items else 1)

    def text(self, included: int) -> str:
        """Render a clause alternative or a retained group of mentions.

        Args:
            included: Number of alternatives remaining to try, or the
                number of leading items retained in a mention group.

        Returns:
            Complete clause, including an omission count for groups.
        """
        if self.alternatives:
            return self.alternatives[-included]
        pieces = list(self.items[:included])
        omitted = len(self.items) - included
        if omitted:
            pieces.append(f"{format_summary_number(omitted)} more")
        leading = pieces[:-1]
        if not leading:
            return self.prefix + "".join(pieces)
        separator = ", and " if len(leading) > 1 else " and "
        return self.prefix + ", ".join(leading) + separator + pieces[-1]


# String inheritance preserves publication and serialization APIs.
class _RenderedSummary(str):  # ruff: ignore[subclass-builtin]
    """Retain complete clauses for publication attribution."""

    base: str
    parts: tuple[_SummaryPart, ...]
    __slots__ = ("base", "parts")

    def __new__(
        cls,
        text: str,
        *,
        base: str | None = None,
        parts: tuple[_SummaryPart, ...] = (),
    ) -> Self:
        """Preserve string behavior and a snapshot of complete clauses.

        Args:
            text: Summary text rendered for the current byte budget.
            base: Essential clause, or none during deserialization.
            parts: Complete optional clauses before shortening.

        Returns:
            Complete clauses retained for publication attribution.
        """
        value = super().__new__(cls, text)
        value.base = text if base is None else base
        value.parts = parts
        return value


class EditSummary:
    """Build a summary with essential plain text and optional details.

    The limit is at most 255 UTF-8 bytes. Chinese characters typically
    occupy three bytes. Optional links are shortened as whole mentions;
    they are never sliced or left with unbalanced wiki markup.
    """

    def __init__(
        self,
        base: str,
        *,
        max_bytes: int = MAX_EDIT_SUMMARY_BYTES,
    ) -> None:
        """Set the essential plain-text date or count clause.

        Args:
            base: Essential plain text, without wiki links.
            max_bytes: Requested budget, capped at the universal limit.
        """
        self.base = base.strip()
        self.max_bytes = max(0, min(max_bytes, MAX_EDIT_SUMMARY_BYTES))
        self._parts: list[_SummaryPart] = []

    def append(
        self,
        clause: str,
        *,
        alternatives: Sequence[str] = (),
    ) -> Self:
        """Append a complete clause with optional shorter alternatives.

        Try each alternative in order as the byte budget shrinks, also
        when attribution is added. Drop the clause only after its last
        alternative cannot fit; never slice an alternative.

        Args:
            clause: Complete optional text, including any wiki links.
            alternatives: Progressively shorter complete replacements
                for the primary clause, with the shortest last.

        Returns:
            This builder for additional clauses.
        """
        if clause:
            self._parts.append(
                _SummaryPart(alternatives=(clause, *alternatives)),
            )
        return self

    def add_group(
        self,
        prefix: str,
        items: Sequence[str],
        *,
        collapse_priority: int = 0,
    ) -> Self:
        """Append complete mentions that may be replaced by a count.

        Args:
            prefix: Sentence-case verb or label with a trailing space.
            items: Complete article mentions or other indivisible text.
            collapse_priority: Shorten the highest positive priority
                first, then omit compacted groups if still over budget.

        Returns:
            This builder for additional clauses.
        """
        if items:
            self._parts.append(
                _SummaryPart(
                    prefix=prefix,
                    items=tuple(items),
                    collapse_priority=collapse_priority,
                ),
            )
        return self

    @classmethod
    def daily(cls, day: dt.date, *, action: str = "Update report") -> Self:
        """Start an action-led summary with a compact calendar date.

        Use an unpadded day and a three-letter month regardless of the
        process locale, as in ``Reassess 21 pages for Nov 1.``.
        Years outside the current UTC year remain explicit.

        Args:
            day: Date of the report records being updated.
            action: Essential action and counts before the report date.

        Returns:
            A builder retaining the essential action and date clause.
        """
        year = f" {day.year}" if day.year != _current_year() else ""
        date = f"{_MONTHS[day.month - 1]} {day.day}{year}"
        return cls(f"{action.strip().rstrip('.')} for {date}.")

    @classmethod
    def membership(
        cls,
        added: Sequence[str],
        removed: Sequence[str],
        count: int,
        *,
        max_bytes: int = MAX_EDIT_SUMMARY_BYTES,
    ) -> Self:
        """Describe a current total and membership changes with actions.

        Args:
            added: Titles of newly included pages.
            removed: Titles of pages no longer included.
            count: Current number of distinct report articles.
            max_bytes: Requested budget, capped at the universal limit.

        Returns:
            A builder with essential counts before optional links.
        """
        total = (
            f"{format_summary_number(count)} "
            f"{'article' if count == 1 else 'articles'}"
            f"{summary_change(len(added), len(removed))}."
        )
        summary = cls(total, max_bytes=max_bytes)
        summary.add_group(
            "Add ",
            [article_mention(title) for title in added],
        )
        summary.add_group(
            "Remove ",
            [article_mention(title) for title in removed],
        )
        return summary

    def _compose(self, counts: Sequence[int | None]) -> str:
        """Render each active clause as a complete sentence.

        Args:
            counts: Remaining clause alternatives or retained group-item
                counts, or none for omitted clauses.

        Returns:
            Candidate summary ending in a full stop.
        """
        clauses = [
            self.base,
            *(
                part.text(count)
                for part, count in zip(self._parts, counts, strict=True)
                if count is not None
            ),
        ]
        return " ".join(
            clause if clause.endswith(".") else f"{clause}."
            for clause in clauses
            if clause
        )

    def render(self) -> str:
        """Return a byte-limited summary with complete optional links.

        Returns:
            Summary preserving essential text and details that fit.
            Very small budgets retain only complete essential clauses.
        """
        counts: list[int | None] = [
            len(part.alternatives) if part.alternatives else len(part.items)
            for part in self._parts
        ]

        def collapse_order(
            entry: tuple[int, int],
        ) -> tuple[bool, bool, int, int]:
            index, count = entry
            part = self._parts[index]
            return (
                part.collapse_priority > 0,
                part.can_shorten(count),
                part.collapse_priority,
                len(part.text(count).encode("utf-8")),
            )

        while len((text := self._compose(counts)).encode("utf-8")) > (
            self.max_bytes
        ):
            active = [
                (index, count)
                for index, count in enumerate(counts)
                if count is not None
            ]
            if not active:
                return _RenderedSummary(
                    _fit_existing_summary(text, self.max_bytes),
                    base=self.base,
                    parts=tuple(self._parts),
                )
            index, count = max(active, key=collapse_order)
            counts[index] = (
                count - 1 if self._parts[index].can_shorten(count) else None
            )
        return _RenderedSummary(
            text,
            base=self.base,
            parts=tuple(self._parts),
        )

    @classmethod
    def with_attribution(
        cls, summary: str, *, userscript: bool = False
    ) -> str:
        """End a summary with the attribution for its editing workflow.

        Args:
            summary: Rendered report summary or caller-supplied text.
            userscript: Use the marker for a browser editor handoff.

        Returns:
            One attributed summary with complete clauses within the
            byte budget. Repeated calls retain exactly one attribution.
        """
        suffix = (
            _USERSCRIPT_ATTRIBUTION_SUFFIX
            if userscript
            else _ATTRIBUTION_SUFFIX
        )
        budget = MAX_EDIT_SUMMARY_BYTES - len(suffix.encode())
        body = _TRAILING_ATTRIBUTION.sub("", summary.strip()).rstrip()
        if isinstance(summary, _RenderedSummary) and body == summary:
            rebuilt = cls(summary.base, max_bytes=budget)
            rebuilt._parts = list(summary.parts)
            body = rebuilt.render()
        else:
            body = _fit_existing_summary(body, budget)
        return body + suffix


def _fit_existing_summary(text: str, budget: int) -> str:
    """Shorten caller-supplied text without cutting links or quotations.

    Args:
        text: Summary text without its final attribution link.
        budget: Bytes available before the mandatory attribution.

    Returns:
        A complete prefix with balanced links, quotes, and brackets.
    """
    if len(text.encode("utf-8")) <= budget:
        return text
    prefix = ""
    safe = ""
    quote_end: str | None = None
    parentheses = 0
    brackets = 0
    trailing_punctuation = 0
    for node in mwparserfromhell.parse(text).nodes:
        pieces = str(node) if isinstance(node, Text) else (str(node),)
        for piece in pieces:
            prefix += piece
            trailing_punctuation = (
                trailing_punctuation + 1
                if isinstance(node, Text) and piece in " ,;."
                else 0
            )
            if isinstance(node, (Text, HTMLEntity)):
                character = (
                    node.normalize() if isinstance(node, HTMLEntity) else piece
                )
                if quote_end is not None:
                    quote_end = None if character == quote_end else quote_end
                elif character in {"«", "“"}:
                    quote_end = {"«": "»", "“": "”"}[character]
                else:
                    parentheses = max(
                        0,
                        parentheses + {"(": 1, ")": -1}.get(character, 0),
                    )
                    brackets = max(
                        0,
                        brackets + {"[": 1, "]": -1}.get(character, 0),
                    )
            boundary = not isinstance(node, Text) or piece in ",;.!?)]»”"
            if (
                boundary
                and quote_end is None
                and not parentheses
                and not brackets
            ):
                candidate = (
                    prefix[:-trailing_punctuation]
                    if trailing_punctuation
                    else prefix
                ) + "."
                if len(candidate.encode("utf-8")) <= budget:
                    safe = candidate
            if len(prefix.encode("utf-8")) > budget:
                return safe
    return safe
