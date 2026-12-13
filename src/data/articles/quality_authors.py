"""Store editor activity and apply retained B-class proofs."""

from __future__ import annotations

from typing import TYPE_CHECKING

import polars as pl

from data.articles import authorship_corrections
from data.articles.storage import MILESTONES_PATH
from shared.support.files import exclusive_file_lock
from shared.support.parquet import parquet_metadata, validate_parquet_metadata
from shared.support.parquet_tables import install_table, stage_table

if TYPE_CHECKING:
    from pathlib import Path

ACTIVITY_PATH = MILESTONES_PATH.with_name("quality-author-activity.parquet")
ACTIVITY_SCHEMA = {
    "name": pl.String,
    "last_active": pl.Datetime("us", "UTC"),
    "observed_at": pl.Datetime("us", "UTC"),
}
_MAX_ROWS = 10_000
_MAX_BYTES = 8 * 1024 * 1024


def _validate_activity(frame: pl.DataFrame, max_rows: int) -> None:
    """Reject malformed identities, duplicates and impossible times.

    Raises:
        ValueError: Activity violates its storage contract.
    """
    if (
        frame.schema != pl.Schema(ACTIVITY_SCHEMA)
        or frame.height > max_rows
        or frame.estimated_size() > _MAX_BYTES * 4
        or frame["name"].n_unique() != frame.height
        or frame.filter(
            pl.col("name").is_null()
            | ~pl.col("name").str.len_bytes().is_between(1, 1000)
            | pl.col("name").str.strip_chars().eq("")
            | pl.col("name").str.contains(r"[\[\]{}|<>\x00-\x1f\x7f]")
            | pl.col("observed_at").is_null()
            | (pl.col("last_active") > pl.col("observed_at")).fill_null(
                value=False,
            ),
        ).height
    ):
        message = "Invalid quality-author activity observations."
        raise ValueError(message)


def load_activity(path: Path, *, max_rows: int = _MAX_ROWS) -> pl.DataFrame:
    """Read bounded saved latest-public-edit observations.

    Args:
        path: Activity Parquet destination outside source generations.
        max_rows: Account bound for the calling project's table.

    Returns:
        Validated activity, or a typed empty frame before collection.

    Raises:
        OSError: The path is unsafe or unreadable.
        ValueError: The saved activity is corrupt or exceeds its bounds.
    """
    if path.is_symlink() or path.parent.is_symlink():
        message = "Quality-author activity requires regular paths."
        raise OSError(message)
    if not path.exists():
        return pl.DataFrame(schema=ACTIVITY_SCHEMA)
    if not path.is_file() or path.stat().st_size > _MAX_BYTES:
        message = "Quality-author activity exceeds its file bound."
        raise ValueError(message)
    try:
        with path.open("rb") as stream:
            metadata = pl.read_parquet_metadata(stream)
            stream.seek(0)
            frame = pl.read_parquet(stream, n_rows=max_rows + 1)
        validate_parquet_metadata(
            metadata,
            frame,
            contract="quality-author-activity",
            allow_legacy=False,
        )
    except pl.exceptions.PolarsError as error:
        message = "Quality-author activity is not readable Parquet."
        raise ValueError(message) from error
    _validate_activity(frame, max_rows)
    return frame


def save_activity(
    path: Path, refreshed: pl.DataFrame, *, max_rows: int = _MAX_ROWS
) -> None:
    """Retain newest activity observations with atomic, locked writes.

    Args:
        path: Durable activity destination.
        refreshed: Source observations with nullable edit times.
        max_rows: Account bound for the calling project's table.

    Raises:
        OSError: Storage is unsafe or unavailable.
        ValueError: Observations or their encoded file exceed bounds.
    """  # ruff: ignore[docstring-extraneous-exception]
    _validate_activity(refreshed, max_rows)
    if path.is_symlink() or path.parent.is_symlink():
        message = "Quality-author activity requires regular paths."
        raise OSError(message)
    path.parent.mkdir(parents=True, exist_ok=True)
    with exclusive_file_lock(path.with_name(f".{path.name}.lock")):
        merged = (
            pl
            .concat([load_activity(path, max_rows=max_rows), refreshed])
            .sort("observed_at")
            .unique(subset="name", keep="last", maintain_order=True)
        )
        _validate_activity(merged, max_rows)
        with stage_table(
            path,
            merged,
            parquet_metadata(merged, contract="quality-author-activity"),
            max_bytes=_MAX_BYTES,
        ) as staged:
            install_table(staged, path)


def apply_b_proofs(
    tables: dict[str, pl.DataFrame],
    proofs: pl.DataFrame,
) -> dict[str, pl.DataFrame]:
    """Prepare a derived B evidence view without changing raw tables.

    Args:
        tables: Current B membership and raw revision evidence.
        proofs: Saved provenance ledger loaded by this reader's caller.

    Returns:
        Original tables when no proofs exist, otherwise a new mapping
        with exact-revision corrected evidence and coverage metadata.
    """
    if proofs.is_empty():
        return tables
    return {
        **tables,
        "evidence": authorship_corrections.apply(
            tables["evidence"],
            proofs,
            revision_column="revision_id",
        ),
    }
