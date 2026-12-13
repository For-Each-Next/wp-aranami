"""Pin the selected Replica generation for a complete consumer pass."""

from __future__ import annotations

import datetime as dt
from contextlib import contextmanager
from functools import cache, partial
from pathlib import Path
from typing import TYPE_CHECKING

from data import project_base, project_data
from data.observations import (
    observation_scope,
    record_daily_inputs,
    record_page_inputs,
)
from data.revisions import RevisionStore
from shared.config import PROJECT_DATA_SCOPES
from shared.project_base import select_members
from shared.sources.cycle import TopPageviewsCache, selected_base, source_cycle
from shared.sources.quarry.heads import revision_heads
from shared.sources.revisions import RevisionTextCache, revision_text_cache
from shared.support.cache import cache_key

if TYPE_CHECKING:
    from collections.abc import Iterator

    import polars as pl
    from pywikibot.site import BaseSite

    from shared.project_base import ProjectBase

DAILY_REPORTS = frozenset({
    "assessment_log",
    "assessment_lists",
    "enwp_key_articles",
    "new_pages",
    "pageviews",
})
_DATABASES = frozenset(f"{lang}wiki" for lang, _ in PROJECT_DATA_SCOPES)
_TOP_PAGEVIEWS = TopPageviewsCache()
_PREVIEW_TOP_PAGEVIEWS = TopPageviewsCache()


def _daily_membership(
    site: BaseSite,
    project: str,
    boundary: dt.date,
    *,
    dry: bool,
) -> pl.DataFrame:
    """Read the immutable cohort and retain its source identity.

    Returns:
        Stored membership in the source adapter's column names.

    Raises:
        ValueError: Collection has not committed the requested day.
    """
    snapshot = project_data.read_snapshot(
        site.dbName(), project, boundary, dry=dry
    )
    if snapshot is None:
        message = f"No complete daily observation for {project} at {boundary}."
        raise ValueError(message)
    return record_daily_inputs(site.dbName(), project, snapshot)


def _current_membership(site: BaseSite, project: str) -> pl.DataFrame:
    """Read a project's membership from the pinned source observation.

    Returns:
        Subject and talk rows with branch-specific visibility flags.

    Raises:
        FileNotFoundError: The selected generation is unavailable.
    """
    wiki = site.dbName()
    base = selected_base(wiki)
    if base is None:
        message = f"No complete project observation for {wiki}."
        raise FileNotFoundError(message)
    frame = select_members(base.members, wiki, project)
    record_page_inputs(wiki, project, frame, observed_at=base.observed_at)
    return frame


def _revision_store(
    wiki: str, *, instant: dt.datetime, dry: bool
) -> RevisionStore | RevisionTextCache:
    """Keep project archives independent of temporary source caches.

    Returns:
        The production or preview store for this database.
    """
    root = Path("dry-run" if dry else ".")
    if wiki in _DATABASES:
        return RevisionStore.for_wiki(root, wiki)
    return RevisionTextCache(
        root / "cache/revision-contents" / cache_key("revision-text", wiki),
        instant,
    )


@contextmanager
def project_cycle(
    *,
    now: dt.datetime | None = None,
    daily: bool = False,
    dry: bool = False,
    boundary_date: dt.date | None = None,
) -> Iterator[None]:
    """Pin exact quarter-hour inputs or a completed-day observation.

    Ordinary selection uses actual UTC time. A dated consumer can select
    its exact saved boundary without inventing historical captures.
    Failed daily acquisition propagates; current replica rows cannot
    replace it.

    Args:
        now: Aware execution cycle, or the latest complete capture.
        daily: Require today's durable membership at any execution hour.
        dry: Isolate newly captured observations from production data.
        boundary_date: Exact saved midnight boundary required by a dated
            consumer, or none for ordinary actual-day selection.

    Yields:
        Control with isolated source observations for this pass.

    Raises:
        ValueError: The clock is naive or the boundary is in the future.
    """
    instant = now if now is not None else dt.datetime.now(dt.UTC)
    if instant.tzinfo is None:
        message = "Project collection requires an aware execution clock."
        raise ValueError(message)
    instant = instant.astimezone(dt.UTC)
    boundary = boundary_date if boundary_date is not None else instant.date()
    if boundary > instant.date():
        message = "Project membership cannot select a future boundary."
        raise ValueError(message)
    frozen = boundary_date is not None or daily

    @cache
    def read_base(wiki: str, *, first: bool = False) -> ProjectBase | None:
        if wiki not in _DATABASES:
            return None
        cycle = now
        if first:
            cycle = dt.datetime.combine(boundary, dt.time(), dt.UTC)
        return project_base.read(wiki, cycle=cycle, daily=first)

    def generation(wiki: str) -> ProjectBase | None:
        return read_base(wiki, first=True) if frozen else read_base(wiki)

    def reader(site: BaseSite, project: str) -> pl.DataFrame:
        if frozen:
            return _daily_membership(site, project, boundary, dry=dry)
        return _current_membership(site, project)

    with (
        observation_scope(),
        revision_heads(read_base),
        revision_text_cache(
            Path("dry-run/cache" if dry else "cache") / "revision-contents",
            factory=partial(_revision_store, instant=instant, dry=dry),
        ),
        source_cycle(
            membership_reader=reader,
            base_reader=generation,
            top_pageviews=_PREVIEW_TOP_PAGEVIEWS if dry else _TOP_PAGEVIEWS,
        ),
    ):
        try:
            yield
        finally:
            read_base.cache_clear()
