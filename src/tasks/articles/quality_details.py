"""Collect Article List metadata from the public Wiki Replicas."""

from __future__ import annotations

import datetime as dt
import logging
from typing import TYPE_CHECKING

import polars as pl
from sqlalchemy.exc import SQLAlchemyError

from data.articles import quality_details, revision_timeline
from shared.sources.quarry.enwp import english_counterparts
from shared.sources.quarry.revisions import article_edit_years

if TYPE_CHECKING:
    from pathlib import Path

    from pywikibot.site import BaseSite

_LOG = logging.getLogger(__name__)


def _due(runtime: Path, candidates: pl.DataFrame) -> pl.DataFrame:
    """Prioritize unobserved articles, then the oldest observations.

    Returns:
        Subjects without a saved observation from the past seven days.
    """
    checked = (
        quality_details
        .load(runtime)
        .group_by("page_id")
        .agg(
            pl.col("observed_at").max(),
        )
    )
    cutoff = dt.datetime.now(dt.UTC) - dt.timedelta(days=7)
    return (
        candidates
        .join(checked, on="page_id", how="left", validate="1:1")
        .filter(
            pl.col("observed_at").is_null() | (pl.col("observed_at") < cutoff),
        )
        .sort(
            ["observed_at", "listed_date", "page_id"],
            descending=[False, True, False],
            nulls_last=[False, True, True],
        )
    )


def _edit_years(
    site: BaseSite,
    runtime: Path,
    pages: pl.DataFrame,
) -> pl.DataFrame:
    """Reuse completed timeline facts at the requested article heads.

    Returns:
        Saved annual facts and a replica read for the remaining pages.
    """
    years = revision_timeline.edit_years(runtime, pages)
    missing = pages.join(years, on="page_id", how="anti")["page_id"].to_list()
    return (
        pl.concat([years, article_edit_years(site, missing)])
        if missing
        else years
    )


def refresh_article_details(
    site: BaseSite,
    runtime: Path,
    articles: pl.DataFrame,
    limit: int,
) -> None:
    """Update a batch of pages, starting with recent assessments."""
    try:
        pages = _due(
            runtime,
            articles.select(
                "page_id",
                "listed_date",
                pl.col("article_revision_id").alias("head"),
            ),
        ).head(limit)
        if pages.is_empty():
            return
        details = (
            pages
            .select("page_id")
            .join(
                _edit_years(site, runtime, pages.select("page_id", "head")),
                on="page_id",
                how="left",
                validate="1:m",
            )
            .join(
                english_counterparts(pages["page_id"].to_list()),
                on="page_id",
                how="left",
                validate="m:1",
            )
            .with_columns(pl.col("edits").fill_null(0))
        )
        quality_details.save(
            runtime,
            details,
            dt.datetime.now(dt.UTC),
        )
    except OSError, ValueError, pl.exceptions.PolarsError, SQLAlchemyError:
        _LOG.warning("Article detail observations unavailable.", exc_info=True)
