"""Execute one isolated source or analysis workload for a UTC cycle."""

from __future__ import annotations

import datetime as dt
import logging
import os
from contextlib import contextmanager
from functools import partial
from importlib import import_module
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING

lazy import pywikibot

from data.collection_leases import collection_lease
from data.runtime.logs import open_run_log
from runtime.observability.collection_status import collection_run
from runtime.observability.execution import (
    execution_outcomes,
    execution_trigger,
)
from shared.config import (
    ARTICLE_REFRESH_MINUTES,
    PROJECT_DATA_SCOPES,
    TASK_DEFINITIONS,
)
from shared.toolforge.jobs import (
    ARTICLE_DATA,
    ARTICLE_HISTORY,
    ARTICLE_METADATA,
    ARTICLE_STATISTICS,
    ARTICLE_WORKLOADS,
    FETCH_WORKLOADS,
    MAINTENANCE,
    PAGEVIEWS,
    PROJECT_HOURLY,
    PROJECT_REVISIONS,
    PROJECT_SNAPSHOT,
    REPORT_WORKLOADS,
    TALK_REVISIONS,
    WEB_QUERY,
    WEBSITE_BADGES,
    WEBSITE_FETCH,
    WEBSITE_PAGEVIEWS,
    WEBSITE_REVIEWS,
    job_name,
)
from shared.toolforge.state import (
    article_history_cycle,
    article_source_deadline,
    completed,
    record_completion,
)
lazy from data.observations import (
    observation_scope,
    page_input_keys,
    project_snapshot_references,
)
lazy from data.project_data import latest_snapshot
lazy from data.project_revision_database import for_wiki as project_archive
lazy from data.revisions import RevisionStore
lazy from data.runtime.report_inputs import load_inputs, save_inputs
lazy from runtime.backfills import article_statistics, quality_analysis
lazy from runtime.fetch import (
    article_badges,
    article_query,
    newsletter_history,
    project_data,
    project_revisions,
    talk_revisions,
    website as sources,
)
lazy from runtime.fetch.project_observations import (
    DAILY_REPORTS,
    project_cycle,
)
lazy from runtime.reporting import website as output
lazy from runtime.services import lifecycle, maintenance
lazy from shared.identity import configure_pywikibot
lazy from shared.sources.cycle import source_cycle
lazy from shared.sources.quarry.projects import query_pages_by_wikiproject
lazy from shared.sources.revisions import revision_text_cache
lazy from tasks.enwiki import directory as english_directory

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    import polars as pl
    from pywikibot.site import BaseSite

NEWSLETTER = "newsletter-daily"
ARTICLE_OUTPUT = "article-statistics-output"
_HISTORY_WINDOW = dt.timedelta(seconds=55)
_ARTICLE_CHECKPOINT = dt.timedelta(seconds=5)
_LIVE_METADATA_WINDOW = dt.timedelta(seconds=100)
_PROJECT_REVISION_DEFAULT_SECONDS = 40
_PROJECT_REVISION_CHECKPOINT_SECONDS = 10
_LOGGER = logging.getLogger(__name__)
_WORKLOADS = {
    "fetch": {
        ARTICLE_DATA,
        ARTICLE_STATISTICS,
        PROJECT_SNAPSHOT,
        PROJECT_HOURLY,
        PROJECT_REVISIONS,
        WEB_QUERY,
        TALK_REVISIONS,
        NEWSLETTER,
        WEBSITE_REVIEWS,
        *FETCH_WORKLOADS,
        *TASK_DEFINITIONS,
        *ARTICLE_WORKLOADS,
    },
    "analyze": {ARTICLE_OUTPUT, PAGEVIEWS, *REPORT_WORKLOADS},
    "audit": {MAINTENANCE},
    "repair": {PROJECT_SNAPSHOT, "website"},
}


def _utc_now() -> dt.datetime:
    """Read the actual clock independently of the report cycle.

    Returns:
        The current UTC instant for source readiness and input expiry.
    """
    return dt.datetime.now(dt.UTC)


