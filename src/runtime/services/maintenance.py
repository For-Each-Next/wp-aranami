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
    PAGE_CACHE,
    PROJECT_REFRESH,
    PROJECT_REVISIONS,
    PROJECT_SNAPSHOT,
    REPORT_UPDATE,
    TALK_REVISIONS,
    WEB_QUERY,
    job_name,
)
from shared.toolforge.state import (
    MAINTENANCE_AUDIT_MINUTE,
    MAINTENANCE_DEADLINE_MINUTE,
    STATE_DIRECTORY,
    article_backfill_deadline,
    article_data_cycle,
    article_history_cycle,
    completed,
    hour,
    midnight,
    record_completion,
    workload_receipt_path,
)
lazy from data.articles.quality_analysis import load_articles
lazy from data.caching.http_views import needs_visibility_refresh
lazy from data.project_data import (
    ACTIVATION_DATE,
    read_snapshot,
    snapshot_retention,
)
lazy from data.revision_invalidations import restriction_identity
lazy from data.website import read_dashboard, read_timestamp
lazy from runtime.backfills import prose_history, revision_migration
lazy from runtime.backfills.article_statistics import (
    authorship_coverage,
    backfill_complete,
    inputs_ready,
)
lazy from runtime.fetch import talk_revisions
lazy from runtime.fetch.website import DEFAULT_OUTPUT
lazy from runtime.services.workloads import ARTICLE_OUTPUT

if TYPE_CHECKING:
    from threading import Event

    from apscheduler.schedulers.background import BackgroundScheduler

