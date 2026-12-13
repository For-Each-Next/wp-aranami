"""Track project scope and protect historical article evidence.

Only complete, nonempty membership observations advance this ledger.
Existing tombstones are checked inside every store write lock, so
delayed collectors cannot restore removed page records. Membership
changes never create new tombstones or remove historical evidence.
Existing tombstones remain authoritative until a page returns.
"""

# Store imports are lazy to avoid cycles with writer tombstone checks.
# ruff: file-ignore[import-outside-top-level]

from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

import polars as pl

from data.articles.storage import HISTORY_PATH, MILESTONES_PATH
from shared.support.cache import FileReadCache
from shared.support.files import (
    atomic_writer,
    exclusive_file_lock,
    staging_directory,
)
from shared.support.parquet import parquet_metadata, validate_parquet_metadata

if TYPE_CHECKING:
    from pathlib import Path
    from typing import BinaryIO

SCHEMA = {
    "page_id": pl.Int64,
    "last_seen": pl.Datetime("us", "UTC"),
    "first_out_of_scope": pl.Datetime("us", "UTC"),
    "observed_at": pl.Datetime("us", "UTC"),
    "purged_at": pl.Datetime("us", "UTC"),
}
_MAX_ROWS = 1_000_000
_MAX_BYTES = 64 * 1024 * 1024
_GRACE_DAYS = 365
_LEDGERS = FileReadCache[pl.DataFrame](
    max_bytes=4 * 1024 * 1024,
    size=lambda frame: int(frame.estimated_size()),
)


def load(root: Path) -> pl.DataFrame:
    """Read validated scope observations, or an empty first-use ledger.

    Args:
        root: Canonical article milestones directory.

    Returns:
        Scope observations and permanent absent-page tombstones.

    Raises:
        ValueError: The ledger is unsafe, oversized, or invalid.
    """
    path = root / "scope.parquet"
    if path.is_symlink() or root.is_symlink():
        message = "Scope ledger requires regular paths."
        raise ValueError(message)
    if not path.exists():
        return pl.DataFrame(schema=SCHEMA)
    if not path.is_file() or path.stat().st_size > _MAX_BYTES:
        message = "Scope ledger exceeds its storage bound."
        raise ValueError(message)
    return _LEDGERS.read(path, _MAX_BYTES, (), _decode).clone()


def _decode(stream: BinaryIO) -> pl.DataFrame:
    """Read and validate one atomic scope generation.

    Returns:
        The complete ledger for repeated checks by durable writers.

    Raises:
        ValueError: Schema, cardinality or observations are invalid.
    """
    metadata = pl.read_parquet_metadata(stream)
    stream.seek(0)
    frame = pl.read_parquet(stream, n_rows=_MAX_ROWS + 1)
    validate_parquet_metadata(metadata, frame, contract="article-scope")
    if frame.schema != pl.Schema(SCHEMA) or frame.height > _MAX_ROWS:
        message = "Invalid article scope schema."
        raise ValueError(message)
    if (
        frame["page_id"].n_unique() != frame.height
        or frame.filter(
            pl.col("page_id").is_null()
            | (pl.col("page_id") <= 0)
            | pl.col("observed_at").is_null()
            | (pl.col("first_out_of_scope") > pl.col("observed_at")).fill_null(
                value=False,
            )
            | (pl.col("last_seen") > pl.col("observed_at")).fill_null(
                value=False,
            )
            | (
                pl.col("purged_at")
                < pl.col("first_out_of_scope") + pl.duration(days=_GRACE_DAYS)
            ).fill_null(value=False)
            | (
                pl.col("purged_at").is_not_null()
                & pl.col("first_out_of_scope").is_null()
            ),
        ).height
    ):
        message = "Invalid article scope observations."
        raise ValueError(message)
    return frame


def retain_active(frame: pl.DataFrame, path: Path) -> pl.DataFrame:
    """Exclude tombstoned pages inside the destination write lock.

    Args:
        frame: Candidate durable records.
        path: Store path beside the canonical scope ledger.

    Returns:
        Records whose page IDs have not been purged from project scope.
    """
    excluded = (
        load(path.parent)
        .filter(pl.col("purged_at").is_not_null())
        .select("page_id")
    )
    if excluded.is_empty():
        return frame
    return frame.join(excluded, on="page_id", how="anti")


