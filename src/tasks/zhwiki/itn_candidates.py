"""Read Chinese Wikipedia's live In the news candidate board.

The dated suggestion sections and nomination fields follow revisions
96121229 of Wikipedia:新闻动态候选 and 95788943 of Template:ITNc.
Module:Status/data.json (94822104) supplies the decision codes.
"""

from __future__ import annotations

import datetime as dt
import re
from calendar import DECEMBER, JANUARY
from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

import mwparserfromhell
from mwparserfromhell.nodes import Comment, Template, Text

if TYPE_CHECKING:
    from mwparserfromhell.wikicode import Wikicode

_DATE = re.compile(r"([0-9]{1,2})月([0-9]{1,2})日")
_AREAS = {"建議區", "建议区"}
_FIELDS = {"article", "RD", "status", "ongoing"}
type CandidateStatus = Literal["open", "posted", "declined"]
_STATES: dict[str, CandidateStatus] = {
    "": "open",
    "+": "posted",
    "-": "declined",
}


@dataclass(frozen=True, slots=True)
class ITNCandidate:
    """One explicit subject and its decision on the live board.

    Attributes:
        title: Subject from the opening template, before resolution.
        date: Board date, independent of the actual display date.
        heading: Plain section heading identifying the discussion.
        status: Open, posted or declined according to the board.
        recent_death: Whether the nomination requests the RD slot.
    """

    title: str
    date: dt.date
    heading: str
    status: CandidateStatus
    recent_death: bool


def _day(label: str, today: dt.date) -> dt.date | None:
    """Return the UTC section date if it is valid and not future."""
    match = _DATE.fullmatch(label)
    if not match:
        return None
    month, day = map(int, match.groups())
    year = today.year - int(today.month == JANUARY and month == DECEMBER)
    try:
        result = dt.date(year, month, day)
    except ValueError:
        return None
    return result if result <= today else None


def _plain(code: Wikicode) -> str | None:
    """Return a plain field, excluding comments but rejecting markup."""
    if not all(isinstance(n, (Text, Comment)) for n in code.nodes):
        return None
    return "".join(str(n) for n in code.nodes if isinstance(n, Text)).strip()


def _status(code: Wikicode) -> CandidateStatus | None:
    """Return a decision from the single explicit Status marker."""
    nodes = [
        n for n in code.nodes if not isinstance(n, Comment) and str(n).strip()
    ]
    if len(nodes) != 1 or not isinstance(nodes[0], Template):
        return None
    marker = nodes[0]
    if not marker.name.matches("Status"):
        return None
    if not marker.params:
        return "open"
    if len(marker.params) != 1 or not marker.has("1"):
        return None
    marker_value = _plain(marker.get("1").value)
    return _STATES.get(marker_value) if marker_value is not None else None


def _fields(section: Wikicode) -> dict[str, Wikicode]:
    """Return unambiguous fields from a single opening ITNc."""
    first = next(
        (
            n
            for n in section.nodes[1:]
            if not isinstance(n, Comment) and str(n).strip()
        ),
        None,
    )
    entries = [
        t
        for t in section.filter_templates(recursive=False)
        if t.name.matches("ITNc")
    ]
    if len(entries) != 1 or entries[0] is not first:
        return {}
    params = {}
    for param in entries[0].params:
        key = _plain(param.name)
        if key in _FIELDS:
            if key in params:
                return {}
            params[key] = param.value
    return params


def _nomination(
    section: Wikicode, date: dt.date, heading: str
) -> ITNCandidate | None:
    """Return a dated nomination with its explicit status marker."""
    params = _fields(section)
    if "article" not in params or "status" not in params:
        return None
    if "ongoing" in params and _plain(params["ongoing"]) not in {"", "add"}:
        return None
    title = _plain(params["article"])
    if (
        not title
        or title.startswith(":")
        or re.search(r"[\n\r#|<>{}\[\]]", title)
    ):
        return None
    status = _status(params["status"])
    rd = _plain(params["RD"]) if "RD" in params else ""
    if not status or rd is None or rd.lower() not in {"", "no", "yes"}:
        return None
    return ITNCandidate(
        title=title.replace("_", " "),
        date=date,
        heading=heading,
        status=status,
        recent_death=rd.lower() == "yes",
    )


def parse_itn_candidates(text: str, *, today: dt.date) -> list[ITNCandidate]:
    """Read the nomination board's active suggestions area.

    Args:
        text: Public wikitext of the checked revision.
        today: UTC date of the observation.

    Returns:
        Board entries in source order, before membership filtering.
        Skip ambiguous anchors and incomplete nominations.

    Raises:
        ValueError: The board or date structure is unsupported.
    """
    code = mwparserfromhell.parse(text)
    areas = [
        area
        for area in code.get_sections(levels=[1], include_lead=False)
        if _plain(area.nodes[0].title) in _AREAS
    ]
    if len(areas) != 1:
        message = "Expected one ITN suggestions area."
        raise ValueError(message)
    area = areas[0]
    headings = Counter(
        str(h.title).strip().replace("_", " ")
        for h in code.filter_headings(recursive=False)
    )
    dated = False
    rows = []
    for day in area.get_sections(levels=[2], include_lead=False):
        date = _day(str(day.nodes[0].title).strip(), today)
        if not date:
            continue
        dated = True
        for section in day.get_sections(
            levels=[3], flat=True, include_lead=False
        ):
            heading = _plain(section.nodes[0].title)
            if not heading or headings[heading.replace("_", " ")] != 1:
                continue
            if row := _nomination(section, date, heading):
                rows.append(row)
    if not dated and (
        len(area.filter_headings(recursive=False)) > 1
        or any(
            t.name.matches("ITNc")
            for t in area.filter_templates(recursive=False)
        )
    ):
        message = "Unrecognized ITN nomination date sections."
        raise ValueError(message)
    return rows
