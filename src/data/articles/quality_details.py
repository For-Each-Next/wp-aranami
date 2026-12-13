"""Retain the annual edit histories used by Article List dialogs."""

from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING
from uuid import uuid4

import polars as pl

from data.articles import revision_timeline
from data.articles.storage import DEFAULT_ROOT
from data.reports import ReportResult, ReportStore

if TYPE_CHECKING:
    from datetime import datetime
    from pathlib import Path

_STAMP = pl.Datetime("us", "UTC")
_SCHEMA = {
    "page_id": pl.Int64,
    "year": pl.Int32,
    "edits": pl.Int64,
    "observed_at": _STAMP,
    "first_edit": _STAMP,
    "last_edit": _STAMP,
    "english_title": pl.String,
    "english_grade": pl.String,
}
_REPORT = "articles/quality-details/articles"
_MAX_ROWS = 900_000


def load(runtime: Path) -> pl.DataFrame:
    """Read the selected generation of article histories.

    Returns:
        Annual rows, or a typed empty frame before collection.
    """
    bundle = ReportStore(runtime / DEFAULT_ROOT).read(_REPORT)
    return bundle.tables["years"] if bundle else pl.DataFrame(schema=_SCHEMA)


def save(
    runtime: Path,
    pulled: pl.DataFrame,
    at: datetime,
) -> None:
    """Replace only updated histories and keep the latest observations.

    Raises:
        ValueError: Annual counts, identities or timestamps are invalid.
    """
    if pulled.is_empty():
        return
    updates = (
        pulled
        .with_columns(pl.lit(at).alias("observed_at"))
        .select(list(_SCHEMA))
        .cast(_SCHEMA)
    )
    year = pl.col("year")
    edits = pl.col("edits")
    message = "Invalid Article List edit history."
    if (
        updates.filter(
            pl.col("page_id").is_null()
            | edits.is_null()
            | (edits < 0)
            | (year.is_null() != (edits == 0))
            | ~year.is_between(1900, at.year),
        ).height
        or updates.n_unique(["page_id", "year"]) != updates.height
    ):
        raise ValueError(message)
    store = ReportStore(runtime / DEFAULT_ROOT)
    with store.locked(_REPORT):
        bundle = store.read(_REPORT, locked=True)
        previous = (
            bundle.tables["years"] if bundle else pl.DataFrame(schema=_SCHEMA)
        )
        current = (
            pl
            .concat([previous, updates])
            .filter(
                pl.col("observed_at")
                == pl.col("observed_at").max().over("page_id"),
            )
            .unique(["page_id", "year"], keep="last")
        )
        if current.height > _MAX_ROWS:
            raise ValueError(message)
        store.write(
            _REPORT,
            ReportResult(family="quality-details", tables={"years": current}),
            "",
            run_id=uuid4().hex,
            started_at=dt.datetime.now(dt.UTC),
            target={"site": "zhwiki", "title": "Video games edit histories"},
            locked=True,
        )


def presentation(runtime: Path, page_ids: pl.Series) -> dict:
    """Prepare compact annual series for the saved frontend document.

    Returns:
        Article metadata and annual edit counts by page ID.
    """
    annual = pl.struct("year", "edits").filter(pl.col("year").is_not_null())
    articles = (
        load(runtime)
        .join(page_ids.to_frame(), on="page_id", how="semi")
        .sort("year")
        .group_by("page_id")
        .agg(
            pl.col("first_edit").min().dt.to_string("%+").alias("created_at"),
            pl.col("first_edit").min().dt.year().alias("creation_year"),
            pl.col("last_edit").max().dt.to_string("%+").alias("latest_at"),
            pl.col("english_title", "english_grade").first(),
            annual.alias("years"),
        )
    )
    return {
        str(row.pop("page_id")): row for row in articles.iter_rows(named=True)
    }


def creation_years(
    runtime: Path,
    articles: pl.DataFrame,
    details: dict,
) -> pl.DataFrame:
    """Resolve creation years from saved article edit histories.

    Returns:
        Known creation years by page ID. Reuse complete matching-head
        timelines for articles that lack a saved detail observation.
    """
    saved = pl.DataFrame(
        (
            (int(page_id), row["creation_year"])
            for page_id, row in details.items()
            if row.get("creation_year") is not None
        ),
        schema={"page_id": pl.Int64, "creation_year": pl.Int32},
        orient="row",
    )
    pending = (
        articles
        .select("page_id", pl.col("article_revision_id").alias("head"))
        .drop_nulls("head")
        .join(saved, on="page_id", how="anti")
    )
    if pending.is_empty():
        return saved
    timelines = (
        revision_timeline
        .edit_years(runtime, pending)
        .group_by("page_id")
        .agg(pl.col("first_edit").min().dt.year().alias("creation_year"))
    )
    return pl.concat([saved, timelines])