def _fetch_report(runtime: Path, name: str, cycle: dt.datetime) -> None:
    """Acquire and retain source inputs for a scheduled wiki report."""
    callback = import_module(f"runtime.reporting.{name}").fetch
    configure_pywikibot()
    with (
        collection_run(f"fetch-{name}", trigger="scheduled"),
        project_cycle(now=cycle, daily=name in DAILY_REPORTS),
    ):
        value = callback(
            pywikibot.Site("zh", "wikipedia"),
            _utc_now(),
        )
        save_inputs(
            runtime,
            name,
            cycle,
            (value, project_snapshot_references(), page_input_keys()),
        )


def _publish_report(runtime: Path, name: str, cycle: dt.datetime) -> None:
    """Analyze retained inputs and verify publication.

    Raises:
        RuntimeError: The report did not confirm completion.
    """
    inputs, snapshots, page_keys = load_inputs(runtime, name, cycle)
    if isinstance(inputs, dt.datetime):
        if inputs > _utc_now():
            return
        message = f"{name} needs inputs for a newer eligible report date."
        raise RuntimeError(message)
    callback = import_module(f"runtime.reporting.{name}").run
    with (
        observation_scope(snapshots, page_keys),
        execution_trigger("scheduled"),
        execution_outcomes() as outcomes,
    ):
        next_check = callback(inputs=inputs)
    if outcomes != ["success"] or (
        name in {"new_pages", "pageviews"} and next_check is None
    ):
        message = f"{name} still needs a confirmed report update."
        raise RuntimeError(message)


def collect_article_inputs(name: str) -> None:
    """Collect article evidence for later projection.

    Args:
        name: Prose or authorship collection workload.
    """
    os.environ["ARANAMI_FETCH_ONLY"] = "1"
    callback = (
        quality_analysis.refresh_quality_analysis
        if name == "quality-analysis"
        else quality_analysis.refresh_quality_authorship
    )
    callback(toolforge_job=True)


def _live_article_observation() -> tuple[BaseSite, pl.DataFrame, dt.datetime]:
    """Capture the current cohort before any of its consumers run.

    Returns:
        Wiki client, membership and UTC observation time.

    Raises:
        ValueError: Current project membership is missing.
    """
    site = pywikibot.Site("zh", "wikipedia")
    membership = query_pages_by_wikiproject(site, "电子游戏")
    if membership.is_empty():
        message = "Current article metadata requires project membership."
        raise ValueError(message)
    return site, membership, dt.datetime.now(dt.UTC)


def _refresh_english_directory(
    runtime: Path,
    cycle: dt.datetime,
    should_yield: Callable[[], bool],
    *,
    history_due: bool,
) -> None:
    """Use a bounded share of the article pass for the English list."""
    if should_yield():
        return
    snapshot = latest_snapshot(
        "enwiki", "Video games", cycle.date(), runtime=runtime
    )
    if snapshot is not None:
        stop_at = _utc_now() + dt.timedelta(seconds=40 if history_due else 60)
        english_directory.refresh(
            pywikibot.Site("en", "wikipedia"),
            snapshot.tables["members"],
            dt.datetime.fromisoformat(snapshot.manifest["calculated_at"]),
            runtime,
            should_yield=lambda: should_yield() or _utc_now() >= stop_at,
        )


