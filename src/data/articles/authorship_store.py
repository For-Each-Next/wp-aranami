"""Define reusable contributor measurements and dependency versions."""

from __future__ import annotations

import polars as pl

from data.articles import attribution_checkpoints, prose_measurements

# Change the scoring version whenever reference or byte rules change.
_SCORING_VERSION = 1
CONTRACT = (
    f"s{attribution_checkpoints.SCHEMA_VERSION}"
    f"-tokens{attribution_checkpoints.ALGORITHM_VERSION}"
    f"-prose{prose_measurements.VERSION}"
    f"-bytes{_SCORING_VERSION}"
)
CONTRIBUTOR_SCHEMA = {
    "editor": pl.String,
    "name": pl.String,
    "tokens": pl.UInt32,
    "bytes": pl.UInt32,
    "characters": pl.UInt32,
    "prose_characters": pl.UInt32,
    "raw_bytes": pl.UInt32,
    "share": pl.Float64,
}
MAIN_SHARE_THRESHOLD = 0.33
MAIN_MIN_PROSE_CHARACTERS = 500
SIGNIFICANT_SHARE_THRESHOLD = 0.1


def complete_contributor_evidence(frame: pl.DataFrame) -> pl.DataFrame:
    """Check significant contributors against assigned byte totals.

    Returns:
        Results with both measures for all significant editors. Partial
        evidence remains eligible for bounded collection retries.
    """
    contributor = pl.element().struct
    assigned = contributor.field("bytes").cast(pl.UInt64)
    return frame.filter(
        ~pl
        .col("contributors")
        .list.eval(
            (
                contributor.field("raw_bytes").is_null()
                | contributor.field("prose_characters").is_null()
            )
            & (assigned >= assigned.sum() * SIGNIFICANT_SHARE_THRESHOLD),
        )
        .list.any(),
    )
