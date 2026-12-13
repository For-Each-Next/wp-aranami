"""Keep successful public prose measurements across project cohorts.

Content-only counts depend on wiki, page ownership, revision and parsing
policy. Current directory and timeline projections share these facts,
including zero counts, independently of presentation cache lifetimes.
"""

from __future__ import annotations

import logging
from functools import partial
from typing import TYPE_CHECKING

import mwparserfromhell
import polars as pl

from data import revision_invalidations
from data.articles.storage import DEFAULT_ROOT
from data.paths import storage_path
from shared.support.cache import FileReadCache
from shared.support.files import exclusive_file_lock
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
    from pathlib import Path
    from typing import BinaryIO

# Increment when extraction rules or counting semantics change.
ALGORITHM_VERSION = 4
VERSION = f"v{ALGORITHM_VERSION}-{mwparserfromhell.__version__}"
ZH_LIST_GRADES = ("FL", "AL", "BL")
_SOURCE_KEY = ["page_id", "article_revision_id"]
MEASURE_KEY = [*_SOURCE_KEY, "measurement_contract"]
_STAMP = pl.Datetime("us", "UTC")
SCHEMA = {
    "page_id": pl.Int64,
    "article_revision_id": pl.Int64,
    "measurement_contract": pl.String,
    "source_bytes": pl.Int64,
    "prose_words": pl.Int64,
    "prose_characters": pl.Int64,
    "prose_bytes": pl.Int64,
    "measured_at": _STAMP,
    "attempted_at": _STAMP,
}
_COUNT = {"zhwiki": "prose_characters", "enwiki": "prose_words"}
_LOG = logging.getLogger(__name__)
_SHARD_SIZE = 100_000
_MAX_BYTES = 64 * 1024 * 1024
_READS = FileReadCache[pl.DataFrame](
    max_bytes=_MAX_BYTES,
    size=lambda rows: int(rows.estimated_size()),
)


def _path(runtime: Path, wiki: str, shard: int) -> Path:
    """Locate one wiki's retained revision range.

    Returns:
        A regular path for that revision range.

    Raises:
        ValueError: The wiki is outside the measured projects.
    """
    if wiki not in _COUNT:
        message = "Prose measurements require a supported wiki."
        raise ValueError(message)
    prefix = "" if wiki == "zhwiki" else "enwiki-"
    name = f"{prefix}article-prose-measurements--{shard}.parquet"
    return storage_path(runtime, str(DEFAULT_ROOT / name))


def _shard() -> pl.Expr:
    """Group consecutive revisions into bounded ranges.

    Returns:
        The revision's fixed-size range as a native expression.
    """
    return pl.col("article_revision_id") // _SHARD_SIZE


def _validate(rows: pl.DataFrame, wiki: str, shard: int) -> None:
    """Require a complete public observation for each measurement.

    Raises:
        ValueError: Saved identities or measurements are invalid.
    """
    required = [*MEASURE_KEY, _COUNT[wiki], "measured_at"]
    if wiki == "zhwiki":
        required.append("prose_bytes")
    if (
        rows.schema != pl.Schema(SCHEMA)
        or rows.height > 2 * _SHARD_SIZE
        or rows.estimated_size() > _MAX_BYTES
        or rows.n_unique(MEASURE_KEY) != rows.height
        or rows.filter(
            pl.any_horizontal(pl.col(*required).is_null())
            | pl.any_horizontal(pl.col(*_SOURCE_KEY) <= 0)
            | (pl.col("measurement_contract").str.len_bytes() == 0)
            | (_shard() != shard)
            | pl.any_horizontal(
                pl.col(
                    "source_bytes",
                    "prose_characters",
                    "prose_words",
                    "prose_bytes",
                )
                < 0,
            ),
        ).height
    ):
        message = "Invalid retained article prose measurements."
        raise ValueError(message)


def _contract(wiki: str) -> str:
    """Return the storage schema identity for this database."""
    return f"{wiki}-video-games-prose-measurements:2"