def _refresh_article_data(runtime: Path, cycle: dt.datetime) -> None:
    """Refresh live sources and advance any due history sweep.

    Raises:
        ExceptionGroup: One or more independent source stages failed.
    """
    configure_pywikibot()
    deadline = article_source_deadline(cycle) - _ARTICLE_CHECKPOINT
    history = article_history_cycle(cycle)
    history_due = not completed(runtime, ARTICLE_HISTORY, history)
    current_deadline = deadline - _HISTORY_WINDOW if history_due else deadline

    def should_yield(stop_at: dt.datetime) -> bool:
        """Check whether the worker can start another request.

        Returns:
            Whether work should wait for the next pass.
        """
        now = dt.datetime.now(dt.UTC)
        return now >= stop_at or not lifecycle.enabled(runtime)

    current_yield = partial(should_yield, current_deadline)
    history_yield = partial(should_yield, deadline)
    revision_membership = partial(
        query_pages_by_wikiproject,
        include_titles=False,
    )
    failures: list[Exception] = []

    @contextmanager
    def attempt() -> Iterator[None]:
        """Retain each stage error for the worker's final outcome.

        Yields:
            Control to one independent article acquisition stage.
        """
        try:
            yield
        except Exception as error:  # ruff: ignore[blind-except] - Reraise after independent stages complete.
            failures.append(error)

    with (
        source_cycle(share_project_groups=True),
        revision_text_cache(
            None,
            factory=partial(RevisionStore.for_wiki, runtime),
        ),
    ):
        observation = None
        with attempt():
            _refresh_english_directory(
                runtime, cycle, current_yield, history_due=history_due
            )
        if not current_yield():
            with attempt():
                observation = _live_article_observation()
        if observation is not None and not current_yield():
            site, membership, observed_at = observation
            metadata_deadline = min(
                current_deadline, _utc_now() + _LIVE_METADATA_WINDOW
            )
            with (
                attempt(),
                collection_run(ARTICLE_METADATA, trigger="scheduled"),
            ):
                quality_analysis.collect_live_metadata(
                    site,
                    membership,
                    runtime=runtime,
                    observed_at=observed_at,
                    should_yield=partial(should_yield, metadata_deadline),
                )
        if not current_yield():
            with attempt():
                talk_revisions.refresh_inputs(
                    cycle,
                    membership_reader=revision_membership,
                    should_yield=current_yield,
                )
        if history_due and not history_yield():
            with attempt():
                if talk_revisions.refresh_inputs(
                    history,
                    membership_reader=revision_membership,
                    historical=True,
                    should_yield=history_yield,
                ):
                    record_completion(runtime, ARTICLE_HISTORY, history)
    if failures:
        message = "Some article data stages will retry."
        raise ExceptionGroup(message, failures)


def _refresh_project_revisions(runtime: Path, cycle: dt.datetime) -> None:
    """Advance both project archives through consecutive saved batches.

    Raises:
        ExceptionGroup: One or more project scans failed and will retry.
    """
    deadline = lifecycle.worker_deadline()
    stop_at = (
        deadline - _PROJECT_REVISION_CHECKPOINT_SECONDS
        if deadline is not None
        else monotonic() + _PROJECT_REVISION_DEFAULT_SECONDS
    )
    slot = _utc_now().minute // ARTICLE_REFRESH_MINUTES
    scopes = PROJECT_DATA_SCOPES[::-1] if slot % 2 else PROJECT_DATA_SCOPES
    failures = []
    configure_pywikibot()

    def should_yield(deadline: float) -> bool:
        """Return whether the collector should pause before a batch."""
        return monotonic() >= deadline or not lifecycle.enabled(runtime)

    for index, (language, project) in enumerate(scopes):
        if should_yield(stop_at):
            break
        started = monotonic()
        wiki_deadline = started + (stop_at - started) / (len(scopes) - index)
        wiki = f"{language}wiki"
        archive = project_archive(runtime, wiki)
        if archive is None:
            return
        try:
            snapshot = latest_snapshot(
                wiki, project, cycle.date(), runtime=runtime
            )
            if snapshot is None:
                continue
            complete = project_revisions.refresh(
                archive,
                pywikibot.Site(language, "wikipedia"),
                snapshot.tables["members"],
                runtime=runtime,
                should_yield=partial(should_yield, wiki_deadline),
            )
            _LOGGER.info(
                "%s revision history sweep complete: %s.", wiki, complete
            )
        except Exception as error:  # ruff: ignore[blind-except] - Finish the other wiki before reporting errors.
            failures.append(error)
    if failures:
        message = "Some project revision batches will retry."
        raise ExceptionGroup(message, failures)


def _project_pageviews(cycle: dt.datetime) -> None:
    """Publish accepted pageviews when the saved dashboard is behind.

    Raises:
        RuntimeError: The accepted top list still needs publication.
    """
    if not output.pageviews_pending():
        return
    with collection_lease(Path.cwd(), job_name("website")) as acquired:
        if not acquired:
            message = "The saved top list still needs publication."
            raise RuntimeError(message)
        if output.pageviews_pending():
            output.publish(cycle)


