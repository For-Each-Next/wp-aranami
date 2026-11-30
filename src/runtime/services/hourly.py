"""Run the scheduled project, fetch, report, and pageviews services."""

from __future__ import annotations

import datetime as dt
import logging
import subprocess  # ruff: ignore[suspicious-subprocess-import] - Handle bounded worker failures.
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from threading import BoundedSemaphore
from time import sleep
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
    JOB_DEFINITIONS,
    LEGACY_SERVICES,
    PAGEVIEWS,
    PROJECT_HOURLY,
    PROJECT_SNAPSHOT,
    REPORT_UPDATE,
    REPORT_WORKLOADS,
    WEB_QUERY,
    WEBSITE_FETCH,
    WEBSITE_PAGEVIEWS,
    WEBSITE_REVIEWS,
    job_name,
)
from shared.toolforge.state import (
    HOURLY_ACTIVE,
    STATE_DIRECTORY,
    article_data_cycle,
    article_data_deadline,
    article_source_deadline,
    completed,
    fetch_outcome,
    hour,
    midnight,
    pageviews_completed_until,
    pageviews_cycle,
    record_completion,
    record_fetch,
)
lazy from runtime.services.maintenance import pending_repairs

if TYPE_CHECKING:
    from collections.abc import Callable
    from concurrent.futures import Future
    from threading import Event

_LOGGER = logging.getLogger(__name__)
_POLL_SECONDS = 5
_MAX_WORKERS = 2
_WORKER_SLOTS = BoundedSemaphore(_MAX_WORKERS)
_PROJECT_INPUT = f"fetch-{PROJECT_HOURLY}"
_NEWSLETTER_INPUT = f"fetch-{NEWSLETTER}"
_WEBSITE_REVIEW_WINDOW = dt.timedelta(seconds=90)


@dataclass(frozen=True, slots=True)
class _Work:
    """One job and the source receipts it needs before dispatch."""

    phase: str
    name: str
    checkpoint: dt.datetime
    requires: tuple[str, ...] = ()
    after: tuple[str, ...] = ()

    @property
    def wiki_write(self) -> bool:
        """Whether the job may write to a shared wiki destination."""
        return self.phase == "analyze" and self.name in TASK_DEFINITIONS


def _wait(
    runtime: Path,
    ready: Callable[[], bool],
    deadline: dt.datetime,
) -> None:
    """Wait for the current hour's upstream receipt.

    Raises:
        TimeoutError: The service is paused or its deadline has elapsed.
    """
    while not ready():
        if not enabled(runtime) or dt.datetime.now(dt.UTC) >= deadline:
            message = "The current UTC hour's upstream work has not finished."
            raise TimeoutError(message)
        sleep(_POLL_SECONDS)


def _due_cycle(name: str, cycle: dt.datetime) -> dt.datetime:
    """Return the success key used for hourly and daily work."""
    definition = JOB_DEFINITIONS.get(name)
    return midnight(cycle) if definition and definition.hour == "0" else cycle


def _attempt(  # ruff: ignore[too-many-arguments] - Bind the UTC cycle and deadline.
    runtime: Path,
    phase: str,
    name: str,
    cycle: dt.datetime,
    deadline: dt.datetime | None,
    *,
    checkpoint: dt.datetime | None = None,
    stopped: Event | None = None,
) -> bool:
    """Run and checkpoint one due workload.

    Returns:
        Whether this workload is confirmed complete for its cycle.
    """
    receipt = (
        f"fetch-{name}"
        if phase == "fetch" and name != PROJECT_SNAPSHOT
        else name
    )
    expected = checkpoint or cycle
    if completed(runtime, receipt, expected):
        return True
    try:
        with _WORKER_SLOTS:
            remaining = (
                (deadline - dt.datetime.now(dt.UTC)).total_seconds()
                if deadline is not None
                else None
            )
            if (
                not enabled(runtime)
                or (stopped is not None and stopped.is_set())
                or (remaining is not None and remaining <= 0)
            ):
                return False
            _run_child(phase, name, cycle, remaining)
            record_completion(runtime, receipt, expected)
    except OSError, subprocess.SubprocessError:
        _LOGGER.exception("%s of %s will retry.", phase, name)
        return False
    return True


