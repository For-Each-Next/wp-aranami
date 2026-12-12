"""Advance Article Statistics in bounded maintenance slices."""

from __future__ import annotations

import datetime as dt
import logging
import subprocess  # ruff: ignore[suspicious-subprocess-import] - Catch errors from the bounded local worker.
from typing import TYPE_CHECKING

lazy import polars as pl

from shared.support.files import atomic_json, read_json_object
from shared.support.timestamps import parse_utc_timestamp
from shared.toolforge.jobs import (
    ARTICLE_ASSESSMENT_HISTORY,
    PROJECT_HOURLY,
)
from shared.toolforge.state import (
    STATE_DIRECTORY,
    completed,
    fetch_outcome,
    hour,
)
lazy from data.articles import (
    assessment_history,
    current_authorship,
    current_quality,
    quality_analysis,
    rating_history,
)
lazy from data.articles.authorship_store import complete_contributor_evidence
lazy from runtime.backfills.quality_analysis import (
    refresh_assessment_histories,
)
lazy from runtime.services.lifecycle import enabled
lazy from runtime.services.workloads import collect_article_inputs

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

_LOGGER = logging.getLogger(__name__)
_PENDING_DATE_STATES = {"pending", "in_progress", "awaiting_update"}
_RECEIPT = STATE_DIRECTORY / "article-statistics-coverage.json"
_RECEIPT_BYTES = 2048
_FIRST_MINUTE = 2
_DEADLINE_MINUTE = 58
_AUTHORSHIP = "quality-authorship"
_WORK = (
    ("quality-analysis", ("prose_unchecked",)),
    (ARTICLE_ASSESSMENT_HISTORY, ("strip_unchecked",)),
    (_AUTHORSHIP, ("unchecked", "history_unchecked", "editors_unchecked")),
)
_GROUPS = tuple(name for name, _pending in _WORK)


def _contributor_coverage(
    tables: dict[str, pl.DataFrame],
    articles: pl.DataFrame | None = None,
) -> dict[str, int]:
    """Compare saved credit and public history to current heads.

    Returns:
        Coverage and pending counts for credit and public history.
    """
    targets = (
        articles.select(
            "page_id",
            pl.col("article_revision_id").alias("revision_id"),
        )
        if articles is not None
        else tables["targets"].select(current_authorship.KEY)
    )
    missing = targets.join(
        complete_contributor_evidence(tables["evidence"]).select(
            current_authorship.KEY,
        ),
        on=current_authorship.KEY,
        how="anti",
    )
    unchecked = missing.join(
        tables["attempts"].select(current_authorship.KEY),
        on=current_authorship.KEY,
        how="anti",
    )
    editor_targets = (
        targets
        if articles is not None
        else tables["targets"]
        .filter(pl.col("grade").is_in(quality_analysis.GRADES))
        .select(current_authorship.KEY)
    )
    editor_missing = editor_targets.join(
        tables["editors"].select(current_authorship.KEY),
        on=current_authorship.KEY,
        how="anti",
    )
    editor_unavailable = editor_missing.join(
        tables["editor_attempts"]
        .filter(pl.col("unavailable"))
        .select(current_authorship.KEY),
        on=current_authorship.KEY,
        how="semi",
    ).height
    return {
        "targets": targets.height,
        "attributed": targets.height - missing.height,
        "unchecked": unchecked.height,
        "editors_covered": editor_targets.height - editor_missing.height,
        "editors_unavailable": editor_unavailable,
        "editors_unchecked": editor_missing.height - editor_unavailable,
    }


def authorship_coverage(runtime: Path) -> dict[str, int]:
    """Measure retained attribution and bounded rating-date coverage.

    Returns:
        Counts of eligible, covered and unchecked saved targets.
    """
    histories = rating_history.load(runtime)["inference"].filter(
        pl.col("talk_page_id").is_not_null()
        & pl.col("scanned_talk_rev_id").is_not_null(),
    )
    pending_history = histories.filter(
        (pl.col("banner_transition_status") != "proven").fill_null(value=True)
        & ~pl
        .col("reason")
        .is_in({
            "earliest_visible",
            "cohort_mismatch",
            "unknown_interval",
            "history_gap",
        })
        .fill_null(value=False),
    )
    return {
        **_contributor_coverage(
            current_authorship.load(runtime, include_editor_attempts=True),
        ),
        "history_targets": histories.height,
        "history_unchecked": pending_history.height,
    }


