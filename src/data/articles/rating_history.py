"""Retain article/list rating ranges and resumable history in Parquet.

Exact talk/parser keys reuse listing dates across subject edits.
The report store owns locking and atomic generations.
"""

from __future__ import annotations

import datetime as dt
import logging
from functools import lru_cache
from pathlib import Path
from uuid import uuid4

import polars as pl

from data.articles.storage import DEFAULT_ROOT
from data.reports import ReportResult, ReportStore
from data.revisions import RevisionStore

_LOG = logging.getLogger(__name__)
_INVALID = (FileNotFoundError, KeyError, ValueError, pl.exceptions.PolarsError)
STAMP = pl.Datetime("us", "UTC")
KEY = [
    "page_id",
    "talk_page_id",
    "scanned_talk_rev_id",
    "class",
    "parser_version",
    "visibility_version",
]
MEMBER_SCHEMA = {
    "page_id": pl.Int64,
    "talk_page_id": pl.Int64,
    "scanned_talk_rev_id": pl.Int64,
    "class": pl.String,
    "parser_version": pl.String,
    "visibility_version": pl.String,
    "title": pl.String,
    "talk_title": pl.String,
    "observed_at": STAMP,
}
PROGRESS_SCHEMA = {
    "banner_entry_talk_rev_id": pl.Int64,
    "banner_entry_timestamp": STAMP,
    "banner_prior_talk_rev_id": pl.Int64,
    "banner_transition_status": pl.String,
    "reason": pl.String,
    "cursor_revision": pl.Int64,
    "cursor_timestamp": STAMP,
    "expected_revision": pl.Int64,
    "attempted_at": STAMP,
}
ANCHOR_SCHEMA = {
    "anchor_talk_rev_id": pl.Int64,
    "anchor_class": pl.String,
    "anchor_entry_talk_rev_id": pl.Int64,
    "anchor_entry_timestamp": STAMP,
    "anchor_prior_talk_rev_id": pl.Int64,
    "anchor_transition_status": pl.String,
}
PROGRESS_SCHEMA = {**PROGRESS_SCHEMA, **ANCHOR_SCHEMA}
INFERENCE_SCHEMA = {**MEMBER_SCHEMA, **PROGRESS_SCHEMA}
_STORE_ROOT = DEFAULT_ROOT
_KEY = "articles/rating-history/zhwiki-video-games"
_MAX_ROWS = 100_000
_MAX_BYTES = 64 * 1024 * 1024


def _validate(frame: pl.DataFrame) -> None:
    """Reject corrupt identities, chronology and incomplete proof.

    Raises:
        ValueError: Range evidence violates its storage contract.
    """
    if (
        frame.schema != pl.Schema(INFERENCE_SCHEMA)
        or frame.height > _MAX_ROWS
        or frame.estimated_size() > _MAX_BYTES
    ):
        message = "Invalid rating-history schema or size."
        raise ValueError(message)
    if (
        frame["page_id"].n_unique() != frame.height
        or frame.filter(
            pl.col("page_id").is_null()
            | (pl.col("page_id") <= 0)
            | pl.col("class").is_null()
            | ~pl.col("class").is_in([
                "乙",
                "乙级列表",
                "丙",
                "丙级列表",
                "初",
                "列表",
                "小作品",
                "小列表",
                "未评",
            ])
            | pl.col("parser_version").is_null()
            | pl.col("observed_at").is_null()
            | pl.col("title").is_null()
            | ~pl.col("title").str.len_bytes().is_between(1, 4096)
            | (pl.col("parser_version").str.len_bytes() == 0)
            | (
                ~pl.col("visibility_version").str.contains(r"^[0-9a-f]{32}$")
            ).fill_null(value=False)
            | (pl.col("talk_page_id") <= 0)
            | (pl.col("scanned_talk_rev_id") <= 0)
            | (pl.col("banner_entry_talk_rev_id") <= 0)
            | (pl.col("banner_prior_talk_rev_id") <= 0)
            | (
                pl.col("banner_prior_talk_rev_id")
                >= pl.col("banner_entry_talk_rev_id")
            )
            | (
                pl.col("banner_entry_talk_rev_id")
                > pl.col("scanned_talk_rev_id")
            )
            | (
                ~pl.col("banner_transition_status").is_in([
                    "proven",
                    "partial",
                    "unavailable",
                ])
            ).fill_null(value=False)
            | (
                (pl.col("reason") == "earliest_visible")
                & (
                    pl.col("expected_revision").ne(0).fill_null(value=True)
                    | pl.col("banner_entry_talk_rev_id").is_null()
                )
            )
            | (pl.col("banner_entry_timestamp") > pl.col("observed_at"))
            | (
                pl.col("banner_entry_talk_rev_id").is_null()
                != pl.col("banner_entry_timestamp").is_null()
            )
            | (
                (pl.col("banner_transition_status") == "proven")
                & (
                    pl.col("banner_entry_talk_rev_id").is_null()
                    | pl.col("banner_prior_talk_rev_id").is_null()
                )
            )
            | (pl.col("anchor_talk_rev_id") <= 0)
            | (pl.col("anchor_entry_talk_rev_id") <= 0)
            | (
                pl.col("anchor_entry_talk_rev_id")
                > pl.col("anchor_talk_rev_id")
            )
            | (pl.col("anchor_talk_rev_id") >= pl.col("scanned_talk_rev_id"))
            | (
                pl.col("anchor_talk_rev_id").is_not_null()
                & pl.any_horizontal(
                    pl.col(
                        "anchor_class",
                        "anchor_entry_talk_rev_id",
                        "anchor_entry_timestamp",
                        "anchor_transition_status",
                    ).is_null(),
                )
            ),
        ).height
    ):
        message = "Invalid rating-history identity or proof boundary."
        raise ValueError(message)


