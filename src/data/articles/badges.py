"""Store complete daily cross-language badge observations."""

# Invalid saved data consistently raises ValueError.
# ruff: file-ignore[type-check-without-type-error]

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import TYPE_CHECKING
from uuid import uuid4

import polars as pl

from data.reports import ReportResult, ReportStore, report_key
from shared.wiki_badges import (
    ARTICLE_BADGES,
    LINK_PATTERN,
    MAX_EDITION_LENGTH,
    QID_PATTERN,
)

if TYPE_CHECKING:
    from pathlib import Path

    from polars import DataFrame

_FAMILY = "article-badges"
_KEY = report_key(_FAMILY, "enwiki", "Video games")
_MAX_ROWS = 100_000
_INVALID = "Invalid saved article badge observation."
SCHEMA = dict.fromkeys(
    ("qid", "edition", "title", "url", "english_title", "badge"),
    pl.String,
)


@dataclass(frozen=True, slots=True)
class BadgeObservation:
    """Keep the scope date, collection time and sitelink badges."""

    scope_date: dt.date
    observed_at: dt.datetime
    badges: DataFrame


def _validate(observation: BadgeObservation) -> None:
    """Check the complete saved schema and its sitelink identities.

    Raises:
        ValueError: The observation has invalid or contradictory values.
    """
    frame = observation.badges
    if (
        observation.observed_at.utcoffset() != dt.timedelta(0)
        or observation.observed_at.date() != observation.scope_date
        or frame.schema != pl.Schema(SCHEMA)
        or frame.height > _MAX_ROWS
    ):
        raise ValueError(_INVALID)
    if (
        frame.filter(
            pl.any_horizontal(pl.all().is_null())
            | ~pl.col("qid").str.contains(rf"^{QID_PATTERN}$")
            | (
                pl.col("url").str.extract(rf"^{LINK_PATTERN}$").fill_null("")
                != pl.col("edition")
            )
            | ~pl
            .col("edition")
            .str.len_bytes()
            .is_between(1, MAX_EDITION_LENGTH)
            | ~pl.col("badge").is_in(list(ARTICLE_BADGES))
            | ~pl.col("title").str.len_bytes().is_between(1, 1024)
            | ~pl.col("english_title").str.len_bytes().is_between(1, 1024)
        ).height
        or frame.n_unique(["qid", "edition", "badge"]) != frame.height
        or frame.n_unique(["qid", "edition", "title", "url"])
        != frame.n_unique(["qid", "edition"])
        or frame.n_unique(["qid", "english_title"]) != frame["qid"].n_unique()
    ):
        raise ValueError(_INVALID)


def identity(runtime: Path) -> tuple[tuple[int, ...] | None, ...]:
    """Return the file identities used to invalidate saved HTML."""
    return ReportStore(runtime / "data/parsed").current_identity(
        _KEY,
        "badges.parquet",
        "manifest.json",
    )


def read(runtime: Path) -> BadgeObservation | None:
    """Load and validate the latest complete generation.

    Returns:
        The observation, or none before the first successful refresh.

    Raises:
        ValueError: The selected generation has invalid saved data.
    """
    saved = ReportStore(runtime / "data/parsed").read(_KEY)
    if saved is None:
        return None
    metadata = saved.manifest.get("metadata")
    if not isinstance(metadata, dict) or "badges" not in saved.tables:
        raise ValueError(_INVALID)
    scope_date = metadata.get("scope_date")
    observed_at = metadata.get("observed_at")
    if not isinstance(scope_date, str) or not isinstance(observed_at, str):
        raise ValueError(_INVALID)
    observation = BadgeObservation(
        dt.date.fromisoformat(scope_date),
        dt.datetime.fromisoformat(observed_at),
        saved.tables["badges"],
    )
    _validate(observation)
    return observation


def save(runtime: Path, observation: BadgeObservation) -> None:
    """Select a complete result and retain its predecessor."""
    _validate(observation)
    ReportStore(runtime / "data/parsed").write(
        _KEY,
        ReportResult(
            family=_FAMILY,
            tables={"badges": observation.badges},
            metadata={
                "scope_date": observation.scope_date.isoformat(),
                "observed_at": observation.observed_at.isoformat(),
            },
            provenance={
                "scope": "enwiki Video games",
                "badges": "wikidatawiki",
            },
        ),
        "",
        run_id=uuid4().hex,
        started_at=observation.observed_at,
        target={"site": "enwiki", "title": "Video games article badges"},
    )
