"""Audit saved data and advance idle Article Statistics backfill."""

from __future__ import annotations

import datetime as dt
import json
import logging
import subprocess  # ruff: ignore[suspicious-subprocess-import] - Handle bounded worker failures.
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING

from apscheduler.triggers.cron import CronTrigger
lazy from polars.exceptions import PolarsError

from data.collection_leases import collection_lease
from data.project_revision_database import database_name
from data.runtime.logs import open_run_log
from runtime.services.lifecycle import enabled, run_clock, run_worker
from shared.config import ARTICLE_REFRESH_MINUTES, PROJECT_DATA_SCOPES
from shared.support.files import atomic_json, read_json_object
from shared.support.resources import container_memory_limit
from shared.toolforge.jobs import (
    ARTICLE_STATISTICS,
    DATA_FETCH,
    MAINTENANCE,
    MAINTENANCE_MEMORY,
    PROJECT_HOURLY,
    PROJECT_REVISIONS,
    PROJECT_SNAPSHOT,
    REPORT_UPDATE,
    TALK_REVISIONS,
    job_name,
)
from shared.toolforge.state import (
    MAINTENANCE_AUDIT_MINUTE,
    MAINTENANCE_DEADLINE_MINUTE,
    STATE_DIRECTORY,
    article_backfill_deadline,
    completed,
    fetch_outcome,
    hour,
    midnight,
    record_completion,
)
lazy from data.articles.quality_analysis import load_articles
lazy from data.project_data import ACTIVATION_DATE, read_snapshot
lazy from data.website import read_dashboard, read_timestamp
lazy from runtime.backfills.article_statistics import (
    authorship_coverage,
    backfill_complete,
)
lazy from runtime.fetch import talk_revisions
lazy from runtime.fetch.website import DEFAULT_OUTPUT

if TYPE_CHECKING:
    from threading import Event

    from apscheduler.schedulers.background import BackgroundScheduler

_LOGGER = logging.getLogger(__name__)
_DAYS = 7
_AUDIT = STATE_DIRECTORY / "completeness.json"
_AUDIT_BYTES = 16 * 1024
_ARCHIVE_MINUTE = 8
_AUDIT_SECONDS = 180
_BACKFILL_MIN_SECONDS = 60
_REVISION_WORKER_SECONDS = 55
_WORKER_LOCK = Lock()
_ARCHIVE_RECEIPT = f"fetch-{TALK_REVISIONS}"
_ARCHIVE_LEASE = f"{TALK_REVISIONS}-service"


def pending_repairs(runtime: Path, now: dt.datetime) -> dict[str, dt.datetime]:
    """Read unresolved requests from the latest complete audit.

    Returns:
        Known repair workloads keyed to the audit's observation time.
        Snapshot repairs expire at the end of the audited UTC day.
    """
    try:
        audit_record = read_json_object(runtime / _AUDIT, _AUDIT_BYTES)
    except OSError, ValueError, RecursionError:
        return {}
    observed = read_timestamp(audit_record.get("observed_at"))
    requests = audit_record.get("repair_requests")
    if observed is None or observed > now or not isinstance(requests, list):
        return {}
    return {
        name: observed
        for name in (PROJECT_SNAPSHOT, "website")
        if name in requests
        and (name != PROJECT_SNAPSHOT or observed.date() == now.date())
        and not completed(runtime, f"repair-{name}", observed)
    }


def _snapshot_gaps(runtime: Path, now: dt.datetime) -> list[dict[str, str]]:
    """Check the recent daily snapshots against their storage contracts.

    Returns:
        A record for each missing, invalid or unreadable snapshot.
    """
    missing = []
    for language, project in PROJECT_DATA_SCOPES:
        for offset in range(_DAYS):
            boundary = now.date() - dt.timedelta(days=offset)
            if boundary < ACTIVATION_DATE:
                continue
            try:
                snapshot = read_snapshot(
                    f"{language}wiki",
                    project,
                    boundary,
                    runtime=runtime,
                )
            except FileNotFoundError:
                status = "missing"
            except OSError:
                status = "unreadable"
            except ValueError, PolarsError:
                status = "invalid"
            else:
                status = "missing" if snapshot is None else None
            if status is not None:
                missing.append({
                    "wiki": f"{language}wiki",
                    "project": project,
                    "date": (boundary - dt.timedelta(days=1)).isoformat(),
                    "status": status,
                })
    return missing