def _read(store: ReportStore, *, previous: bool = False) -> pl.DataFrame:
    """Read a validated generation or first-use empty state.

    Returns:
        Current talk-range facts with resumable cursors.
    """
    bundle = store.read(_KEY, previous=previous, locked=True)
    frame = (
        bundle.tables["inference"]
        if bundle
        else pl.DataFrame(schema=INFERENCE_SCHEMA)
    )
    _validate(frame)
    return frame


@lru_cache(maxsize=2)
def _cached_frame(root: Path, _identity: tuple) -> pl.DataFrame:
    """Reuse the immutable inference frame for one selector identity.

    Returns:
        The validated table under the caller's rating-history lock.
    """
    return _read(ReportStore(root))


def _retained_frame(store: ReportStore) -> pl.DataFrame:
    """Read current evidence under the same lock used at publication.

    Returns:
        Current validated inference rows.
    """
    identity = store.current_identity(
        _KEY, "inference.parquet", "manifest.json"
    )
    return _cached_frame(store.root, identity)


def load(runtime: Path = Path()) -> dict[str, pl.DataFrame]:
    """Read saved range facts without source requests.

    Args:
        runtime: Runtime root containing the established report store.

    Returns:
        Validated inference table, or typed first-use emptiness.
    """
    store = ReportStore(runtime / _STORE_ROOT)
    with store.locked(_KEY):
        frame = _retained_frame(store)
    versions = RevisionStore.for_wiki(
        runtime,
        "zhwiki",
    ).talk_visibility_versions()
    return {
        "inference": frame
        .join(
            versions.rename({"visibility_version": "_availability"}),
            on="talk_page_id",
            how="left",
            validate="m:1",
        )
        .filter(
            pl.col("visibility_version").eq_missing(pl.col("_availability")),
        )
        .drop("_availability"),
    }


def _baseline(
    store: ReportStore,
    members: pl.DataFrame | None,
) -> tuple[pl.DataFrame, bool]:
    """Recover an invalid proof generation when given a source cohort.

    Returns:
        Current or previously verified proofs and the need to republish.

    Raises:
        ValueError: A damaged selection requires a fresh cohort.
    """
    try:
        return _retained_frame(store), False
    except _INVALID as error:
        if members is None:
            message = "Repairing damaged rating proofs needs a fresh cohort."
            raise ValueError(message) from error
        _LOG.warning("Rebuilding damaged rating proofs from verified sources.")
    try:
        return _read(store, previous=True), True
    except _INVALID:
        _LOG.warning("Rating history has no verified predecessor.")
        return pl.DataFrame(schema=INFERENCE_SCHEMA), True


