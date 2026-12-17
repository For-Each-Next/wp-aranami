"""Define reusable contributor measurements and dependency versions."""

from __future__ import annotations

import datetime as dt
from operator import itemgetter

import polars as pl

from data.articles import attribution_checkpoints, prose_measurements
from data.articles.quality_authors import valid_account_name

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
# Brackets are reserved characters in Wikimedia actor titles.
HIDDEN_EDITOR = "0|[hidden-editor]"


def contribution_days_dtype(*, english: bool = False) -> pl.List:
    """Return the daily editor measurements for one revision."""
    return pl.List(
        pl.Struct({
            "editor": pl.String,
            "day": pl.Date,
            "words" if english else "prose_characters": pl.UInt32,
            "raw_bytes": pl.UInt32,
        })
    )


def registered_significant(
    *, english: bool, key: list[str] | None = None
) -> pl.Expr:
    """Select named accounts with at least 10% of assigned bytes.

    Returns:
        The qualifying editor predicate for a single article revision.
    """
    # English proofs retain only significant editors. Chinese proofs
    # require recomputing the denominator without unassigned bytes.
    registered = (
        pl.col("editor").str.contains(r"^[1-9][0-9]*$")
        & pl.col("name").is_not_null()
    )
    if english:
        return registered
    assigned = pl.col("bytes").cast(pl.UInt64).sum()
    if key:
        assigned = assigned.over(key)
    return (
        registered
        & (pl.col("bytes") > 0)
        & (pl.col("bytes") >= assigned * SIGNIFICANT_SHARE_THRESHOLD)
    )


def validate_contribution_days(
    rows: pl.DataFrame, *, english: bool = False
) -> None:
    """Check dated measurements against the exact editor evidence.

    Raises:
        ValueError: Dates, public identities or totals disagree.
    """
    measured = rows.filter(pl.col("contribution_days").is_not_null())
    if measured.is_empty():
        return
    key = ["page_id", "rev_id" if english else "revision_id"]
    editor_key = [*key, "editor"]
    prose = "words" if english else "prose_characters"
    start = (
        pl.lit(dt.date.min)
        if english
        else pl.col("creation_timestamp").dt.date().fill_null(dt.date.min)
    )
    end = pl.col("scope_at" if english else "revision_timestamp").dt.date()
    days = (
        measured
        .select(
            *key, start.alias("start"), end.alias("end"), "contribution_days"
        )
        .explode("contribution_days", empty_as_null=False)
        .unnest("contribution_days")
    )
    if (
        measured["contributors"].null_count()
        or days.filter(
            pl.any_horizontal(pl.col("editor", "day", "raw_bytes").is_null())
            | ~pl.col("day").is_between(pl.col("start"), pl.col("end"))
            | (pl.col("raw_bytes") == 0)
            | pl.struct(*editor_key, "day").is_duplicated()
        ).height
    ):
        message = "Invalid contribution day or source bytes."
        raise ValueError(message)
    expected = (
        measured
        .select(*key, "contributors")
        .explode("contributors", empty_as_null=False)
        .unnest("contributors")
        .filter(registered_significant(english=english, key=key))
    )
    totals = days.group_by(editor_key).agg(
        pl
        .when(pl.col(prose).count() > 0)
        .then(pl.col(prose).cast(pl.UInt64).sum())
        .alias(prose),
        pl.col("raw_bytes").cast(pl.UInt64).sum(),
        (
            pl.col(prose).is_null().any() & pl.col(prose).is_not_null().any()
        ).alias("partial"),
    )
    scores = expected.select(
        *editor_key, pl.col(prose, "raw_bytes").cast(pl.UInt64)
    )
    if (
        expected.filter(
            ~valid_account_name() | pl.struct(*key, "name").is_duplicated()
        ).height
        or totals["partial"].any()
        or not totals
        .drop("partial")
        .sort(editor_key)
        .equals(scores.sort(editor_key))
    ):
        message = "Contribution days disagree with registered editor totals."
        raise ValueError(message)


def contribution_metadata(row: dict, *, english: bool = False) -> dict:
    """Project a validated daily breakdown under public account names.

    Returns:
        Compact ordered days, or no field for unmeasured revisions.
    """
    days = row.get("contribution_days")
    if days is None:
        return {}
    prose = "words" if english else "prose_characters"
    names = {item["editor"]: item["name"] for item in row["contributors"]}
    values = {}
    for item in sorted(days, key=itemgetter("day")):
        name = names[item["editor"]]
        values.setdefault(name, []).append([
            item["day"].isoformat(),
            item[prose],
            item["raw_bytes"],
        ])
    return {"contribution_days": values}


def complete_contributor_evidence(frame: pl.DataFrame) -> pl.DataFrame:
    """Check significant contributors against assigned byte totals.

    Returns:
        Results with both measures and origin days. Partial evidence
        remains eligible for bounded collection retries.
    """
    contributor = pl.element().struct
    assigned = contributor.field("bytes").cast(pl.UInt64)
    return frame.filter(
        pl.col("contribution_days").is_not_null(),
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
