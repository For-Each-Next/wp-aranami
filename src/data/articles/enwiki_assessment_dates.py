"""Retain exact English assessment observations and scan cursors."""

from __future__ import annotations

from typing import TYPE_CHECKING

import polars as pl

from data.articles import enwiki_listing_dates as quality_dates
from data.articles.storage import DEFAULT_ROOT
from data.revisions import RevisionStore
from shared.assessment_profiles import assessment_profile
from shared.support.cache import ParquetCache
from shared.support.files import exclusive_file_lock

if TYPE_CHECKING:
    from pathlib import Path

_PROFILE = assessment_profile("enwiki", "Video games")
_STAMP = pl.Datetime("us", "UTC")
KEY = ("page_id", "pa_class", "talk_page_id", "talk_page_rev")
_IDENTITIES = {
    "page_id": pl.Int64,
    "pa_class": pl.String,
    "talk_page_id": pl.Int64,
    "talk_page_rev": pl.Int64,
}
_RESULT = {
    **_IDENTITIES,
    "assessment_date": pl.Date,
    "assessment_at": _STAMP,
    "milestone_date": pl.Date,
    "date_status": pl.String,
    "date_failure_revision": pl.Int64,
    "observed_at": _STAMP,
}
SCHEMA = {
    **_IDENTITIES,
    "parser": pl.String,
    "visibility_version": pl.String,
    "scope_at": _STAMP,
    "observed_at": _STAMP,
    "cursor_revision": pl.Int64,
    "cursor_at": _STAMP,
    "expected_revision": pl.Int64,
    "reason": pl.String,
    "milestone_date": pl.Date,
}
_CACHE = ParquetCache(
    schema=SCHEMA,
    contract="enwiki-video-games-assessment-dates:2",
    max_rows=200_000,
    max_bytes=64 * 1024 * 1024,
    reuse=True,
)
_PATH = DEFAULT_ROOT / "enwiki-article-assessment-dates-v2.parquet"
_PROVED = ("contiguous_transition", "earliest_visible")
_FAILED = ("unknown_interval", "cohort_mismatch")
_REASONS = (*_PROVED, *_FAILED, "bounded_prefix", "history_gap")


def _validate(rows: pl.DataFrame) -> None:
    """Reject inconsistent talk identities, bounds, and progress states.

    Raises:
        ValueError: A row violates the retained assessment contract.
    """
    required = (
        *KEY,
        "parser",
        "scope_at",
        "observed_at",
        "reason",
        "expected_revision",
    )
    cursor = pl.col("cursor_revision")
    expected = pl.col("expected_revision")
    reason = pl.col("reason")
    if (
        rows.schema != pl.Schema(SCHEMA)
        or rows["page_id"].n_unique() != rows.height
        or rows.filter(
            pl.any_horizontal(pl.col(*required).is_null())
            | pl.any_horizontal(
                pl.col("page_id", "talk_page_id", "talk_page_rev") <= 0
            )
            | ~pl.col("pa_class").is_in(_PROFILE.article_class_values)
            | ~pl.col("parser").str.contains(r"^[0-9a-f]{64}$")
            | ~reason.is_in(_REASONS)
            | (pl.col("scope_at") > pl.col("observed_at"))
            | (pl.col("cursor_at") > pl.col("scope_at"))
            | (pl.col("milestone_date") > pl.col("scope_at").dt.date())
            | (cursor.is_null() != pl.col("cursor_at").is_null())
            | (cursor <= 0)
            | (cursor > pl.col("talk_page_rev"))
            | (expected < 0)
            | (expected >= cursor)
            | (cursor.is_null() & (expected != pl.col("talk_page_rev")))
            | (reason.is_in((*_PROVED, "bounded_prefix")) & cursor.is_null())
            | ((reason == "earliest_visible") != (expected == 0))
        ).height
    ):
        message = "Invalid retained English assessment dates."
        raise ValueError(message)


def path(runtime: Path) -> Path:
    """Return the English rating-proof and scan checkpoint path."""
    return runtime / _PATH


