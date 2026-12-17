"""Save daily and annual edit counts and article prose observations."""

# Public storage functions propagate errors from shared helpers.
# ruff: file-ignore[docstring-extraneous-exception]

from __future__ import annotations

import datetime as dt
import hashlib
import logging
import sys
from contextlib import AbstractContextManager, suppress
from pathlib import Path
from typing import TYPE_CHECKING

import polars as pl

from data.articles.prose_measurements import VERSION as PROSE_VERSION
from data.articles.storage import DEFAULT_ROOT
from data.paths import storage_path
from shared.support.cache import ParquetCache
from shared.support.files import (
    atomic_writer,
    exclusive_file_lock,
    open_regular,
    sync_directory,
)
from shared.support.parquet import (
    frame_digest,
    parquet_metadata,
    validate_parquet_metadata,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

_LOGGER = logging.getLogger(__name__)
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
_FIELDS = {**_YEARS, "head": pl.Int64, **_SIZES}
_ANNUAL = {
    **_FIELDS,
    "maximum_id": pl.Int64,
    "reconciled_at": _STAMP,
}
_DAY = pl.Struct({"day": pl.Date, "edits": pl.UInt32})
_SCHEMA = {**_ANNUAL, "days": pl.List(_DAY)}
UPDATE_SCHEMA = {
    **_FIELDS,
    "maximum_id": pl.Int64,
    "after": pl.Int64,
    "days": pl.List(_DAY),
}
_UNVERIFIED = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)
_PROSE_KIND = f"prose-{PROSE_VERSION}"
_KEYS = ["page_id", "year"]
_SAMPLE = {"page_id": pl.Int64, "revision_id": pl.Int64, "at": _STAMP}
_PROSE_POINT = {"page_id": pl.Int64, "at": _STAMP, "count": pl.Int64}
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
        contract=f"{wiki}-video-games-article-revision-{_PROSE_KIND}:1",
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
    return _shard_path(runtime, _shard_for(page_id), wiki, _PROSE_KIND)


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
        | ~pl.col(name + "_revision").is_between(1, pl.col("maximum_id"))
        | (pl.col(name + "_bytes") < 0)
    ).fill_null(value=False)


def _invalid_days() -> pl.Expr:
    """Require complete, increasing daily counts matching each year.

    Returns:
        A predicate for incomplete or contradictory daily evidence.
    """
    values = pl.col("days")
    day = pl.element().struct.field("day")
    count = pl.element().struct.field("edits")
    return (values.is_null().n_unique().over("page_id") != 1) | (
        values.is_not_null()
        & (
            ~values.list.len().is_between(1, 366)
            | (
                values.list.first().struct.field("day")
                != pl.col("first_edit").dt.date()
            )
            | (
                values.list.last().struct.field("day")
                != pl.col("last_edit").dt.date()
            )
            | values.list.eval(
                day.is_null()
                | count.is_null()
                | (count == 0)
                | (day <= day.shift())
            ).list.any()
            | (
                values.list.eval(count.cast(pl.Int64)).list.sum()
                != pl.col("edits")
            )
        )
    )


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
            pl.any_horizontal(
                pl.exclude(*_SIZES, "reconciled_at", "days").is_null()
            )
            | (pl.col("page_id") <= 0)
            | ((pl.col("page_id") % _SHARDS) != shard)
            | (pl.col("head") <= 0)
            | (pl.col("maximum_id") < pl.col("head"))
            | (pl.col("reconciled_at") < _UNVERIFIED)
            | (pl.col("edits") <= 0)
            | ~year.is_between(_EARLIEST_YEAR, dt.datetime.now(dt.UTC).year)
            | (pl.col("first_edit").dt.year() != year)
            | (pl.col("last_edit").dt.year() != year)
            | (pl.col("first_edit") > pl.col("last_edit"))
            | _invalid_days()
            | _invalid_sample("first_size")
            | _invalid_sample("size")
            | (first_size.is_null() != size.is_null())
            | (first_size > size).fill_null(value=False)
            | pl.any_horizontal(
                pl
                .col("head", "maximum_id", "reconciled_at")
                .n_unique()
                .over("page_id")
                != 1,
            ),
        ).height
    ):
        raise ValueError(_INVALID)