def _backfill_coverage(
    runtime: Path,
) -> tuple[dict[str, int], dt.datetime | None]:
    """Count evidence for the current article and talk revisions.

    Returns:
        The backlog and its membership observation time. Unavailable
        observations count as checked without adding a measurement.
    """
    articles = quality_analysis.load_articles(runtime)
    observed = articles["observed_at"].max()
    tables = current_authorship.load(runtime, include_editor_attempts=True)
    dated, _clock, missing_dates = current_quality.project_assessment_dates(
        articles,
        tables["members"],
        runtime,
    )
    talk_keys = assessment_history.BACKFILL_KEY
    talks = articles.select(talk_keys).filter(
        pl.all_horizontal(pl.col(*talk_keys) > 0),
    )
    checked = (
        assessment_history
        .load_backfill(runtime)
        .filter(
            pl.col("parser_checked_at") >= hour(observed)
            if observed is not None
            else pl.lit(value=False),
        )
        .join(talks, on=talk_keys, how="semi")
    )
    # Reviewed grades use official dates. A checked talk with no such
    # source record has no date to backfill.
    reviewed = articles.filter(
        pl.col("grade").is_in(quality_analysis.QUALITY_GRADES),
    ).join(checked.select("page_id"), on="page_id", how="semi")
    reviewed_ids = {str(page_id) for page_id in reviewed["page_id"]}
    return {
        **_contributor_coverage(tables, articles),
        "prose_targets": articles.height,
        "prose_measured": articles["prose_characters"].count(),
        "prose_unchecked": articles.filter(
            pl.col("prose_characters").is_null()
            & pl.col("attempted_at").is_null(),
        ).height,
        "history_targets": articles.height,
        "history_dated": dated["listed_date"].count(),
        "history_unchecked": sum(
            state in _PENDING_DATE_STATES
            and not (state == "pending" and page_id in reviewed_ids)
            for page_id, state in missing_dates.items()
        ),
        "strip_targets": talks.height,
        "strip_charted": checked["charted"].sum(),
        "strip_unchecked": talks.height - checked.height,
    }, observed


def _measure_coverage(
    runtime: Path,
) -> tuple[dict[str, int], dt.datetime | None]:
    """Read saved evidence and log a recoverable coverage failure.

    Returns:
        Coverage and the article observation time, or empty coverage
        when the datasets are temporarily unavailable.
    """
    try:
        return _backfill_coverage(runtime)
    except OSError, ValueError, pl.exceptions.PolarsError:
        _LOGGER.exception("Article Statistics coverage will retry.")
        return {}, None


def _read_receipt(runtime: Path) -> dict[str, object]:
    """Read the last bounded coverage and rotation checkpoint.

    Returns:
        Saved state, or an empty object when the file is unavailable.
    """
    try:
        return read_json_object(runtime / _RECEIPT, _RECEIPT_BYTES)
    except OSError, ValueError, RecursionError:
        return {}


def _counts_checked(
    coverage: Mapping[str, object],
    keys: tuple[str, ...],
) -> bool:
    """Recognize explicit integer zeroes for a group's pending counts.

    Returns:
        Whether all of the requested counts have been checked.
    """
    return all(
        type(count) is int and count == 0
        for count in (coverage.get(key) for key in keys)
    )


def _coverage_complete(coverage: Mapping[str, object]) -> bool:
    """Check all pending counts for a nonempty article cohort.

    Returns:
        Whether the saved counts qualify as a completed backfill.
    """
    targets = coverage.get("prose_targets")
    return (
        type(targets) is int
        and targets > 0
        and all(_counts_checked(coverage, keys) for _name, keys in _WORK)
    )


def _cohort_current(
    observed: dt.datetime | None,
    cycle: dt.datetime,
    now: dt.datetime,
) -> bool:
    """Check that the saved cohort belongs to the selected UTC hour.

    Returns:
        Whether the cohort can be used for current coverage decisions.
    """
    return (
        observed is not None
        and cycle <= observed <= now
        and cycle == hour(now)
    )


def _receipt_complete(receipt: Mapping[str, object]) -> bool:
    """Validate completion evidence from either backfill entry point.

    Returns:
        Whether the saved receipt confirms that the backlog was checked.
    """
    now = parse_utc_timestamp(receipt.get("observed_at"))
    if (
        receipt.get("done") is not True
        or now is None
        or not _coverage_complete(receipt)
    ):
        return False
    if "cycle" not in receipt and "cohort_observed_at" not in receipt:
        return True
    cycle = parse_utc_timestamp(receipt.get("cycle"))
    observed = parse_utc_timestamp(receipt.get("cohort_observed_at"))
    return cycle is not None and _cohort_current(observed, cycle, now)


