"""Retain English listing dates with their exact evidence."""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

import polars as pl

from data import enwiki
from data.articles.storage import DEFAULT_ROOT
from shared.support.cache import ParquetCache
from shared.support.files import exclusive_file_lock, file_identity

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping
    from pathlib import Path

SCHEMA = {
    "page_id": pl.Int64,
    "en_class": pl.String,
    "talk_page_id": pl.Int64,
    "oldid": pl.Int64,
    "aliases": pl.String,
    "quality_date": pl.Date,
}
_STORE = ParquetCache(
    schema=SCHEMA,
    contract="enwiki-quality-listing-dates:2",
    max_rows=100_000,
    max_bytes=64 * 1024 * 1024,
    reuse=True,
)


def path(runtime: Path) -> Path:
    """Return the durable English listing metadata path."""
    return runtime / DEFAULT_ROOT / "enwiki-quality-dates.parquet"


def _validate(rows: pl.DataFrame) -> None:
    """Require one observation and one unambiguous source per article.

    Raises:
        ValueError: A source or parser identity is inconsistent.
    """
    if (
        rows.schema != pl.Schema(SCHEMA)
        or rows["page_id"].n_unique() != rows.height
        or rows.filter(
            pl.any_horizontal(
                pl.col("page_id", "en_class", "aliases").is_null()
            )
            | (pl.col("page_id") <= 0)
            | (pl.col("en_class").str.len_chars() == 0)
            | ~pl.col("aliases").str.contains(r"^[0-9a-f]{64}$")
            | (pl.col("talk_page_id").is_null() != pl.col("oldid").is_null())
            | (pl.col("talk_page_id") <= 0)
            | (pl.col("oldid") <= 0)
            | (
                pl.col("talk_page_id").is_null()
                & pl.col("quality_date").is_not_null()
            )
        ).height
    ):
        message = "Invalid English quality listing observations."
        raise ValueError(message)


def load(*, runtime: Path | None = None) -> pl.DataFrame:
    """Read saved observations from the selected runtime.

    An explicit runtime reads its own facts independently of preview
    state. Preview collection can reuse the production baseline.

    Returns:
        One observation per article, including parsed unknown dates.
    """
    if runtime is None:
        frame = enwiki.read(_STORE, path(enwiki.runtime_path()))
    else:
        try:
            frame = _STORE.read_required(path(runtime))
        except FileNotFoundError:
            return pl.DataFrame(schema=SCHEMA)
    _validate(frame)
    return frame


def save(frame: pl.DataFrame) -> None:
    """Atomically replace a complete, validated listing observation."""
    _validate(frame)
    _STORE.write(path(enwiki.runtime_path()), frame)


def visibility_epoch() -> tuple[int, ...] | None:
    """Return the revision restriction marker for this observation."""
    return file_identity(
        enwiki.runtime_path() / "data/revisions/restricted-epoch"
    )


@contextmanager
def _lock(runtime: Path) -> Iterator[None]:
    """Serialize nomination and listing saves with invalidation.

    Yields:
        A short exclusive section for final checks and atomic writes.
    """
    lock = path(runtime).with_suffix(".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    with exclusive_file_lock(lock):
        yield


@contextmanager
def publish(epoch: tuple[int, ...] | None) -> Iterator[None]:
    """Check the visibility epoch before replacing an observation.

    Yields:
        A commit window with no concurrent talk evidence removals.

    Raises:
        ValueError: A restriction changed during the calculation.
    """
    with _lock(enwiki.runtime_path()):
        if epoch != visibility_epoch():
            message = "English nomination or listing visibility changed."
            raise ValueError(message)
        yield


def invalidate(runtime: Path, restricted: Mapping[int, int]) -> None:
    """Withdraw saved nominations and dates for revoked revisions."""
    if not restricted:
        return
    with _lock(runtime):
        for store, location in (
            (_STORE, path(runtime)),
            (enwiki.REVIEWS, enwiki.review_path(runtime=runtime)),
        ):
            try:
                saved = store.read_required(location)
            except FileNotFoundError:
                continue
            kept = saved.filter(
                ~pl.col("oldid").is_in(list(restricted)).fill_null(value=False)
            )
            if saved.height != kept.height:
                store.write(location, kept)