def _fetch_website(name: str, cycle: dt.datetime) -> None:
    """Refresh website inputs under the shared writer leases."""
    if name == WEBSITE_PAGEVIEWS:
        try:
            sources.fetch_pageviews(cycle)
        finally:
            _project_pageviews(cycle)
    elif name == WEBSITE_REVIEWS:
        with collection_lease(Path.cwd(), job_name("website")) as acquired:
            if acquired and sources.refresh_reviews(cycle):
                output.publish_reviews(cycle)
    elif name == WEBSITE_BADGES:
        article_badges.fetch(cycle)
    else:
        sources.fetch(cycle, newsletter=name == NEWSLETTER)


def _fetch(name: str, cycle: dt.datetime) -> None:
    """Invoke a dataset collector using the selected source boundary."""
    if name == PROJECT_SNAPSHOT:
        project_data.run(now=cycle, work="snapshot")
    elif name == PROJECT_HOURLY:
        project_data.run(now=cycle, work="hourly")
    elif name == WEB_QUERY:
        article_query.run()
    elif name == ARTICLE_DATA:
        _refresh_article_data(Path.cwd(), cycle)
    elif name == TALK_REVISIONS:
        maintenance.run(talk_cycle=cycle)
    elif name in {ARTICLE_STATISTICS, PROJECT_REVISIONS}:
        callback = {
            ARTICLE_STATISTICS: article_statistics.advance,
            PROJECT_REVISIONS: _refresh_project_revisions,
        }[name]
        callback(Path.cwd(), cycle)
    elif name == "newsletter-history":
        newsletter_history.run(now=cycle)
    elif name in {
        WEBSITE_FETCH,
        NEWSLETTER,
        WEBSITE_BADGES,
        WEBSITE_PAGEVIEWS,
        WEBSITE_REVIEWS,
    }:
        _fetch_website(name, cycle)
    elif name in TASK_DEFINITIONS:
        _fetch_report(Path.cwd(), name, cycle)
    else:
        collect_article_inputs(name)


def _analyze(name: str, cycle: dt.datetime) -> None:
    """Calculate and publish outputs from committed inputs."""
    if name in TASK_DEFINITIONS:
        _publish_report(Path.cwd(), name, cycle)
    elif name == NEWSLETTER:
        output.publish_newsletter()
    elif name == "website":
        output.publish(cycle)
    else:
        with collection_run(ARTICLE_OUTPUT, trigger="scheduled"):
            quality_analysis.publish_saved_quality(Path.cwd())


def _repair(name: str, cycle: dt.datetime) -> None:
    """Recheck a requested dataset under its normal writer lease."""
    if name == PROJECT_SNAPSHOT:
        project_data.run(now=cycle, work="snapshot", repair_invalid=True)
    else:
        output.repair(cycle)


def _audit(_name: str, _cycle: dt.datetime) -> None:
    """Record coverage at the time the saved data is checked."""
    maintenance.write_audit(Path.cwd(), dt.datetime.now(dt.UTC))


def run_workload(phase: str, name: str, cycle: dt.datetime) -> None:
    """Run a child under the workload lease.

    Raises:
        RuntimeError: Another invocation already owns the workload.
        ValueError: The workload does not belong to this phase.
    """
    if name not in _WORKLOADS.get(phase, ()):
        message = f"Unknown {phase} workload {name!r}."
        raise ValueError(message)
    lease = (
        name
        if phase == "audit"
        else job_name(
            WEBSITE_FETCH if name == WEBSITE_REVIEWS else name,
        )
    )
    with (
        open_run_log(),
        collection_lease(Path.cwd(), lease) as acquired,
    ):
        if not acquired:
            message = f"{name} already owns a live invocation."
            raise RuntimeError(message)
        callback = {
            "fetch": _fetch,
            "analyze": _analyze,
            "audit": _audit,
            "repair": _repair,
        }[phase]
        try:
            callback(name, cycle)
        except Exception:
            _LOGGER.exception("Workload %s failed in %s.", name, phase)
            raise
