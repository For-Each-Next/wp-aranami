"""Project Article List details from shared annual edit timelines."""

from __future__ import annotations

from typing import TYPE_CHECKING

import polars as pl

from data import project_base
from data.articles import project_links, revision_timeline

if TYPE_CHECKING:
    from datetime import datetime
    from pathlib import Path

_HIDDEN_TEXT = 1
_HIDDEN_USER = 4


def last_editor(members: pl.DataFrame) -> pl.Expr:
    """Select only a verified, public editor of the article revision.

    Returns:
        A nullable name. Daily fallback snapshots lack actor evidence.
    """
    if not {"page_user", "page_deleted"}.issubset(members.columns):
        return pl.lit(None, dtype=pl.String).alias("last_editor")
    visible = (pl.col("page_deleted") & (_HIDDEN_TEXT | _HIDDEN_USER)) == 0
    name = pl.col("page_user")
    return (
        pl
        .when(visible & name.str.strip_chars().ne(""))
        .then(name)
        .alias("last_editor")
    )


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
    records = {
        str(row.pop("page_id")): row for row in details.iter_rows(named=True)
    }
    selected = project_base.project_members(
        "zhwiki", "电子游戏", runtime=runtime
    )
    if selected is not None and selected[0] == observed_at:
        members = selected[1]
        heads = (
            members
            .filter((pl.col("page_deleted") & _HIDDEN_TEXT) == 0)
            .select(
                "page_id",
                pl.col("page_revision").alias("head"),
                pl.col("page_rev_timestamp").dt.to_string("%+"),
                last_editor(members),
            )
            .join(pages, on=["page_id", "head"], how="semi")
        )
        for page_id, _, latest, editor in heads.iter_rows():
            record = records.setdefault(str(page_id), {})
            if latest:
                record["latest_at"] = latest
            if editor:
                record["last_editor"] = editor
    return records, annual.select("page_id", "creation_year")