def _ensure_snapshot(
    runtime: Path,
    cycle: dt.datetime,
    deadline: dt.datetime,
    *,
    attempts: int = 1,
    stopped: Event | None = None,
) -> None:
    """Recover today's missed snapshot under the daily lease.

    Raises:
        RuntimeError: The daily capture is unavailable.
    """
    boundary = midnight(cycle)
    while not completed(runtime, PROJECT_SNAPSHOT, boundary):
        with collection_lease(
            runtime,
            f"{PROJECT_SNAPSHOT}-service",
        ) as acquired:
            if acquired:
                for _ in range(attempts):
                    if _attempt(
                        runtime,
                        "fetch",
                        PROJECT_SNAPSHOT,
                        cycle,
                        deadline,
                        checkpoint=boundary,
                        stopped=stopped,
                    ):
                        return
        if (
            acquired
            or not enabled(runtime)
            or (stopped is not None and stopped.is_set())
            or dt.datetime.now(dt.UTC) >= deadline
        ):
            message = f"The project snapshot is missing for {boundary.date()}."
            raise RuntimeError(message)
        sleep(_POLL_SECONDS)


def _work_plan(runtime: Path, cycle: dt.datetime) -> dict[str, _Work]:
    """Describe due work by input receipts and saved-data fallbacks.

    Returns:
        Fetch and publication jobs keyed by their completion receipts.
    """
    history = "fetch-newsletter-history"
    website_sources = f"fetch-{WEBSITE_FETCH}"
    plan = {
        _PROJECT_INPUT: _Work("fetch", PROJECT_HOURLY, cycle),
        f"fetch-{WEBSITE_PAGEVIEWS}": _Work(
            "fetch", WEBSITE_PAGEVIEWS, cycle, requires=(_PROJECT_INPUT,)
        ),
        history: _Work(
            "fetch",
            "newsletter-history",
            cycle,
            requires=(_PROJECT_INPUT,),
        ),
        website_sources: _Work(
            "fetch",
            WEBSITE_FETCH,
            cycle,
            requires=(_PROJECT_INPUT,),
        ),
    }
    new_pages_complete = new_pages_completed_until(
        runtime,
        dt.datetime.now(dt.UTC),
    )
    for name in REPORT_WORKLOADS:
        if name == "new_pages" and new_pages_complete is not None:
            continue
        due = _due_cycle(name, cycle)
        if completed(runtime, name, due):
            continue
        if name == "website":
            plan[name] = _Work(
                "analyze",
                name,
                due,
                requires=(_PROJECT_INPUT,),
                after=(website_sources, _NEWSLETTER_INPUT),
            )
            continue
        source = f"fetch-{name}"
        plan[source] = _Work(
            "fetch",
            name,
            cycle,
            requires=(history,) if name == NEWSLETTER else (_PROJECT_INPUT,),
            after=(website_sources, "fetch-dyks")
            if name == NEWSLETTER
            else (),
        )
        plan[name] = _Work("analyze", name, due, requires=(source,))
    return plan


def _dispatch(
    jobs: dict[str, _Work],
    confirmed: set[str],
    perform: Callable[[_Work], bool],
    attempts_per_job: int,
) -> None:
    """Fill worker slots with jobs whose inputs are ready.

    A failed job can retry after other ready work gets its first chance.
    A report with a missing prerequisite stays due, while consumers with
    saved-data fallbacks can run after their sources finish attempting.
    """
    pending = set(jobs) - confirmed
    running: dict[Future[bool], str] = {}
    attempts: Counter[str] = Counter()
    with ThreadPoolExecutor(max_workers=_MAX_WORKERS) as pool:
        while pending:
            active = set(running.values())
            unavailable = {
                key
                for key in pending - active
                if not (pending | confirmed).issuperset(jobs[key].requires)
            }
            pending.difference_update(unavailable)
            wiki_busy = any(jobs[key].wiki_write for key in active)
            ready = {
                key
                for key in pending - active
                if confirmed.issuperset(jobs[key].requires)
                and pending.isdisjoint(jobs[key].after)
                and not (wiki_busy and jobs[key].wiki_write)
            }
            while ready and len(running) < _MAX_WORKERS:
                key = min(
                    ready,
                    key=lambda name: (
                        attempts[name],
                        jobs[name].name != WEBSITE_PAGEVIEWS,
                    ),
                )
                job = jobs[key]
                running[pool.submit(perform, job)] = key
                attempts[key] += 1
                ready.remove(key)
                if job.wiki_write:
                    ready = {key for key in ready if not jobs[key].wiki_write}
            if not running:
                if unavailable:
                    continue
                break
            finished, _ = wait(running, return_when=FIRST_COMPLETED)
            for future in finished:
                key = running.pop(future)
                if future.result():
                    confirmed.add(key)
                    pending.remove(key)
                elif attempts[key] >= attempts_per_job:
                    pending.remove(key)


def _perform(
    runtime: Path,
    cycle: dt.datetime,
    deadline: dt.datetime,
    stopped: Event | None,
    job: _Work,
) -> bool:
    """Run a ready workload within the shared hourly deadline.

    Returns:
        Whether the workload completed within the deadline.
    """
    return _attempt(
        runtime,
        job.phase,
        job.name,
        cycle,
        deadline,
        checkpoint=job.checkpoint,
        stopped=stopped,
    )


