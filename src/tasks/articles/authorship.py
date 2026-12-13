"""Aggregate contributor scores from locally replayed revisions."""

from __future__ import annotations

from typing import TYPE_CHECKING

import polars as pl

from data.articles import authorship_store as store

if TYPE_CHECKING:
    from collections.abc import Mapping


def revision_contributors(
    scored: pl.DataFrame,
    total_bytes: int,
    *,
    names: Mapping[str, str],
) -> pl.DataFrame:
    """Aggregate known editors against the full byte denominator.

    Args:
        scored: Exact token scores for one article revision.
        total_bytes: Eligible revision bytes including unassigned bytes.
        names: Public editor names observed during replay.

    Returns:
        Known contributor rows with byte shares and nullable counts.

    Raises:
        ValueError: No content bytes can be attributed.
    """
    counts = (
        scored
        .filter(pl.col("editor").is_not_null())
        .group_by("editor")
        .agg(
            pl.len().alias("tokens"),
            pl.col("bytes", "raw_bytes").sum(),
            pl
            .when(pl.col("characters").count() > 0)
            .then(pl.col("characters").sum())
            .alias("characters"),
            pl
            .when(pl.col("prose_characters").count() > 0)
            .then(pl.col("prose_characters").sum())
            .alias("prose_characters"),
        )
        .sort("editor")
    )
    if counts["bytes"].sum() == 0:
        message = "Article revision has no attributable content bytes."
        raise ValueError(message)
    return counts.with_columns(
        pl.col("editor").replace_strict(names, default=None).alias("name"),
        (pl.col("bytes") / total_bytes).alias("share"),
    ).select(list(store.CONTRIBUTOR_SCHEMA))
