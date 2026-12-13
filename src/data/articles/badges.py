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
    EDITION_PATTERN,
    LINK_PATTERN,
    MAX_EDITION_LENGTH,
    QID_PATTERN,
)

if TYPE_CHECKING:
    from pathlib import Path

    from polars import DataFrame

_FAMILY = "article-badges"
_KEY = report_key(_FAMILY, "wikidatawiki", "Video games")
_MAX_SITELINKS = 1_000_000
_MAX_LANGUAGES = 10_000
_INVALID = "Invalid saved article badge observation."
SITELINK_SCHEMA = {
    "qid": pl.String,
    "edition": pl.String,
    "title": pl.String,
    "url": pl.String,
    "badges": pl.List(pl.String),
    "pa_class": pl.String,
}
LANGUAGE_SCHEMA = {"edition": pl.String, "speakers": pl.UInt64}


@dataclass(frozen=True, slots=True)
class BadgeObservation:
    """Keep the assessment date, sitelinks and language estimates."""

    scope_date: dt.date
    observed_at: dt.datetime
    sitelinks: DataFrame
    languages: DataFrame


def _validate_sitelinks(frame: DataFrame) -> None:
    """Validate the saved Wikipedia URLs, assessments and badges.

    Raises:
        ValueError: Sitelink rows violate the saved contract.
    """
    badges = pl.col("badges")
    if (
        frame.schema != pl.Schema(SITELINK_SCHEMA)
        or frame.height > _MAX_SITELINKS
        or frame.n_unique(["qid", "edition"]) != frame.height
        or frame.filter(
            pl.any_horizontal(pl.exclude("pa_class").is_null())
            | ~pl.col("qid").str.contains(rf"^{QID_PATTERN}$")
            | (
                pl.col("url").str.extract(rf"^{LINK_PATTERN}$").fill_null("")
                != pl.col("edition")
            )
            | ~pl
            .col("edition")
            .str.len_bytes()
            .is_between(1, MAX_EDITION_LENGTH)
            | ~pl.col("title").str.len_bytes().is_between(1, 1024)
            | (
                pl.col("pa_class").is_not_null()
                & (
                    (pl.col("edition") != "zh")
                    | ~pl.col("pa_class").str.len_bytes().is_between(0, 1024)
                )
            )
            | (badges.list.n_unique() != badges.list.len())
            | ~badges.list.eval(
                pl.element().is_in(list(ARTICLE_BADGES)).fill_null(value=False)
            ).list.all()
        ).height
    ):
        raise ValueError(_INVALID)


def _validate_languages(frame: DataFrame) -> None:
    """Validate unique Wikimedia language codes and known estimates.

    Raises:
        ValueError: Language estimates violate the saved contract.
    """
    if (
        frame.schema != pl.Schema(LANGUAGE_SCHEMA)
        or frame.height > _MAX_LANGUAGES
        or frame["edition"].n_unique() != frame.height
        or frame.filter(
            pl.any_horizontal(pl.all().is_null())
            | ~pl.col("edition").str.contains(rf"^{EDITION_PATTERN}$")
            | (pl.col("edition").str.len_bytes() > MAX_EDITION_LENGTH)
        ).height
    ):
        raise ValueError(_INVALID)


def _validate(observation: BadgeObservation) -> None:
    """Check the complete saved schema and its sitelink identities.

    Raises:
        ValueError: The observation has invalid or contradictory values.
    """
    if (
        observation.observed_at.utcoffset() != dt.timedelta(0)
        or observation.observed_at.date() != observation.scope_date
    ):
        raise ValueError(_INVALID)
    _validate_sitelinks(observation.sitelinks)
    _validate_languages(observation.languages)


def identity(runtime: Path) -> tuple[tuple[int, ...] | None, ...]:
    """Return the file identities used to invalidate saved HTML."""
    return ReportStore(runtime / "data/parsed").current_identity(
        _KEY,
        "sitelinks.parquet",
        "languages.parquet",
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
    if not isinstance(metadata, dict) or set(saved.tables) != {
        "sitelinks",
        "languages",
    }:
        raise ValueError(_INVALID)
    scope_date = metadata.get("scope_date")
    observed_at = metadata.get("observed_at")
    if not isinstance(scope_date, str) or not isinstance(observed_at, str):
        raise ValueError(_INVALID)
    observation = BadgeObservation(
        dt.date.fromisoformat(scope_date),
        dt.datetime.fromisoformat(observed_at),
        saved.tables["sitelinks"],
        saved.tables["languages"],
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
            tables={
                "sitelinks": observation.sitelinks,
                "languages": observation.languages,
            },
            metadata={
                "scope_date": observation.scope_date.isoformat(),
                "observed_at": observation.observed_at.isoformat(),
            },
            provenance={
                "scope": "Wikidata video game classifications",
                "badges": "wikidatawiki",
                "languages": "wikidatawiki P424 and P1098",
                "assessment": "zhwiki 电子游戏",
            },
        ),
        "",
        run_id=uuid4().hex,
        started_at=observation.observed_at,
        target={"site": "wikidatawiki", "title": "Video games article badges"},
    )
