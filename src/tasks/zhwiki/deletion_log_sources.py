"""Discover current page and file deletion logs on Chinese Wikipedia."""

from __future__ import annotations

import datetime as dt
from functools import partial
from typing import TYPE_CHECKING

import mwparserfromhell
from pywikibot import Page
from pywikibot.exceptions import InvalidTitleError, SiteDefinitionError
from pywikibot.site import Namespace

from shared.alert_sources import ACTIVE_LOGS
from shared.review_sources import (
    FILE_BACKLOG,
    PAGE_BACKLOG,
    RECENT_LOG_DAYS,
    deletion_log_title,
)
from shared.sources.quarry.projects import category_members
from shared.sources.wiki import read_current_pages
from shared.support.dates import parse_iso_date

if TYPE_CHECKING:
    from collections.abc import Collection, Iterator

    from pywikibot.site import BaseSite

    from data.alert_metadata import AlertMetadata


def _backlog_targets(text: str) -> Iterator[str]:
    """Yield targets from direct backlog transclusions."""
    for template in mwparserfromhell.parse(text).ifilter_templates(
        recursive=False,
    ):
        function, _, target = str(template.name).partition(":")
        if (
            function.strip().casefold() in {"#lst", "#section"}
            and template.has("1")
            and str(template.get("1").value).strip() == "backlog"
        ):
            yield target.strip()


def _current_daily_title(
    site: BaseSite,
    candidate: str,
    today: dt.date,
) -> str | None:
    """Validate a source reference against the local daily log names.

    Returns:
        The canonical log title, or none for an invalid reference.
    """
    _, separator, suffix = candidate.rpartition("/記錄/")
    day = parse_iso_date(suffix.replace("/", "-")) if separator else None
    if day is None or day > today:
        return None
    try:
        page = Page(site, candidate)
        title = page.title()
        if page.site != site:
            return None
    except InvalidTitleError, SiteDefinitionError:
        return None
    return (
        title
        if title
        in {deletion_log_title(day), deletion_log_title(day, files=True)}
        else None
    )


def deletion_log_titles(
    site: BaseSite,
    now: dt.datetime,
    tagged_dates: Collection[tuple[dt.date, bool]],
    *,
    facts: AlertMetadata | None = None,
) -> tuple[str, ...]:
    """Select local daily logs that can contain active nominations.

    Args:
        site: Chinese Wikipedia source client.
        now: A timezone-aware report observation time.
        tagged_dates: Verified explicit dates on active nomination tags.
            Pair each date with whether it refers to the file board.
        facts: Saved transclusion targets for checked board revisions.

    Returns:
        Distinct canonical titles in title order. Recent candidates can
        include dates for which a log has yet to be created.

    Raises:
        ValueError: The report observation time is naive.
    """
    if now.utcoffset() is None:
        message = "Deletion log discovery needs an aware observation time."
        raise ValueError(message)
    today = now.astimezone(dt.UTC).date()
    dates = {
        (today - dt.timedelta(days=offset), files)
        for offset in range(RECENT_LOG_DAYS)
        for files in (False, True)
    }
    dates.update((day, files) for day, files in tagged_dates if day <= today)
    titles = {deletion_log_title(day, files=files) for day, files in dates}
    active = category_members(site, ACTIVE_LOGS, namespace=Namespace.PROJECT)
    candidates = [f"Wikipedia:{title}" for title in active["page_title"]]
    for page in read_current_pages(site, (PAGE_BACKLOG, FILE_BACKLOG)):
        if page.revision is not None and not page.redirect:
            parse = partial(_backlog_targets, page.revision.text)
            candidates.extend(
                parse()
                if facts is None
                else facts.titles(page.revision, "backlog:1", parse)
            )
    for candidate in candidates:
        if title := _current_daily_title(site, candidate, today):
            titles.add(title)
    return tuple(sorted(titles))
