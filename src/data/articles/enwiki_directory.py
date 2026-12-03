"""Retain English project directory observations by page identity."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

import polars as pl

from data.articles.storage import DEFAULT_ROOT
from shared.support.cache import ParquetCache
from shared.support.files import exclusive_file_lock

if TYPE_CHECKING:
    from pathlib import Path

type Kind = Literal["details", "prose", "credits"]
STAMP = pl.Datetime("us", "UTC")
KEY = ["page_id", "rev_id", "list_prose"]
AUTHORS = pl.List(
    pl.Struct({"editor": pl.String, "name": pl.String, "words": pl.UInt32})
)
_SOURCE = {"page_id": pl.Int64, "rev_id": pl.Int64}
_MEASURE = {**_SOURCE, "list_prose": pl.Boolean}
_SCHEMAS = {
    "details": {
        **_SOURCE,
        "zh_title": pl.String,
        "zh_class": pl.String,
        "created_at": STAMP,
        "text_visible": pl.Boolean,
    },
    "prose": {**_MEASURE, "prose_words": pl.UInt32},
    "credits": {**_MEASURE, "authors": AUTHORS},
}
_TABLES = {
    kind: ParquetCache(
        schema={**schema, "scope_at": STAMP, "checked_at": STAMP},
        contract=f"enwiki-video-games-directory-{kind}:1",
        max_rows=1_000_000,
        max_bytes=128 * 1024 * 1024,
        reuse=True,
    )
    for kind, schema in _SCHEMAS.items()
}


def empty(kind: Kind) -> pl.DataFrame:
    """Return the typed first-use result for this collection."""
    return pl.DataFrame(schema=_TABLES[kind].schema)


def _validate(rows: pl.DataFrame, kind: Kind) -> None:
    """Reject ambiguous page identities and invalid saved observations.

    Raises:
        ValueError: Rows violate the selected table's contract.
    """
    required = ["page_id", "scope_at", "checked_at"]
    if kind == "details":
        invalid = (pl.col("zh_title").str.len_chars() == 0) | (
            pl.col("zh_title").is_null() & pl.col("zh_class").is_not_null()
        )
    else:
        required.extend(["rev_id", "list_prose"])
        invalid = pl.col("rev_id") <= 0
    if (
        rows.schema != pl.Schema(_TABLES[kind].schema)
        or rows["page_id"].n_unique() != rows.height
        or rows.filter(
            pl.any_horizontal(pl.col(*required).is_null())
            | (pl.col("page_id") <= 0)
            | invalid
        ).height
    ):
        message = "Invalid saved English article directory observations."
        raise ValueError(message)


def read(runtime: Path, kind: Kind) -> pl.DataFrame:
    """Read one validated table, including typed first-use absence.

    Returns:
        The most recent observation for each English page ID.
    """
    path = runtime / DEFAULT_ROOT / f"enwiki-article-{kind}.parquet"
    try:
        rows = _TABLES[kind].read_required(path)
    except FileNotFoundError:
        return empty(kind)
    _validate(rows, kind)
    return rows


def checkpoint(runtime: Path, kind: Kind, rows: pl.DataFrame) -> None:
    """Merge one bounded batch without displacing newer observations."""
    _validate(rows, kind)
    if rows.is_empty():
        return
    path = runtime / DEFAULT_ROOT / f"enwiki-article-{kind}.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    with exclusive_file_lock(path.with_suffix(".lock")):
        previous = read(runtime, kind)
        merged = (
            pl
            .concat([previous, rows])
            .sort("scope_at", "checked_at", maintain_order=True)
            .unique("page_id", keep="last")
            .sort("page_id")
        )
        _TABLES[kind].write(path, merged)


def list_prose() -> pl.Expr:
    """Select the template policy for English prose measurements.

    Returns:
        True for list grades with readable template values.
    """
    return pl.col("pa_class").is_in(["FL", "List"]).fill_null(value=False)
