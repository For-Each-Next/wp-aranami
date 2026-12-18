"""Collect saved analysis in an expendable background worker.

The parent tracks execution status and waits for one bounded child.
The child checkpoints shared membership and Parquet summaries. On exit,
its parser, tokenizer and native allocation pools are released.
Imports and ``--help`` never initialize wiki clients or collect sources.
"""

from __future__ import annotations

import argparse
import datetime as dt
import logging
import os
import re
import signal
import subprocess  # ruff: ignore[suspicious-subprocess-import] - Fixed interpreter and worker.
import sys
from contextlib import nullcontext
from functools import partial
from pathlib import Path
from threading import Event
from time import monotonic
from typing import TYPE_CHECKING

lazy import pywikibot
lazy from polars.exceptions import PolarsError
lazy from sqlalchemy.exc import SQLAlchemyError

from data.runtime.status import StatusReadCache, get_boot_id, read_status
from runtime.observability.collection_status import collection_run
from runtime.observability.dataset_updates import resumed_dataset_updates
from shared.config import (
    ARTICLE_REFRESH_MINUTES,
    TASK_DEFINITIONS,
    idle_priority,
)
from shared.toolforge.jobs import ARTICLE_ASSESSMENT_HISTORY
from shared.toolforge.state import article_backfill_deadline
lazy from data import project_base
lazy from data.articles import quality_history
lazy from data.articles.current_quality import (
    refresh_saved_quality as _refresh_saved_quality,
)
lazy from data.collection_leases import collection_lease
lazy from data.revision_invalidations import restriction_identity
lazy from runtime.fetch.project_observations import project_cycle
lazy from runtime.services.lifecycle import worker_deadline
lazy from shared.identity import configure_pywikibot
lazy from shared.sources.quarry.projects import query_pages_by_wikiproject
lazy from tasks.articles import assessment_history, revision_timeline
lazy from tasks.articles.current_authorship import (
    refresh_article_creators,
    refresh_article_editor_histories,
    refresh_current_versions,
    refresh_rating_cutoffs,
)
lazy from tasks.articles.quality_analysis import (
    observe_heads,
    refresh_quality_analysis as collect,
    unavailable_heads,
)
lazy from tasks.articles.quality_history_annotations import (
    refresh as refresh_quality_annotations,
)
lazy from tasks.articles.rating_history import refresh_rating_history
lazy from webservice.quality_pages import prepare_quality_pages

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from types import FrameType

    import polars as pl
    from pywikibot.site import BaseSite

_TASK_ID = "quality-analysis"
_AUTHOR_TASK_ID = "quality-authorship"
_MAX_PAGES = 50
_TIME_BUDGET = 60
_LIVE_CREATOR_SECONDS = 8
_LIVE_PROSE_SECONDS = 30
_PUBLIC_EDITOR_SECONDS = 15
_WORKER_TIMEOUT = 180
_TERMINATION_TIMEOUT = 10
_COVERAGE_SECONDS = 20
_WORKER_CHECKPOINT_SECONDS = 10
_MAX_BOOTSTRAP_PAGES = 500
_MAX_BOOTSTRAP_SECONDS = 300
_AUTHOR_RANGE_PAGES = 120
_AUTHOR_TIME_BUDGET = 360
_AUTHOR_WORKER_TIMEOUT = 480
_LOG = logging.getLogger(__name__)


def refresh_saved_quality(runtime: Path) -> bool:
    """Prepare optional saved views without stopping runtime startup.

    Args:
        runtime: Owner of the retained source facts and report cache.

    Returns:
        Whether a new report was prepared. Invalid or unavailable saved
        inputs are logged and leave the previous generation intact.
    """
    try:
        updated = _refresh_saved_quality(runtime)
        if updated or not (runtime / quality_history.COUNTS_PATH).is_file():
            prepare_quality_pages(runtime)
    except (OSError, ValueError, PolarsError) as error:
        _LOG.warning(
            "Saved current-quality projection unavailable (%s).",
            type(error).__name__,
            exc_info=True,
        )
        updated = False
    try:
        quality_history.prepare_directory(runtime)
    except (OSError, ValueError, PolarsError) as error:
        _LOG.warning(
            "Saved Article history directory unavailable (%s).",
            type(error).__name__,
            exc_info=True,
        )
    return updated


