"""Count surviving project articles and lists by UTC creation date."""

from __future__ import annotations

import datetime as dt
from collections import Counter
from typing import TYPE_CHECKING

import polars as pl

from data.articles import revision_timeline
from data.articles.quality_analysis import GRADES
from shared.assessment_profiles import ZHWIKI_VIDEO_GAMES
from shared.sources.quarry.revisions import (
    ARTICLE_CREATOR_BATCH_SIZE,
    article_revision_creators,
)

if TYPE_CHECKING:
    from pathlib import Path

    from pywikibot.site import BaseSite

    from shared.newsletter import Issue


def creation_cohort(
    site: BaseSite,
    membership: pl.DataFrame,
    runtime: Path | None,
) -> pl.DataFrame | None:
    """Select first edits for the daily Chinese Article List population.

    Use exact matching history heads, consulting the Replica only for
    uncovered revisions. Names and redirect targets never establish a
    page's creation time.

    Returns:
        Unique page IDs with current grades and UTC creation times, or
        none for a legacy observation without subject revision evidence.

    Raises:
        ValueError: A subject is missing or has conflicting heads.
    """
    if not {"page_revision", "page_is_redirect"}.issubset(membership.columns):
        return None
    grade = ZHWIKI_VIDEO_GAMES.expression(
        "pa_class", "class", preserve_unknown=False
    )
    pages = (
        membership
        .filter(
            (pl.col("page_namespace") == 0) & (pl.col("page_is_redirect") == 0)
        )
        .select(
            "page_id",
            pl.col("page_revision").alias("head"),
            grade.alias("grade"),
        )
        .filter(pl.col("grade").is_in(GRADES))
        .unique()
    )
    if pages["page_id"].n_unique() != pages.height:
        message = "Conflicting newsletter page identities."
        raise ValueError(message)
    keys = pages.select("page_id", "head")
    dates = pl.DataFrame(
        schema={"page_id": pl.Int64, "created_at": pl.Datetime("us", "UTC")}
    )
    if runtime is not None:
        dates = (
            revision_timeline
            .edit_years(runtime, keys)
            .group_by("page_id")
            .agg(pl.col("first_edit").min().alias("created_at"))
        )
    pending = keys.join(dates, on="page_id", how="anti")
    parts = [dates]
    for batch in pending.iter_slices(ARTICLE_CREATOR_BATCH_SIZE):
        first = article_revision_creators(
            site, dict(batch.iter_rows()), include_created_at=True
        )
        parts.append(
            first
            .rename({"revision_id": "head"})
            .join(batch, on=["page_id", "head"], validate="1:1")
            .select("page_id", "created_at")
        )
    cohort = pages.drop("head").join(
        pl.concat(parts), on="page_id", how="left", validate="1:1"
    )
    if cohort["created_at"].null_count():
        message = "Newsletter creation evidence changed during capture."
        raise ValueError(message)
    return cohort


def collect_new_pages(
    creations: pl.DataFrame,
    issue: Issue,
    *,
    through: dt.date,
    observed_at: dt.datetime,
) -> dict:
    """Group the current creation cohort by month and assessment grade.

    Args:
        creations: One row per current Article List page.
        issue: Publication month following the reporting quarter.
        through: Exclusive UTC boundary for completed days.
        observed_at: Time of the membership and grade observation.

    Returns:
        Quarter totals and matched grade counts, with future months
        left unobserved. Frozen captures keep their saved figures.

    Raises:
        ValueError: The cutoff exceeds the quarter or the observation.
    """
    if observed_at.tzinfo is None:
        message = "Newsletter creation counts require an aware timestamp."
        raise ValueError(message)
    observed_at = observed_at.astimezone(dt.UTC)
    if not issue.start <= through <= issue.end or (
        through > issue.start and through > observed_at.date()
    ):
        message = "Invalid newsletter creation cutoff."
        raise ValueError(message)
    counts = (
        creations
        .filter(
            pl
            .col("created_at")
            .dt.date()
            .is_between(issue.start, through, closed="left")
        )
        .group_by(pl.col("created_at").dt.month().alias("month"), "grade")
        .len(name="count")
    )
    totals = Counter()
    months = []
    for month in range(issue.start.month, issue.start.month + 3):
        start = issue.start.replace(month=month)
        end = (
            issue.end
            if month == issue.start.month + 2
            else start.replace(month=month + 1)
        )
        days = max(0, (min(through, end) - start).days)
        grades = dict(
            counts
            .filter(pl.col("month") == month)
            .select("grade", "count")
            .iter_rows()
        )
        totals.update(grades)
        count = sum(grades.values())
        months.append({
            "month": start.strftime("%Y-%m"),
            "observed_days": days,
            "missing_days": 0,
            "known_count": count,
            "count": count if days else None,
            "grades": grades,
        })
    result = {
        "total": totals.total() if through > issue.start else None,
        "known_count": totals.total(),
        "missing_days": 0,
        "observation_end": through.isoformat(),
        "months": months,
        "grades": dict(totals),
    }
    if through <= observed_at.date():
        result["source_observed_at"] = observed_at.isoformat()
        result["grades_observed_at"] = observed_at.isoformat()
    return result
