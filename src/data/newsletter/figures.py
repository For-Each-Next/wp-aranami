"""Select annual observations for the newsletter graph module."""

from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

import polars as pl

from data.newsletter.grades import QUALITY_HISTORY_GRADES

if TYPE_CHECKING:
    from collections.abc import Mapping

_QUALITY_HISTORY_SCHEMA = {
    "year": pl.Int32,
    "grades": pl.Struct(dict.fromkeys(QUALITY_HISTORY_GRADES, pl.Int64)),
}


def annual_data_through(
    review: Mapping,
    *,
    data_through: str | None = None,
) -> dt.date | None:
    """Read the inclusive figure date from an override or annual cutoff.

    Returns:
        The last covered date when source evidence supplies one.
    """
    try:
        if data_through is not None:
            return dt.date.fromisoformat(data_through)
        return dt.date.fromisoformat(review["observation_end"]) - dt.timedelta(
            days=1,
        )
    except KeyError, TypeError, ValueError:
        return None


def promotion_counts(rows: list[dict]) -> dict[str, list[int]]:
    """Group articles and lists without removing empty years.

    Returns:
        Years and the promotion series that have positive counts.
    """
    columns = (
        pl
        .DataFrame(rows, schema=_QUALITY_HISTORY_SCHEMA)
        .unnest("grades")
        .select(
            years=pl.col("year"),
            featured=pl.col("FA") + pl.col("FL"),
            A=pl.col("A") + pl.col("AL"),
            GA=pl.col("GA"),
            Bplus=pl.col("Bplus"),
        )
        .to_dict(as_series=False)
    )
    return {
        key: counts
        for key, counts in columns.items()
        if key == "years" or any(counts)
    }


def dyk_points(review: Mapping, year: int) -> dict[str, list[int | bool]]:
    """Align annual appearances and creation cohorts by calendar year.

    Returns:
        Two series with explicit gaps. Only dated appearances can count
        repeat nominations, so legacy first-appearance totals stay out.
    """

    def counts(key: str) -> dict[int, int]:
        return {
            row["year"]: row["count"]
            for row in review.get(key) or []
            if row["year"] <= year
        }

    dyk = counts("dyk_years")
    articles = counts("creation_years")
    if not dyk or not articles:
        return {}
    observed = dyk.keys() | articles.keys()
    years = list(range(min(observed), max(observed) + 1))
    return {
        "years": years,
        "dyk": [dyk.get(key, False) for key in years],
        "articles": [articles.get(key, False) for key in years],
    }
