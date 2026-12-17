"""Retain ordered public history outside cache storage."""

from __future__ import annotations

import logging
from dataclasses import replace
from typing import TYPE_CHECKING

import polars as pl

from data import revision_invalidations
from data.revisions import RevisionStore
from shared.article_revision import ArticleRevision, public_actor
from shared.support.cache import FileReadCache
from shared.support.files import exclusive_file_lock, sync_directory
from shared.support.parquet import (
    frame_digest,
    parquet_metadata,
    validate_parquet_metadata,
)
from shared.support.parquet_tables import (
    install_table,
    read_table,
    stage_table,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path
    from typing import BinaryIO

_LOG = logging.getLogger(__name__)
_LEGACY_SCHEMA = {
    "revision_id": pl.Int64,
    "timestamp": pl.Datetime("us", "UTC"),
    "parent_id": pl.Int64,
    "text_visible": pl.Boolean,
    "user_id": pl.Int64,
    "user": pl.String,
    "minor": pl.Boolean,
    "source_bytes": pl.Int64,
}
_SCHEMA = {**_LEGACY_SCHEMA, "user_hidden": pl.Boolean}
_MAX_REVISIONS = 50_000
_MAX_BYTES = 16 * 1024 * 1024
SHARDS = 256
_LEGACY_CONTRACT = "public-article-history:1"
_CONTRACT = "public-article-history:2"
_READS = FileReadCache[pl.DataFrame](
    max_bytes=_MAX_BYTES,
    size=lambda frame: int(frame.estimated_size()),
)


def path_for(runtime: Path, wiki: str, page_id: int) -> Path:
    """Locate one page's public revision metadata.

    Returns:
        A page file under its wiki's sharded revision index.

    Raises:
        ValueError: The project or page identity is invalid.
    """
    if (
        wiki not in {"zhwiki", "enwiki"}
        or type(page_id) is not int
        or page_id <= 0
    ):
        message = "Revision histories require a supported wiki and page."
        raise ValueError(message)
    return (
        runtime
        / "data/revisions/history"
        / wiki
        / f"{page_id % SHARDS:02x}"
        / f"{page_id}.parquet"
    )


def _validate(frame: pl.DataFrame) -> None:
    """Check identities, public flags and timestamp order.

    Raises:
        ValueError: History rows are invalid or out of order.
    """
    if (
        frame.schema != pl.Schema(_SCHEMA)
        or not 1 <= frame.height <= _MAX_REVISIONS
        or frame.estimated_size() > _MAX_BYTES
    ):
        message = "Invalid public article history shape."
        raise ValueError(message)
    if (
        frame["revision_id"].n_unique() != frame.height
        or not frame.equals(frame.sort("timestamp", "revision_id"))
        or frame.filter(
            pl.any_horizontal(
                pl.col(
                    "revision_id",
                    "timestamp",
                    "parent_id",
                    "text_visible",
                    "minor",
                ).is_null()
            )
            | (pl.col("revision_id") <= 0)
            | (pl.col("parent_id") < 0)
            | (pl.col("user_id") < 0)
            | (pl.col("source_bytes") < 0)
            | (~pl.col("text_visible") & pl.col("source_bytes").is_not_null())
            | (pl.col("user").is_null() & pl.col("user_id").is_not_null())
            | (pl.col("user_hidden") & pl.col("user").is_not_null())
        ).height
    ):
        message = "Invalid public article history."
        raise ValueError(message)


def read(runtime: Path, wiki: str, page_id: int) -> pl.DataFrame:
    """Read the exact public history, validating its page and digest.

    Returns:
        Ordered public observations or a typed first-use absence.

    Raises:
        ValueError: Saved history is damaged or belongs to another page.
    """  # ruff: ignore[docstring-extraneous-exception] - Nested validator checks identity.
    path = path_for(runtime, wiki, page_id)

    def decode(stream: BinaryIO) -> pl.DataFrame:
        frame, metadata = read_table(
            path, stream, max_rows=_MAX_REVISIONS, max_bytes=_MAX_BYTES
        )
        legacy = frame.schema == pl.Schema(_LEGACY_SCHEMA)
        validate_parquet_metadata(
            metadata,
            frame,
            contract=_LEGACY_CONTRACT if legacy else _CONTRACT,
            allow_legacy=False,
        )
        if (
            metadata.get("wiki") != wiki
            or metadata.get("page_id") != str(page_id)
            or metadata.get("sha256") != frame_digest(frame)
        ):
            message = "Incorrect article history identity or digest."
            raise ValueError(message)
        if legacy:
            frame = frame.with_columns(
                pl
                .when(
                    pl.col("text_visible")
                    & (pl.col("user").str.strip_chars().str.len_bytes() > 0)
                )
                .then(pl.lit(value=False))
                .alias("user_hidden")
            )
        _validate(frame)
        return frame.with_columns(public_actor("user", "user_id"))

    try:
        return _READS.read(path, _MAX_BYTES, (wiki, page_id), decode).clone()
    except FileNotFoundError:
        return pl.DataFrame(schema=_SCHEMA)


def _replace(
    path: Path,
    wiki: str,
    page_id: int,
    frame: pl.DataFrame,
) -> None:
    """Install an article history only after validating its identity."""
    metadata = parquet_metadata(
        frame,
        contract=_CONTRACT,
        metadata={
            "wiki": wiki,
            "page_id": str(page_id),
            "sha256": frame_digest(frame),
        },
    )
    with stage_table(path, frame, metadata, max_bytes=_MAX_BYTES) as staged:
        install_table(staged, path)


def discard(runtime: Path, wiki: str, page_id: int) -> None:
    """Remove stale editor evidence under its history writer lock."""
    path = path_for(runtime, wiki, page_id)
    if path.exists():
        with exclusive_file_lock(path.parent / ".lock"):
            path.unlink(missing_ok=True)
            sync_directory(path.parent)


def _retire(
    runtime: Path,
    wiki: str,
    page_id: int,
    previous: list[ArticleRevision],
    current: list[ArticleRevision],
) -> None:
    """Retire observations affected by an altered prefix."""
    updated = {row.revision_id: row for row in current}
    restricted = {}
    changed_actor = False
    for old in previous:
        row = updated.get(old.revision_id)
        if row is None or (old.text_visible and not row.text_visible):
            restricted[old.revision_id] = page_id
        elif old.user is not None and row.user is None:
            changed_actor = True
    if restricted:
        store = RevisionStore.for_wiki(runtime, wiki)
        for identifier, saved in store.metadata_many(restricted).items():
            if saved.get("page_id") == page_id:
                store.unavailable(identifier, queue=False)
    revision_invalidations.invalidate(
        runtime,
        wiki,
        {page_id},
        restricted=restricted,
        reset=changed_actor,
    )


def update(
    runtime: Path,
    wiki: str,
    page_id: int,
    build: Callable[[list[ArticleRevision]], list[ArticleRevision]],
) -> list[ArticleRevision]:
    """Serialize compare, historical acquisition and per-page repair.

    The builder may return the input sequence for a complete local hit.
    A changed prefix invalidates downstream results before installation.
    An ordinary append preserves all historical attribution state.

    Returns:
        Validated history for the selected page and wiki.

    Raises:
        OSError: The history owner is unsafe or cannot be updated.
    """
    path = path_for(runtime, wiki, page_id)
    if path.is_symlink() or path.parent.is_symlink():
        message = "History files require a regular parent and file."
        raise OSError(message)
    path.parent.mkdir(parents=True, exist_ok=True)
    with exclusive_file_lock(path.parent / ".lock"):
        damaged = False
        try:
            saved = read(runtime, wiki, page_id)
        except ValueError, pl.exceptions.PolarsError:
            _LOG.warning(
                "Recovering invalid history for %s page %d.", wiki, page_id
            )
            saved = pl.DataFrame(schema=_SCHEMA)
            damaged = True
        previous = [
            ArticleRevision(**row, comment=None)
            for row in saved.iter_rows(named=True)
        ]
        current = build(previous)
        if not damaged and current == previous:
            return previous
        frame = pl.DataFrame(
            [tuple(getattr(row, key) for key in _SCHEMA) for row in current],
            schema=_SCHEMA,
            orient="row",
        )
        _validate(frame)
        if damaged:
            revision_invalidations.invalidate(
                runtime, wiki, {page_id}, reset=True
            )
        elif current[: len(previous)] != previous:
            # Confirming a previously unknown actor is simply absent
            # preserves the earlier attribution result.
            comparable = [
                replace(row, user_hidden=False)
                if row.user_hidden is None and row.text_visible
                else row
                for row in previous
            ]
            if current[: len(previous)] != comparable:
                _retire(runtime, wiki, page_id, previous, current)
        _replace(path, wiki, page_id, frame)
        return current


def due_pages(
    runtime: Path, wiki: str, cursor: tuple[int, int], limit: int
) -> tuple[dict[int, int], tuple[int, int]]:
    """Select one sharded range for historical reconciliation.

    Returns:
        Last known exact heads and a continuation cursor. A sweep
        includes former members while their histories still exist.

    Raises:
        ValueError: The history shard or its cursor is invalid.
    """
    shard, after = cursor
    directory = path_for(runtime, wiki, shard or SHARDS).parent
    if directory.is_symlink() or not 0 <= shard < SHARDS:
        message = "Invalid reconciliation cursor or history directory."
        raise ValueError(message)
    pages = sorted(
        int(path.stem)
        for path in directory.glob("*.parquet")
        if path.stem.isdecimal() and int(path.stem) > after
    )
    selected = {}
    count = 0
    for page_id in pages:
        try:
            rows = read(runtime, wiki, page_id)
        except ValueError, pl.exceptions.PolarsError:
            revision_invalidations.invalidate(
                runtime, wiki, {page_id}, reset=True
            )
            discard(runtime, wiki, page_id)
            continue
        if rows.is_empty():
            continue
        if selected and (
            len(selected) >= limit or count + rows.height > _MAX_REVISIONS // 2
        ):
            return selected, (shard, max(selected))
        count += rows.height
        selected[page_id] = rows["revision_id"][-1]
    return selected, ((shard + 1) % SHARDS, 0)