def publish_saved_quality(runtime: Path) -> None:
    """Generate Article Statistics outputs from saved evidence."""
    _refresh_saved_quality(runtime)
    quality_history.prepare_directory(runtime)
    quality_history.prepare_directory(runtime, wiki="enwiki")
    prepare_quality_pages(runtime)


def _foreground_active(status: dict, now: dt.datetime) -> bool:
    """Check recent observations from foreground jobs.

    Returns:
        Whether a foreground worker has a current active observation.
    """
    foreground = {
        "project-data",
        "newsletter-history",
        "newsletter-daily",
        "website",
        *TASK_DEFINITIONS,
    }
    for row in status.get("executions", {}).values():
        if (
            row.get("task_id") in foreground
            and row.get("outcome") in {"queued", "running"}
            and not row.get("finished_at")
        ):
            updated = dt.datetime.fromisoformat(row["updated_at"])
            if dt.timedelta(0) <= now - updated <= dt.timedelta(seconds=90):
                return True
    return False


def _toolforge_worker() -> bool:
    """Return whether the Toolforge service governs this child."""
    return os.environ.get("ARANAMI_TOOLFORGE_WORKER") == "1"


def _should_yield(
    runtime: Path,
    owner: str | None,
    stop: Event,
    task_id: str = _TASK_ID,
    *,
    cache: StatusReadCache | None = None,
) -> bool:
    """Stop source admissions for drain or foreground work.

    Returns:
        Whether this worker should leave saved partial progress intact.
    """
    if stop.is_set():
        return True
    if owner is None:
        return False
    now = dt.datetime.now(dt.UTC)
    if now.minute % ARTICLE_REFRESH_MINUTES in {
        ARTICLE_REFRESH_MINUTES - 1,
        0,
    }:
        return True
    status = read_status(runtime, cache=cache)
    if _toolforge_worker():
        return _foreground_active(status, now)
    scheduler = status.get("services", {}).get("scheduler", {})
    if (
        scheduler.get("boot_id") != owner
        or scheduler.get("lifecycle") != "running"
        or any(
            row.get("queued_since") is not None
            and idle_priority(name) < idle_priority(task_id)
            for schedules in scheduler.get("schedules", {}).values()
            for name, row in schedules.items()
        )
    ):
        return True
    return any(
        row.get("boot_id") == owner
        and row.get("task_id") != task_id
        and row.get("outcome") in {"queued", "running"}
        for row in status.get("executions", {}).values()
    )


def _terminate(child: subprocess.Popen) -> None:
    """Reap the worker before releasing execution ownership."""
    if child.poll() is None:
        child.terminate()
        try:
            child.wait(timeout=_TERMINATION_TIMEOUT)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()


def refresh_quality_analysis(*, toolforge_job: bool = False) -> None:
    """Advance article measurements and checkpoint completed batches.

    Args:
        toolforge_job: Use foreground observations from separate jobs
            for an idle pass.
    """
    _run_worker(
        _TASK_ID,
        None,
        _TIME_BUDGET,
        _WORKER_TIMEOUT,
        toolforge_job=toolforge_job,
    )


def refresh_quality_authorship(*, toolforge_job: bool = False) -> None:
    """Advance all-grade rating dates and credits in an idle worker.

    Unchanged talk and article revisions reuse the saved Parquet facts.

    Args:
        toolforge_job: Use foreground observations from separate jobs
            for an idle pass.
    """
    _run_worker(
        _AUTHOR_TASK_ID,
        _AUTHOR_RANGE_PAGES,
        _AUTHOR_TIME_BUDGET,
        _AUTHOR_WORKER_TIMEOUT,
        toolforge_job=toolforge_job,
    )


def refresh_assessment_histories() -> None:
    """Advance the article-dialog grade histories in one idle batch."""
    _run_worker(
        ARTICLE_ASSESSMENT_HISTORY,
        _MAX_PAGES,
        _TIME_BUDGET,
        _WORKER_TIMEOUT,
        toolforge_job=True,
    )


