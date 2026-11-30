"""Read and write the shared UTC checkpoints for Toolforge workloads."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from shared.config import (
    ARTICLE_HISTORY_HOURS,
    ARTICLE_REFRESH_MINUTES,
    PAGEVIEWS_START_HOUR,
)
from shared.support.files import atomic_json, read_json_object
from shared.support.timestamps import parse_aware_timestamp

STATE_DIRECTORY = Path("state/toolforge-jobs")
ACTIVE_PATH = STATE_DIRECTORY / "active"
GROUPED_PATH = STATE_DIRECTORY / "grouped"
SCHEDULES_PATH = STATE_DIRECTORY / "schedules.json"
QUERY_SERVICE_PATH = STATE_DIRECTORY / "query-service"
HOURLY_ACTIVE = "hourly-active"
MAINTENANCE_AUDIT_MINUTE = 38
MAINTENANCE_DEADLINE_MINUTE = 58
_ARTICLE_HANDOFF = dt.timedelta(seconds=5)
_ARTICLE_OUTPUT_WINDOW = dt.timedelta(seconds=30)
_RECEIPT_BYTES = 512


def hour(instant: dt.datetime) -> dt.datetime:
    """Return the start of the selected UTC hour."""
    return instant.replace(minute=0, second=0, microsecond=0)


def midnight(instant: dt.datetime) -> dt.datetime:
    """Return the start of the selected UTC day."""
    return hour(instant).replace(hour=0)


def pageviews_cycle(instant: dt.datetime) -> dt.datetime:
    """Return the most recent daily Pageviews launch boundary.

    Returns:
        The UTC cycle shared by the initial launch and hourly retries.
    """
    current = hour(instant.astimezone(dt.UTC))
    start = current.replace(hour=PAGEVIEWS_START_HOUR)
    return start if current >= start else start - dt.timedelta(days=1)


def article_data_cycle(instant: dt.datetime) -> dt.datetime:
    """Return the most recent five-minute article refresh boundary."""
    current = instant.astimezone(dt.UTC)
    return current.replace(
        minute=current.minute
        // ARTICLE_REFRESH_MINUTES
        * ARTICLE_REFRESH_MINUTES,
        second=0,
        microsecond=0,
    )


def article_data_deadline(cycle: dt.datetime) -> dt.datetime:
    """Leave time to release the writer before the next poll.

    Returns:
        The UTC cutoff for the selected refresh.
    """
    deadline = cycle + dt.timedelta(minutes=ARTICLE_REFRESH_MINUTES)
    if deadline.hour == 0 and deadline.minute == 0:
        deadline -= dt.timedelta(minutes=1)
    return deadline - _ARTICLE_HANDOFF


def article_source_deadline(cycle: dt.datetime) -> dt.datetime:
    """Reserve a separate window for the saved web projection.

    Returns:
        The UTC cutoff for live source collection.
    """
    return article_data_deadline(cycle) - _ARTICLE_OUTPUT_WINDOW


def article_backfill_deadline(now: dt.datetime) -> dt.datetime:
    """Leave time for the next article poll and maintenance audit.

    Returns:
        The UTC cutoff for the current maintenance slice.
    """
    now = now.astimezone(dt.UTC)
    audit = hour(now).replace(minute=MAINTENANCE_AUDIT_MINUTE)
    boundary = (
        audit
        if now < audit
        else audit.replace(minute=MAINTENANCE_DEADLINE_MINUTE)
    )
    return min(
        article_data_deadline(article_data_cycle(now)),
        boundary - _ARTICLE_HANDOFF,
    )


def article_history_cycle(instant: dt.datetime) -> dt.datetime:
    """Return the latest 11:00 or 23:00 UTC history sweep boundary."""
    current = instant.astimezone(dt.UTC)
    early, late = (
        midnight(current).replace(hour=h) for h in ARTICLE_HISTORY_HOURS
    )
    if current >= late:
        return late
    return early if current >= early else late - dt.timedelta(days=1)


def workload_receipt_path(runtime: Path, name: str) -> Path:
    """Locate a configured Toolforge workload's receipt.

    Returns:
        The path retained under the shared runtime state.
    """
    return runtime / STATE_DIRECTORY / f"{name}.json"


def completed(
    runtime: Path,
    name: str,
    cycle: dt.datetime,
    *,
    through: dt.datetime | None = None,
) -> bool:
    """Check for a successful workload receipt.

    Args:
        runtime: Root containing the saved workload receipts.
        name: Workload receipt name.
        cycle: Expected checkpoint or earliest acceptable success.
        through: Allow a saved success through this UTC hour. Used by
            Pageviews to accept its previous per-hour receipts.

    Returns:
        Whether the workload completed this UTC cycle.
    """
    try:
        receipt = read_json_object(
            workload_receipt_path(runtime, name),
            _RECEIPT_BYTES,
        )
    except OSError, ValueError:
        return False
    if through is None:
        return receipt == {"cycle": cycle.isoformat()}
    if set(receipt) != {"cycle"}:
        return False
    observed = parse_aware_timestamp(receipt["cycle"])
    return observed is not None and cycle <= observed <= through


def pageviews_completed_until(
    runtime: Path, now: dt.datetime
) -> dt.datetime | None:
    """Return the next boundary after a completed Pageviews cycle."""
    start = pageviews_cycle(now)
    if completed(
        runtime, "pageviews", start, through=hour(now.astimezone(dt.UTC))
    ):
        return start + dt.timedelta(days=1)
    return None


def record_completion(runtime: Path, name: str, cycle: dt.datetime) -> None:
    """Publish a workload checkpoint after its data commits."""
    atomic_json(
        workload_receipt_path(runtime, name),
        {"cycle": cycle.isoformat()},
        max_bytes=_RECEIPT_BYTES,
    )


def fetch_outcome(runtime: Path, cycle: dt.datetime) -> str | None:
    """Read the fetch job's status for the requested hour.

    Returns:
        The last recorded outcome, or none if the hour is unknown.
    """
    try:
        value = read_json_object(
            runtime / STATE_DIRECTORY / "fetch-status.json",
            _RECEIPT_BYTES,
        )
    except OSError, ValueError:
        return None
    outcome = value.get("outcome")
    if value.get("cycle") == cycle.isoformat() and outcome in {
        "running",
        "succeeded",
        "failed",
    }:
        return outcome
    return None


def record_fetch(runtime: Path, cycle: dt.datetime, outcome: str) -> None:
    """Atomically report the phase that consumers wait for."""
    atomic_json(
        runtime / STATE_DIRECTORY / "fetch-status.json",
        {"cycle": cycle.isoformat(), "outcome": outcome},
        max_bytes=_RECEIPT_BYTES,
    )