def audit(runtime: Path, now: dt.datetime) -> dict:
    """Audit committed data coverage and freshness.

    Returns:
        Data gaps, invalid observations and safe repairs for the hub.
    """
    missing = _snapshot_gaps(runtime, now)
    repairs = []
    previous_day = (now.date() - dt.timedelta(days=1)).isoformat()
    if any(
        item["date"] == previous_day
        and item["status"] in {"missing", "invalid"}
        for item in missing
    ):
        repairs.append(PROJECT_SNAPSHOT)
    website = {}
    invalid = []
    try:
        website = read_dashboard(runtime / DEFAULT_OUTPUT)
    except FileNotFoundError:
        repairs.append("website")
    except OSError:
        invalid.append({"dataset": "dashboard", "status": "unreadable"})
    except ValueError, PolarsError, RecursionError:
        invalid.append({"dataset": "dashboard", "status": "invalid"})
        repairs.append("website")
    coverage = {}
    try:
        coverage.update(authorship_coverage(runtime))
    except OSError, ValueError, KeyError, PolarsError:
        invalid.append({"dataset": "article-evidence", "status": "invalid"})
    try:
        articles = load_articles(runtime)
        coverage.update(
            prose_targets=articles.height,
            prose_measured=articles["prose_characters"].count(),
        )
    except OSError, ValueError, KeyError, PolarsError:
        invalid.append({"dataset": "quality-analysis", "status": "invalid"})
    previous = hour(now) - dt.timedelta(hours=1)
    return {
        "observed_at": now.isoformat(timespec="seconds"),
        "previous_hour": previous.isoformat(),
        "services": {
            PROJECT_SNAPSHOT: completed(
                runtime,
                PROJECT_SNAPSHOT,
                midnight(now),
            ),
            **{
                name: completed(runtime, name, hour(now))
                or completed(runtime, name, previous)
                for name in (DATA_FETCH, REPORT_UPDATE)
            },
        },
        "snapshot_gaps": missing,
        "invalid_datasets": invalid,
        "repair_requests": repairs,
        "website_updated_at": website.get("updated_at"),
        "website_reports": website.get("reports", {}),
        "article_statistics": coverage,
    }


def write_audit(runtime: Path, now: dt.datetime) -> None:
    """Commit a complete audit under the caller's audit lease."""
    result = audit(runtime, now)
    atomic_json(runtime / _AUDIT, result, max_bytes=_AUDIT_BYTES)
    print(json.dumps(result, ensure_ascii=False, indent=2))  # ruff: ignore[print]


def _run_due(stopped: Event) -> None:
    """Audit saved data while leaving revision updates to the hub."""
    with _WORKER_LOCK:
        runtime = Path.cwd()
        now = dt.datetime.now(dt.UTC)
        if (
            stopped.is_set()
            or not enabled(runtime)
            or not (
                MAINTENANCE_AUDIT_MINUTE
                <= now.minute
                < MAINTENANCE_DEADLINE_MINUTE
            )
        ):
            return
        cycle = hour(now)
        if completed(runtime, MAINTENANCE, cycle):
            return
        remaining = (
            cycle.replace(minute=MAINTENANCE_DEADLINE_MINUTE) - now
        ).total_seconds()
        try:
            run_worker(
                "audit",
                MAINTENANCE,
                cycle,
                min(_AUDIT_SECONDS, remaining),
            )
            record_completion(runtime, MAINTENANCE, cycle)
        except OSError, subprocess.SubprocessError:
            _LOGGER.exception("The completeness audit will retry.")


def _run_backfill(stopped: Event) -> None:
    """Advance revision batches and statistics in a free window."""
    if not _WORKER_LOCK.acquire(blocking=False):
        return
    try:
        runtime = Path.cwd()
        now = dt.datetime.now(dt.UTC)
        if (
            stopped.is_set()
            or not enabled(runtime)
            or not (_ARCHIVE_MINUTE < now.minute < MAINTENANCE_DEADLINE_MINUTE)
            or now.minute == MAINTENANCE_AUDIT_MINUTE
            or now.minute % ARTICLE_REFRESH_MINUTES == 0
        ):
            return
        cycle = hour(now)
        deadline = article_backfill_deadline(now)
        statistics_pending = (
            completed(runtime, f"fetch-{PROJECT_HOURLY}", cycle)
            and fetch_outcome(runtime, cycle) in {"succeeded", "failed"}
            and not backfill_complete(runtime, cycle)
        )
        remaining = (deadline - now).total_seconds()
        if (
            remaining
            >= _REVISION_WORKER_SECONDS
            + (_BACKFILL_MIN_SECONDS if statistics_pending else 0)
            and database_name(runtime) is not None
        ):
            revision_seconds = (
                _REVISION_WORKER_SECONDS if statistics_pending else remaining
            )
            try:
                run_worker(
                    "fetch",
                    PROJECT_REVISIONS,
                    cycle,
                    revision_seconds,
                    stopped=stopped,
                )
            except OSError, subprocess.SubprocessError:
                _LOGGER.exception("Project revision collection will retry.")
        if not statistics_pending:
            return
        try:
            # Probe here and let the child acquire the writer lease.
            with collection_lease(
                runtime,
                job_name(ARTICLE_STATISTICS),
            ) as available:
                if not available:
                    return
            remaining = (deadline - dt.datetime.now(dt.UTC)).total_seconds()
            if remaining >= _BACKFILL_MIN_SECONDS and not stopped.is_set():
                run_worker("fetch", ARTICLE_STATISTICS, cycle, remaining)
        except OSError, subprocess.SubprocessError:
            _LOGGER.exception("Article Statistics backfill will retry.")
    finally:
        _WORKER_LOCK.release()