def _run_pass(
    runtime: Path,
    cycle: dt.datetime,
    deadline: dt.datetime,
    phases: frozenset[str],
    stopped: Event | None = None,
) -> None:
    """Run the requested hourly phases and checkpoint their outcomes.

    Raises:
        RuntimeError: A snapshot or workload still needs a retry.
    """
    fetch = "fetch" in phases
    if fetch:
        record_fetch(runtime, cycle, "running")
    outcome = "failed"
    attempts = 2 if len(phases) > 1 else 1
    try:
        if fetch:
            _ensure_snapshot(
                runtime,
                cycle,
                deadline,
                attempts=attempts,
                stopped=stopped,
            )
        plan = _work_plan(runtime, cycle)
        confirmed = {
            key
            for key, job in plan.items()
            if completed(runtime, key, job.checkpoint)
        }
        jobs = {key: job for key, job in plan.items() if job.phase in phases}
        _dispatch(
            jobs,
            confirmed,
            partial(_perform, runtime, cycle, deadline, stopped),
            attempts,
        )
        failures = jobs.keys() - confirmed
        if fetch and all(jobs[key].phase != "fetch" for key in failures):
            record_completion(runtime, DATA_FETCH, cycle)
            outcome = "succeeded"
        if "analyze" in phases and all(
            jobs[key].phase != "analyze" for key in failures
        ):
            record_completion(runtime, REPORT_UPDATE, cycle)
        if failures and (stopped is None or not stopped.is_set()):
            missing = ", ".join(sorted(failures))
            message = f"The hourly update needs a retry for {missing}."
            raise RuntimeError(message)
    finally:
        if fetch:
            record_fetch(runtime, cycle, outcome)


def run_hourly(stopped: Event | None = None) -> None:
    """Collect and publish the current hour under shared leases.

    Args:
        stopped: Optional signal to stop admitting work during drain.
    """
    if stopped is not None and stopped.is_set():
        return
    runtime = Path.cwd()
    with (
        open_run_log(),
        collection_lease(runtime, f"{DATA_FETCH}-service") as fetch,
        collection_lease(runtime, f"{REPORT_UPDATE}-service") as report,
    ):
        started = dt.datetime.now(dt.UTC)
        cycle = hour(started)
        deadline = cycle + dt.timedelta(minutes=58)
        if not (fetch and report and enabled(runtime) and started < deadline):
            return
        recover_interrupted_runs(before=started)
        record_completion(runtime, HOURLY_ACTIVE, cycle)
        requests = pending_repairs(runtime, started)
        try:
            if PROJECT_SNAPSHOT in requests:
                _repair(runtime, PROJECT_SNAPSHOT, cycle, requests, deadline)
            _run_pass(
                runtime,
                cycle,
                deadline,
                frozenset({"fetch", "analyze"}),
                stopped,
            )
        finally:
            try:
                if "website" in requests and (
                    stopped is None or not stopped.is_set()
                ):
                    _repair(runtime, "website", cycle, requests, deadline)
            finally:
                (runtime / STATE_DIRECTORY / f"{HOURLY_ACTIVE}.json").unlink(
                    missing_ok=True,
                )


def _repair(
    runtime: Path,
    name: str,
    cycle: dt.datetime,
    requests: dict[str, dt.datetime],
    deadline: dt.datetime,
) -> None:
    """Process one repair under the normal hub and workload leases."""
    with _WORKER_SLOTS:
        remaining = (deadline - dt.datetime.now(dt.UTC)).total_seconds()
        if remaining <= 0 or not enabled(runtime):
            return
        try:
            _run_child("repair", name, cycle, remaining)
            if name == PROJECT_SNAPSHOT:
                record_completion(runtime, name, midnight(cycle))
            record_completion(runtime, f"repair-{name}", requests[name])
        except OSError, subprocess.SubprocessError:
            _LOGGER.exception("Repair of %s will retry.", name)


def run_article_data(stopped: Event) -> None:
    """Refresh live inputs and project saved results in one idle slot.

    Args:
        stopped: Signal that the hub is draining.
    """
    runtime = Path.cwd()
    cycle = article_data_cycle(dt.datetime.now(dt.UTC))
    if (
        stopped.is_set()
        or not enabled(runtime)
        or cycle == midnight(cycle)
        or not _WORKER_SLOTS.acquire(blocking=False)
    ):
        return
    try:
        with (
            open_run_log(),
            collection_lease(
                runtime,
                job_name(ARTICLE_STATISTICS),
            ) as acquired,
        ):
            if acquired:
                _run_article_pass(runtime, cycle, stopped)
    except OSError:
        _LOGGER.exception("The article writer will retry on the next check.")
    finally:
        _WORKER_SLOTS.release()