def backfill_complete(runtime: Path, cycle: dt.datetime | None = None) -> bool:
    """Check whether maintenance has finished the requested work.

    Args:
        runtime: Root containing the coverage receipt.
        cycle: UTC hour of the current contributor refresh, if required.

    Returns:
        Whether the initial backlog and any requested hourly refresh are
        checked. Older receipts still certify the initial pass.
    """
    receipt = _read_receipt(runtime)
    return _receipt_complete(receipt) and (
        cycle is None or receipt.get("authorship_cycle") == cycle.isoformat()
    )


def _next_group(
    coverage: Mapping[str, object],
    previous: object,
    *,
    authorship_due: bool = False,
) -> str | None:
    """Select pending work in cyclic order after the preceding group.

    Returns:
        The next group with pending or unknown counts, if any.
    """
    offset = _GROUPS.index(previous) + 1 if previous in _GROUPS else 0
    return next(
        (
            name
            for name, pending in _WORK[offset:] + _WORK[:offset]
            if (name == _AUTHORSHIP and authorship_due)
            or not _counts_checked(coverage, pending)
        ),
        None,
    )


def _collect_group(name: str) -> bool:
    """Advance one bounded worker while allowing failures to retry.

    Returns:
        Whether the worker exited successfully.
    """
    try:
        if name == ARTICLE_ASSESSMENT_HISTORY:
            refresh_assessment_histories()
        else:
            collect_article_inputs(name)
    except OSError, subprocess.SubprocessError:
        _LOGGER.exception("Article Statistics %s will retry.", name)
        return False
    return True


def _inputs_ready(runtime: Path, cycle: dt.datetime) -> bool:
    """Confirm current project observations and an idle hourly fetch.

    Returns:
        Whether the committed sources are ready for backfill.
    """
    project_ready = completed(runtime, f"fetch-{PROJECT_HOURLY}", cycle)
    return project_ready and fetch_outcome(runtime, cycle) in {
        "succeeded",
        "failed",
    }


def advance(runtime: Path, cycle: dt.datetime) -> None:
    """Advance one Article Statistics group under the caller's lease.

    Use current coverage to skip checked initial groups. Give current
    authorship one bounded slice each hour even after initial coverage.
    Measuring afterward keeps the coverage reader's work outside the
    nested worker's lifetime.

    Args:
        runtime: Runtime root and worker's current directory.
        cycle: UTC hour of committed foreground project inputs.
    """
    now = dt.datetime.now(dt.UTC)
    if (
        cycle != hour(now)
        or not _FIRST_MINUTE <= now.minute < _DEADLINE_MINUTE
        or not enabled(runtime)
        or not _inputs_ready(runtime, cycle)
    ):
        return
    receipt = _read_receipt(runtime)
    cycle_stamp = cycle.isoformat()
    authorship_cycle = receipt.get("authorship_cycle")
    authorship_due = authorship_cycle != cycle_stamp
    if _receipt_complete(receipt):
        if authorship_due and _collect_group(_AUTHORSHIP):
            atomic_json(
                runtime / _RECEIPT,
                {
                    **receipt,
                    "authorship_cycle": cycle_stamp,
                    "next_group": None,
                },
                max_bytes=_RECEIPT_BYTES,
            )
        return
    observed = parse_utc_timestamp(receipt.get("cohort_observed_at"))
    current = receipt.get("cycle") == cycle_stamp and _cohort_current(
        observed,
        cycle,
        now,
    )
    group = (
        None
        if receipt.get("done") is True
        else _next_group(
            receipt if current else {},
            receipt.get("group"),
            authorship_due=authorship_due,
        )
    )
    success = group is None or _collect_group(group)
    if success and group == _AUTHORSHIP:
        authorship_cycle = cycle_stamp
    coverage, observed = _measure_coverage(runtime)
    now = dt.datetime.now(dt.UTC)
    current = _cohort_current(observed, cycle, now)
    done = success and current and _coverage_complete(coverage)
    _LOGGER.info("Article Statistics backfill: %s", coverage)
    atomic_json(
        runtime / _RECEIPT,
        {
            **coverage,
            "done": done,
            "observed_at": now.isoformat(),
            "cohort_observed_at": observed.isoformat() if observed else None,
            "cycle": cycle_stamp,
            "authorship_cycle": authorship_cycle,
            "group": group,
            "next_group": _next_group(
                coverage if current else {},
                group,
                authorship_due=authorship_cycle != cycle_stamp,
            ),
        },
        max_bytes=_RECEIPT_BYTES,
    )