def _days_digest(rows: pl.DataFrame) -> str:
    """Hash the sparse index in bounded blocks including its owner.

    Returns:
        A digest of fixed-size block digests in annual row order.
    """
    digest = hashlib.sha256()
    for block in rows.select(*_KEYS, "days").iter_slices(_ROWS_PER_GROUP):
        digest.update(frame_digest(block).encode("ascii"))
    return digest.hexdigest()


def _version(schema: pl.Schema) -> int:
    """Select the stored generation before projecting any columns.

    Returns:
        The timeline contract version for this physical schema.

    Raises:
        ValueError: The stored columns are unknown.
    """
    for version, fields in enumerate((_FIELDS, _ANNUAL, _SCHEMA), 1):
        if schema == pl.Schema(fields):
            return version
    raise ValueError(_INVALID)


def _scan_shard(
    source: Path,
    shard: int,
    page_id: int | None,
    wiki: str,
    *,
    annual_only: bool,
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
    schema = scan.collect_schema()
    version = _version(schema)
    validate_parquet_metadata(
        metadata,
        pl.DataFrame(schema=schema),
        contract=f"{wiki}-video-games-article-revision-timeline:{version}",
        allow_legacy=False,
        row_count=row_count,
    )
    if page_id is not None:
        scan = scan.filter(pl.col("page_id") == page_id)
    if annual_only and "days" in schema:
        scan = scan.select(*_ANNUAL)
    rows = scan.collect()
    if version == 1:
        rows = rows.with_columns(
            pl.col("head").alias("maximum_id"),
            pl.lit(_UNVERIFIED).alias("reconciled_at"),
        )
    elif row_count == rows.height and (
        metadata.get("sha256") != frame_digest(rows.select(*_ANNUAL))
        or (
            "days" in rows.columns
            and metadata.get("days_sha256") != _days_digest(rows)
        )
    ):
        raise ValueError(_INVALID)
    if "days" not in rows.columns:
        rows = rows.with_columns(pl.lit(None, pl.List(_DAY)).alias("days"))
    if not rows.is_empty() or page_id is None:
        _validate(rows, shard)
    return rows


def _read(
    runtime: Path,
    shard: int,
    *,
    page_id: int | None = None,
    wiki: str = "zhwiki",
    annual_only: bool = False,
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
            return _scan_shard(
                source, shard, page_id, wiki, annual_only=annual_only
            )
    except FileNotFoundError:
        return pl.DataFrame(schema=_SCHEMA)


def writer(runtime: Path, wiki: str) -> AbstractContextManager[None]:
    """Serialize edits and invalidation across both background services.

    Returns:
        Exclusive history lock scoped to this project and wiki.
    """
    path = storage_path(
        runtime,
        str(DEFAULT_ROOT / f"{_PREFIX[wiki]}article-revision-timeline.lock"),
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    return exclusive_file_lock(path)


def _baseline(runtime: Path, shard: int, wiki: str) -> pl.DataFrame:
    """Recover damaged history shards only through full source scans.

    Returns:
        Valid committed rows or a typed frame requiring reconciliation.
    """
    try:
        return _read(runtime, shard, wiki=wiki)
    except ValueError, pl.exceptions.PolarsError:
        _LOGGER.warning(
            "Rebuilding damaged %s article timeline shard %s.",
            wiki,
            shard,
            exc_info=True,
        )
        # A damaged day index can leave independently verified chart
        # observations available during the bounded rebuild.
        with suppress(ValueError, pl.exceptions.PolarsError):
            return _read(runtime, shard, wiki=wiki, annual_only=True)
        return pl.DataFrame(schema=_SCHEMA)


def heads(runtime: Path, *, wiki: str = "zhwiki") -> pl.DataFrame:
    """Identify incremental anchors and the oldest full scans.

    Returns:
        One page ID, head, high-water mark and check per saved history.
    """
    return pl.concat([
        _baseline(runtime, shard, wiki)
        .select(
            "page_id",
            "head",
            "maximum_id",
            "reconciled_at",
            pl.col("days").is_null().alias("needs_days"),
            (pl.col("reconciled_at") > _UNVERIFIED)
            .fill_null(value=False)
            .alias("aggregate"),
        )
        .unique()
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
            _shard_path(runtime, shard, wiki, _PROSE_KIND),
        )
        _validate_prose(rows, shard)
    except FileNotFoundError:
        return pl.DataFrame(schema=PROSE_SCHEMA)
    except ValueError:
        _LOGGER.warning(
            "Rebuilding damaged %s article prose shard %s.",
            wiki,
            shard,
            exc_info=True,
        )
        return pl.DataFrame(schema=PROSE_SCHEMA)
    return rows


def _prioritize(
    rows: pl.DataFrame, limit: int
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Reserve separate bounded slots for missing and existing counts.

    Returns:
        Matching ordered batches, with known restrictions first.
    """
    due = rows.sort(
        "restricted",
        "checked_at",
        "rank",
        "grade_order",
        "page_id",
        "at",
        descending=[True, False, True, False, False, True],
        nulls_last=[True, False, True, True, True, True],
    )
    return (
        due.filter(pl.col("count").is_null()).head(limit),
        due.filter(pl.col("count").is_not_null()).head(limit),
    )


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
        rows = _read(runtime, shard, wiki=wiki, annual_only=True).join(
            cohort, on=["page_id", "head"], how="semi"
        )
        if rows.is_empty():
            continue
        due = (
            _samples(rows)
            .join(cohort, on="page_id", validate="m:1")
            .with_columns(
                (
                    (pl.col("head") == pl.col("revision_id"))
                    & ~pl.col("head_visible")
                )
                .fill_null(value=False)
                .alias("restricted")
            )
            .join(
                _read_prose(runtime, shard, wiki),
                on=_PROSE_KEYS,
                how="left",
                validate="1:1",
            )
            .filter(
                pl.col("restricted")
                | pl.col("checked_at").is_null()
                | (
                    pl.col("checked_at")
                    <= pl
                    .when(pl.col("count").is_null())
                    .then(now - _PROSE_RETRY)
                    .otherwise(now - _PROSE_RECHECK)
                ),
            )
        )
        # Keep the initial full-cohort backfill inside the worker's
        # memory bound by reducing to per-shard contenders first.
        if not due.is_empty():
            candidates.extend(_prioritize(due, limit))
    if not candidates:
        empty = pl.DataFrame(schema=PROSE_SCHEMA)
        return empty, empty
    pending, previous = _prioritize(pl.concat(candidates), limit)
    return pending.select(*PROSE_SCHEMA), previous.select(*PROSE_SCHEMA)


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
        samples = _samples(_read(runtime, shard, wiki=wiki, annual_only=True))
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
                _shard_path(runtime, shard, wiki, _PROSE_KIND),
                merged,
            )


def _prose_points(
    runtime: Path, shard: int, wiki: str, rows: pl.DataFrame
) -> pl.DataFrame:
    """Project the earliest measured sample and latest count each year.

    Returns:
        Ordered page, timestamp and count values for available samples.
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
        .select(*_PROSE_POINT)
    )
    latest = (
        measured
        .group_by("page_id", pl.col("at").dt.year().alias("year"))
        .agg(pl.col("at", "count").last())
        .drop("year")
    )
    return (
        pl
        .concat([measured.unique("page_id", keep="first"), latest])
        .unique(["page_id", "at"], keep="last")
        .sort("page_id", "at")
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
    retained = previous.join(selected, on="page_id", how="anti")
    if anchored.is_empty():
        # A complete page is already grouped and verified by day.
        return pl.concat([retained, updates.select(*_SCHEMA)]).sort(_KEYS)
    if not anchored.join(
        previous
        .filter(pl.col("days").is_not_null())
        .select("page_id", pl.col("head").alias("after"))
        .unique(),
        on=["page_id", "after"],
        how="anti",
    ).is_empty():
        raise ValueError(_INVALID)
    baseline = previous.drop("head").join(
        anchored.drop("after"),
        on="page_id",
        validate="m:1",
    )
    combined = pl.concat([baseline.select(*_SCHEMA), updates.select(*_SCHEMA)])
    days = (
        combined
        .select(*_KEYS, "days")
        .explode("days")
        .unnest("days")
        .group_by(*_KEYS, "day")
        .agg(pl.col("edits").cast(pl.Int64).sum())
        .group_by(*_KEYS)
        .agg(
            pl
            .struct("day", pl.col("edits").cast(pl.UInt32))
            .sort()
            .alias("days")
        )
    )
    revised = (
        combined
        .group_by(*_KEYS, "head")
        .agg(
            pl.col("edits").sum(),
            pl.col("maximum_id").max(),
            pl.col("reconciled_at").min(),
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
        .with_columns(
            pl.col("maximum_id").max().over("page_id"),
            pl.col("reconciled_at").min().over("page_id"),
        )
        .join(days, on=_KEYS, validate="1:1")
        .select(*_SCHEMA)
    )
    return pl.concat([retained, revised]).sort(_KEYS)


def _write(runtime: Path, rows: pl.DataFrame, shard: int, wiki: str) -> None:
    """Replace one validated history shard under its writer lock.

    Raises:
        ValueError: The serialized shard exceeds its size limit.
    """
    path = _shard_path(runtime, shard, wiki)
    if rows.is_empty():
        path.unlink(missing_ok=True)
        sync_directory(path.parent)
        return
    _validate(rows, shard)
    path.parent.mkdir(parents=True, exist_ok=True)
    with atomic_writer(path) as stream:
        rows.write_parquet(
            stream,
            metadata=parquet_metadata(
                rows,
                contract=f"{wiki}-video-games-article-revision-timeline:3",
                metadata={
                    "sha256": frame_digest(rows.select(*_ANNUAL)),
                    "days_sha256": _days_digest(rows),
                },
            ),
            row_group_size=_ROWS_PER_GROUP,
        )
        if stream.tell() > _MAX_BYTES:
            raise ValueError(_INVALID)


def invalidate_history(
    runtime: Path,
    page_ids: set[int],
    *,
    wiki: str = "zhwiki",
) -> None:
    """Revoke confirmed changed pages and force complete recollection.

    The private revision archive invokes this when ownership, history
    or visibility changes without a corresponding change to the head.
    """
    affected = pl.DataFrame(
        {"page_id": sorted(page_ids)},
        schema={"page_id": pl.Int64},
    )
    with writer(runtime, wiki):
        for (shard,), withdrawn in (
            affected
            .with_columns((pl.col("page_id") % _SHARDS).alias("_shard"))
            .partition_by("_shard", as_dict=True, include_key=False)
            .items()
        ):
            try:
                series = _read(runtime, shard, wiki=wiki)
            except ValueError, pl.exceptions.PolarsError:
                # A damaged day index must not block revocation of an
                # otherwise readable chart. Propagate any annual damage.
                series = _read(runtime, shard, wiki=wiki, annual_only=True)
            kept = series.join(withdrawn, on="page_id", how="anti")
            if kept.height != series.height:
                _write(runtime, kept, shard, wiki)
            samples = _read_prose(runtime, shard, wiki)
            kept = samples.join(withdrawn, on="page_id", how="anti")
            if kept.height != samples.height:
                _PROSE[wiki].write(
                    _shard_path(runtime, shard, wiki, _PROSE_KIND),
                    kept,
                )


def commit(
    runtime: Path,
    updates: pl.DataFrame,
    *,
    wiki: str = "zhwiki",
    checked_at: dt.datetime | None = None,
) -> None:
    """Select complete per-article facts under the caller's lease.

    Each atomic shard replacement preserves the other pages. A zero
    lower anchor replaces a history, including when its head recedes.
    For a nonzero anchor the update contains only the newly read edits.
    Histories tracked by the shared revision archive use a null local
    recheck date. Aggregate-only pages keep their own check time.

    Raises:
        ValueError: The source facts or saved baseline are invalid.
        OSError: Atomic persistence failed.
    """
    for (shard,), rows in (
        updates
        .with_columns(
            pl.lit(checked_at, dtype=_STAMP).alias("reconciled_at"),
            (pl.col("page_id") % _SHARDS).alias("_shard"),
        )
        .partition_by("_shard", as_dict=True, include_key=False)
        .items()
    ):
        if rows["days"].null_count():
            raise ValueError(_INVALID)
        _validate(rows.select(*_SCHEMA), shard)
        previous = _baseline(runtime, shard, wiki)
        merged = _merged(previous, rows)
        _write(runtime, merged, shard, wiki)
        # A merge, rollback or visibility change can displace samples
        # without producing a pending replacement in this same pass.
        samples = _read_prose(runtime, shard, wiki)
        if not samples.is_empty():
            kept = samples.join(
                _samples(merged),
                on=list(_SAMPLE),
                how="semi",
            )
            if kept.height != samples.height:
                _PROSE[wiki].write(
                    _shard_path(runtime, shard, wiki, _PROSE_KIND),
                    kept,
                )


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
    rows = _read(runtime, shard, page_id=page_id, wiki=wiki, annual_only=True)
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
        prose = (
            _prose_points(runtime, shard, wiki, rows)
            .select(pl.col("at").dt.to_string("%+"), "count")
            .to_dicts()
        )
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


def edit_days(
    runtime: Path,
    page_id: int,
    *,
    head: int,
    wiki: str = "zhwiki",
    period: tuple[dt.date, dt.date] = (dt.date.min, dt.date.max),
) -> pl.DataFrame | None:
    """Read an exact article head's edit counts by inclusive UTC date.

    Returns:
        Ordered days with edits, or none without a matching day index.

    Raises:
        ValueError: The wiki, head, dates or stored index are invalid.
    """
    if wiki not in _PREFIX or type(head) is not int or head <= 0:
        raise ValueError(_INVALID)
    start, end = period
    if type(start) is not dt.date or type(end) is not dt.date or start > end:
        raise ValueError(_INVALID)
    rows = _read(runtime, _shard_for(page_id), page_id=page_id, wiki=wiki)
    if rows.is_empty() or rows["head"][0] != head or rows["days"].null_count():
        return None
    return (
        rows
        .filter(pl.col("year").is_between(start.year, end.year))
        .select("days")
        .explode("days")
        .unnest("days")
        .filter(pl.col("day").is_between(start, end))
        .sort("day")
    )


def _selected_annual(
    runtime: Path, pages: pl.DataFrame, wiki: str
) -> Iterator[tuple[int, pl.DataFrame]]:
    """Read and select the matching article heads once per shard.

    Yields:
        The shard number and its complete saved annual records.
    """
    groups = pages.with_columns(
        (pl.col("page_id") % _SHARDS).alias("_shard"),
    ).partition_by("_shard", as_dict=True, include_key=False)
    for (shard,), wanted in groups.items():
        rows = _read(runtime, shard, wiki=wiki, annual_only=True)
        selected = rows.join(wanted, on=["page_id", "head"], how="semi")
        if not selected.is_empty():
            yield shard, selected


def edit_years(
    runtime: Path, pages: pl.DataFrame, *, wiki: str = "zhwiki"
) -> pl.DataFrame:
    """Reuse annual facts for complete, exact-head timelines.

    Returns:
        Counts and times for the requested page and head pairs.
    """
    return pl.concat([
        pl.DataFrame(schema=_YEARS),
        *(
            rows.select(*_YEARS)
            for _, rows in _selected_annual(runtime, pages, wiki)
        ),
    ])


def edit_trends(
    runtime: Path, pages: pl.DataFrame, *, wiki: str = "zhwiki"
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Read annual counts and prose trends for a cohort's exact heads.

    Returns:
        Annual rows and matching measured prose points. An unreadable
        optional prose shard leaves the annual observations available.
    """
    years = [pl.DataFrame(schema=_YEARS)]
    prose = [pl.DataFrame(schema=_PROSE_POINT)]
    for shard, rows in _selected_annual(runtime, pages, wiki):
        years.append(rows.select(*_YEARS))
        with suppress(OSError, ValueError, pl.exceptions.PolarsError):
            prose.append(_prose_points(runtime, shard, wiki, rows))
    return pl.concat(years), pl.concat(prose)
