"""Retain exact prose measurements outside the current cohort."""

from __future__ import annotations

from typing import TYPE_CHECKING

import polars as pl

from data.articles.storage import DEFAULT_ROOT
from data.paths import storage_path
from shared.support.cache import ParquetCache

if TYPE_CHECKING:
    from pathlib import Path

_SOURCE_KEY = ["page_id", "article_revision_id"]
MEASURE_KEY = [*_SOURCE_KEY, "measurement_contract"]
_STAMP = pl.Datetime("us", "UTC")
_SCHEMA = {
    "page_id": pl.Int64,
    "article_revision_id": pl.Int64,
    "measurement_contract": pl.String,
    "source_bytes": pl.Int64,
    "prose_words": pl.Int64,
    "prose_characters": pl.Int64,
    "prose_bytes": pl.Int64,
    "measured_at": _STAMP,
    "attempted_at": _STAMP,
}
_SHARD_SIZE = 100_000
_TABLE = ParquetCache(
    schema=_SCHEMA,
    contract="zhwiki-video-games-prose-measurements:1",
    max_rows=2 * _SHARD_SIZE,
    max_bytes=64 * 1024 * 1024,
    reuse=True,
)


def _path(runtime: Path, shard: int) -> Path:
    """Locate the retained Chinese Wikipedia revision range.

    Returns:
        A regular path for that revision range.
    """
    return storage_path(
        runtime,
        str(DEFAULT_ROOT / f"article-prose-measurements--{shard}.parquet"),
    )


def _shard() -> pl.Expr:
    """Group consecutive revision ranges for retention.

    Returns:
        The revision's fixed-size range as a native expression.
    """
    return pl.col("article_revision_id") // _SHARD_SIZE


def _read(path: Path, shard: int) -> pl.DataFrame:
    """Read complete successful measurements within one revision range.

    Returns:
        Validated retained observations or typed first-use absence.

    Raises:
        ValueError: Saved identities or measurements are invalid.
    """
    try:
        rows = _TABLE.read_required(path)
    except FileNotFoundError:
        return pl.DataFrame(schema=_SCHEMA)
    required = [
        *MEASURE_KEY,
        "prose_characters",
        "prose_bytes",
        "measured_at",
    ]
    if (
        rows.n_unique(MEASURE_KEY) != rows.height
        or rows.filter(
            pl.any_horizontal(pl.col(*required).is_null())
            | pl.any_horizontal(pl.col(*_SOURCE_KEY) <= 0)
            | (pl.col("measurement_contract").str.len_bytes() == 0)
            | (_shard() != shard)
            | pl.any_horizontal(
                pl.col(
                    "source_bytes",
                    "prose_characters",
                    "prose_words",
                    "prose_bytes",
                )
                < 0,
            ),
        ).height
    ):
        message = "Invalid retained article prose measurements."
        raise ValueError(message)
    return rows


def matching(runtime: Path, selected: pl.DataFrame) -> pl.DataFrame:
    """Select successful counts for the requested measurement keys.

    The caller verifies current revision ownership and text visibility
    before projecting the returned facts into a current report.

    Returns:
        Available retained counts for the selected keys.
    """
    keys = selected.select(MEASURE_KEY)
    return pl.concat([
        pl.DataFrame(schema=_SCHEMA),
        *(
            _read(_path(runtime, shard), shard).join(
                keys.filter(_shard() == shard),
                on=MEASURE_KEY,
                how="semi",
            )
            for shard in keys.select(_shard()).to_series().unique()
        ),
    ])


def retain(
    runtime: Path,
    displaced: pl.DataFrame,
    restricted: pl.DataFrame,
) -> None:
    """Retain departed counts and remove restricted measurements.

    The caller holds the quality-analysis writer lock and validates
    both the prior report and the new cohort before calling.
    """
    measured = displaced.filter(
        pl.col("prose_characters").is_not_null()
    ).select(
        list(_SCHEMA),
    )
    shards = (
        pl
        .concat([
            measured.select(_shard()),
            restricted.select(_shard()),
        ])
        .to_series()
        .unique()
    )
    for shard in shards:
        path = _path(runtime, shard)
        previous = _read(path, shard)
        updates = (
            pl
            .concat([previous, measured.filter(_shard() == shard)])
            .unique(MEASURE_KEY, keep="first")
            .join(restricted, on=_SOURCE_KEY, how="anti")
            .sort(MEASURE_KEY)
        )
        if not previous.equals(updates):
            _TABLE.write(path, updates)
