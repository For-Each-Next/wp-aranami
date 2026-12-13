"""Retain all project recognition events and their coverage.

This inventory spans all recorded dates and retains departed members and
older talk revisions. Source credits and computed authorship stay
distinct. Missing evidence prevents completion; exhausted attempts
remain unresolved.
"""

# Public persistence propagates validated file errors.

from __future__ import annotations

import datetime as dt
from contextlib import contextmanager
from typing import TYPE_CHECKING

import polars as pl

from data.articles.scope import retain_active
from shared.support.dataset_activity import dataset_activity
from shared.support.files import exclusive_file_lock
from shared.support.parquet import (
    parquet_metadata,
    report_parquet_activity,
    validate_parquet_metadata,
)
from shared.support.parquet_tables import (
    install_table,
    open_table,
    read_table,
    stage_table,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from shared.assessment_profiles import AssessmentProfile

SOURCE_SCHEMA = {"title": pl.String, "revision_id": pl.Int64, "url": pl.String}
SCHEMA = {
    "event_id": pl.String,
    "aliases": pl.List(pl.String),
    "page_id": pl.Int64,
    "title": pl.String,
    "talk_page_id": pl.Int64,
    "revision_id": pl.Int64,
    "date": pl.Date,
    "kind": pl.String,
    "grade": pl.String,
    "action": pl.String,
    "parameter": pl.String,
    "nominator": pl.String,
    "main_author": pl.Boolean,
    "nomination_link": pl.String,
    "contributors": pl.List(pl.String),
    "authors": pl.List(pl.String),
    "sources": pl.List(pl.Struct(SOURCE_SCHEMA)),
    "lookup_state": pl.String,
    "reason": pl.String,
    "lookup_cursor": pl.String,
    "assessment_observed_at": pl.Datetime("us", "UTC"),
    "date_status": pl.String,
    "nominator_status": pl.String,
    "authors_status": pl.String,
    "contributors_status": pl.String,
    "nomination_status": pl.String,
    "main_author_status": pl.String,
    "source_status": pl.String,
    "status": pl.String,
    "updated_at": pl.Datetime("us", "UTC"),
    "action_type": pl.String,
    "question": pl.String,
    "question_status": pl.String,
    "occurred_at": pl.Datetime("us", "UTC"),
    "oldid": pl.Int64,
}
_FIELDS = (
    "date",
    "nominator",
    "authors",
    "contributors",
    "nomination",
    "source",
    "question",
)
_MAX_ROWS = 200_000
_MAX_BYTES = 128 * 1024 * 1024
_MAX_CURSOR = 2048
_UNKNOWN = ["pending", "blocked", "unresolved"]
_ATTRIBUTION = [
    "nominator",
    "main_author",
    "nomination_link",
    "contributors",
    "authors",
    "question",
]


def identities(events: pl.DataFrame) -> pl.DataFrame:
    """Attach stable identities with distinct undated parameters.

    Args:
        events: Historical event rows with source parameter identities.

    Returns:
        Original rows with stable recognition event IDs.
    """
    events = events.with_columns(
        *(
            pl.lit(None, dtype=SCHEMA[name]).alias(name)
            for name in ("parameter", "grade", "action_type")
            if name not in events.columns
        ),
    )
    return events.with_columns(
        pl.concat_str(
            pl.col("page_id").cast(pl.String),
            "kind",
            pl.col("date").dt.to_string("%Y-%m-%d").fill_null("unknown"),
            pl
            .when(pl.col("kind") == "review")
            .then(pl.col("action_type"))
            .otherwise(pl.col("grade"))
            .fill_null("none"),
            "action",
            pl
            .when(pl.col("date").is_null())
            .then(pl.col("parameter").fill_null("unknown"))
            .otherwise(pl.lit("dated")),
            separator=":",
        ).alias("event_id"),
    )


def _coverage(frame: pl.DataFrame) -> pl.DataFrame:
    """Derive field and record states from evidence.

    Returns:
        Records with recalculated applicable-field coverage.
    """
    frame = frame.with_columns(
        pl.coalesce(
            "action_type",
            pl
            .when(pl.col("kind") == "quality")
            .then(
                pl
                .when(pl.col("action") == "removed")
                .then(
                    pl.col("grade").replace_strict(
                        {
                            "GA": "GAR",
                            "FA": "FAR",
                            "FL": "FLR",
                            "A": "WAR",
                            "AL": "WAR",
                            "Bplus": "BPAR",
                        },
                        default=None,
                    ),
                )
                .otherwise(
                    pl.col("grade").replace_strict(
                        {
                            "GA": "GAN",
                            "FA": "FAC",
                            "FL": "FLC",
                            "A": "WAR",
                            "AL": "WAR",
                            "Bplus": "BPAR",
                        },
                        default=None,
                    ),
                ),
            )
            .otherwise(
                pl.col("kind").replace_strict(
                    {"dyk": "DYK", "news": "ITN", "history": "OTD"},
                    default=None,
                ),
            ),
        ).alias("action_type"),
    )
    added = (pl.col("kind") == "quality") & (pl.col("action") == "added")
    dyk = pl.col("kind") == "dyk"
    nomination = dyk | (added & pl.col("grade").is_in(["FA", "FL", "GA"]))
    rules = {
        "date": (pl.lit(value=True), pl.col("date").is_not_null()),
        "source": (
            pl.lit(value=True),
            (pl.col("sources").list.len() > 0)
            | pl.col("assessment_observed_at").is_not_null(),
        ),
        "nominator": (nomination, pl.col("nominator").is_not_null()),
        "nomination": (nomination, pl.col("nomination_link").is_not_null()),
        "authors": (added, pl.col("authors").list.len() > 0),
        "contributors": (dyk, pl.col("contributors").list.len() > 0),
        "question": (dyk, pl.col("question").str.len_bytes() > 0),
        "main_author": (nomination, pl.col("main_author").is_not_null()),
    }
    frame = frame.with_columns(
        pl
        .when(~required)
        .then(pl.lit("not_applicable"))
        .when(known.fill_null(value=False))
        .then(pl.lit("known"))
        .otherwise(pl.col("lookup_state"))
        .alias(f"{field}_status")
        for field, (required, known) in rules.items()
    )
    return frame.with_columns(
        pl
        .when(
            pl.all_horizontal(
                pl.col(f"{field}_status").is_in(["known", "not_applicable"])
                for field in _FIELDS
            ),
        )
        .then(pl.lit("complete"))
        .otherwise(pl.col("lookup_state"))
        .alias("status"),
    )


def _validate(frame: pl.DataFrame, *, duplicates: bool = False) -> None:
    """Reject corrupt identities, unsafe credits, and false coverage.

    Raises:
        ValueError: A recognition record violates the durable schema.
    """
    valid_schema = frame.schema == pl.Schema(SCHEMA)
    if (
        not valid_schema
        or frame.height > _MAX_ROWS
        or frame.estimated_size() > _MAX_BYTES * 4
    ):
        message = "Invalid recognition schema or size."
        raise ValueError(message)
    if frame.is_empty():
        return
    bad_name = r"[\[\]{}|<>\x00-\x1f\x7f]"
    invalid = frame.filter(
        pl.any_horizontal(
            pl.col(
                "event_id",
                "page_id",
                "title",
                "kind",
                "action",
                "lookup_state",
                "updated_at",
            ).is_null(),
        )
        | (pl.col("page_id") <= 0)
        | ~pl.col("kind").is_in([
            "quality",
            "dyk",
            "news",
            "history",
            "review",
        ])
        | (
            (pl.col("kind") == "review")
            & (
                ~pl.col("action").is_in([
                    "nominated",
                    "passed",
                    "failed",
                    "pending",
                ])
                | pl.col("action_type").is_null()
            )
        )
        | (pl.col("question").str.len_bytes() > 16 * 1024).fill_null(
            value=False,
        )
        | pl
        .col("question")
        .str.contains(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
        .fill_null(value=False)
        | (
            (pl.col("kind") == "quality")
            & (
                ~pl
                .col("grade")
                .is_in(["FA", "FL", "GA", "A", "AL", "Bplus"])
                .fill_null(value=False)
                | ~pl.col("action").is_in(["added", "removed"])
            )
        )
        | (
            (pl.col("kind") == "dyk")
            & (
                (pl.col("action") != "appeared")
                | pl.col("grade").is_not_null()
            )
        )
        | ~pl.col("lookup_state").is_in(_UNKNOWN)
        | ~pl.col("title").str.len_bytes().is_between(1, 1000)
        | pl.col("title").str.contains(bad_name)
        | (
            pl.col("nominator").is_not_null()
            & (
                pl.col("nominator").str.contains(bad_name)
                | ~pl.col("nominator").str.len_bytes().is_between(1, 1000)
            )
        )
        | pl.any_horizontal(
            pl
            .col(field)
            .list.eval(
                pl.element().is_null()
                | pl.element().str.contains(bad_name)
                | ~pl.element().str.len_bytes().is_between(1, 1000),
            )
            .list.any()
            .fill_null(value=False)
            for field in ("authors", "contributors")
        )
        | (
            pl.col("reason").is_not_null()
            & ~pl.col("reason").str.contains(r"^[a-z_]{1,80}$")
        )
        | (
            pl.col("nomination_link").is_not_null()
            & (
                pl.col("nomination_link").str.contains(bad_name)
                | ~pl
                .col("nomination_link")
                .str.len_bytes()
                .is_between(1, 2000)
            )
        )
        | (pl.col("lookup_cursor").str.len_bytes() > _MAX_CURSOR).fill_null(
            value=False,
        ),
    )
    if (
        not invalid.is_empty()
        or (not duplicates and frame["event_id"].n_unique() != frame.height)
        or not _coverage(frame).equals(frame)
        or not identities(frame)["event_id"].equals(frame["event_id"])
    ):
        message = "Invalid recognition evidence or coverage."
        raise ValueError(message)
    aliases = (
        frame
        .select(
            "page_id",
            "kind",
            "grade",
            "action",
            "date",
            "aliases",
            "action_type",
        )
        .explode("aliases", empty_as_null=False)
        .drop_nulls("aliases")
    )
    prefix = (
        pl.concat_str(
            pl.col("page_id").cast(pl.String),
            "kind",
            pl.lit("unknown"),
            pl
            .when(pl.col("kind") == "review")
            .then(pl.col("action_type"))
            .otherwise(pl.col("grade"))
            .fill_null("none"),
            "action",
            separator=":",
        )
        + ":"
    )
    if aliases.filter(
        pl.col("date").is_null() | ~pl.col("aliases").str.starts_with(prefix),
    ).height:
        message = "Invalid recognition resolved-date alias."
        raise ValueError(message)
    sources = (
        frame
        .select("sources")
        .explode("sources", empty_as_null=False)
        .drop_nulls()
        .unnest("sources")
    )
    if not sources.filter(
        pl.any_horizontal(pl.all().is_null())
        | (pl.col("revision_id") <= 0)
        | ~pl.col("url").str.starts_with("https://zh.wikipedia.org/")
        | pl.col("url").str.contains(r"[\x00-\x20<>\[\]{}|]")
        | pl.col("title").str.contains(bad_name),
    ).is_empty():
        message = "Invalid recognition source provenance."
        raise ValueError(message)


def _read(path: Path) -> pl.DataFrame:
    """Read bounded inventory rows without accepting their schema.

    Returns:
        Decoded inventory, or a canonical empty first-use frame.

    Raises:
        OSError: A path is unsafe or unreadable.
        ValueError: Saved records are corrupt or oversized.
    """
    if path.is_symlink() or path.parent.is_symlink():
        message = "Recognition data requires regular paths."
        raise OSError(message)
    if not path.exists():
        return pl.DataFrame(schema=SCHEMA)
    if not path.is_file() or path.stat().st_size > _MAX_BYTES:
        message = "Recognition data exceeds its file bound."
        raise ValueError(message)
    with open_table(path, _MAX_BYTES) as stream:
        frame, metadata = read_table(
            path,
            stream,
            max_rows=_MAX_ROWS,
            max_bytes=_MAX_BYTES,
        )
    validate_parquet_metadata(metadata, frame, contract="article-milestones")
    report_parquet_activity(path, "source_loaded")
    return frame


def load(path: Path) -> pl.DataFrame:
    """Read the canonical durable inventory without source requests.

    Args:
        path: Canonical recognition Parquet file.

    Returns:
        Validated records, or a typed empty first-use frame.
    """
    frame = _read(path)
    _validate(frame)
    return frame


def merge_save(path: Path, refreshed: pl.DataFrame) -> pl.DataFrame:
    """Merge evidence under a lock without erasing known fields.

    Args:
        path: Durable recognition destination.
        refreshed: Complete schema rows from inventory or lookups.

    Returns:
        Complete retained inventory with recalculated coverage.
    """
    with _locked_inventory(path) as previous:
        return _merge(path, previous, refreshed)


@contextmanager
def _locked_inventory(path: Path) -> Iterator[pl.DataFrame]:
    """Serialize one read and its dependent inventory update.

    Yields:
        Validated previous evidence under the inventory writer lock.

    Raises:
        OSError: The inventory path is unsafe.
    """
    if path.is_symlink() or path.parent.is_symlink():
        message = "Recognition data requires regular paths."
        raise OSError(message)
    path.parent.mkdir(parents=True, exist_ok=True)
    with exclusive_file_lock(path.with_name(f".{path.name}.lock")):
        yield load(path)


def _merge(
    path: Path, previous: pl.DataFrame, refreshed: pl.DataFrame
) -> pl.DataFrame:
    """Resolve aliases and credits while holding the inventory lock.

    Returns:
        The complete inventory including independent lookups.

    Raises:
        ValueError: Aliases resolve to conflicting canonical identities.
    """
    if refreshed.is_empty():
        active = retain_active(previous, path)
        if active.height != previous.height:
            return _save(path, active)
        report_parquet_activity(path, "source_unchanged")
        return previous
    _validate(refreshed, duplicates=True)
    all_rows = retain_active(
        pl.concat([previous, refreshed]),
        path,
    ).sort(
        "updated_at",
        maintain_order=True,
    )
    aliases = (
        all_rows
        .select("event_id", "aliases")
        .explode("aliases", empty_as_null=False)
        .drop_nulls()
        .unique()
    )
    if aliases["aliases"].n_unique() != aliases.height:
        message = "Recognition aliases have conflicting resolved identities."
        raise ValueError(message)
    all_rows = (
        all_rows
        .join(
            aliases.rename({
                "event_id": "_canonical",
                "aliases": "event_id",
            }),
            on="event_id",
            how="left",
            maintain_order="left",
        )
        .with_columns(
            pl.coalesce("_canonical", "event_id").alias("event_id"),
        )
        .drop("_canonical")
    )
    merged = (
        all_rows
        .group_by("event_id", maintain_order=True)
        .agg(
            *(
                pl.col(name).drop_nulls().last().alias(name)
                for name in SCHEMA
                if name
                not in {
                    "event_id",
                    "sources",
                    "lookup_state",
                    "reason",
                    "contributors",
                    "aliases",
                }
            ),
            pl
            .col("aliases")
            .explode(empty_as_null=False)
            .drop_nulls()
            .unique()
            .sort()
            .implode(),
            pl
            .when(pl.col("contributors").is_not_null().any())
            .then(
                pl
                .col("contributors")
                .explode(empty_as_null=False)
                .drop_nulls()
                .unique()
                .sort()
                .implode(),
            )
            .otherwise(pl.lit(None, dtype=pl.List(pl.String)))
            .alias("contributors"),
            pl
            .col("sources")
            .explode(empty_as_null=False)
            .drop_nulls()
            .unique(maintain_order=True)
            .implode(),
            pl
            .col("lookup_state")
            .filter(pl.col("lookup_state") != "pending")
            .last()
            .fill_null("pending"),
            pl.col("reason").drop_nulls().last(),
        )
        .select(list(SCHEMA))
    )
    merged = _coverage(merged)
    _validate(merged)
    if merged.equals(previous):
        report_parquet_activity(path, "source_unchanged")
        return previous
    return _save(path, merged)


def _save(path: Path, merged: pl.DataFrame) -> pl.DataFrame:
    """Atomically replace the locked inventory with validated evidence.

    Returns:
        The selected evidence.
    """
    dataset_activity("begin", path)
    metadata = parquet_metadata(merged, contract="article-milestones")
    with stage_table(
        path,
        merged,
        metadata,
        max_bytes=_MAX_BYTES,
    ) as temporary:
        install_table(temporary, path)
    report_parquet_activity(path, "source_written")
    return merged


def invalidate(path: Path, restricted: dict[int, int]) -> None:
    """Withdraw events that depend on a restricted revision.

    A merged record can mix sources for its credits and lookup state.
    Recollect the affected event from its remaining public sources.
    """
    if not restricted or not path.exists():
        return
    hidden = list(restricted)
    with _locked_inventory(path) as previous:
        affected = pl.any_horizontal(
            pl.col("revision_id", "oldid").is_in(hidden),
            pl
            .col("sources")
            .list.eval(pl.element().struct.field("revision_id").is_in(hidden))
            .list.any(),
            pl
            .col("lookup_cursor")
            .str.json_path_match("$.proof.revision_id")
            .cast(pl.Int64, strict=False)
            .is_in(hidden),
        ).fill_null(value=False)
        retained = previous.filter(~affected)
        if retained.height != previous.height:
            _save(path, retained)


def _changed(events: pl.DataFrame, previous: pl.DataFrame) -> pl.DataFrame:
    """Compare supplied evidence without discarding unrelated lookups.

    Returns:
        Events with new identities or newly observed evidence.
    """
    if previous.is_empty() or events.is_empty():
        return events
    fields = [
        field
        for field in (
            "title",
            "grade",
            "talk_page_id",
            "revision_id",
            "parameter",
            "oldid",
            "occurred_at",
            "action_type",
            "sources",
            "assessment_observed_at",
            *_ATTRIBUTION,
        )
        if field in events.columns
    ]
    known = previous.select(
        "event_id",
        pl.lit(value=True).alias("_known"),
        *(pl.col(name).alias(f"_previous_{name}") for name in fields),
    )
    return (
        events
        .join(known, on="event_id", how="left")
        .filter(
            pl.any_horizontal(
                pl.col("_known").is_null(),
                *(
                    pl.col(name).is_not_null()
                    & pl.col(name).ne_missing(pl.col(f"_previous_{name}"))
                    for name in fields
                ),
            )
        )
        .select(events.columns)
    )


def _prepare(events: pl.DataFrame, previous: pl.DataFrame) -> pl.DataFrame:
    """Attach exact source links and initialize changed cursors.

    Returns:
        Complete changed event rows with stable identities and coverage.
    """
    selected = _changed(
        identities(
            events.filter(
                pl.col("kind").is_in([
                    "quality",
                    "dyk",
                    "news",
                    "history",
                    "review",
                ]),
            ),
        ),
        previous,
    )
    if selected.is_empty():
        return pl.DataFrame(schema=SCHEMA)
    previous = previous.select(
        "event_id",
        pl.col("revision_id").alias("_previous_revision"),
        pl.col("title").alias("_previous_title"),
    )
    if "revision_id" in selected.columns:
        selected = (
            selected
            .join(previous, on="event_id", how="left")
            .with_columns(
                pl
                .when(
                    (pl.col("revision_id") != pl.col("_previous_revision"))
                    | (pl.col("title") != pl.col("_previous_title"))
                )
                .then(pl.lit("{}"))
                .otherwise(
                    pl.col("lookup_cursor")
                    if "lookup_cursor" in selected.columns
                    else pl.lit(None, dtype=pl.String),
                )
                .alias("lookup_cursor"),
            )
            .drop("_previous_revision", "_previous_title")
        )
    selected = (
        selected
        .with_columns(
            *(
                pl.lit(None, dtype=dtype).alias(name)
                for name, dtype in SCHEMA.items()
                if name not in selected.columns
            ),
        )
        .select(list(SCHEMA))
        .cast(pl.Schema(SCHEMA))
        .with_columns(
            pl.lit("pending").alias("lookup_state"),
            pl.col("aliases").fill_null(pl.lit([], dtype=pl.List(pl.String))),
            pl
            .lit(dt.datetime.now(dt.UTC).isoformat())
            .str.to_datetime(time_zone="UTC")
            .alias("updated_at"),
            pl
            .when(pl.col("sources").is_not_null())
            .then(pl.col("sources"))
            .when(pl.col("revision_id").is_not_null())
            .then(
                pl.concat_list(
                    pl.struct(
                        pl.concat_str(pl.lit("Talk:"), "title").alias("title"),
                        "revision_id",
                        pl.concat_str(
                            pl.lit(
                                "https://zh.wikipedia.org/w/index.php?oldid=",
                            ),
                            pl.col("revision_id").cast(pl.String),
                        ).alias("url"),
                    ),
                ),
            )
            .otherwise(pl.lit([], dtype=SCHEMA["sources"]))
            .alias("sources"),
        )
    )
    return _coverage(selected)


def sync_events(events: pl.DataFrame, path: Path) -> pl.DataFrame:
    """Retain supplied recognition events without date windows.

    Args:
        events: All-time events with optional computed authors.
        path: Durable recognition destination.

    Returns:
        Complete durable inventory, including earlier retained events.
    """
    with _locked_inventory(path) as previous:
        return _merge(path, previous, _prepare(events, previous))


def sync_current_assessments(
    membership: pl.DataFrame,
    path: Path,
    *,
    observed_at: dt.datetime,
    profile: AssessmentProfile,
) -> pl.DataFrame:
    """Retain observed badges with unknown listing dates.

    Args:
        membership: Current project page IDs, full titles, and pa_class.
        path: Durable recognition destination.
        observed_at: Observation time, never a listing date.
        profile: Selected wiki/project policy for source grade lookup.

    Returns:
        Complete inventory including unknown-date status observations.
    """
    with _locked_inventory(path) as saved:
        known = saved.filter(
            (pl.col("kind") == "quality") & (pl.col("action") == "added"),
        ).select("page_id", "grade")
        selected = (
            membership
            .with_columns(
                profile.expression(
                    "pa_class", "class", preserve_unknown=False
                ).alias("grade"),
            )
            .filter(
                pl.col("grade").is_in(["FA", "FL", "GA", "A", "AL", "Bplus"])
            )
            .join(known, on=["page_id", "grade"], how="anti")
        )
        if selected.is_empty():
            return saved
        badges = _assessment_sources(selected).select(
            "revision_id",
            "talk_page_id",
            "sources",
            "page_id",
            "grade",
            pl.col("full_title").alias("title"),
            pl.lit("quality").alias("kind"),
            pl.lit("added").alias("action"),
            pl.lit("assessment").alias("parameter"),
            pl.lit(None, dtype=pl.Date).alias("date"),
            pl.lit(observed_at).alias("assessment_observed_at"),
        )
        return _merge(path, saved, _prepare(badges, saved))


def _assessment_sources(membership: pl.DataFrame) -> pl.DataFrame:
    """Associate observed badges with their PageAssessments sources.

    Returns:
        Public source links with exact talk IDs when the assessed
        revision matches the selected talk head.
    """
    membership = membership.with_columns(
        *(
            pl.lit(None, dtype=pl.Int64).alias(name)
            for name in (
                "pa_page_revision",
                "page_revision",
                "page_deleted",
                "talk_page_id",
                "talk_revision",
                "talk_deleted",
            )
            if name not in membership.columns
        )
    )
    revision = pl.col("pa_page_revision")
    talk = revision == pl.col("talk_revision")
    subject = revision == pl.col("page_revision")
    hidden = (
        (talk & ((pl.col("talk_deleted").fill_null(1) & 1) != 0))
        | (subject & ((pl.col("page_deleted").fill_null(1) & 1) != 0))
    ).fill_null(value=False)
    return membership.filter(~hidden).with_columns(
        pl.when(talk).then(revision).alias("revision_id"),
        pl.when(talk).then(pl.col("talk_page_id")).alias("talk_page_id"),
        pl
        .when(revision > 0)
        .then(
            pl.concat_list(
                pl.struct(
                    pl
                    .when(talk)
                    .then(pl.lit("Talk:") + pl.col("full_title"))
                    .when(subject)
                    .then(pl.col("full_title"))
                    .otherwise(
                        pl.lit("Special:PermanentLink/")
                        + revision.cast(pl.String)
                    )
                    .alias("title"),
                    revision.alias("revision_id"),
                    (
                        pl.lit("https://zh.wikipedia.org/w/index.php?oldid=")
                        + revision.cast(pl.String)
                    ).alias("url"),
                )
            )
        )
        .alias("sources"),
    )


def apply_lookup(record: dict, result: dict) -> pl.DataFrame:
    """Prepare one verified source-lookup result for durable merging.

    Args:
        record: Existing complete-schema inventory record.
        result: Explicit source fields and safe lookup outcome.

    Returns:
        One typed record with updated field coverage.
    """
    row = dict(record)
    # Date corrections require review; lookups only fill unknown dates.
    if record["date"] is not None:
        result = {
            name: value for name, value in result.items() if name != "date"
        }
    for name in (*_ATTRIBUTION, "date"):
        if result.get(name) is not None:
            row[name] = result[name]
    row["sources"] = record["sources"] + result.get("sources", [])
    row["lookup_state"] = (
        result.get("status") if result.get("status") in _UNKNOWN else "pending"
    )
    row["reason"] = result.get("reason")
    if "lookup_cursor" in result:
        row["lookup_cursor"] = result["lookup_cursor"] or ""
    row["updated_at"] = dt.datetime.now(dt.UTC)
    frame = identities(pl.DataFrame([row], schema=SCHEMA))
    if frame["event_id"].item() != record["event_id"]:
        frame = frame.with_columns(
            pl
            .concat_list("aliases", pl.lit([record["event_id"]]))
            .list.unique()
            .alias("aliases"),
        )
    return _coverage(frame)


def project(events: pl.DataFrame, records: pl.DataFrame) -> pl.DataFrame:
    """Attach durable credits without filtering selected events.

    Args:
        events: Source events with caller-selected scope.
        records: Complete recognition inventory.

    Returns:
        Original events enriched with retained attribution.
    """
    alias_rows = (
        records
        .select(
            pl.col("aliases").alias("event_id"),
            pl.col("date").alias("_resolved_date"),
            pl.col("title").alias("_canonical_title"),
            *_ATTRIBUTION,
        )
        .explode("event_id", empty_as_null=False)
        .drop_nulls("event_id")
    )
    lookup = pl.concat([
        records.select(
            "event_id",
            pl.col("date").alias("_resolved_date"),
            pl.col("title").alias("_canonical_title"),
            *_ATTRIBUTION,
        ),
        alias_rows,
    ]).unique(subset="event_id", keep="first")
    joined = identities(events).join(
        lookup,
        on="event_id",
        how="left",
        suffix="_retained",
        maintain_order="left",
    )
    for name in _ATTRIBUTION:
        if name in events.columns:
            value = pl.coalesce(f"{name}_retained", name)
            if name == "authors":
                value = (
                    pl
                    .when(pl.col(name).list.len() > 0)
                    .then(pl.col(name))
                    .otherwise(pl.col(f"{name}_retained"))
                )
            joined = joined.with_columns(value.alias(name)).drop(
                f"{name}_retained",
            )
    return joined.with_columns(
        pl.coalesce("_resolved_date", "date").alias("date"),
        pl.coalesce("_canonical_title", "title").alias("title"),
    ).drop("event_id", "_resolved_date", "_canonical_title")


def coverage(records: pl.DataFrame) -> dict[str, int]:
    """Count complete records and explicit missing-field coverage.

    Args:
        records: Validated complete project inventory.

    Returns:
        Actual all-time counts, never substituting retry exhaustion.
    """
    result = records.select(
        pl.len().alias("total"),
        *(
            (pl.col("status") == state).sum().alias(label)
            for state, label in (
                ("complete", "completed"),
                ("pending", "pending"),
                ("blocked", "blocked"),
                ("unresolved", "unresolved"),
            )
        ),
        *(
            pl.col(f"{field}_status").is_in(_UNKNOWN).sum().alias(label)
            for field, label in (
                ("date", "missing_dates"),
                ("authors", "missing_authors"),
                ("nominator", "missing_nominators"),
                ("contributors", "missing_contributors"),
                ("nomination", "missing_nomination_links"),
                ("question", "missing_questions"),
            )
        ),
    ).row(0, named=True)
    return {key: int(value) for key, value in result.items()}


def read_events(
    path: Path,
    membership: pl.DataFrame | None = None,
    *,
    required: bool = False,
) -> pl.DataFrame:
    """Read retained event rows without source requests.

    Args:
        path: Durable milestones file.
        membership: Optional current project pages with full titles.
        required: Reject a missing first-use dataset for consumers.

    Returns:
        Saved events with optional current membership scope and titles.

    Raises:
        FileNotFoundError: A required dataset has not been acquired.
    """
    if required and not path.exists():
        raise FileNotFoundError(path)
    events = load(path)
    if membership is not None:
        titles = membership.select(
            "page_id",
            pl.col("full_title").alias("_current_title"),
        ).unique("page_id")
        events = (
            events
            .join(titles, on="page_id", how="inner")
            .with_columns(
                pl.col("_current_title").alias("title"),
            )
            .drop("_current_title")
        )
    return events
