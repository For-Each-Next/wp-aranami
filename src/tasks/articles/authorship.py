"""Aggregate contributor scores from locally replayed revisions."""

from __future__ import annotations

from typing import TYPE_CHECKING

import polars as pl

from data.articles import authorship_store as store
from shared.config import REFRESH_SECONDS

if TYPE_CHECKING:
    import datetime as dt
    from collections.abc import Mapping


def replay_batch(
    pending: pl.DataFrame,
    undated_keys: pl.DataFrame,
    *,
    limit: int,
    now: dt.datetime,
) -> pl.DataFrame:
    """Share a bounded replay pass between new and undated credit.

    Args:
        pending: Eligible heads in ordinary priority and retry order.
        undated_keys: Exact keys with full-period scores but no days.
        limit: Maximum number of heads admitted in this pass.
        now: UTC scheduling time, independent of the cohort's age.

    Returns:
        Interleaved heads, rotating the first repair even when replay
        used the entire previous window without completing a page.
    """
    keys = undated_keys.columns
    repairs = pending.join(
        undated_keys, on=keys, how="semi", maintain_order="left"
    )
    if repairs.is_empty():
        return pending.head(limit)
    ordinary = pending.join(
        undated_keys, on=keys, how="anti", maintain_order="left"
    )
    slot = int(now.timestamp()) // REFRESH_SECONDS
    offset = (slot // 2) % repairs.height
    repairs = pl.concat([repairs.slice(offset), repairs.head(offset)])
    queues = (ordinary, repairs) if slot % 2 else (repairs, ordinary)
    return (
        pl
        .concat([
            queue.head(limit).with_row_index("_position") for queue in queues
        ])
        .sort("_position", maintain_order=True)
        .head(limit)
        .drop("_position")
    )


def contribution_days(
    scored: pl.DataFrame,
    contributors: pl.DataFrame,
    *,
    english: bool = False,
) -> list[dict]:
    """Group surviving bytes and prose by their original UTC day.

    Args:
        scored: Aligned tokens with a public owner and day when known.
        contributors: Either all Chinese editors or the already
            significant English editors with their public names.
        english: Use English word counts for the prose measurement.

    Returns:
        Daily measurements for registered significant accounts only.
    """
    owners = contributors.filter(store.registered_significant(english=english))
    prose = pl.col("prose_words" if english else "prose_characters")
    return (
        scored
        .select("editor", "day", prose, "raw_bytes")
        .join(owners.select("editor"), on="editor", how="semi")
        .group_by("editor", "day")
        .agg(
            pl
            .when(prose.count() > 0)
            .then(prose.sum())
            .alias("words" if english else "prose_characters"),
            pl.col("raw_bytes").sum(),
        )
        .filter(pl.col("raw_bytes") > 0)
        .sort("editor", "day")
        .to_dicts()
    )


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