def _schedule(
    scheduler: BackgroundScheduler,
    started: dt.datetime,
    stopped: Event,
) -> None:
    """Schedule audits and bounded backfill in idle slots."""
    scheduler.add_job(
        _run_due,
        CronTrigger(
            minute=MAINTENANCE_AUDIT_MINUTE,
            second=0,
            timezone=dt.UTC,
        ),
        id=MAINTENANCE,
        args=(stopped,),
        next_run_time=started,
        coalesce=True,
        max_instances=1,
        misfire_grace_time=300,
    )
    limit = container_memory_limit()
    if limit is not None and limit < MAINTENANCE_MEMORY * 1024**2:
        _LOGGER.warning(
            "Article Statistics backfill needs %s MiB. "
            "The maintenance container limit is %s MiB.",
            MAINTENANCE_MEMORY,
            limit // 1024**2,
        )
        return
    scheduler.add_job(
        _run_backfill,
        CronTrigger(
            minute=(
                f"{_ARCHIVE_MINUTE + 1}-{MAINTENANCE_AUDIT_MINUTE - 1},"
                f"{MAINTENANCE_AUDIT_MINUTE + 1}-"
                f"{MAINTENANCE_DEADLINE_MINUTE - 1}"
            ),
            second=0,
            start_date=started + dt.timedelta(minutes=1),
            timezone=dt.UTC,
        ),
        id=ARTICLE_STATISTICS,
        args=(stopped,),
        coalesce=True,
        # Let a probe skip an occupied slot without queuing a worker.
        max_instances=2,
        misfire_grace_time=20,
    )


def run_service() -> None:
    """Run the UTC clock for audits and article backfill."""
    run_clock(MAINTENANCE, _schedule)


def run(
    *,
    talk_cycle: dt.datetime | None = None,
    talk_backfill: dt.date | None = None,
) -> None:
    """Run the audit, hourly talk archive or full talk recovery.

    Args:
        talk_cycle: Archive-only cycle under the hub's workload lease.
        talk_backfill: Committed UTC capture date for a full recovery.

    Raises:
        RuntimeError: Another archive owns the backfill's lease.
        ValueError: A backfill date has yet to occur.
    """
    if talk_cycle is not None:
        talk_revisions.run(talk_cycle)
        return
    runtime = Path.cwd()
    now = dt.datetime.now(dt.UTC)
    if talk_backfill is None:
        with open_run_log():
            with collection_lease(runtime, MAINTENANCE) as acquired:
                if acquired:
                    write_audit(runtime, now)
            _archive_once(runtime, now)
        return
    if talk_backfill > now.date():
        message = "Talk revision backfill requires a committed UTC date."
        raise ValueError(message)
    with (
        open_run_log(),
        collection_lease(runtime, job_name(TALK_REVISIONS)) as acquired,
    ):
        if not acquired:
            message = "Another maintenance run owns the talk revision archive."
            raise RuntimeError(message)
        talk_revisions.run(now, backfill=talk_backfill)


def _archive_once(runtime: Path, now: dt.datetime) -> None:
    """Preserve the one-off command's pending archive check."""
    cycle = hour(now)
    with (
        collection_lease(runtime, _ARCHIVE_LEASE) as scheduled,
        collection_lease(runtime, job_name(TALK_REVISIONS)) as acquired,
    ):
        if (
            scheduled
            and acquired
            and completed(runtime, PROJECT_SNAPSHOT, midnight(now))
            and not completed(runtime, _ARCHIVE_RECEIPT, cycle)
        ):
            talk_revisions.run(cycle)
            record_completion(runtime, _ARCHIVE_RECEIPT, cycle)
