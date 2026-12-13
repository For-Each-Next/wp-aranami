"""Save annual edit counts and prose observations for article charts."""

# Public storage functions propagate errors from shared helpers.
# ruff: file-ignore[docstring-extraneous-exception]

from __future__ import annotations

import datetime as dt
import sys
from contextlib import suppress
from pathlib import Path

import polars as pl

from data.articles.storage import DEFAULT_ROOT
from data.paths import storage_path
from shared.support.cache import ParquetCache
from shared.support.files import atomic_writer, open_regular
from shared.support.parquet import parquet_metadata, validate_parquet_metadata

_SHARDS = 32
_MAX_ROWS = 50_000
_MAX_BYTES = 8 * 1024 * 1024
_ROWS_PER_GROUP = 2048
_EARLIEST_YEAR = 1900
_PREFIX = {"zhwiki": "", "enwiki": "enwiki-"}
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
_SAMPLE = {"page_id": pl.Int64, "revision_id": pl.Int64, "at": _STAMP}
_PROSE_KEYS = [*_SAMPLE, "list_prose"]
PROSE_SCHEMA = {
    **_SAMPLE,
    "list_prose": pl.Boolean,
    "checked_at": _STAMP,
    "count": pl.Int64,
}
_PROSE = {
    wiki: ParquetCache(
        schema=PROSE_SCHEMA,
        contract=f"{wiki}-video-games-article-revision-prose:1",
        max_rows=2 * _MAX_ROWS,
        max_bytes=_MAX_BYTES,
        reuse=True,
    )
    for wiki in _PREFIX
}
_PROSE_RETRY = dt.timedelta(hours=6)
_PROSE_RECHECK = dt.timedelta(days=30)


def _shard_path(
    runtime: Path, shard: int, wiki: str, kind: str = "timeline"
) -> Path:
    """Locate one bounded shard in the durable runtime directory.

    Returns:
        The regular path assigned to the shard.
    """
    return storage_path(
        runtime,
        str(
            DEFAULT_ROOT
            / f"{_PREFIX[wiki]}article-revision-{kind}--{shard:02}.parquet"
        ),
    )


def path_for(runtime: Path, page_id: int, *, wiki: str = "zhwiki") -> Path:
    """Locate the saved shard containing one project article.

    Returns:
        The shard path used for data reads and generation identity.

    Raises:
        ValueError: The article ID is invalid.
        OSError: The storage path is unsafe.
    """
    return _shard_path(runtime, _shard_for(page_id), wiki)


def prose_path_for(
    runtime: Path, page_id: int, *, wiki: str = "zhwiki"
) -> Path:
    """Locate the shard containing an article's sampled prose lengths.

    Returns:
        The shard path used for data reads and generation identity.
    """
    return _shard_path(runtime, _shard_for(page_id), wiki, "prose")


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
    wiki: str,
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
        contract=f"{wiki}-video-games-article-revision-timeline:1",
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
    wiki: str = "zhwiki",
) -> pl.DataFrame:
    """Open a bounded regular shard for a complete or filtered scan.

    Returns:
        Saved rows, or an empty frame before collection.
    """
    try:
        with open_regular(
            _shard_path(runtime, shard, wiki), _MAX_BYTES
        ) as stream:
            source = _DESCRIPTORS / str(stream.fileno())
            return _scan_shard(source, shard, page_id, wiki)
    except FileNotFoundError:
        return pl.DataFrame(schema=_SCHEMA)


def heads(runtime: Path, *, wiki: str = "zhwiki") -> pl.DataFrame:
    """Read only the committed identities into the collector's schedule.

    Returns:
        One page ID and head per saved series, including former members.
    """
    return pl.concat([
        _read(runtime, shard, wiki=wiki).select("page_id", "head").unique()
        for shard in range(_SHARDS)
    ])


