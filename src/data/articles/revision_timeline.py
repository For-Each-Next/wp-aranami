"""Save annual edit counts and source sizes for article charts."""

# Public storage functions propagate errors from shared helpers.
# ruff: file-ignore[docstring-extraneous-exception]

from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

import polars as pl

from data.articles.storage import DEFAULT_ROOT
from data.paths import storage_path
from shared.support.files import atomic_writer, open_regular
from shared.support.parquet import parquet_metadata, validate_parquet_metadata

_SHARDS = 32
_MAX_ROWS = 50_000
_MAX_BYTES = 8 * 1024 * 1024
_ROWS_PER_GROUP = 2048
_EARLIEST_YEAR = 1900
_CONTRACT = "zhwiki-video-games-article-revision-timeline:1"
_INVALID = "Invalid saved article revision timeline."
_DESCRIPTORS = Path("/proc/self/fd" if sys.platform == "linux" else "/dev/fd")
_STAMP = pl.Datetime("us", "UTC")
_YEARS = {
    "page_id": pl.Int64,
    "year": pl.Int32,
    "edits": pl.Int64,
    "first_edit": _STAMP,
    "last_edit": _STAMP,
}
_SIZES = {
    name + suffix: dtype
    for name in ("first_size", "size")
    for suffix, dtype in (
        ("_at", _STAMP),
        ("_revision", pl.Int64),
        ("_bytes", pl.Int64),
    )
}
_SCHEMA = {**_YEARS, "head": pl.Int64, **_SIZES}
_KEYS = ["page_id", "year"]


def _shard_path(runtime: Path, shard: int) -> Path:
    """Locate one bounded shard in the durable runtime directory.

    Returns:
        The regular path assigned to the shard.
    """
    return storage_path(
        runtime,
        str(DEFAULT_ROOT / f"article-revision-timeline--{shard:02}.parquet"),
    )


def path_for(runtime: Path, page_id: int) -> Path:
    """Locate the saved shard containing one Chinese Wikipedia article.

    Returns:
        The shard path used for data reads and generation identity.

    Raises:
        ValueError: The article ID is invalid.
        OSError: The storage path is unsafe.
    """
    return _shard_path(runtime, _shard_for(page_id))


def _shard_for(page_id: int) -> int:
    """Map a positive article identifier to its stable shard number.

    Returns:
        The assigned shard number.

    Raises:
        ValueError: The article ID is invalid.
    """
    if type(page_id) is not int or page_id <= 0:
        message = "An article revision timeline requires a positive page ID."
        raise ValueError(message)
    return page_id % _SHARDS


def _invalid_sample(name: str) -> pl.Expr:
    """Check the timestamp, revision and length of a size sample.

    Returns:
        A predicate finding invalid or incomplete samples.
    """
    stamp = pl.col(name + "_at")
    return (
        (stamp.is_null() != pl.col(name + "_revision").is_null())
        | (stamp.is_null() != pl.col(name + "_bytes").is_null())
        | ~stamp.is_between(pl.col("first_edit"), pl.col("last_edit"))
        | ~pl.col(name + "_revision").is_between(1, pl.col("head"))
        | (pl.col(name + "_bytes") < 0)
    ).fill_null(value=False)


def _validate(rows: pl.DataFrame, shard: int) -> None:
    """Check the shape and content of one complete shard.

    Raises:
        ValueError: The rows violate their schema or shard identity.
    """
    if rows.schema != pl.Schema(_SCHEMA) or not 0 < rows.height <= _MAX_ROWS:
        raise ValueError(_INVALID)
    year = pl.col("year")
    first_size, size = pl.col("first_size_at"), pl.col("size_at")
    if (
        rows.n_unique(_KEYS) != rows.height
        or rows.filter(
            pl.any_horizontal(pl.exclude(*_SIZES).is_null())
            | (pl.col("page_id") <= 0)
            | ((pl.col("page_id") % _SHARDS) != shard)
            | (pl.col("head") <= 0)
            | (pl.col("edits") <= 0)
            | ~year.is_between(_EARLIEST_YEAR, dt.datetime.now(dt.UTC).year)
            | (pl.col("first_edit").dt.year() != year)
            | (pl.col("last_edit").dt.year() != year)
            | (pl.col("first_edit") > pl.col("last_edit"))
            | _invalid_sample("first_size")
            | _invalid_sample("size")
            | (first_size.is_null() != size.is_null())
            | (first_size > size).fill_null(value=False)
            | (pl.col("head").n_unique().over("page_id") != 1),
        ).height
    ):
        raise ValueError(_INVALID)


def _scan_shard(
    source: Path,
    shard: int,
    page_id: int | None,
) -> pl.DataFrame:
    """Read the complete or filtered rows from an open generation.

    Returns:
        Validated rows for the shard or requested page.

    Raises:
        ValueError: Saved schema, bounds or observations are invalid.
    """
    metadata = pl.read_parquet_metadata(source)
    scan = pl.scan_parquet(source, glob=False, hive_partitioning=False)
    row_count = scan.select(pl.len()).collect().item()
    if not 0 < row_count <= _MAX_ROWS:
        raise ValueError(_INVALID)
    if page_id is not None:
        scan = scan.filter(pl.col("page_id") == page_id)
    rows = scan.collect()
    validate_parquet_metadata(
        metadata,
        rows,
        contract=_CONTRACT,
        allow_legacy=False,
        row_count=row_count,
    )
    if rows.schema != pl.Schema(_SCHEMA):
        raise ValueError(_INVALID)
    if not rows.is_empty() or page_id is None:
        _validate(rows, shard)
    return rows