def _run_worker(
    task_id: str,
    max_pages: int | None,
    time_budget: float,
    timeout: float,
    *,
    toolforge_job: bool,
) -> None:
    """Own one bounded child without retaining its data or output.

    Raises:
        subprocess.CalledProcessError: The worker reported a failure.
    """
    if toolforge_job:
        now = dt.datetime.now(dt.UTC)
        remaining = (article_backfill_deadline(now) - now).total_seconds()
        if (deadline := worker_deadline()) is not None:
            remaining = min(remaining, deadline - monotonic())
        timeout = min(
            timeout,
            remaining - _COVERAGE_SECONDS - _TERMINATION_TIMEOUT,
        )
        time_budget = min(time_budget, timeout - _WORKER_CHECKPOINT_SECONDS)
        if time_budget <= 0:
            return
    runtime = Path.cwd().resolve()
    source = Path(__file__).resolve().parents[2]
    environment = {
        **os.environ,
        "PYTHONPATH": str(source),
        "PYTHONDONTWRITEBYTECODE": "1",
        "POLARS_MAX_THREADS": os.environ.get("POLARS_MAX_THREADS", "2"),
    }
    command = [
        sys.executable,
        "-B",
        "-m",
        "runtime.backfills.quality_analysis",
        "--collect",
        "--task",
        task_id,
        "--runtime",
        str(runtime),
        "--owner-boot",
        get_boot_id(),
        "--time-budget",
        str(time_budget),
    ]
    if max_pages is not None:
        command.extend(["--max-pages", str(max_pages)])
    if toolforge_job:
        environment["ARANAMI_TOOLFORGE_WORKER"] = "1"
    trigger = (
        "manual" if task_id == ARTICLE_ASSESSMENT_HISTORY else "scheduled"
    )
    with collection_run(task_id, trigger=trigger) as execution:
        environment["ARANAMI_DATASET_RUN_ID"] = execution.run_id
        child = subprocess.Popen(  # ruff: ignore[subprocess-without-shell-equals-true] - Fixed local command.
            command,
            cwd=runtime,
            env=environment,
        )
        try:
            result = child.wait(timeout=timeout)
            if result:
                raise subprocess.CalledProcessError(result, command)
        finally:
            _terminate(child)


def _collect(
    runtime: Path,
    owner: str | None,
    max_pages: int | None,
    time_budget: float,
    task_id: str = _TASK_ID,
) -> None:
    """Read a shared source cycle and checkpoint saved summaries."""
    stop = Event()
    toolforge_job = _toolforge_worker()
    epoch = restriction_identity(runtime) if toolforge_job else None
    deadline = monotonic() + time_budget if toolforge_job else float("inf")

    def request_stop(_signal: int, _frame: FrameType | None) -> None:
        """Finish the active request before leaving the worker."""
        stop.set()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    status_cache = StatusReadCache()
    last_check = float("-inf")
    paused = False

    def should_yield() -> bool:
        """Reuse scheduler state for up to one second.

        Returns:
            Whether collection should yield to other work.
        """
        nonlocal last_check, paused
        now = monotonic()
        if stop.is_set() or now >= deadline:
            return True
        if now - last_check < 1:
            return paused
        paused = (
            epoch is not None and restriction_identity(runtime) != epoch
        ) or _should_yield(runtime, owner, stop, task_id, cache=status_cache)
        # Validating a new generation can take longer than a poll.
        last_check = monotonic()
        return paused or stop.is_set() or last_check >= deadline

    if should_yield():
        return
    os.chdir(runtime)
    with (
        collection_lease(runtime, _AUTHOR_TASK_ID)
        if task_id == _AUTHOR_TASK_ID
        else nullcontext(enter_result=True)
    ) as acquired:
        if not acquired:
            return
        cycle = dt.datetime.now(dt.UTC)
        observed_at = project_base.observed_at(
            "zhwiki", cycle=cycle, runtime=runtime
        )
        if observed_at is None:
            _LOG.info("Waiting for this quarter's project membership.")
            return
        configure_pywikibot()
        with (
            resumed_dataset_updates(
                runtime,
                os.environ.get("ARANAMI_DATASET_RUN_ID"),
                task_id,
                owner,
            ),
            project_cycle(now=cycle),
        ):
            site = pywikibot.Site("zh", "wikipedia")
            membership = query_pages_by_wikiproject(site, "电子游戏")
            if toolforge_job and task_id == _AUTHOR_TASK_ID:
                time_budget = max(0, deadline - monotonic())
            _collect_group(
                task_id,
                site,
                membership,
                runtime,
                max_pages=max_pages,
                time_budget=time_budget,
                should_yield=should_yield,
                observed_at=observed_at,
            )
            if (
                task_id != ARTICLE_ASSESSMENT_HISTORY
                and not should_yield()
                and os.environ.get("ARANAMI_FETCH_ONLY") != "1"
            ):
                refresh_saved_quality(runtime)