def _cohort(frame: pl.DataFrame, members: pl.DataFrame) -> pl.DataFrame:
    """Reconcile projected members with saved proofs and cursors.

    Returns:
        Prior proofs for unchanged talks, anchors for new heads and
        unchecked rows for all other changed dependencies.

    Raises:
        ValueError: The base observation predates a stored cohort.
    """
    previous = frame.select(
        "page_id",
        *(
            pl.col(name).alias(f"old_{name}")
            for name in INFERENCE_SCHEMA
            if name != "page_id"
        ),
    )
    joined = members.join(
        previous,
        on="page_id",
        how="left",
        validate="1:1",
    )
    if joined.filter(
        pl.col("old_observed_at") > pl.col("observed_at"),
    ).height:
        message = "An older snapshot cannot replace current ratings."
        raise ValueError(message)
    complete = (pl.col("old_banner_transition_status") == "proven") | (
        pl.col("old_reason") == "earliest_visible"
    )
    parser_matches = pl.col("parser_version") == pl.col(
        "old_parser_version",
    )
    exact = parser_matches & pl.all_horizontal(
        pl.col(name).eq_missing(pl.col(f"old_{name}"))
        for name in KEY
        if name not in {"page_id", "parser_version"}
    )
    # Implicit List diagnostics depend on the article title.
    exact &= (pl.col("class") != "列表") | pl.col("title").eq_missing(
        pl.col("old_title")
    )
    context = (
        pl.col("talk_page_id").is_not_null()
        & pl.col("talk_page_id").eq(pl.col("old_talk_page_id"))
        & pl.col("visibility_version").eq_missing(
            pl.col("old_visibility_version"),
        )
        & parser_matches
        & (pl.col("scanned_talk_rev_id") > pl.col("old_scanned_talk_rev_id"))
    )
    anchor_fields = {
        "anchor_talk_rev_id": "scanned_talk_rev_id",
        "anchor_class": "class",
        "anchor_entry_talk_rev_id": "banner_entry_talk_rev_id",
        "anchor_entry_timestamp": "banner_entry_timestamp",
        "anchor_prior_talk_rev_id": "banner_prior_talk_rev_id",
        "anchor_transition_status": "banner_transition_status",
    }
    updates = []
    for name in PROGRESS_SCHEMA:
        expression = pl.when(exact).then(pl.col(f"old_{name}"))
        if name in anchor_fields:
            expression = (
                expression
                .when(context & complete)
                .then(
                    pl.col(f"old_{anchor_fields[name]}"),
                )
                .when(context)
                .then(pl.col(f"old_{name}"))
            )
        updates.append(expression.otherwise(None).alias(name))
    current = (
        joined
        .with_columns(
            *updates,
            pl
            .when(
                exact
                & pl.col("title").eq_missing(pl.col("old_title"))
                & pl.col("talk_title").eq_missing(
                    pl.col("old_talk_title"),
                ),
            )
            .then(pl.col("old_observed_at"))
            .otherwise(pl.col("observed_at"))
            .alias("observed_at"),
        )
        .select(list(INFERENCE_SCHEMA))
        .cast(pl.Schema(INFERENCE_SCHEMA))
    )
    return pl.concat([
        frame.join(
            members.select("page_id"),
            on="page_id",
            how="anti",
        ),
        current,
    ])


def checkpoint(
    runtime: Path,
    *,
    members: pl.DataFrame | None = None,
    update: pl.DataFrame | None = None,
    persist: bool = True,
) -> pl.DataFrame:
    """Atomically retain the cohort or one bounded history attempt.

    Args:
        runtime: Runtime owner for the report store.
        members: Current article/list cohort, or none to retain it.
        update: Partial or completed progress for one exact member.
        persist: Publish changes, or prepare the in-memory scan cohort.

    Returns:
        Complete selected range state after validation.

    Raises:
        ValueError: A stale attempt was supplied.
    """
    store = ReportStore(runtime / _STORE_ROOT)
    with store.locked(_KEY):
        previous_frame, repairing = _baseline(store, members)
        frame = previous_frame
        if members is not None:
            frame = _cohort(frame, members)
        if update is not None:
            update_key = [*KEY, "title", "talk_title"]
            if update.join(
                frame.select(update_key),
                on=update_key,
                how="anti",
                nulls_equal=True,
            ).height:
                message = (
                    "Rating history progress no longer matches its cohort."
                )
                raise ValueError(message)
            frame = pl.concat([
                frame.join(update.select("page_id"), on="page_id", how="anti"),
                update,
            ])
        frame = frame.sort("page_id")
        _validate(frame)
        unchanged = not repairing and frame.equals(previous_frame)
        if not persist or unchanged:
            return frame
        store.write(
            _KEY,
            ReportResult(family="rating-history", tables={"inference": frame}),
            "",
            run_id=uuid4().hex,
            started_at=dt.datetime.now(dt.UTC),
            target={"site": "zhwiki", "title": "Article/list rating history"},
            locked=True,
            repair_invalid=repairing,
        )
        return frame
