"""Retain English project directory observations by page identity."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Literal

import polars as pl

from data.articles import prose_measurements, quality_authors
from data.articles.authorship_store import (
    CONTRACT,
    MAIN_MIN_PROSE_CHARACTERS,
    MAIN_SHARE_THRESHOLD,
    SIGNIFICANT_SHARE_THRESHOLD,
    contribution_days_dtype,
    validate_contribution_days,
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
_AUTHOR = {"editor": pl.String, "name": pl.String, "words": pl.UInt32}
AUTHORS = pl.List(pl.Struct(_AUTHOR))
_CONTRIBUTORS = pl.List(
    pl.Struct({
        **_AUTHOR,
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
        "contribution_days": contribution_days_dtype(english=True),
    },
    "creators": {**_SOURCE, "creator": pl.String},
    "editors": {**_SOURCE, "public_editors": pl.List(pl.String)},
}
_VERSIONS = {
    "prose": prose_measurements.VERSION,
    "attribution": CONTRACT,
    "credits": CONTRACT,
}


def path(runtime: Path, kind: Kind) -> Path:
    """Locate the current schema and algorithm's observations.

    Returns:
        A path scoped to the English project and measurement.
    """
    version = f"-{_VERSIONS[kind]}" if kind in _VERSIONS else ""
    return runtime / DEFAULT_ROOT / f"enwiki-article-{kind}{version}.parquet"


_TABLES = {
    kind: ParquetCache(
        schema={**schema, "scope_at": STAMP, "checked_at": STAMP},
        contract=(
            f"enwiki-video-games-directory-{kind}:"
            f"{2 if kind == 'attribution' else 1}{_VERSIONS.get(kind, '')}"
        ),
        max_rows=1_000_000,
        max_bytes=128 * 1024 * 1024,
        reuse=True,
    )
    for kind, schema in _SCHEMAS.items()
}
_LEGACY_ATTRIBUTION = replace(
    _TABLES["attribution"],
    contract=f"enwiki-video-games-directory-attribution:1{CONTRACT}",
    schema={
        name: dtype
        for name, dtype in _TABLES["attribution"].schema.items()
        if name != "contribution_days"
    },
)


def empty(kind: Kind) -> pl.DataFrame:
    """Return the typed first-use result for this collection."""
    return pl.DataFrame(schema=_TABLES[kind].schema)


def main_authors() -> pl.Expr:
    """Project the public main-contributor records from English proof.

    Returns:
        Nullable authors satisfying both contribution thresholds.
    """
    editor = pl.element().struct
    qualifying = pl.element().filter(
        (editor.field("share") > MAIN_SHARE_THRESHOLD)
        & (editor.field("words") >= MAIN_MIN_PROSE_WORDS)
    )
    return pl.col("contributors").list.eval(
        pl.struct(*(qualifying.struct.field(name) for name in _AUTHOR))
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
    if kind == "attribution":
        validate_contribution_days(rows, english=True)


def read(runtime: Path, kind: Kind) -> pl.DataFrame:
    """Read one validated table, including typed first-use absence.

    Returns:
        The most recent observation for each English page ID.

    Raises:
        ValueError: The table does not match a supported contract.
    """
    target = path(runtime, kind)
    try:
        rows = _TABLES[kind].read_required(target)
    except FileNotFoundError:
        return empty(kind)
    except ValueError:
        if kind != "attribution":
            raise
        rows = _LEGACY_ATTRIBUTION.read_required(target).match_to_schema(
            _TABLES[kind].schema,
            missing_columns={"contribution_days": "insert"},
        )
    _validate(rows, kind)
    return rows


def _retain_undated_scores(
    previous: pl.DataFrame, rows: pl.DataFrame
) -> pl.DataFrame:
    """Keep existing scores when a replay cannot establish their days.

    Returns:
        New observations and failed attempts. A failed attempt against
        matching undated evidence advances only its retry clock.
    """
    failed = rows.filter(pl.col("contributors").is_null())
    if failed.is_empty():
        return rows
    retained = (
        previous
        .filter(
            pl.col("contributors").is_not_null(),
            pl.col("contribution_days").is_null(),
        )
        .drop("checked_at")
        .join(
            failed.select(
                *KEY, "checked_at", pl.col("scope_at").alias("_scope")
            ),
            on=KEY,
            how="inner",
        )
        .filter(pl.col("_scope") >= pl.col("scope_at"))
        .select(rows.columns)
    )
    return pl.concat([rows.join(retained, on=KEY, how="anti"), retained])


def checkpoint(runtime: Path, kind: Kind, rows: pl.DataFrame) -> None:
    """Merge one bounded batch without displacing newer observations."""
    _validate(rows, kind)
    if rows.is_empty():
        return
    target = path(runtime, kind)
    target.parent.mkdir(parents=True, exist_ok=True)
    with exclusive_file_lock(target.with_suffix(".lock")):
        previous = read(runtime, kind)
        if kind == "attribution":
            rows = _retain_undated_scores(previous, rows)
        merged = (
            pl
            .concat([previous, rows])
            .sort("scope_at", "checked_at", maintain_order=True)
            .unique("page_id", keep="last")
            .sort("page_id")
        )
        _TABLES[kind].write(target, merged)


def author_activity_names(runtime: Path) -> pl.DataFrame:
    """Select registered contributors to verified public article heads.

    Returns:
        Unique account names for the next English project query.
    """
    editor = pl.col("authors").struct
    visible = read(runtime, "details").filter(pl.col("text_visible"))
    return (
        read(runtime, "credits")
        .join(visible, on=["page_id", "rev_id"], how="semi")
        .select("authors")
        .explode("authors", empty_as_null=False)
        .filter(editor.field("editor").str.contains(r"^[1-9][0-9]*$"))
        .select(editor.field("name"))
        .drop_nulls()
        .unique()
        .sort("name")
    )


def author_activity_path(runtime: Path) -> Path:
    """Locate the public account activity table.

    Returns:
        The English author activity file for this runtime.
    """
    return runtime / _ACTIVITY_PATH


def read_author_activity(runtime: Path) -> pl.DataFrame:
    """Read saved English Wikipedia account activity.

    Returns:
        The latest public edit and observation time for known accounts.
    """
    return quality_authors.load_activity(
        author_activity_path(runtime), max_rows=_ACTIVITY_MAX_ACCOUNTS
    )


def checkpoint_author_activity(runtime: Path, rows: pl.DataFrame) -> None:
    """Merge public account activity for English Wikipedia."""
    quality_authors.save_activity(
        author_activity_path(runtime), rows, max_rows=_ACTIVITY_MAX_ACCOUNTS
    )


def list_prose() -> pl.Expr:
    """Select the template policy for English prose measurements.

    Returns:
        True for list grades with readable template values.
    """
    return pl.col("pa_class").is_in(["FL", "List"]).fill_null(value=False)


def invalidate_history(runtime: Path, page_ids: set[int]) -> None:
    """Discard derived facts whose historical sources changed.

    Invalidate exact editor and creator identities even when the head
    did not change. Original word counts depend on text visibility,
    which the collection pass checks separately.
    """
    for kind in ("credits", "attribution", "creators", "editors", "details"):
        _discard(runtime, kind, page_ids)


def invalidate_text(runtime: Path, page_ids: set[int]) -> None:
    """Drop current measurements for unavailable article revisions."""
    invalidate_history(runtime, page_ids)
    _discard(runtime, "prose", page_ids)


def _discard(runtime: Path, kind: Kind, page_ids: set[int]) -> None:
    """Remove affected article observations inside the writer lock."""
    target = path(runtime, kind)
    if not page_ids or not target.exists():
        return
    with exclusive_file_lock(target.with_suffix(".lock")):
        previous = read(runtime, kind)
        retained = previous.filter(~pl.col("page_id").is_in(page_ids))
        if retained.height != previous.height:
            _TABLES[kind].write(target, retained)