def _collect_group(  # ruff: ignore[too-many-arguments] - Bind a cohort and its work budget.
    task_id: str,
    site: BaseSite,
    membership: pl.DataFrame,
    runtime: Path,
    *,
    max_pages: int | None,
    time_budget: float,
    should_yield: Callable[[], bool],
    observed_at: dt.datetime,
) -> None:
    """Advance the selected measurement from the pinned source clock."""
    if task_id == ARTICLE_ASSESSMENT_HISTORY:
        _collect_metadata(
            site,
            membership,
            runtime,
            observed_at=observed_at,
            should_yield=should_yield,
            charts=False,
        )
        return
    measure = _collect_authorship if task_id == _AUTHOR_TASK_ID else collect
    if max_pages is None and task_id == _AUTHOR_TASK_ID:
        max_pages = _MAX_PAGES
    measure(
        site,
        membership,
        runtime=runtime,
        max_pages=max_pages,
        time_budget=time_budget,
        should_yield=should_yield,
        observed_at=observed_at,
    )


def _collect_metadata(  # ruff: ignore[too-many-arguments] - Preserve exact source and scan scope.
    site: BaseSite,
    membership: pl.DataFrame,
    runtime: Path,
    *,
    observed_at: dt.datetime,
    should_yield: Callable[[], bool],
    charts: bool = True,
) -> None:
    """Advance article charts and banner history for this cohort."""
    try:
        if charts:
            revision_timeline.refresh(
                site,
                membership,
                runtime=runtime,
                should_yield=should_yield,
            )
    finally:
        assessment_history.refresh(
            site,
            membership,
            runtime=runtime,
            observed_at=observed_at,
            should_yield=should_yield,
            backfill=True,
        )


def collect_live_metadata(
    site: BaseSite,
    membership: pl.DataFrame,
    *,
    runtime: Path,
    observed_at: dt.datetime,
    should_yield: Callable[[], bool],
) -> None:
    """Checkpoint creators and the current cohort before enrichment.

    Args:
        site: Existing Chinese Wikipedia client in a shared text scope.
        membership: Complete freshly observed project cohort and heads.
        runtime: Runtime root owning the collected facts.
        observed_at: Actual UTC capture time of the shared cohort.
        should_yield: Check for cancellation or a reached pass deadline.

    Raises:
        ExceptionGroup: One or more independent sources failed.
    """
    if should_yield():
        return
    failures = []
    try:
        refresh_article_creators(
            site,
            membership,
            runtime=runtime,
            time_budget=_LIVE_CREATOR_SECONDS,
            should_yield=should_yield,
        )
    except (OSError, SQLAlchemyError, ValueError, PolarsError) as error:
        failures.append(error)
    steps = [
        partial(
            refresh_quality_annotations,
            site,
            membership,
            observed_at=observed_at,
            runtime=runtime,
            should_yield=should_yield,
        ),
        partial(
            _collect_metadata,
            site,
            membership,
            runtime,
            observed_at=observed_at,
            should_yield=should_yield,
        ),
        partial(
            refresh_rating_history,
            site,
            membership,
            runtime=runtime,
            max_requests=_MAX_PAGES,
            observed_at=observed_at,
            should_yield=should_yield,
        ),
        partial(
            refresh_rating_cutoffs,
            site,
            membership,
            runtime=runtime,
            observed_at=observed_at,
            should_yield=should_yield,
        ),
    ]
    if not should_yield():
        try:
            visibility = observe_heads(site, membership)
        except (OSError, SQLAlchemyError, ValueError) as error:
            failures.append(error)
        else:
            options = {
                "runtime": runtime,
                "observed_at": observed_at,
                "should_yield": should_yield,
            }
            steps.insert(
                0,
                partial(
                    collect,
                    site,
                    membership,
                    visibility=visibility,
                    time_budget=_LIVE_PROSE_SECONDS,
                    **options,
                ),
            )
            steps.insert(
                1,
                partial(
                    refresh_article_editor_histories,
                    site,
                    membership,
                    unavailable_revisions=visibility.unavailable,
                    time_budget=_PUBLIC_EDITOR_SECONDS,
                    **options,
                ),
            )
            steps.append(
                partial(
                    refresh_current_versions,
                    site,
                    membership,
                    unavailable_revisions=visibility.unavailable,
                    collect_creators=False,
                    **options,
                ),
            )
    for refresh in steps:
        if should_yield():
            break
        try:
            refresh()
        except (OSError, SQLAlchemyError, ValueError, PolarsError) as error:
            failures.append(error)
    if failures:
        message = "Some article metadata could not be updated."
        raise ExceptionGroup(message, failures)