def _decode(
    path: Path, wiki: str, shard: int, stream: BinaryIO
) -> pl.DataFrame:
    """Validate one generation before admitting any of its rows.

    Returns:
        A complete verified measurement shard.

    Raises:
        ValueError: Provenance or integrity verification failed.
    """
    rows, metadata = read_table(
        path, stream, max_rows=2 * _SHARD_SIZE, max_bytes=_MAX_BYTES
    )
    validate_parquet_metadata(
        metadata, rows, contract=_contract(wiki), allow_legacy=False
    )
    _validate(rows, wiki, shard)
    if metadata.get("aranami.prose.sha256") != frame_digest(rows):
        message = "Retained prose measurement checksum mismatch."
        raise ValueError(message)
    return rows


def _read(path: Path, wiki: str, shard: int) -> pl.DataFrame:
    """Select only validated evidence for a revision range.

    Returns:
        Available measurements, with rejected shards due for repair.
    """
    try:
        return _READS.read(
            path,
            _MAX_BYTES,
            (wiki, shard),
            partial(_decode, path, wiki, shard),
        )
    except FileNotFoundError:
        pass
    except ValueError, pl.exceptions.PolarsError:
        _LOG.warning(
            "Rejected prose shard %s. Rebuilding from public sources.",
            path,
            exc_info=True,
        )
    return pl.DataFrame(schema=SCHEMA)


def matching(
    runtime: Path, selected: pl.DataFrame, *, wiki: str = "zhwiki"
) -> pl.DataFrame:
    """Select successful counts for the requested measurement keys.

    The caller verifies current revision ownership and text visibility
    before projecting the returned facts into a current report.

    Returns:
        Available retained counts for the selected keys.
    """
    keys = selected.select(MEASURE_KEY)
    return pl.concat([
        pl.DataFrame(schema=SCHEMA),
        *(
            _read(_path(runtime, wiki, shard), wiki, shard).join(
                keys.filter(_shard() == shard),
                on=MEASURE_KEY,
                how="semi",
            )
            for shard in keys.select(_shard()).to_series().unique()
        ),
    ])


def retain(
    runtime: Path,
    observations: pl.DataFrame,
    restricted: pl.DataFrame | None = None,
    *,
    wiki: str = "zhwiki",
    epoch: tuple[int, ...] | None = None,
) -> None:
    """Commit successful measurements and remove restricted sources.

    Writer serialization covers all producers, including historical
    samples, the article directory and visibility reconciliation.
    """
    measured = observations.filter(pl.col(_COUNT[wiki]).is_not_null()).select(
        list(SCHEMA)
    )
    if restricted is None:
        restricted = measured.head(0).select(_SOURCE_KEY)
    shards = (
        pl
        .concat([
            measured.select(_shard()),
            restricted.select(_shard()),
        ])
        .to_series()
        .unique()
    )
    if shards.is_empty():
        return
    lock = storage_path(runtime, f"state/{wiki}-prose-measurements.lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    with exclusive_file_lock(lock):
        if (
            epoch is not None
            and epoch != revision_invalidations.restriction_identity(runtime)
        ):
            return
        for shard in shards:
            path = _path(runtime, wiki, shard)
            previous = _read(path, wiki, shard)
            updates = (
                pl
                .concat([previous, measured.filter(_shard() == shard)])
                .unique(MEASURE_KEY, keep="first")
                .join(restricted, on=_SOURCE_KEY, how="anti")
                .sort(MEASURE_KEY)
            )
            if previous.equals(updates):
                continue
            _validate(updates, wiki, shard)
            path.parent.mkdir(parents=True, exist_ok=True)
            metadata = parquet_metadata(
                updates,
                contract=_contract(wiki),
                metadata={"aranami.prose.sha256": frame_digest(updates)},
            )
            with stage_table(
                path, updates, metadata, max_bytes=_MAX_BYTES
            ) as staged:
                install_table(staged, path)


def invalidate(runtime: Path, wiki: str, revisions: pl.DataFrame) -> None:
    """Remove all policies for revisions with withdrawn public text."""
    if revisions.is_empty():
        return
    retain(
        runtime,
        pl.DataFrame(schema=SCHEMA),
        revisions.select(
            "page_id", pl.col("revision_id").alias("article_revision_id")
        ),
        wiki=wiki,
    )