def _run_article_pass(
    runtime: Path,
    cycle: dt.datetime,
    stopped: Event,
) -> None:
    """Attempt web publication even if the article fetch fails."""
    for phase, name, deadline in (
        ("fetch", ARTICLE_DATA, article_source_deadline(cycle)),
        ("analyze", ARTICLE_OUTPUT, article_data_deadline(cycle)),
    ):
        remaining = (deadline - dt.datetime.now(dt.UTC)).total_seconds()
        if remaining > 0 and not stopped.is_set() and enabled(runtime):
            try:
                _run_child(phase, name, cycle, remaining)
            except OSError, subprocess.SubprocessError:
                _LOGGER.exception("%s will retry on the next check.", name)


def run_website_reviews(stopped: Event) -> None:
    """Use an idle slot to check and publish live web reviews."""
    runtime = Path.cwd()
    started = dt.datetime.now(dt.UTC)
    cycle = hour(started)
    if (
        stopped.is_set()
        or cycle == midnight(cycle)
        or not enabled(runtime)
        or not completed(runtime, _PROJECT_INPUT, cycle)
        or not _WORKER_SLOTS.acquire(blocking=False)
    ):
        return
    try:
        deadline = (
            started.replace(second=0, microsecond=0) + _WEBSITE_REVIEW_WINDOW
        )
        remaining = (deadline - dt.datetime.now(dt.UTC)).total_seconds()
        if remaining > 0 and not stopped.is_set() and enabled(runtime):
            _run_child("fetch", WEBSITE_REVIEWS, cycle, remaining)
    except OSError, subprocess.SubprocessError:
        _LOGGER.exception("Website reviews will retry on the next check.")
    finally:
        _WORKER_SLOTS.release()


def _pageviews(
    runtime: Path,
    cycle: dt.datetime,
    checkpoint: dt.datetime,
) -> None:
    """Fetch and publish traffic using frozen daily project snapshots.

    Raises:
        RuntimeError: A traffic input or publication needs a retry.
    """
    if not (
        _attempt(runtime, "fetch", PAGEVIEWS, cycle, None)
        and _attempt(
            runtime,
            "analyze",
            PAGEVIEWS,
            cycle,
            None,
            checkpoint=checkpoint,
        )
    ):
        message = "The pageview report still needs a retry."
        raise RuntimeError(message)


def run_service(name: str) -> None:
    """Run a scheduled service using shared ownership and UTC receipts.

    Raises:
        RuntimeError: The project snapshot did not complete.
    """
    runtime = Path.cwd()
    with (
        open_run_log(),
        collection_lease(runtime, f"{name}-service") as acquired,
    ):
        started = dt.datetime.now(dt.UTC)
        cycle = hour(started)
        checkpoint = midnight(cycle) if name == PROJECT_SNAPSHOT else cycle
        finished = (
            pageviews_completed_until(runtime, started) is not None
            if name == PAGEVIEWS
            else completed(runtime, name, checkpoint)
        ) and (
            name != DATA_FETCH
            or completed(runtime, f"fetch-{PROJECT_HOURLY}", cycle)
        )
        if not acquired or not enabled(runtime) or finished:
            return
        recover_interrupted_runs(before=started)
        minutes = LEGACY_SERVICES[name]
        if minutes is None:
            _pageviews(runtime, cycle, pageviews_cycle(cycle))
            return
        deadline = min(
            started + dt.timedelta(minutes=minutes, seconds=-20),
            cycle + dt.timedelta(minutes=58),
        )
        if name == PROJECT_SNAPSHOT:
            if not _attempt(
                runtime,
                "fetch",
                name,
                cycle,
                deadline,
                checkpoint=checkpoint,
            ):
                message = (
                    f"The project snapshot failed for {cycle.isoformat()}."
                )
                raise RuntimeError(message)
        elif name == DATA_FETCH:
            _run_pass(runtime, cycle, deadline, frozenset({"fetch"}))
        elif name == WEB_QUERY:
            if fetch_outcome(runtime, cycle) == "running":
                _LOGGER.info(
                    "Article query refresh deferred during routine fetch.",
                )
            elif _attempt(runtime, "fetch", name, cycle, deadline):
                record_completion(runtime, name, cycle)
            else:
                message = "The Article List query index still needs a refresh."
                raise RuntimeError(message)
        else:
            _wait(
                runtime,
                lambda: (
                    fetch_outcome(runtime, cycle) in {"succeeded", "failed"}
                    and completed(runtime, _PROJECT_INPUT, cycle)
                ),
                deadline,
            )
            _run_pass(runtime, cycle, deadline, frozenset({"analyze"}))