def _collect_authorship(  # ruff: ignore[too-many-arguments] - Explicit request and time bounds.
    site: BaseSite,
    membership: pl.DataFrame,
    runtime: Path,
    *,
    max_pages: int,
    time_budget: float,
    should_yield: Callable[[], bool],
    observed_at: dt.datetime | None = None,
) -> None:
    """Share the available window between replay and metadata."""
    if time_budget <= 0 or should_yield():
        return
    start = monotonic()
    deadline = start + time_budget
    replay_deadline = start + time_budget / 2
    clock = {"observed_at": observed_at} if observed_at is not None else {}

    def replay_done() -> bool:
        """Include the target checkpoint in the replay window.

        Returns:
            Whether to defer attribution to the next pass.
        """
        return monotonic() >= replay_deadline or should_yield()

    try:
        unavailable = unavailable_heads(site, membership)
    except OSError, SQLAlchemyError, ValueError, PolarsError:
        _LOG.warning("Could not verify article visibility.", exc_info=True)
        unavailable = None
    try:
        if unavailable is not None and not replay_done():
            refresh_current_versions(
                site,
                membership,
                runtime=runtime,
                max_requests=max_pages,
                time_budget=max(0, replay_deadline - monotonic()),
                should_yield=replay_done,
                unavailable_revisions=unavailable,
                collect_creators=False,
                **clock,
            )
    finally:
        remaining = deadline - monotonic()
        if unavailable is not None and remaining > 0 and not should_yield():
            try:
                refresh_article_editor_histories(
                    site,
                    membership,
                    runtime=runtime,
                    time_budget=min(_PUBLIC_EDITOR_SECONDS, remaining / 4),
                    should_yield=should_yield,
                    unavailable_revisions=unavailable,
                    **clock,
                )
            except OSError, SQLAlchemyError, ValueError, PolarsError:
                _LOG.warning(
                    "Could not refresh public editor histories.", exc_info=True
                )
        remaining = deadline - monotonic()
        if remaining > 0 and not should_yield():
            refresh_rating_history(
                site,
                membership,
                runtime=runtime,
                max_requests=max_pages,
                time_budget=min(time_budget * 0.375, remaining * 2 / 3),
                should_yield=should_yield,
                **clock,
            )
            # A zero budget still saves the matching rating cohort.
            refresh_rating_cutoffs(
                site,
                membership,
                runtime=runtime,
                max_requests=max_pages,
                time_budget=max(0, deadline - monotonic()),
                should_yield=should_yield,
                **clock,
            )


def main(argv: Sequence[str] | None = None) -> None:
    """Validate worker bounds before any source clients are constructed.

    Args:
        argv: Explicit worker arguments, or the process command line.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--collect", action="store_true")
    parser.add_argument(
        "--task",
        choices=(
            _TASK_ID,
            _AUTHOR_TASK_ID,
            ARTICLE_ASSESSMENT_HISTORY,
        ),
        default=_TASK_ID,
    )
    parser.add_argument("--runtime", type=Path, default=Path.cwd())
    parser.add_argument("--owner-boot")
    parser.add_argument("--max-pages", type=int)
    parser.add_argument("--time-budget", type=float, default=_TIME_BUDGET)
    args = parser.parse_args(argv)
    if not args.collect:
        parser.error("--collect is required to run the background worker")
    maximum_budget = (
        _AUTHOR_TIME_BUDGET
        if args.task == _AUTHOR_TASK_ID
        else _MAX_BOOTSTRAP_SECONDS
    )
    if (
        (
            args.max_pages is not None
            and not 1 <= args.max_pages <= _MAX_BOOTSTRAP_PAGES
        )
        or not 0 < args.time_budget <= maximum_budget
        or (
            args.owner_boot is not None
            and re.fullmatch(r"[0-9a-f]{32}", args.owner_boot) is None
        )
    ):
        parser.error("worker bounds or owner identity are invalid")
    _collect(
        args.runtime.resolve(),
        args.owner_boot,
        args.max_pages,
        args.time_budget,
        args.task,
    )


if __name__ == "__main__":
    main()
