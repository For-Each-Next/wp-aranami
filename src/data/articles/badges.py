"""Select complete Wikidata coverage with live Chinese assessments."""

# Invalid saved data consistently raises ValueError.
# ruff: file-ignore[type-check-without-type-error]

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import TYPE_CHECKING
from uuid import uuid4

import polars as pl

from data.reports import ReportResult, ReportStore, report_key
from shared.project_base import MAX_EXTRA_TITLES
from shared.support.cache import ParquetCache
from shared.wiki_badges import (
    ARTICLE_BADGES,
    EDITION_PATTERN,
    LINK_PATTERN,
    MAX_EDITION_LENGTH,
    QID_PATTERN,
    VIDEO_GAME_SUBJECT_CLASSES,
)

if TYPE_CHECKING:
    from pathlib import Path

    from polars import DataFrame

_SCHEMA = 2
_FAMILY = "article-badges"
_KEY = report_key(_FAMILY, "wikidatawiki", "Video games")
_MAX_SITELINKS = 1_000_000
_MAX_LANGUAGES = 10_000
_INVALID = "Invalid saved article badge observation."
RAW_SCHEMA = {
    "qid": pl.String,
    "edition": pl.String,
    "title": pl.String,
    "url": pl.String,
    "badges": pl.List(pl.String),
}
SITELINK_SCHEMA = {**RAW_SCHEMA, "pa_class": pl.String}
ITEM_SCHEMA = {"qid": pl.String, "revision": pl.Int64}
LANGUAGE_SCHEMA = {"edition": pl.String, "speakers": pl.UInt64}


_EXTERNAL = ParquetCache(
    schema={
        "page_title": pl.String,
        "checked_at": pl.Datetime("us", "UTC"),
        "available": pl.Boolean,
    },
    contract="wikidata-badge-candidates:1",
    max_rows=_MAX_SITELINKS,
    max_bytes=8 * 1024 * 1024,
)
_CANDIDATES = "data/parsed/wikidata-badge-candidates.parquet"


def external_titles(runtime: Path) -> tuple[str, ...]:
    """Return the prioritized candidates for the next project read."""
    return tuple(candidates(runtime)["page_title"].head(MAX_EXTRA_TITLES))


def candidates(runtime: Path) -> pl.DataFrame:
    """Return nonmember verification history, oldest checks first."""
    return _EXTERNAL.read(runtime / _CANDIDATES)


def request_titles(runtime: Path, titles: pl.DataFrame) -> None:
    """Save candidate priorities before publication."""
    _EXTERNAL.write(
        runtime / _CANDIDATES, titles.sort("checked_at", "page_title")
    )


@dataclass(frozen=True, slots=True)
class BadgeObservation:
    """Keep the daily scope separate from the live assessment clock."""

    scope_date: dt.date
    observed_at: dt.datetime
    sitelinks: DataFrame
    languages: DataFrame
    items: DataFrame = field(
        default_factory=lambda: pl.DataFrame(schema=ITEM_SCHEMA)
    )
    omitted: DataFrame = field(
        default_factory=lambda: pl.DataFrame(schema=RAW_SCHEMA)
    )

    def raw_links(self) -> DataFrame:
        """Return all source links, including omitted Chinese pages."""
        return pl.concat([self.sitelinks.drop("pa_class"), self.omitted])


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


def validate_languages(frame: DataFrame) -> None:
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


def validate_items(
    items: DataFrame, links: DataFrame, *, discovery: bool = False
) -> None:
    """Validate unique item identities and their response coverage.

    Raises:
        ValueError: A saved identity or association is inconsistent.
    """
    if links.schema != pl.Schema(RAW_SCHEMA):
        raise ValueError(_INVALID)
    if (
        items.schema != pl.Schema(ITEM_SCHEMA)
        or items.height > _MAX_SITELINKS
        or items["qid"].n_unique() != items.height
        or items.filter(
            pl.col("qid").is_null()
            | ~pl.col("qid").str.contains(rf"^{QID_PATTERN}$")
            | (pl.col("revision") < 1)
            | (pl.col("revision").is_null() & pl.lit(discovery))
        ).height
        or links.select("qid").join(items, on="qid", how="anti").height
    ):
        raise ValueError(_INVALID)


def validate_batch(items: DataFrame, links: DataFrame) -> None:
    """Check an unpublished Wikidata response before checkpointing."""
    validate_items(items, links)
    _validate_sitelinks(
        links.with_columns(pl.lit(None, pl.String).alias("pa_class"))
    )


def _validate(observation: BadgeObservation) -> None:
    """Check the complete saved schema and its sitelink identities.

    Raises:
        ValueError: The observation has invalid or contradictory values.
    """
    if (
        observation.observed_at.utcoffset() != dt.timedelta(0)
        or observation.observed_at.date() < observation.scope_date
        or observation.omitted.schema != pl.Schema(RAW_SCHEMA)
        or observation.omitted.filter(pl.col("edition") != "zh").height
    ):
        raise ValueError(_INVALID)
    links = observation.sitelinks
    if observation.omitted.height:
        links = pl.concat([
            links,
            observation.omitted.with_columns(
                pl.lit(None, pl.String).alias("pa_class")
            ),
        ])
    _validate_sitelinks(links)
    if observation.items.height:
        validate_items(observation.items, links.drop("pa_class"))
    validate_languages(observation.languages)


def identity(runtime: Path) -> tuple[tuple[int, ...] | None, ...]:
    """Return the file identities used to invalidate saved HTML."""
    return ReportStore(runtime / "data/parsed").current_identity(
        _KEY,
        "sitelinks.parquet",
        "chinese.parquet",
        "items.parquet",
        "omitted.parquet",
        "languages.parquet",
        "manifest.json",
    )


def read(runtime: Path) -> BadgeObservation | None:
    """Load and validate the latest complete generation.

    Returns:
        The observation, or none without a compatible generation.

    Raises:
        ValueError: The selected generation has invalid saved data.
    """
    saved = ReportStore(runtime / "data/parsed").read(_KEY)
    if saved is None:
        return None
    metadata = saved.manifest.get("metadata")
    if not isinstance(metadata, dict):
        raise ValueError(_INVALID)
    if metadata.get("schema") != _SCHEMA:
        return None
    if metadata.get("subjects") != list(VIDEO_GAME_SUBJECT_CLASSES) or set(
        saved.tables
    ) != {
        "sitelinks",
        "chinese",
        "items",
        "omitted",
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
        pl.concat([saved.tables["sitelinks"], saved.tables["chinese"]]),
        saved.tables["languages"],
        saved.tables["items"],
        saved.tables["omitted"],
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
                "sitelinks": observation.sitelinks.filter(
                    pl.col("edition") != "zh"
                ),
                "chinese": observation.sitelinks.filter(
                    pl.col("edition") == "zh"
                ),
                "items": observation.items,
                "omitted": observation.omitted,
                "languages": observation.languages,
            },
            metadata={
                "schema": _SCHEMA,
                "subjects": list(VIDEO_GAME_SUBJECT_CLASSES),
                "scope_date": observation.scope_date.isoformat(),
                "observed_at": observation.observed_at.isoformat(),
            },
            calculated_at=observation.observed_at,
            provenance={
                "scope": "Wikidata video game classifications",
                "badges": "wikidatawiki",
                "languages": "wikidatawiki P424 and P1098",
                "assessment": "zhwiki 电子游戏",
            },
        ),
        "",
        run_id=uuid4().hex,
        repair_invalid=True,
        started_at=observation.observed_at,
        target={"site": "wikidatawiki", "title": "Video games article badges"},
    )