def _samples(rows: pl.DataFrame) -> pl.DataFrame:
    """Identify the first public sample and the last sample each year.

    Returns:
        Ordered exact revision identities from the saved timeline.
    """
    first = (
        rows
        .select(
            "page_id",
            pl.col("first_size_revision").alias("revision_id"),
            pl.col("first_size_at").alias("at"),
        )
        .drop_nulls()
        .sort("at", "revision_id")
        .unique("page_id", keep="first")
    )
    annual = rows.select(
        "page_id",
        pl.col("size_revision").alias("revision_id"),
        pl.col("size_at").alias("at"),
    ).drop_nulls()
    return pl.concat([first, annual]).unique().sort("at", "revision_id")


def _validate_prose(rows: pl.DataFrame, shard: int) -> None:
    """Reject duplicate, misplaced or incomplete sample observations.

    Raises:
        ValueError: The rows violate their schema or shard identity.
    """
    if (
        rows.schema != pl.Schema(PROSE_SCHEMA)
        or rows.n_unique(list(_SAMPLE)) != rows.height
        or rows.filter(
            pl.any_horizontal(pl.exclude("count").is_null())
            | pl.any_horizontal(pl.col("page_id", "revision_id") <= 0)
            | ((pl.col("page_id") % _SHARDS) != shard)
            | (pl.col("count") < 0)
            | (pl.col("list_prose").n_unique().over("page_id") != 1),
        ).height
    ):
        message = "Invalid saved article revision prose."
        raise ValueError(message)


def _read_prose(runtime: Path, shard: int, wiki: str) -> pl.DataFrame:
    """Read verified prose observations from a timeline shard.

    Returns:
        A validated table or typed first-use absence.
    """
    try:
        rows = _PROSE[wiki].read_required(
            _shard_path(runtime, shard, wiki, "prose"),
        )
    except FileNotFoundError:
        return pl.DataFrame(schema=PROSE_SCHEMA)
    _validate_prose(rows, shard)
    return rows