_LOGGER = logging.getLogger(__name__)
_DAYS = 7
_AUDIT = STATE_DIRECTORY / "completeness.json"
_AUDIT_BYTES = 16 * 1024
_FIRST_MINUTE = 2
_AUDIT_SECONDS = 180
_BACKFILL_MIN_SECONDS = 60
_REVISION_WORKER_SECONDS = 55
PROJECT_REVISIONS_ACTIVE = f"{PROJECT_REVISIONS}-active"
PAGE_RECOVERY_SECONDS = 45
RECOVERY_POLL_SECONDS = 15
RECOVERY_SECONDS = 2 * PAGE_RECOVERY_SECONDS
_WORKER_LOCK = Lock()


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
        wiki = f"{language}wiki"
        limit = snapshot_retention(wiki, project)
        days = _DAYS if limit is None else min(_DAYS, limit)
        for offset in range(days):
            boundary = now.date() - dt.timedelta(days=offset)
            if boundary < ACTIVATION_DATE:
                break
            try:
                snapshot = read_snapshot(
                    wiki, project, boundary, runtime=runtime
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
                    "wiki": wiki,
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
    current = article_data_cycle(now)
    previous = current - dt.timedelta(minutes=ARTICLE_REFRESH_MINUTES)
    return {
        "observed_at": now.isoformat(timespec="seconds"),
        "previous_cycle": previous.isoformat(),
        "services": {
            PROJECT_SNAPSHOT: completed(
                runtime,
                PROJECT_SNAPSHOT,
                midnight(now),
            ),
            **{
                name: completed(runtime, name, current)
                or completed(runtime, name, previous)
                for name in (
                    f"fetch-{PROJECT_REFRESH}",
                    DATA_FETCH,
                    REPORT_UPDATE,
                )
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


def _revision_slice(
    runtime: Path,
    cycle: dt.datetime,
    deadline: dt.datetime,
    stopped: Event,
    *,
    statistics_due: bool,
) -> None:
    """Resume unfinished wiki sweeps within the shared writer lease."""
    history = article_history_cycle(cycle)
    sweep_complete = all(
        completed(
            runtime, f"{PROJECT_REVISIONS}-sweep-{language}wiki", history
        )
        for language, _project in PROJECT_DATA_SCOPES
    )
    prose_pending = prose_history.pending(runtime)
    if (
        sweep_complete
        and not revision_migration.pending(runtime)
        and not prose_pending
    ):
        return
    if (
        database_name(runtime) is None
        or stopped.is_set()
        or not enabled(runtime)
    ):
        return
    seconds = (deadline - dt.datetime.now(dt.UTC)).total_seconds()
    if statistics_due:
        seconds = (
            seconds - max(seconds / 2, _BACKFILL_MIN_SECONDS)
            if prose_pending
            else min(_REVISION_WORKER_SECONDS, seconds - _BACKFILL_MIN_SECONDS)
        )
    if seconds < _REVISION_WORKER_SECONDS:
        return
    epoch = restriction_identity(runtime)
    record_completion(runtime, PROJECT_REVISIONS_ACTIVE, cycle)
    finished = False
    try:
        run_worker("fetch", PROJECT_REVISIONS, cycle, seconds, stopped=stopped)
        finished = True
    finally:
        if finished or epoch == restriction_identity(runtime):
            active = workload_receipt_path(runtime, PROJECT_REVISIONS_ACTIVE)
            active.unlink(missing_ok=True)


def visibility_recovery_due(runtime: Path, cycle: dt.datetime) -> bool:
    """Check whether maintenance should yield to a local page restore.

    Returns:
        Whether the active build lost visibility and this quarter's
        website and article dependencies have committed.
    """
    return needs_visibility_refresh(runtime, cycle) and all(
        completed(runtime, name, cycle)
        for name in (ARTICLE_OUTPUT, "website", f"fetch-{WEB_QUERY}")
    )


def _advance(
    runtime: Path,
    now: dt.datetime,
    cycle: dt.datetime,
    stopped: Event,
) -> None:
    """Share the remaining window between maintenance workers."""
    cutoff = article_backfill_deadline(now)
    if completed(runtime, PAGE_CACHE, cycle):
        cutoff -= dt.timedelta(
            seconds=RECOVERY_SECONDS + RECOVERY_POLL_SECONDS
        )
    writer = job_name(ARTICLE_STATISTICS)
    with collection_lease(runtime, writer) as available:
        if not available or visibility_recovery_due(runtime, cycle):
            return
        complete = backfill_complete(runtime, cycle)
        try:
            _revision_slice(
                runtime, cycle, cutoff, stopped, statistics_due=not complete
            )
        except OSError, ValueError, subprocess.SubprocessError:
            _LOGGER.exception("Project revision collection will retry.")
        if complete or visibility_recovery_due(runtime, cycle):
            return
    # The statistics worker takes this lease in its own process.
    remaining = (cutoff - dt.datetime.now(dt.UTC)).total_seconds()
    if (
        remaining >= _BACKFILL_MIN_SECONDS
        and not stopped.is_set()
        and enabled(runtime)
    ):
        run_worker(
            "fetch", ARTICLE_STATISTICS, cycle, remaining, stopped=stopped
        )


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
            or not (_FIRST_MINUTE <= now.minute < MAINTENANCE_DEADLINE_MINUTE)
            or now.minute == MAINTENANCE_AUDIT_MINUTE
            or now.minute % ARTICLE_REFRESH_MINUTES == 0
        ):
            return
        cycle = article_data_cycle(now)
        if not inputs_ready(runtime, cycle):
            return
        try:
            _advance(runtime, now, cycle, stopped)
        except OSError, ValueError, subprocess.SubprocessError:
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
                f"{_FIRST_MINUTE}-{MAINTENANCE_AUDIT_MINUTE - 1},"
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
    talk_backfill: dt.date | None = None,
) -> None:
    """Run a one-off audit or recover a dated talk archive.

    Args:
        talk_backfill: Committed UTC capture date for a full recovery.

    Raises:
        RuntimeError: Another archive owns the backfill's lease.
        ValueError: A backfill date has yet to occur.
    """
    runtime = Path.cwd()
    now = dt.datetime.now(dt.UTC)
    if talk_backfill is None:
        with (
            open_run_log(),
            collection_lease(runtime, MAINTENANCE) as acquired,
        ):
            if acquired:
                write_audit(runtime, now)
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
        talk_revisions.run(talk_backfill)
