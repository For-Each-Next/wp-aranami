"""Store disposable revision-keyed quality dates beneath the caller.

Null dates are valid cached parsing results. The embedded parser
contract invalidates cached dates when extraction rules change.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

import polars as pl

from data import enwiki
from shared.support.cache import ParquetCache

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import date

SCHEMA = {
    "page_id": pl.Int64,
    "en_class": pl.String,
    "talk_page_id": pl.Int64,
    "oldid": pl.Int64,
    "aliases": pl.String,
    "quality_date": pl.Date,
}
_CACHE = ParquetCache(
    schema=SCHEMA,
    contract="enwiki-quality-listing-dates:1",
    max_rows=1_000_000,
    max_bytes=64 * 1024 * 1024,
)
_DIRECTORY = "enwiki-quality-listing-dates"
_LOGGER = logging.getLogger(__name__)


def load(*, runtime: Path | None = None) -> pl.DataFrame:
    """Load a validated snapshot, rebuilding malformed or missing files.

    An explicit runtime selects production observations independently of
    the working directory and preview state.

    Returns:
        One cached result per article, including unresolved dates and
        absent talk pages.
    """
    relative = "parsed/enwiki-quality-dates.parquet"
    if runtime is None:
        path = enwiki.data_path(relative)
        frame = enwiki.read(_CACHE, path)
        root = Path.cwd()
    else:
        root = runtime
        path = root / "data" / relative
        frame = _CACHE.read(path)
    if not path.exists():
        frame = _CACHE.read(root / "cache" / _DIRECTORY)
    invalid = frame.filter(
        pl.col("page_id").is_null()
        | (pl.col("page_id") <= 0)
        | pl.col("en_class").is_null()
        | (pl.col("en_class").str.len_chars() == 0)
        | pl.col("aliases").is_null()
        | (pl.col("aliases").str.len_chars() == 0)
        | (pl.col("talk_page_id").is_null() != pl.col("oldid").is_null())
        | (pl.col("talk_page_id") <= 0).fill_null(value=False)
        | (pl.col("oldid") <= 0).fill_null(value=False)
        | (
            pl.col("talk_page_id").is_null()
            & pl.col("quality_date").is_not_null()
        ),
    )
    if not invalid.is_empty():
        _LOGGER.warning("Ignoring malformed quality-date cache: %s", path)
        return pl.DataFrame(schema=SCHEMA)
    return frame.unique(subset="page_id", keep="last")


def save(frame: pl.DataFrame) -> None:
    """Atomically replace the optional disposable snapshot.

    Args:
        frame: Valid results for the current selected articles.
    """
    path = enwiki.data_path("parsed/enwiki-quality-dates.parquet")
    try:
        _CACHE.write(path, frame.select(list(SCHEMA)).sort("page_id"))
    except OSError, ValueError, pl.exceptions.PolarsError:
        _LOGGER.warning("Could not write quality-date cache: %s", path)


def former_quality_candidates(
    runtime: Path, today: date, acquire: Callable[[], pl.DataFrame]
) -> pl.DataFrame:
    """Reuse one UTC day's replica candidate set across history batches.

    Returns:
        Subject IDs from the last complete category read, including an
        observed empty candidate set.
    """
    cache = ParquetCache(
        schema={"page_id": pl.Int64},
        contract=f"enwiki-former-quality:1:{today.isoformat()}",
        max_rows=100_000,
        max_bytes=4 * 1024 * 1024,
        reuse=True,
    )
    path = runtime / "cache/enwiki-former-quality.parquet"
    try:
        cached = cache.read_required(path)
    except FileNotFoundError, ValueError:
        cached = None
    if cached is not None and cached.filter(pl.col("page_id") <= 0).is_empty():
        return cached.drop_nulls("page_id").unique("page_id")
    candidates = acquire().filter(pl.col("page_id") > 0).unique("page_id")
    cache.write(path, candidates)
    return candidates
