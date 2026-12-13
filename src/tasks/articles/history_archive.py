"""Read retained anniversary sources for newsletter observations."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import polars as pl

from shared.support.cache import ParquetCache

if TYPE_CHECKING:
    from pathlib import Path

_REDIRECT_SCHEMA = {
    "title": pl.String,
    "page_id": pl.Int64,
    "revision_id": pl.Int64,
    "text": pl.String,
}
_SUBJECT_SCHEMA = {
    "linked_title": pl.String,
    "target_title": pl.String,
    "target_page_id": pl.Int64,
}
_DERIVED_COLUMNS = ("subjects", "subjects_observed_at")
SCHEMA = {
    "date": pl.Date,
    "source_title": pl.String,
    "source_page_id": pl.Int64,
    "revision_id": pl.Int64,
    "target_title": pl.String,
    "target_page_id": pl.Int64,
    "target_revision_id": pl.Int64,
    "text": pl.String,
    "redirects": pl.List(pl.Struct(_REDIRECT_SCHEMA)),
    "observed_at": pl.Datetime("us", "UTC"),
    "subjects": pl.List(pl.Struct(_SUBJECT_SCHEMA)),
    "subjects_observed_at": pl.Datetime("us", "UTC"),
}
_ROOT = "Wikipedia:历史上的今天/"
_MAX_ROWS = 50_000
_MAX_BYTES = 64 * 1024 * 1024
_MAX_TEXT_BYTES = 250_000
_MAX_TITLE_BYTES = 1000
_MAX_REDIRECTS = 10
_MAX_SUBJECTS = 1000
_CACHE = ParquetCache(
    schema=SCHEMA,
    contract="today-in-history:1",
    observe=False,
    max_rows=_MAX_ROWS,
    max_bytes=_MAX_BYTES,
)
_LOGGER = logging.getLogger(__name__)


def _validate(frame: pl.DataFrame) -> None:
    """Validate unfiltered source records and completed display dates.

    Raises:
        ValueError: Cached records violate their schema or bounds.
    """
    if (
        frame.schema != pl.Schema(SCHEMA)
        or frame.height > _MAX_ROWS
        or frame.estimated_size() > _MAX_BYTES
    ):
        message = "Anniversary source cache has an invalid schema or size."
        raise ValueError(message)
    if frame.is_empty():
        return
    expected = pl.format(
        _ROOT + "{}月{}日",
        pl.col("date").dt.month(),
        pl.col("date").dt.day(),
    )
    invalid = frame.filter(
        pl.any_horizontal(
            pl.exclude(
                "source_page_id",
                "target_page_id",
                *_DERIVED_COLUMNS,
            ).is_null(),
        )
        | (pl.col("revision_id") <= 0)
        | (pl.col("target_revision_id") <= 0)
        | (pl.col("source_page_id") <= 0).fill_null(value=False)
        | (pl.col("target_page_id") <= 0).fill_null(value=False)
        | (pl.col("source_title") != expected)
        | ~pl
        .col("target_title")
        .str.len_bytes()
        .is_between(1, _MAX_TITLE_BYTES)
        | pl.col("target_title").str.contains(r"[\[\]{}|<>\x00-\x1f\x7f]")
        | (pl.col("date") >= pl.col("observed_at").dt.date())
        | (pl.col("text").str.len_bytes() > _MAX_TEXT_BYTES)
        | (pl.col("redirects").list.len() > _MAX_REDIRECTS),
    )
    if not invalid.is_empty() or frame["date"].n_unique() != frame.height:
        message = "Anniversary source cache has invalid or duplicate dates."
        raise ValueError(message)
    _validate_redirects(frame)
    _validate_subjects(frame)


def _validate_subjects(frame: pl.DataFrame) -> None:
    """Validate nullable observations of article subject identities.

    Raises:
        ValueError: Derived subject rows violate their schema or bounds.
    """
    linked = pl.col("subjects").list.eval(
        pl.element().struct.field("linked_title"),
    )
    invalid = frame.filter(
        (
            pl.col("subjects").is_null()
            != pl.col("subjects_observed_at").is_null()
        )
        | (pl.col("subjects").list.len() > _MAX_SUBJECTS)
        | (linked.list.n_unique() != linked.list.len())
        | (pl.col("date") >= pl.col("subjects_observed_at").dt.date()),
    )
    subjects = (
        frame
        .filter(pl.col("subjects").list.len() > 0)
        .select("subjects")
        .explode("subjects", empty_as_null=False)
        .unnest("subjects")
    )
    titles = pl.col("linked_title", "target_title")
    invalid_subjects = subjects.filter(
        pl.any_horizontal(
            titles.is_null()
            | ~titles.str.len_bytes().is_between(1, _MAX_TITLE_BYTES)
            | titles.str.strip_chars().eq("")
            | titles.str.contains(r"[\[\]{}|<>\x00-\x1f\x7f]"),
        )
        | (pl.col("target_page_id") <= 0).fill_null(value=False),
    )
    if not invalid.is_empty() or not invalid_subjects.is_empty():
        message = "Anniversary cache has invalid article subject identities."
        raise ValueError(message)


def _validate_redirects(frame: pl.DataFrame) -> None:
    """Validate the retained source and target identity relationships.

    Raises:
        ValueError: Chain metadata is invalid or pages repeat.
    """
    has_redirects = pl.col("redirects").list.len() > 0
    first = pl.col("redirects").list.first()
    titles = pl.col("redirects").list.eval(pl.element().struct.field("title"))
    invalid = frame.filter(
        pl
        .when(has_redirects)
        .then(
            (first.struct.field("title") != pl.col("source_title"))
            | (first.struct.field("revision_id") != pl.col("revision_id"))
            | ~first.struct.field("page_id").eq_missing(
                pl.col("source_page_id"),
            )
            | (titles.list.n_unique() != pl.col("redirects").list.len())
            | titles.list.contains(pl.col("target_title")),
        )
        .otherwise(
            (pl.col("source_title") != pl.col("target_title"))
            | (pl.col("revision_id") != pl.col("target_revision_id"))
            | ~pl.col("source_page_id").eq_missing(pl.col("target_page_id")),
        ),
    )
    hops = (
        frame
        .filter(has_redirects)
        .select("redirects")
        .explode("redirects", empty_as_null=False)
        .unnest("redirects")
    )
    bad_hops = hops.filter(
        pl.any_horizontal(pl.col("title", "revision_id", "text").is_null())
        | (pl.col("revision_id") <= 0)
        | (pl.col("page_id") <= 0).fill_null(value=False)
        | ~pl.col("title").str.len_bytes().is_between(1, _MAX_TITLE_BYTES)
        | pl.col("title").str.contains(r"[\[\]{}|<>\x00-\x1f\x7f]")
        | ~pl.col("text").str.len_bytes().is_between(1, _MAX_TEXT_BYTES),
    )
    if not invalid.is_empty() or not bad_hops.is_empty():
        message = "Anniversary source cache has invalid redirect evidence."
        raise ValueError(message)


def retained_sources(path: Path | None) -> pl.DataFrame:
    """Read previously collected day sources and subject observations.

    Args:
        path: Existing cache file or generation directory, if available.

    Returns:
        Valid source rows, or an empty frame for absent/corrupt data.

    Raises:
        OSError: The retained cache path is unsafe.
    """
    if path is None:
        return pl.DataFrame(schema=SCHEMA)
    invalid_parent = path.parent.exists() and not path.parent.is_dir()
    if (
        path.is_symlink()
        or path.parent.is_symlink()
        or (
            path.exists()
            and not (
                path.is_file() if path.suffix == ".parquet" else path.is_dir()
            )
        )
        or invalid_parent
    ):
        message = "Anniversary sources require a safe cache file or directory."
        raise OSError(message)
    try:
        frame = _CACHE.read(path)
        _validate(frame)
    except OSError, ValueError, pl.exceptions.PolarsError:
        _LOGGER.warning(
            "Ignoring unreadable anniversary source cache: %s",
            path,
        )
        return pl.DataFrame(schema=SCHEMA)
    return frame
