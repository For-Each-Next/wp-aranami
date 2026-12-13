"""Retain English project directory observations by page identity."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

import polars as pl

from data.articles import quality_authors
from data.articles.authorship_store import (
    MAIN_MIN_PROSE_CHARACTERS,
    MAIN_SHARE_THRESHOLD,
    SIGNIFICANT_SHARE_THRESHOLD,
)
from data.articles.storage import DEFAULT_ROOT
from shared.support.cache import ParquetCache
from shared.support.files import exclusive_file_lock

if TYPE_CHECKING:
    from pathlib import Path

type Kind = Literal[
    "details", "prose", "credits", "attribution", "creators", "editors"
]
STAMP = pl.Datetime("us", "UTC")
KEY = ["page_id", "rev_id", "list_prose"]
MAIN_MIN_PROSE_WORDS = MAIN_MIN_PROSE_CHARACTERS // 2
AUTHORS = pl.List(
    pl.Struct({"editor": pl.String, "name": pl.String, "words": pl.UInt32})
)
_CONTRIBUTORS = pl.List(
    pl.Struct({
        **AUTHORS.inner.to_schema(),
        "raw_bytes": pl.UInt32,
        "bytes": pl.UInt32,
        "share": pl.Float64,
    })
)
_TOTAL = pl.Struct(
    dict.fromkeys(("editors", "words", "raw_bytes", "bytes"), pl.UInt64)
)
_SHARE_TOLERANCE = 1e-9
_SOURCE = {"page_id": pl.Int64, "rev_id": pl.Int64}
_MEASURE = {**_SOURCE, "list_prose": pl.Boolean}
_MEASURE_KINDS = {"prose", "credits", "attribution"}
_ACTIVITY_PATH = DEFAULT_ROOT / "enwiki-article-author-activity.parquet"
_ACTIVITY_MAX_ACCOUNTS = 100_000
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
    "attribution": {
        **_MEASURE,
        "contributors": _CONTRIBUTORS,
        "assigned_bytes": pl.UInt64,
        "total": _TOTAL,
        "other": _TOTAL,
    },
    "creators": {**_SOURCE, "creator": pl.String},
    "editors": {**_SOURCE, "public_editors": pl.List(pl.String)},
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


def main_authors() -> pl.Expr:
    """Project the public main-contributor records from English proof.

    Returns:
        Nullable authors with the legacy shape and the same threshold.
    """
    editor = pl.element().struct
    qualifying = pl.element().filter(
        (editor.field("share") > MAIN_SHARE_THRESHOLD)
        & (editor.field("words") >= MAIN_MIN_PROSE_WORDS)
    )
    return pl.col("contributors").list.eval(
        pl.struct(
            *(
                qualifying.struct.field(name)
                for name in AUTHORS.inner.to_schema()
            )
        )
    )


def _invalid_attribution(rows: pl.DataFrame) -> bool:
    """Check saved contributor measures against their summaries.

    Returns:
        Whether the saved proof contains inconsistent facts.
    """
    columns = ("contributors", "assigned_bytes", "total", "other")
    present = pl.col("contributors").is_not_null()
    if rows.filter(
        pl.any_horizontal(pl.col(*columns[1:]).is_not_null() != present)
    ).height:
        return True
    observed = rows.filter(present)
    contributors = (
        observed
        .select(*KEY, "contributors", "assigned_bytes")
        .explode("contributors", empty_as_null=False)
        .unnest("contributors")
    )
    if contributors.filter(
        pl.any_horizontal(
            pl.col("editor", "words", "raw_bytes", "bytes", "share").is_null()
        )
        | ~pl.col("editor").str.contains(r"^(?:[1-9][0-9]*|0\|[^\x00-\x20]+)$")
        | (pl.col("bytes") == 0)
        | (pl.col("raw_bytes") < pl.col("bytes"))
        | ~pl.col("share").is_finite()
        | ~pl.col("share").is_between(SIGNIFICANT_SHARE_THRESHOLD, 1.0)
        | (
            (
                pl.col("share") - pl.col("bytes") / pl.col("assigned_bytes")
            ).abs()
            > _SHARE_TOLERANCE
        )
        | (pl.len().over("page_id", "editor") > 1)
    ).height:
        return True
    return bool(
        observed.filter(
            pl.any_horizontal(
                *(
                    pl.col("total").struct.field(name).is_null()
                    | pl.col("other").struct.field(name).is_null()
                    | (
                        pl.col("total").struct.field(name)
                        != pl.col("other").struct.field(name)
                        + (
                            pl.col("contributors").list.len()
                            if name == "editors"
                            else pl
                            .col("contributors")
                            .list.eval(pl.element().struct.field(name))
                            .list.sum()
                        )
                    )
                    for name in _TOTAL.to_schema()
                )
            )
            | (
                pl.col("total").struct.field("bytes")
                != pl.col("assigned_bytes")
            )
        ).height
    )


def _validate(rows: pl.DataFrame, kind: Kind) -> None:
    """Reject ambiguous page identities and invalid saved observations.

    Raises:
        ValueError: Rows violate the selected table's contract.
    """
    if rows.schema != pl.Schema(_TABLES[kind].schema):
        message = "Invalid saved English article directory schema."
        raise ValueError(message)
    required = ["page_id", "scope_at", "checked_at"]
    invalid = pl.col("rev_id") <= 0
    if kind == "details":
        invalid |= (pl.col("zh_title").str.len_chars() == 0) | (
            pl.col("zh_title").is_null() & pl.col("zh_class").is_not_null()
        )
    else:
        required.append("rev_id")
    if kind in _MEASURE_KINDS:
        required.append("list_prose")
    if kind == "creators":
        invalid |= pl.col("creator").str.len_bytes().eq(0)
    if kind == "editors":
        editors = pl.col("public_editors")
        invalid |= editors.list.eval(
            pl.element().is_null() | pl.element().str.len_bytes().eq(0)
        ).list.any() | editors.list.n_unique().ne(editors.list.len())
    if (
        rows["page_id"].n_unique() != rows.height
        or rows.filter(
            pl.any_horizontal(pl.col(*required).is_null())
            | (pl.col("page_id") <= 0)
            | invalid
        ).height
        or (kind == "attribution" and _invalid_attribution(rows))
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


def read_author_activity(runtime: Path) -> pl.DataFrame:
    """Read saved English Wikipedia account activity.

    Returns:
        The latest public edit and observation time for known accounts.
    """
    return quality_authors.load_activity(
        runtime / _ACTIVITY_PATH, max_rows=_ACTIVITY_MAX_ACCOUNTS
    )


def checkpoint_author_activity(runtime: Path, rows: pl.DataFrame) -> None:
    """Merge public account activity for English Wikipedia."""
    quality_authors.save_activity(
        runtime / _ACTIVITY_PATH, rows, max_rows=_ACTIVITY_MAX_ACCOUNTS
    )


def list_prose() -> pl.Expr:
    """Select the template policy for English prose measurements.

    Returns:
        True for list grades with readable template values.
    """
    return pl.col("pa_class").is_in(["FL", "List"]).fill_null(value=False)
