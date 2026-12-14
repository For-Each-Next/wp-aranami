"""Coordinate one project capture and its Toolforge consumers."""

from __future__ import annotations

import datetime as dt
import logging
import subprocess  # ruff: ignore[suspicious-subprocess-import] - Handle bounded worker failures.
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from threading import BoundedSemaphore, Lock
from time import monotonic, sleep
from typing import TYPE_CHECKING

from data.collection_leases import collection_lease
from data.runtime.completion import new_pages_completed_until
from data.runtime.logs import open_run_log
from runtime.observability.interrupted_runs import recover_interrupted_runs
from runtime.services.lifecycle import enabled, run_worker as _run_child
from runtime.services.workloads import ARTICLE_OUTPUT, NEWSLETTER
from shared.config import TASK_DEFINITIONS
from shared.toolforge.jobs import (
    ARTICLE_DATA,
    ARTICLE_STATISTICS,
    DATA_FETCH,
    FETCH_WORKLOADS,
    PAGE_CACHE,
    PAGEVIEWS,
    PROJECT_REFRESH,
    PROJECT_SNAPSHOT,
    REPORT_UPDATE,
    REPORT_WORKLOADS,
    WEB_QUERY,
    WEBSITE_FETCH,
    daily_work,
    every_refresh,
    job_name,
)
from shared.toolforge.state import (
    REFRESH_ACTIVE,
    article_backfill_deadline,
    article_data_cycle,
    article_data_deadline,
    article_source_deadline,
    completed,
    fetch_outcome,
    midnight,
    pageviews_completed_until,
    pageviews_cycle,
    record_completion,
    record_fetch,
    workload_receipt_path,
)
lazy from data.caching.http_views import prepared_for
lazy from data.revision_invalidations import restriction_identity
lazy from runtime.backfills.article_statistics import inputs_ready
lazy from runtime.services.maintenance import (
    PAGE_RECOVERY_SECONDS,
    PROJECT_REVISIONS_ACTIVE,
    RECOVERY_SECONDS,
    pending_repairs,
    visibility_recovery_due,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from concurrent.futures import Future
    from threading import Event

_LOGGER = logging.getLogger(__name__)
_MAX_WORKERS = 2
_SLOTS = BoundedSemaphore(_MAX_WORKERS)
_PUBLICATION = Lock()
_POLL_SECONDS = 1
_MAX_ATTEMPTS = 2
_MIDNIGHT_RESERVE_MINUTES = 2


@dataclass(frozen=True, slots=True)
class _Work:
    """A child with required inputs and optional producers."""

    phase: str
    name: str
    requires: tuple[str, ...] = ()
    after: tuple[str, ...] = ()

    @property
    def receipt(self) -> str:
        """Checkpoint name for this phase."""
        return f"fetch-{self.name}" if self.phase == "fetch" else self.name

    @property
    def wiki_write(self) -> bool:
        """Whether this stage can save a destination page."""
        return self.phase == "analyze" and self.name in TASK_DEFINITIONS

    def checkpoint(self, cycle: dt.datetime) -> dt.datetime:
        """Return the input cycle or daily confirmation."""
        if self.phase == "analyze" and self.name == PAGEVIEWS:
            return pageviews_cycle(cycle)
        if self.phase == "analyze" and daily_work(self.name):
            return midnight(cycle)
        return cycle

    def confirmed(self, runtime: Path, cycle: dt.datetime) -> bool:
        """Validate both the receipt and any disposable page selector.

        Returns:
            Whether the stage's recorded result can still be reused.
        """
        return completed(runtime, self.receipt, self.checkpoint(cycle)) and (
            self.name != PAGE_CACHE or prepared_for(runtime, cycle)
        )


def _can_start(
    runtime: Path,
    deadline: dt.datetime | None,
    stopped: Event | None,
) -> bool:
    """Return whether a child may still start before the next cycle."""
    return (
        (stopped is None or not stopped.is_set())
        and (deadline is None or dt.datetime.now(dt.UTC) < deadline)
        and enabled(runtime)
    )


@contextmanager
def _publish_slot(
    runtime: Path, deadline: dt.datetime | None, stopped: Event | None
) -> Iterator[bool]:
    """Serialize wiki edits without holding a source worker slot.

    Yields:
        Whether the pass acquired the slot before its deadline.
    """
    while _can_start(runtime, deadline, stopped):
        if _PUBLICATION.acquire(timeout=_POLL_SECONDS):
            try:
                yield True
            finally:
                _PUBLICATION.release()
            return
    yield False


def _invalidate(runtime: Path, receipt: str, cycle: dt.datetime) -> None:
    """Retire one receipt without touching older evidence."""
    if completed(runtime, receipt, cycle):
        workload_receipt_path(runtime, receipt).unlink(missing_ok=True)


def _attempt(
    runtime: Path,
    cycle: dt.datetime,
    job: _Work,
    deadline: dt.datetime | None,
    stopped: Event | None,
) -> bool:
    """Run a child and record only acknowledged success.

    Returns:
        Whether the child completed within its remaining budget.
    """
    if job.name == ARTICLE_DATA:
        deadline = article_source_deadline(cycle)
    writer = (
        collection_lease(runtime, job_name(ARTICLE_STATISTICS))
        if job.name in {ARTICLE_DATA, ARTICLE_OUTPUT, PAGE_CACHE}
        else nullcontext(enter_result=True)
    )
    publication = (
        _publish_slot(runtime, deadline, stopped)
        if job.wiki_write
        else nullcontext(enter_result=True)
    )
    options = {"stopped": stopped} if stopped is not None else {}
    try:
        with publication as admitted, _SLOTS, writer as acquired:
            remaining = (
                (deadline - dt.datetime.now(dt.UTC)).total_seconds()
                if deadline is not None
                else None
            )
            if (
                not admitted
                or not acquired
                or not _can_start(runtime, None, stopped)
                or (remaining is not None and remaining <= 0)
            ):
                return False
            _run_child(job.phase, job.name, cycle, remaining, **options)
            record_completion(runtime, job.receipt, job.checkpoint(cycle))
    except OSError, subprocess.SubprocessError:
        _LOGGER.exception("%s of %s will retry.", job.phase, job.name)
        if job.wiki_write:
            # A conflict or unconfirmed save needs a new baseline.
            _invalidate(runtime, f"fetch-{job.name}", cycle)
        return False
    return True


def _work_plan(runtime: Path, cycle: dt.datetime) -> dict[str, _Work]:
    """Order ready producers before their downstream publications.

    Returns:
        All required stages keyed by their durable receipt names.
    """
    website_inputs = f"fetch-{WEBSITE_FETCH}"
    jobs = [
        _Work("fetch", ARTICLE_DATA),
        *(
            _Work("fetch", name)
            for name in FETCH_WORKLOADS
            if cycle.minute == 0 or every_refresh(name)
        ),
        _Work(
            "analyze",
            ARTICLE_OUTPUT,
            requires=(f"fetch-{ARTICLE_DATA}",),
            after=("fetch-newsletter-history",),
        ),
        _Work("fetch", WEB_QUERY, requires=(ARTICLE_OUTPUT,)),
        _Work(
            "analyze",
            "website",
            requires=(website_inputs,),
        ),
        _Work(
            "analyze",
            PAGE_CACHE,
            requires=("website", f"fetch-{WEB_QUERY}"),
        ),
    ]
    for name in REPORT_WORKLOADS:
        if name == "website" or (cycle.minute and not every_refresh(name)):
            continue
        if (
            name == "new_pages"
            and new_pages_completed_until(runtime, dt.datetime.now(dt.UTC))
            is not None
        ):
            continue
        publication = (PAGE_CACHE,) if every_refresh(name) else ()
        report = _Work(
            "analyze",
            name,
            requires=(f"fetch-{name}", *publication),
        )
        if report.confirmed(runtime, cycle):
            continue
        source = _Work(
            "fetch",
            name,
            requires=("fetch-newsletter-history",)
            if name == NEWSLETTER
            else publication,
        )
        jobs.extend((source, report))
    return {job.receipt: job for job in jobs}


def _remove_blocked(pending: dict[str, _Work], done: set[str]) -> None:
    """Drop stages whose required producer exhausted its retries."""
    available = pending.keys() | done
    blocked = {
        key
        for key, job in pending.items()
        if not available.issuperset(job.requires)
    }
    for key in blocked:
        del pending[key]
    if blocked:
        _remove_blocked(pending, done)


def _dispatch(
    runtime: Path,
    cycle: dt.datetime,
    jobs: dict[str, _Work],
    deadline: dt.datetime,
    stopped: Event | None,
) -> set[str]:
    """Retry isolated failures while continuing independent work.

    Returns:
        Receipts of failed stages and their unavailable dependents.
    """
    done = {key for key, job in jobs.items() if job.confirmed(runtime, cycle)}
    pending = {key: job for key, job in jobs.items() if key not in done}
    active: dict[Future[bool], str] = {}
    attempts: Counter[str] = Counter()
    with ThreadPoolExecutor(max_workers=_MAX_WORKERS) as pool:
        while pending:
            _remove_blocked(pending, done)
            writing = any(jobs[key].wiki_write for key in active.values())
            admitting = _can_start(runtime, deadline, stopped)
            for key in sorted(pending, key=attempts.__getitem__):
                if len(active) == _MAX_WORKERS or not admitting:
                    break
                job = pending[key]
                if (
                    key in active.values()
                    or not done.issuperset(job.requires)
                    or not pending.keys().isdisjoint(job.after)
                    or (job.wiki_write and writing)
                ):
                    continue
                future = pool.submit(
                    _attempt, runtime, cycle, job, deadline, stopped
                )
                active[future] = key
                attempts[key] += 1
                writing |= job.wiki_write
            if not active:
                break
            finished, _ = wait(active, return_when=FIRST_COMPLETED)
            for future in finished:
                key = active.pop(future)
                if future.result():
                    done.add(key)
                    del pending[key]
                elif jobs[key].wiki_write or attempts[key] >= _MAX_ATTEMPTS:
                    del pending[key]
    return jobs.keys() - done


def _capture_project(
    runtime: Path,
    cycle: dt.datetime,
    deadline: dt.datetime,
    stopped: Event | None,
    repair: dt.datetime | None,
) -> bool:
    """Collect or validate both the current and daily project data.

    Returns:
        Whether consumers have a committed source generation.
    """
    project = _Work("fetch", PROJECT_REFRESH)
    if repair is not None:
        _invalidate(runtime, PROJECT_SNAPSHOT, midnight(cycle))
        _invalidate(runtime, project.receipt, cycle)
    if not project.confirmed(runtime, cycle) and not _attempt(
        runtime, cycle, project, deadline, stopped
    ):
        return False
    if not completed(runtime, PROJECT_SNAPSHOT, midnight(cycle)):
        record_completion(runtime, PROJECT_SNAPSHOT, midnight(cycle))
    if repair is not None:
        record_completion(runtime, f"repair-{PROJECT_SNAPSHOT}", repair)
    return True


def _run_cycle(
    runtime: Path,
    cycle: dt.datetime,
    deadline: dt.datetime,
    stopped: Event | None,
    requests: dict[str, dt.datetime],
) -> None:
    """Capture one project generation before admitting any consumers.

    Raises:
        RuntimeError: The refresh has unfinished work.
    """
    if not _capture_project(
        runtime, cycle, deadline, stopped, requests.get(PROJECT_SNAPSHOT)
    ):
        if stopped is not None and stopped.is_set():
            return
        message = "The project refresh needs a retry."
        raise RuntimeError(message)
    if "website" in requests:
        _invalidate(runtime, "website", cycle)
        _invalidate(runtime, PAGE_CACHE, cycle)
    plan = _work_plan(runtime, cycle)
    failed = _dispatch(runtime, cycle, plan, deadline, stopped)
    if "website" in requests and "website" not in failed:
        record_completion(runtime, "repair-website", requests["website"])
    if not any(
        plan[key].phase == "fetch" and plan[key].name not in TASK_DEFINITIONS
        for key in failed
    ):
        record_completion(runtime, DATA_FETCH, cycle)
    if not any(plan[key].phase == "analyze" for key in failed):
        record_completion(runtime, REPORT_UPDATE, cycle)
    if failed and (stopped is None or not stopped.is_set()):
        message = f"The refresh needs a retry for {', '.join(sorted(failed))}."
        raise RuntimeError(message)


def _published(runtime: Path, cycle: dt.datetime) -> bool:
    """Check a completed cycle before rewriting restart telemetry.

    Returns:
        Whether both phases and the installed view generation match.
    """
    return (
        fetch_outcome(runtime, cycle) == "succeeded"
        and all(
            completed(runtime, receipt, cycle)
            for receipt in (
                f"fetch-{PROJECT_REFRESH}",
                DATA_FETCH,
                REPORT_UPDATE,
                PAGE_CACHE,
            )
        )
        and completed(runtime, PROJECT_SNAPSHOT, midnight(cycle))
        and prepared_for(runtime, cycle)
    )


def run_refresh(stopped: Event | None = None) -> None:
    """Refresh current observations and dispatch due publications."""
    runtime = Path.cwd()
    with open_run_log(), collection_lease(runtime, "refresh-service") as owned:
        started = dt.datetime.now(dt.UTC)
        cycle = article_data_cycle(started)
        deadline = article_data_deadline(cycle)
        if not owned or not _can_start(runtime, deadline, stopped):
            return
        requests = pending_repairs(runtime, started)
        if not requests and _published(runtime, cycle):
            return
        recover_interrupted_runs(before=started)
        record_completion(runtime, REFRESH_ACTIVE, cycle)
        record_fetch(runtime, cycle, "running")
        timer = monotonic()
        try:
            _run_cycle(runtime, cycle, deadline, stopped, requests)
        finally:
            outcome = (
                "succeeded"
                if (
                    completed(runtime, f"fetch-{PROJECT_REFRESH}", cycle)
                    and completed(runtime, DATA_FETCH, cycle)
                )
                else "failed"
            )
            workload_receipt_path(runtime, REFRESH_ACTIVE).unlink(
                missing_ok=True
            )
            elapsed = monotonic() - timer
            record_fetch(runtime, cycle, outcome, elapsed=elapsed)
            _LOGGER.info(
                "Refresh cycle %s finished in %.2f seconds, fetch %s.",
                cycle.isoformat(),
                elapsed,
                outcome,
            )


def _restore_pages(
    runtime: Path, cycle: dt.datetime, deadline: dt.datetime, stopped: Event
) -> None:
    """Reproject local evidence and render it in separate workers.

    Raises:
        ValueError: The worker did not install a current selector.
    """
    remaining = (deadline - dt.datetime.now(dt.UTC)).total_seconds()
    if remaining < RECOVERY_SECONDS or not _can_start(runtime, None, stopped):
        return
    _run_child(
        "analyze",
        ARTICLE_OUTPUT,
        cycle,
        remaining - PAGE_RECOVERY_SECONDS,
        stopped=stopped,
    )
    epoch = restriction_identity(runtime)
    remaining = (deadline - dt.datetime.now(dt.UTC)).total_seconds()
    if remaining < PAGE_RECOVERY_SECONDS or not _can_start(
        runtime, None, stopped
    ):
        return
    _run_child(
        "analyze",
        PAGE_CACHE,
        cycle,
        remaining,
        stopped=stopped,
        expected_epoch=epoch,
    )
    if restriction_identity(runtime) != epoch or not prepared_for(
        runtime, cycle
    ):
        message = "HTTP recovery did not install the expected generation."
        raise ValueError(message)
    record_completion(runtime, PAGE_CACHE, cycle)


def run_visibility_recovery(stopped: Event) -> None:
    """Restore retired HTTP pages from saved local evidence."""
    runtime = Path.cwd()
    now = dt.datetime.now(dt.UTC)
    cycle = article_data_cycle(now)
    deadline = article_backfill_deadline(now)
    if (
        (now.hour == 0 and now.minute < _MIDNIGHT_RESERVE_MINUTES)
        or (deadline - now).total_seconds() < RECOVERY_SECONDS
        or not _can_start(runtime, None, stopped)
        or not visibility_recovery_due(runtime, cycle)
    ):
        return
    with collection_lease(runtime, "refresh-service") as owned:
        if not owned or not inputs_ready(runtime, cycle):
            return
        with collection_lease(runtime, job_name(ARTICLE_STATISTICS)) as writer:
            if (
                not writer
                or completed(runtime, PROJECT_REVISIONS_ACTIVE, cycle)
                or not visibility_recovery_due(runtime, cycle)
                or not _SLOTS.acquire(blocking=False)
            ):
                return
            try:
                with open_run_log():
                    _restore_pages(runtime, cycle, deadline, stopped)
            except OSError, ValueError, subprocess.SubprocessError:
                _LOGGER.exception("HTTP page recovery will retry.")
            finally:
                _SLOTS.release()


def _await_snapshot(
    runtime: Path,
    started: dt.datetime,
    stopped: Event | None,
) -> bool:
    """Wait outside worker slots for the daily project commitment.

    Returns:
        Whether the immutable daily inputs are ready for Pageviews.
    """
    cycle = article_data_cycle(started)
    deadline = article_data_deadline(cycle)
    while not (
        completed(runtime, f"fetch-{PROJECT_REFRESH}", cycle)
        and completed(runtime, PROJECT_SNAPSHOT, midnight(cycle))
    ):
        if fetch_outcome(runtime, cycle) == "failed" or not _can_start(
            runtime, deadline, stopped
        ):
            return False
        sleep(_POLL_SECONDS)
    return True


def run_pageviews(stopped: Event | None = None) -> None:
    """Keep traffic collection on its daily readiness and retry clock.

    Raises:
        RuntimeError: Traffic inputs or publication need a later retry.
    """
    runtime = Path.cwd()
    with (
        open_run_log(),
        collection_lease(runtime, f"{PAGEVIEWS}-service") as owned,
    ):
        started = dt.datetime.now(dt.UTC)
        if (
            not owned
            or not _can_start(runtime, None, stopped)
            or pageviews_completed_until(runtime, started) is not None
            or not _await_snapshot(runtime, started, stopped)
        ):
            return
        cycle = article_data_cycle(started)
        for phase in ("fetch", "analyze"):
            job = _Work(phase, PAGEVIEWS)
            if not job.confirmed(runtime, cycle) and not _attempt(
                runtime, cycle, job, None, stopped
            ):
                if _can_start(runtime, None, stopped):
                    message = "The pageview report still needs a retry."
                    raise RuntimeError(message)
                return