def _read(
    runtime: Path,
    shard: int,
    *,
    page_id: int | None = None,
) -> pl.DataFrame:
    """Open a bounded regular shard for a complete or filtered scan.

    Returns:
        Saved rows, or an empty frame before collection.
    """
    try:
        with open_regular(_shard_path(runtime, shard), _MAX_BYTES) as stream:
            source = _DESCRIPTORS / str(stream.fileno())
            return _scan_shard(source, shard, page_id)
    except FileNotFoundError:
        return pl.DataFrame(schema=_SCHEMA)


def heads(runtime: Path) -> pl.DataFrame:
    """Read only the committed identities into the collector's schedule.

    Returns:
        One page ID and head per saved series, including former members.
    """
    return pl.concat([
        _read(runtime, shard).select("page_id", "head").unique()
        for shard in range(_SHARDS)
    ])


def _merged(previous: pl.DataFrame, updates: pl.DataFrame) -> pl.DataFrame:
    """Replace full scans and extend only the exact selected baseline.

    Returns:
        Updated histories, with untouched pages retained in the shard.

    Raises:
        ValueError: An incremental update lost its selected anchor.
    """
    selected = updates.select("page_id", "head", "after").unique()
    if not selected.filter(
        pl.col("after").is_null()
        | (pl.col("after") < 0)
        | (pl.col("after") >= pl.col("head")),
    ).is_empty():
        raise ValueError(_INVALID)
    anchored = selected.filter(pl.col("after") > 0)
    if not anchored.join(
        previous.select("page_id", pl.col("head").alias("after")).unique(),
        on=["page_id", "after"],
        how="anti",
    ).is_empty():
        raise ValueError(_INVALID)
    retained = previous.join(selected, on="page_id", how="anti")
    baseline = previous.drop("head").join(
        anchored.drop("after"),
        on="page_id",
        validate="m:1",
    )
    revised = (
        pl
        .concat([baseline.select(*_SCHEMA), updates.select(*_SCHEMA)])
        .group_by(*_KEYS, "head")
        .agg(
            pl.col("edits").sum(),
            pl.col("first_edit").min(),
            pl.col("last_edit").max(),
            pl
            .col("first_size_at", "first_size_revision", "first_size_bytes")
            .sort_by("first_size_at", "first_size_revision", nulls_last=True)
            .first(),
            pl
            .col("size_at", "size_revision", "size_bytes")
            .sort_by(
                "size_at",
                "size_revision",
                descending=True,
                nulls_last=True,
            )
            .first(),
        )
        .select(*_SCHEMA)
    )
    return pl.concat([retained, revised]).sort(_KEYS)


def commit(runtime: Path, updates: pl.DataFrame) -> None:
    """Select complete per-article facts under the caller's lease.

    Each atomic shard replacement preserves the other pages. A zero
    lower anchor replaces a history, including when its head recedes.
    For a nonzero anchor the update contains only the newly read edits.

    Raises:
        ValueError: The source facts or saved baseline are invalid.
        OSError: Atomic persistence failed.
    """
    for (shard,), rows in (
        updates
        .with_columns(
            (pl.col("page_id") % _SHARDS).alias("_shard"),
        )
        .partition_by("_shard", as_dict=True, include_key=False)
        .items()
    ):
        _validate(rows.select(*_SCHEMA), shard)
        merged = _merged(_read(runtime, shard), rows)
        _validate(merged, shard)
        path = _shard_path(runtime, shard)
        path.parent.mkdir(parents=True, exist_ok=True)
        with atomic_writer(path) as stream:
            merged.write_parquet(
                stream,
                metadata=parquet_metadata(merged, contract=_CONTRACT),
                row_group_size=_ROWS_PER_GROUP,
            )
            if stream.tell() > _MAX_BYTES:
                raise ValueError(_INVALID)


def load(runtime: Path, page_id: int) -> dict | None:
    """Read a single article's saved chart series without source access.

    Returns:
        UTC creation, measurable size points and observed annual counts.
        None means this article has no complete saved series yet.
    """
    rows = _read(runtime, _shard_for(page_id), page_id=page_id)
    if rows.is_empty():
        return None
    rows = rows.sort("year")
    first_size = (
        rows
        .select(
            pl.col("first_size_at").alias("at"),
            pl.col("first_size_bytes").alias("bytes"),
        )
        .drop_nulls()
        .head(1)
    )
    annual_sizes = rows.select(
        pl.col("size_at").alias("at"),
        pl.col("size_bytes").alias("bytes"),
    ).drop_nulls()
    return {
        "created_at": rows["first_edit"][0].isoformat(),
        "sizes": (
            pl
            .concat([first_size, annual_sizes])
            .unique("at", keep="last", maintain_order=True)
            .with_columns(pl.col("at").dt.to_string("%+"))
            .to_dicts()
        ),
        "years": rows.select("year", "edits").to_dicts(),
    }


def edit_years(runtime: Path, pages: pl.DataFrame) -> pl.DataFrame:
    """Reuse stored annual facts for exact heads in the Article List.

    Returns:
        Counts and times for the requested pages with complete saved
        timelines at the same heads. Missing entries need collection.
    """
    return pl.concat([
        pl.DataFrame(schema=_YEARS),
        *(
            _read(runtime, shard)
            .join(wanted, on=["page_id", "head"], how="semi")
            .select(*_YEARS)
            for (shard,), wanted in pages
            .with_columns(
                (pl.col("page_id") % _SHARDS).alias("_shard"),
            )
            .partition_by("_shard", as_dict=True, include_key=False)
            .items()
        ),
    ])
