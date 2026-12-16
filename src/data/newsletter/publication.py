"""Validate saved newsletter publication states without source reads."""

from __future__ import annotations

import calendar
import datetime as dt
import re

from shared.newsletter import Issue
from shared.support.dates import parse_iso_date

PUBLICATION_PAGE = "Module:PJ:VG/NL/data"
_REGISTRY_TITLES = (PUBLICATION_PAGE, "Module:VGNL/data")

MAX_ISSUES = 320
RETIRED_ISSUE = "2026-10"
FIRST_MANAGED_ISSUE = "2027-01"

_STATES = {"draft", "published", "cancelled"}
_RETIREMENT_DATE = dt.date(2026, 11, 23)
_PUBLICATION_YEAR = range(2020, 2100)


def valid_lifecycle(value: object) -> bool:
    """Validate saved publication metadata without source requests.

    Args:
        value: Optional registry metadata from prepared facts.

    Returns:
        Whether the publication states and selected issue are bounded.
    """
    if value is None:
        return True
    required = {
        "active",
        "default_issue",
        "source",
        "states",
    }
    if not (
        isinstance(value, dict)
        and required <= value.keys() <= required | {"publication_dates"}
    ):
        return False
    states, active, source = value["states"], value["active"], value["source"]
    dates = value.get("publication_dates", {})
    if (
        not isinstance(states, dict)
        or not 0 < len(states) <= MAX_ISSUES
        or not isinstance(active, list)
        or not all(isinstance(key, str) for key in active)
        or active != sorted(set(active))
    ):
        return False
    if (
        not isinstance(dates, dict)
        or not isinstance(source, dict)
        or source.get("label") not in _REGISTRY_TITLES
        or not isinstance(source.get("url"), str)
        or re.fullmatch(
            r"https://zh\.wikipedia\.org/w/index\.php\?oldid=[1-9]\d*",
            source["url"],
        )
        is None
    ):
        return False
    try:
        Issue.parse(value["default_issue"])
        for key in states:
            Issue.parse(key)
    except TypeError, ValueError:
        return False
    return (
        all(
            isinstance(state, str) and state in _STATES
            for state in states.values()
        )
        and all(states.get(key) == "draft" for key in active)
        and (not active or value["default_issue"] == active[0])
        and all(
            states.get(key) == "published"
            and (published := parse_iso_date(day)) is not None
            and published.year in _PUBLICATION_YEAR
            for key, day in dates.items()
        )
    )


def issue_retired(issue: str, day: dt.date) -> bool:
    """Apply the dated retirement of the October 2026 public draft.

    Returns:
        Whether the issue has been retired as of the supplied date.
    """
    return issue == RETIRED_ISSUE and day >= _RETIREMENT_DATE


def archive_window(
    lifecycle: dict,
    issue: str,
) -> tuple[dt.date, dt.date] | None:
    """Determine the public archival interval for a managed publication.

    Args:
        lifecycle: Validated current issue and publication observations.
        issue: Quarterly publication identifier.

    Returns:
        The declared publication date and its exclusive anniversary, or
        none if this issue has no confirmed date in the managed cycle.
    """
    date = lifecycle.get("publication_dates", {}).get(issue)
    if issue < FIRST_MANAGED_ISSUE or date is None:
        return None
    published = dt.date.fromisoformat(date)
    year, month = published.year + 1, published.month
    anniversary = dt.date(
        year,
        month,
        min(published.day, calendar.monthrange(year, month)[1]),
    )
    return published, anniversary