def _write(root: Path, frame: pl.DataFrame) -> None:
    """Replace the locked scope ledger with a complete observation."""
    path = root / "scope.parquet"
    with atomic_writer(path, staging=staging_directory(path)) as stream:
        frame.write_parquet(
            stream,
            metadata=parquet_metadata(frame, contract="article-scope"),
        )


def reconcile_scope(
    membership: pl.DataFrame,
    root: Path,
    *,
    observed_at: dt.datetime,
    complete: bool = True,
) -> dict[str, int]:
    """Apply complete membership while preserving historical evidence.

    A returning member clears its absence and tombstone. The first
    observation each UTC day also enrolls historical pages outside
    current membership. New absences retain all historical evidence.

    Args:
        membership: Authoritative nonempty current project page IDs.
        root: Canonical shared article data directory.
        observed_at: Actual UTC membership observation time.
        complete: Whether the query returned the full scope.

    Returns:
        Tracked and previously tombstoned page counts.

    Raises:
        ValueError: Membership is empty, incomplete, invalid, or stale.
    """
    from data.articles import (
        history_store as article_history,
        milestone_store as article_milestones,
    )

    if (
        not complete
        or membership.is_empty()
        or "page_id" not in membership.columns
        or observed_at.tzinfo is None
    ):
        message = "Scope reconciliation requires complete nonempty membership."
        raise ValueError(message)
    pages = membership.select("page_id")
    if (
        pages.schema != pl.Schema({"page_id": pl.Int64})
        or pages["page_id"].n_unique() != pages.height
        or pages.filter(
            pl.col("page_id").is_null() | (pl.col("page_id") <= 0),
        ).height
    ):
        message = "Invalid authoritative project page IDs."
        raise ValueError(message)
    if root.is_symlink():
        message = "Scope reconciliation requires a regular directory."
        raise ValueError(message)
    root.mkdir(parents=True, exist_ok=True)
    with exclusive_file_lock(root / ".scope.lock"):
        previous = load(root)
        last = previous.select(pl.col("observed_at").max()).item()
        observed_at = observed_at.astimezone(dt.UTC)
        if last is not None and last > observed_at:
            message = "Scope observations cannot move backwards."
            raise ValueError(message)
        sources = [pages, previous.select("page_id")]
        if last is None or last.date() != observed_at.date():
            sources.extend([
                article_milestones.load(root / MILESTONES_PATH.name).select(
                    "page_id"
                ),
                article_history.read_versions(root / HISTORY_PATH.name).select(
                    "page_id"
                ),
            ])
        ids = pl.concat(sources).unique()
        frame = ids.join(previous, on="page_id", how="left").join(
            pages.with_columns(pl.lit(value=True).alias("_present")),
            on="page_id",
            how="left",
        )
        stamp = pl.lit(observed_at)
        frame = (
            frame
            .with_columns(
                pl
                .when(pl.col("_present").fill_null(value=False))
                .then(stamp)
                .otherwise(pl.col("last_seen"))
                .alias("last_seen"),
                pl
                .when(pl.col("_present").fill_null(value=False))
                .then(None)
                .otherwise(pl.coalesce("first_out_of_scope", stamp))
                .alias("first_out_of_scope"),
                stamp.alias("observed_at"),
            )
            .with_columns(
                pl
                .when(pl.col("_present").fill_null(value=False))
                .then(None)
                .otherwise(pl.col("purged_at"))
                .alias("purged_at"),
            )
            .select(list(SCHEMA))
            .sort("page_id")
        )
        if frame.height > _MAX_ROWS:
            message = "Article scope exceeds its row bound."
            raise ValueError(message)
        if not previous.equals(frame):
            _write(root, frame)
        return {
            "tracked": frame.height,
            "purged": frame.filter(pl.col("purged_at").is_not_null()).height,
        }
