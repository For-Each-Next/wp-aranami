"""Prepare Chinese Video games article charts from Wiki Replicas."""

from __future__ import annotations

import logging
from time import monotonic
from typing import TYPE_CHECKING

import polars as pl

from data.articles import revision_timeline as store
from data.collection_leases import collection_lease
from shared.assessment_profiles import ZHWIKI_VIDEO_GAMES
from shared.sources.quarry.revisions import (
    ARTICLE_TIMELINE_BATCH_SIZE,
    article_revision_years,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from pywikibot.site import BaseSite

_LOG = logging.getLogger(__name__)
_PASS_SECONDS = 30
_MAX_BATCHES = 8


def _pending(runtime: Path, membership: pl.DataFrame) -> pl.DataFrame:
    """Select changed article heads according to the project profile.

    Returns:
        Current and saved head pairs in descending grade order.
    """
    profile = ZHWIKI_VIDEO_GAMES
    head = (
        "page_revision" if "page_revision" in membership.columns else "rev_id"
    )
    return (
        membership
        .filter(
            (pl.col("page_namespace") == 0)
            & (pl.col("page_is_redirect") == 0)
            & profile.expression(
                "pa_class",
                "class",
                field="is_article",
                preserve_unknown=False,
            )
            & (pl.col(head) > 0),
        )
        .select(
            "page_id",
            pl.col(head).alias("head"),
            profile.expression(
                "pa_class",
                "class",
                field="rank",
                preserve_unknown=False,
            ).alias("rank"),
            profile.expression(
                "pa_class",
                "class",
                field="order",
                preserve_unknown=False,
            ).alias("grade_order"),
        )
        .join(
            store.heads(runtime).rename({"head": "previous"}),
            on="page_id",
            how="left",
            validate="1:1",
        )
        .with_columns(pl.col("previous").fill_null(0))
        .filter(pl.col("head") != pl.col("previous"))
        .sort(
            "rank",
            "grade_order",
            "page_id",
            descending=[True, False, False],
            nulls_last=True,
        )
        .select("page_id", "head", "previous")
    )


def refresh(
    site: BaseSite,
    membership: pl.DataFrame,
    *,
    runtime: Path,
    should_yield: Callable[[], bool] | None = None,
) -> None:
    """Advance a bounded slice of new and changed article chart data.

    Args:
        site: Read-only Chinese Wikipedia client.
        membership: The saved Video games membership and subject heads.
        runtime: Runtime directory for facts and the collection lease.
        should_yield: Check cancellation before each replica batch.

    Raises:
        ValueError: The supplied site or saved timeline is invalid.
    """
    if site.dbName() != "zhwiki":
        message = "Article revision timelines require Chinese Wikipedia."
        raise ValueError(message)
    with collection_lease(runtime, "article-revision-timeline") as acquired:
        if not acquired:
            return
        deadline = monotonic() + _PASS_SECONDS
        pending = _pending(runtime, membership)
        updated = []
        try:
            for batch in pending.head(
                _MAX_BATCHES * ARTICLE_TIMELINE_BATCH_SIZE,
            ).iter_slices(ARTICLE_TIMELINE_BATCH_SIZE):
                if monotonic() >= deadline or (
                    should_yield and should_yield()
                ):
                    break
                rows = article_revision_years(
                    site,
                    {
                        page_id: (head, previous)
                        for page_id, head, previous in batch.iter_rows()
                    },
                )
                if not rows.is_empty():
                    updated.append(rows)
        finally:
            if updated:
                rows = pl.concat(updated)
                store.commit(runtime, rows)
                _LOG.info(
                    "Article revision timelines updated for %s/%s due pages.",
                    rows["page_id"].n_unique(),
                    pending.height,
                )
