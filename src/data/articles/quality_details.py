"""Project Article List details from shared annual edit timelines."""

from __future__ import annotations

from typing import TYPE_CHECKING

import polars as pl

from data.articles import project_links, revision_timeline

if TYPE_CHECKING:
    from datetime import datetime
    from pathlib import Path


def presentation(
    runtime: Path, articles: pl.DataFrame, *, observed_at: datetime
) -> tuple[dict, pl.DataFrame]:
    """Prepare current Article List dialogs and creation-year summaries.

    Bind annual counts to the exact subject heads in this cohort. A
    missing history leaves the creation year unknown. English links
    come from the shared generation for the same project observation.

    Returns:
        Detail records keyed by page ID and current creation years.
    """
    pages = articles.select(
        "page_id",
        pl.col("article_revision_id").alias("head"),
    )
    annual = (
        revision_timeline
        .edit_years(runtime, pages.drop_nulls("head"))
        .sort("page_id", "year")
        .group_by("page_id", maintain_order=True)
        .agg(
            pl.col("first_edit").min().dt.to_string("%+").alias("created_at"),
            pl.col("first_edit").min().dt.year().alias("creation_year"),
            pl.col("last_edit").max().dt.to_string("%+").alias("latest_at"),
            pl.struct("year", "edits").alias("years"),
        )
    )
    try:
        links = project_links.counterparts(
            runtime,
            "zhwiki",
            observed_at=observed_at,
        )
    except FileNotFoundError:
        details = annual
    else:
        details = annual.join(
            links.drop_nulls("english_title").join(
                pages, on="page_id", how="semi"
            ),
            on="page_id",
            how="full",
            coalesce=True,
            validate="1:1",
            maintain_order="left_right",
        )
    return {
        str(row.pop("page_id")): row for row in details.iter_rows(named=True)
    }, annual.select("page_id", "creation_year")
