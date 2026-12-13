"""Select reviews and discussions from a single observation."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import polars as pl
from pywikibot import Page

from shared.config import PROJECT_TALK_PAGES
from shared.review_sources import COMMUNITY_SOURCES
from shared.sources.cycle import selected_base
from shared.sources.quarry.heads import title_key
from tasks.zhwiki.discussions import activity_start

if TYPE_CHECKING:
    import datetime as dt

    from pywikibot.site import BaseSite


@dataclass(frozen=True, slots=True)
class ReviewSources:
    """Carry the verified visible nomination and discussion heads."""

    reviews: dict[str, int | None]
    discussions: dict[str, int]


def observe_review_sources(
    site: BaseSite, membership: pl.DataFrame, now: dt.datetime
) -> ReviewSources:
    """Select public community boards and marked project talk pages.

    Returns:
        Verified heads from the selected membership capture.

    Raises:
        ValueError: The source cycle or a required board is unavailable.
    """
    base = selected_base(site.dbName())
    if base is None or base.observed_at != now:
        message = "The review sources require current project metadata."
        raise ValueError(message)
    pages = {
        (namespace, title): (revision, touched)
        for namespace, title, revision, touched in (
            base.pages
            .filter((pl.col("deleted") & 1) == 0)
            .select("page_namespace", "page_title", "page_latest", "touched")
            .iter_rows()
        )
    }
    reviews = {}
    for source in COMMUNITY_SOURCES.values():
        page = Page(site, source)
        revision, _ = pages.get(title_key(page), (None, None))
        if type(revision) is not int or revision <= 0:
            message = "A required community review source is unavailable."
            raise ValueError(message)
        reviews[page.title()] = revision
    boundary = activity_start(now)
    talks = membership.select(
        pl
        .when(pl.col("page_namespace") % 2 == 1)
        .then("full_title")
        .otherwise("talk_title")
        .alias("source"),
        pl
        .when(
            ((pl.col("talk_deleted") & 1) == 0) & (pl.col("talk_revision") > 0)
        )
        .then("talk_revision")
        .alias("revision"),
        "talk_touched",
    ).drop_nulls("source")
    # Review categories can still include older or restricted pages.
    # Their selected heads supersede any previously retained parse.
    reviews.update(talks.select("source", "revision").iter_rows())
    discussions = dict(
        talks
        .filter(pl.col("talk_touched") >= boundary)
        .select("source", "revision")
        .drop_nulls()
        .iter_rows()
    )
    central = Page(site, PROJECT_TALK_PAGES["zhwiki"])
    discussions.pop(central.title(), None)
    revision, touched = pages.get(title_key(central), (None, None))
    if touched is not None and touched >= boundary and revision:
        discussions[central.title()] = revision
    return ReviewSources(reviews, discussions)