def _confirmed(runtime: Path, rows: pl.DataFrame) -> pl.DataFrame:
    """Intersect saved proofs with the current talk inventory.

    Returns:
        Proofs whose visibility token is unchanged.
    """
    versions = RevisionStore.for_wiki(
        runtime, "enwiki"
    ).talk_visibility_versions()
    return (
        rows
        .join(
            versions,
            on="talk_page_id",
            how="left",
            validate="m:1",
        )
        .filter(
            pl.col("visibility_version").eq_missing(
                pl.col("visibility_version_right")
            )
        )
        .select(*SCHEMA)
    )


def read_progress(runtime: Path) -> pl.DataFrame:
    """Read the latest checkpoint without acquiring source observations.

    Returns:
        Validated resumable rows, or typed absence before collection.
    """
    try:
        rows = _CACHE.read_required(path(runtime))
    except FileNotFoundError:
        return pl.DataFrame(schema=SCHEMA)
    _validate(rows)
    return _confirmed(runtime, rows)


def checkpoint(runtime: Path, rows: pl.DataFrame) -> None:
    """Install the latest batch while preserving newer observations."""
    _validate(rows)
    if rows.is_empty():
        return
    target = path(runtime)
    target.parent.mkdir(parents=True, exist_ok=True)
    with exclusive_file_lock(target.with_suffix(".lock")):
        merged = (
            pl
            .concat([read_progress(runtime), _confirmed(runtime, rows)])
            .sort("scope_at", "observed_at", maintain_order=True)
            .unique("page_id", keep="last")
            .sort("page_id")
        )
        _CACHE.write(target, merged)


def read(runtime: Path) -> pl.DataFrame:
    """Read project entry dates and independent promotion milestones.

    Join the four identity columns against the English snapshot.
    The independent listing cache supplies promotions for matching talks
    while the current-class scan is pending.

    Returns:
        Dated evidence and lookup statuses without contacting the wiki.
    """
    reason = pl.col("reason")
    progress = read_progress(runtime).select(
        *KEY,
        pl
        .when(reason.is_in(_PROVED))
        .then(pl.col("cursor_at").dt.date())
        .alias("assessment_date"),
        pl
        .when(reason.is_in(_PROVED))
        .then(pl.col("cursor_at"))
        .alias("assessment_at"),
        "milestone_date",
        pl
        .when(reason.is_in(_PROVED))
        .then(pl.lit("proven"))
        .when(reason.is_in(_FAILED))
        .then(pl.lit("failed"))
        .when(reason == "history_gap")
        .then(pl.lit("interrupted"))
        .otherwise(pl.lit("in_progress"))
        .alias("date_status"),
        pl
        .when(reason.is_in(_FAILED))
        .then(pl.col("expected_revision"))
        .alias("date_failure_revision"),
        "observed_at",
    )
    milestones = (
        quality_dates
        .load(runtime=runtime)
        .drop_nulls("quality_date")
        .select(
            "page_id",
            pl.col("en_class").alias("pa_class"),
            "talk_page_id",
            pl.col("oldid").alias("talk_page_rev"),
            pl.col("quality_date").alias("saved_milestone"),
        )
    )
    return (
        progress
        .join(milestones, on=KEY, how="full", coalesce=True, validate="1:1")
        .with_columns(
            pl.coalesce("milestone_date", "saved_milestone").alias(
                "milestone_date"
            ),
            pl.col("date_status").fill_null("pending"),
        )
        .select(*_RESULT)
    )


def invalidate(runtime: Path, restricted: dict[int, int]) -> None:
    """Withdraw proofs that may depend on a restricted talk revision."""
    target = path(runtime)
    if not restricted or not target.exists():
        return
    cutoffs = (
        pl
        .DataFrame(
            list(restricted.items()),
            schema={"revision_id": pl.Int64, "talk_page_id": pl.Int64},
            orient="row",
        )
        .group_by("talk_page_id")
        .agg(pl.col("revision_id").min())
    )
    with exclusive_file_lock(target.with_suffix(".lock")):
        previous = _CACHE.read_required(target)
        kept = (
            previous
            .join(cutoffs, on="talk_page_id", how="left", validate="m:1")
            .filter(
                pl.col("revision_id").is_null()
                | (pl.col("revision_id") > pl.col("talk_page_rev"))
            )
            .select(*SCHEMA)
        )
        if kept.height != previous.height:
            _CACHE.write(target, kept)
