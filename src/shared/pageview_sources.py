"""Identify the site lists used for dashboard traffic observations."""

import re
from calendar import DECEMBER
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import datetime as dt

CHINESE_PROJECT = "zh.wikipedia.org"
ANNUAL_SELECTORS = ("all-months", "all-days")


def comparison_periods(
    previous: dt.date,
) -> tuple[tuple[str, str, tuple[str, str, str]], ...]:
    """Select complete calendar periods ending before this month.

    Args:
        previous: A date in the last complete UTC month.

    Returns:
        Field name, period label and source selectors for each list.
    """
    year = previous.year if previous.month == DECEMBER else previous.year - 1
    return (
        (
            "monthly",
            previous.strftime("%Y-%m"),
            (previous.strftime("%Y"), previous.strftime("%m"), "all-days"),
        ),
        ("yearly", str(year), (str(year), *ANNUAL_SELECTORS)),
    )


def top_list_url(project: str, period: tuple[str, str, str]) -> str:
    """Address a single all-access top list.

    Returns:
        Analytics API endpoint or the published annual Topviews file.

    Raises:
        ValueError: An annual request has an invalid year or project.
    """
    if period[1:] == ANNUAL_SELECTORS:
        year = period[0]
        if project != CHINESE_PROJECT or not re.fullmatch(
            r"[1-9][0-9]{3}", year
        ):
            message = "Invalid Chinese Topviews annual dataset."
            raise ValueError(message)
        return (
            "https://gitlab.wikimedia.org/api/v4/projects/"
            "repos%2Fdata-engineering%2Fpageviews/repository/files/"
            f"data%2Ftopviews%2Fzh.wikipedia%2F{year}.json/raw?ref=HEAD"
        )
    root = "https://wikimedia.org/api/rest_v1/metrics/pageviews/top/"
    return root + "/".join((project, "all-access", *period))