def pending_prose(
    runtime: Path,
    pages: pl.DataFrame,
    *,
    wiki: str,
    now: dt.datetime,
    limit: int,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Select samples to measure and samples due for visibility review.

    Returns:
        Independently bounded batches from exact saved heads. The prose
        policy follows the requested article cohort in both batches.
    """
    candidates = []
    for (shard,), cohort in (
        pages
        .with_columns((pl.col("page_id") % _SHARDS).alias("_shard"))
        .partition_by("_shard", as_dict=True, include_key=False)
        .items()
    ):
        rows = _read(runtime, shard, wiki=wiki).join(
            cohort, on=["page_id", "head"], how="semi"
        )
        if rows.is_empty():
            continue
        due = (
            _samples(rows)
            .join(cohort.drop("head"), on="page_id", validate="m:1")
            .join(
                _read_prose(runtime, shard, wiki),
                on=_PROSE_KEYS,
                how="left",
                validate="1:1",
            )
            .filter(
                pl.col("checked_at").is_null()
                | (
                    pl.col("checked_at")
                    <= pl
                    .when(pl.col("count").is_null())
                    .then(now - _PROSE_RETRY)
                    .otherwise(now - _PROSE_RECHECK)
                ),
            )
        )
        candidates.append(due)
    if not candidates:
        empty = pl.DataFrame(schema=PROSE_SCHEMA)
        return empty, empty
    due = pl.concat(candidates).sort(
        "checked_at",
        "rank",
        "grade_order",
        "page_id",
        "at",
        descending=[False, True, False, False, True],
        nulls_last=[False, True, True, True, True],
    )
    return (
        due
        .filter(pl.col("count").is_null())
        .head(limit)
        .select(*PROSE_SCHEMA),
        due
        .filter(pl.col("count").is_not_null())
        .head(limit)
        .select(*PROSE_SCHEMA),
    )


def commit_prose(runtime: Path, updates: pl.DataFrame, *, wiki: str) -> None:
    """Checkpoint sampled counts under the timeline collector's lease.

    Retain only current sample identities and one policy per page.
    A failed or hidden sample records an attempt without a count.
    """
    for (shard,), observed in (
        updates
        .with_columns((pl.col("page_id") % _SHARDS).alias("_shard"))
        .partition_by("_shard", as_dict=True, include_key=False)
        .items()
    ):
        _validate_prose(observed, shard)
        previous = _read_prose(runtime, shard, wiki)
        policies = observed.select("page_id", "list_prose").unique()
        retained = (
            previous
            .join(
                policies,
                on="page_id",
                how="left",
                suffix="_new",
                validate="m:1",
            )
            .filter(
                pl.col("list_prose_new").is_null()
                | (pl.col("list_prose") == pl.col("list_prose_new")),
            )
            .drop("list_prose_new")
        )
        samples = _samples(_read(runtime, shard, wiki=wiki))
        merged = (
            pl
            .concat([observed, retained])
            .unique(_PROSE_KEYS, keep="first")
            .join(samples, on=list(_SAMPLE), how="semi")
            .sort(_PROSE_KEYS)
        )
        _validate_prose(merged, shard)
        if not previous.equals(merged):
            _PROSE[wiki].write(
                _shard_path(runtime, shard, wiki, "prose"),
                merged,
            )


def _prose_points(
    runtime: Path, shard: int, wiki: str, rows: pl.DataFrame
) -> list[dict]:
    """Project the earliest measured sample and latest count each year.

    Returns:
        Ordered timestamp and count values for available samples.
    """
    measured = (
        _samples(rows)
        .join(
            _read_prose(runtime, shard, wiki).select(*_SAMPLE, "count"),
            on=list(_SAMPLE),
            how="inner",
            validate="1:1",
            maintain_order="left",
        )
        .drop_nulls("count")
        .select("at", "count")
    )
    latest = (
        measured
        .group_by(pl.col("at").dt.year().alias("year"), maintain_order=True)
        .agg(pl.col("at", "count").last())
        .drop("year")
    )
    return (
        pl
        .concat([measured.head(1), latest])
        .unique("at", keep="last", maintain_order=True)
        .with_columns(pl.col("at").dt.to_string("%+"))
        .to_dicts()
    )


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


def commit(
    runtime: Path, updates: pl.DataFrame, *, wiki: str = "zhwiki"
) -> None:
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
        merged = _merged(_read(runtime, shard, wiki=wiki), rows)
        _validate(merged, shard)
        path = _shard_path(runtime, shard, wiki)
        path.parent.mkdir(parents=True, exist_ok=True)
        with atomic_writer(path) as stream:
            merged.write_parquet(
                stream,
                metadata=parquet_metadata(
                    merged,
                    contract=f"{wiki}-video-games-article-revision-timeline:1",
                ),
                row_group_size=_ROWS_PER_GROUP,
            )
            if stream.tell() > _MAX_BYTES:
                raise ValueError(_INVALID)


def load(
    runtime: Path,
    page_id: int,
    *,
    wiki: str = "zhwiki",
    head: int | None = None,
) -> dict | None:
    """Read a single article's saved chart series without source access.

    Returns:
        UTC creation, saved measurements and annual edit counts.
        None means no complete series exists for the selected head.
    """
    shard = _shard_for(page_id)
    rows = _read(runtime, shard, page_id=page_id, wiki=wiki)
    if rows.is_empty() or (head is not None and rows["head"][0] != head):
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
    prose = []
    with suppress(OSError, ValueError, pl.exceptions.PolarsError):
        prose = _prose_points(runtime, shard, wiki, rows)
    return {
        "created_at": rows["first_edit"][0].isoformat(),
        "sizes": (
            pl
            .concat([first_size, annual_sizes])
            .unique("at", keep="last", maintain_order=True)
            .with_columns(pl.col("at").dt.to_string("%+"))
            .to_dicts()
        ),
        "prose": prose,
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
