"""Retain wiki category annotations for recognized articles."""

from __future__ import annotations

from typing import TYPE_CHECKING

import polars as pl

from data.articles.quality_analysis import QUALITY_GRADES
from data.articles.quality_history import ENGLISH_GRADES
from data.articles.storage import DEFAULT_ROOT
from shared.support.cache import ParquetCache
from shared.support.files import exclusive_file_lock

if TYPE_CHECKING:
    from pathlib import Path

GRADES = {"zhwiki": QUALITY_GRADES, "enwiki": ENGLISH_GRADES}
ENGLISH_WORKGROUPS = (
    "esports",
    "indie",
    "nintendo",
    "sega",
    "characters",
    "visual-novels",
)
COMMON_NOTES = ("reassess", "needs-infobox", "needs-cover", "needs-screenshot")
ENGLISH_NOTES = ("vital", *COMMON_NOTES, "needs-photo")
SCHEMA = {
    "page_id": pl.Int64,
    "observed_at": pl.Datetime("us", "UTC"),
    "tags": pl.List(pl.String),
}
MAX_ROWS = 20_000
_TABLES = {
    wiki: ParquetCache(
        schema=SCHEMA,
        contract=f"{wiki}-quality-history-annotations:1",
        max_rows=MAX_ROWS,
        max_bytes=4 * 1024 * 1024,
        reuse=True,
    )
    for wiki in GRADES
}


def path_for(runtime: Path, wiki: str) -> Path:
    """Return the selected wiki's saved observation path.

    Raises:
        ValueError: The wiki has no annotation scope.
    """
    if wiki not in _TABLES:
        message = "Unsupported quality history annotation wiki."
        raise ValueError(message)
    return (
        runtime / DEFAULT_ROOT / f"quality-history-{wiki}-annotations.parquet"
    )


def _validate(rows: pl.DataFrame, wiki: str) -> None:
    """Check that saved labels cover one unambiguous observation.

    Raises:
        ValueError: A saved identity, clock, or tag is invalid.
    """
    allowed = (
        (*ENGLISH_WORKGROUPS, *ENGLISH_NOTES)
        if wiki == "enwiki"
        else COMMON_NOTES
    )
    tags = pl.col("tags")
    if (
        rows.schema != pl.Schema(SCHEMA)
        or not 0 < rows.height <= MAX_ROWS
        or rows["page_id"].n_unique() != rows.height
        or rows["observed_at"].n_unique() != 1
        or rows.filter(
            pl.any_horizontal(pl.all().is_null())
            | (pl.col("page_id") <= 0)
            | tags.list.eval(
                pl.element().is_null() | ~pl.element().is_in(allowed)
            ).list.any()
            | (tags.list.n_unique() != tags.list.len())
        ).height
    ):
        message = "Invalid quality history annotations."
        raise ValueError(message)


def read(runtime: Path, wiki: str) -> pl.DataFrame:
    """Read the last complete category observation, if available.

    Returns:
        A validated table, or a typed empty frame before collection.
    """
    path = path_for(runtime, wiki)
    try:
        rows = _TABLES[wiki].read_required(path)
    except FileNotFoundError:
        return pl.DataFrame(schema=SCHEMA)
    _validate(rows, wiki)
    return rows


def save(runtime: Path, wiki: str, rows: pl.DataFrame) -> None:
    """Atomically replace an older observation after collection."""
    _validate(rows, wiki)
    path = path_for(runtime, wiki)
    path.parent.mkdir(parents=True, exist_ok=True)
    with exclusive_file_lock(path.with_suffix(".lock")):
        previous = read(runtime, wiki)["observed_at"].max()
        if previous is None or previous < rows["observed_at"].max():
            _TABLES[wiki].write(path, rows.sort("page_id"))
