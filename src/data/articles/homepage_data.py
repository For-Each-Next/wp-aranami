"""Validate source-backed appearances retained in article history.

These facts describe actual homepage evidence independently of parsed
talk-page snapshots. The canonical article-history writer owns their
shared physical Parquet file and atomic transactions.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import polars as pl

if TYPE_CHECKING:
    import datetime as dt

RECENT_DEATHS = "Template:Itn/Recentdeaths"
NEWS_SOURCES = ("Template:Itn", "Template:Itn/Ongoing", RECENT_DEATHS)

SCHEMA = {
    "wiki": pl.String,
    "page_id": pl.Int64,
    "title": pl.String,
    "field": pl.String,
    "source_kind": pl.String,
    "date": pl.Date,
    "source_title": pl.String,
    "source_url": pl.String,
    "source_revision": pl.Int64,
    "source_timestamp": pl.Datetime("us", "UTC"),
    "observed_at": pl.Datetime("us", "UTC"),
    "entry": pl.String,
    "article_revision": pl.Int64,
    "link": pl.String,
}
FIELDS = ("maindateFA", "maindateGA", "dykdate", "itndate", "otddate")
_KEY = ["wiki", "page_id", "field", "date", "source_kind", "source_url"]
_MAX_ROWS = 200_000
_MAX_MEMORY_BYTES = 256 * 1024 * 1024
_MAX_LINK_BYTES = 2000


@dataclass(frozen=True, slots=True)
class NewsCoverage:
    """Identify a successfully reread ITN window for current members.

    Attributes:
        start: First covered UTC display day.
        end: Exclusive final display day.
        observed_at: Time of this complete acquisition.
        page_ids: Project identities covered by this acquisition.
    """

    start: dt.date
    end: dt.date
    observed_at: dt.datetime
    page_ids: frozenset[int]


def validate(frame: pl.DataFrame) -> None:
    """Require bounded, typed appearance identities and provenance.

    Args:
        frame: Supplied or retained homepage evidence.

    Raises:
        ValueError: The schema, identities or observations are invalid.
    """
    if (
        frame.schema != pl.Schema(SCHEMA)
        or frame.height > _MAX_ROWS
        or frame.estimated_size() > _MAX_MEMORY_BYTES
    ):
        message = "Invalid homepage appearance schema or size."
        raise ValueError(message)
    required = set(SCHEMA) - {
        "source_revision",
        "source_timestamp",
        "entry",
        "article_revision",
        "link",
    }
    invalid = frame.filter(
        pl.any_horizontal(pl.col(name).is_null() for name in required)
        | (pl.col("wiki") != "zhwiki")
        | (pl.col("page_id") <= 0)
        | ~pl.col("field").is_in(FIELDS)
        | ~pl.col("source_kind").is_in(["homepage", "talk"])
        | (
            (pl.col("source_kind") == "homepage")
            & (pl.col("date") > pl.col("observed_at").dt.date())
        )
        | (pl.col("source_timestamp") > pl.col("observed_at"))
        | (pl.col("source_revision") <= 0).fill_null(value=False)
        | (pl.col("article_revision") <= 0).fill_null(value=False)
        | (pl.col("entry").str.len_bytes() > 16 * 1024).fill_null(value=False)
        | (pl.col("link").str.len_bytes() > _MAX_LINK_BYTES).fill_null(
            value=False,
        )
        | pl
        .col("link")
        .str.contains(r"[\x00-\x1f\x7f]")
        .fill_null(value=False)
        | pl.any_horizontal(
            ~pl.col(name).str.len_bytes().is_between(1, limit)
            | pl.col(name).str.contains(r"[\x00-\x1f\x7f]")
            for name, limit in (
                ("title", 1000),
                ("source_title", 1000),
                ("source_url", 4096),
            )
        )
        | ~pl.col("source_url").str.contains(
            r"^https://zh\.wikipedia\.org/(?:wiki/|w/index\.php\?)",
        ),
    )
    if invalid.height or frame.select(_KEY).n_unique() != frame.height:
        message = "Invalid or duplicate homepage appearance evidence."
        raise ValueError(message)


def merge(
    previous: pl.DataFrame,
    observed: pl.DataFrame,
    *,
    news: NewsCoverage | None = None,
) -> pl.DataFrame:
    """Merge retained evidence and reconcile any complete ITN reread.

    Args:
        previous: Complete retained appearance evidence.
        observed: Newly acquired facts, with unknown details left null.
        news: Complete ITN scope, including a valid empty observation.

    Returns:
        Complete merged evidence. Unknown refreshed details cannot erase
        an earlier known hook, article oldid or permanent link on the
        same proof. A complete news reread replaces obsolete results in
        its scope.

    Raises:
        ValueError: The supplied news evidence is outside its coverage.

    """
    validate(previous)
    validate(observed)
    if news is not None:
        scope = (
            (pl.col("source_kind") == "homepage")
            & (pl.col("field") == "itndate")
            & pl.col("date").is_between(news.start, news.end, closed="left")
            & pl.col("page_id").is_in(list(news.page_ids))
        )
        if (
            news.start >= news.end
            or not observed.filter(
                ~scope | (pl.col("observed_at") != news.observed_at),
            ).is_empty()
        ):
            message = "News evidence is outside the verified reread window."
            raise ValueError(message)
        newer = pl.col("observed_at") > news.observed_at
        confirmed = previous.filter(scope & ~newer).join(
            observed.select(_KEY),
            on=_KEY,
            how="semi",
        )
        previous = pl.concat([previous.filter(~scope | newer), confirmed])
    merged = (
        pl
        .concat([previous, observed])
        .sort("observed_at", maintain_order=True)
        .group_by(_KEY, maintain_order=True)
        .agg(
            pl
            .col(
                "title",
                "source_title",
                "source_revision",
                "source_timestamp",
                "entry",
                "article_revision",
                "link",
            )
            .drop_nulls()
            .last(),
            pl.col("observed_at").max(),
        )
        .select(list(SCHEMA))
        .sort("wiki", "page_id", "field", "date", "source_url")
    )
    validate(merged)
    return merged
