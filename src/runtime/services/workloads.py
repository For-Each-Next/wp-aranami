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
from typing import TYPE_CHECKING, TypeGuard

lazy import polars as pl
lazy import pywikibot

from data.collection_leases import collection_lease
from data.runtime.logs import open_run_log
from runtime.observability.collection_status import collection_run
from runtime.observability.execution import (
    execution_outcomes,
    execution_trigger,
)
from runtime.observability.worker import measure_work
from shared.config import (
    ARTICLE_REFRESH_MINUTES,
    PROJECT_DATA_SCOPES,
    TASK_DEFINITIONS,
)
from shared.support.timestamps import parse_utc_timestamp
from shared.toolforge.jobs import (
    ARTICLE_DATA,
    ARTICLE_HISTORY,
    ARTICLE_METADATA,
    ARTICLE_STATISTICS,
    ARTICLE_WORKLOADS,
    FETCH_WORKLOADS,
    MAINTENANCE,
    PAGE_CACHE,
    PAGEVIEWS,
    PROJECT_REFRESH,
    PROJECT_REVISIONS,
    REPORT_WORKLOADS,
    WEB_QUERY,
    WEBSITE_BADGES,
    WEBSITE_FETCH,
    WEBSITE_PAGEVIEWS,
    job_name,
)
from shared.toolforge.state import (
    article_history_cycle,
    article_source_deadline,
    completed,
    record_completion,
)
lazy from data import project_base
lazy from data.caching.http_views import needs_visibility_refresh
lazy from data.enwiki import current_snapshot
lazy from data.observations import (
    PAGE_INPUT_SCHEMA,
    observation_scope,
    page_input_keys,
    project_snapshot_references,
)
lazy from data.project_revision_database import for_wiki as project_archive
lazy from data.revision_invalidations import restriction_identity
lazy from data.revision_queue import drain_pending
lazy from data.runtime.report_inputs import load_inputs, save_inputs
lazy from runtime.backfills import (
    article_statistics,
    prose_history,
    quality_analysis,
    revision_migration,
)
lazy from runtime.fetch import (
    article_badges,
    article_query,
    history_reconciliation,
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
lazy from shared.sources.quarry.projects import query_pages_by_wikiproject
lazy from tasks.enwiki import directory as english_directory
lazy from webservice.quality_pages import quality_pages_ready
lazy from webservice.server import prepare_pages

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from pywikibot.site import BaseSite

NEWSLETTER = "newsletter-daily"
ARTICLE_OUTPUT = "article-statistics-output"
_HANDOFF_FIELDS = 3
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
        PROJECT_REFRESH,
        PROJECT_REVISIONS,
        WEB_QUERY,
        NEWSLETTER,
        *FETCH_WORKLOADS,
        *TASK_DEFINITIONS,
        *ARTICLE_WORKLOADS,
    },
    "analyze": {ARTICLE_OUTPUT, PAGE_CACHE, PAGEVIEWS, *REPORT_WORKLOADS},
    "audit": {MAINTENANCE},
}


def _utc_now() -> dt.datetime:
    """Read the actual clock independently of the report cycle.

    Returns:
        The current UTC instant for source readiness and input expiry.
    """
    return dt.datetime.now(dt.UTC)


def _fetch_report(runtime: Path, name: str, cycle: dt.datetime) -> None:
    """Acquire and retain source inputs for a scheduled wiki report."""
    epoch = restriction_identity(runtime)
    callback = import_module(f"runtime.reporting.{name}").fetch
    configure_pywikibot()
    with (
        collection_run(f"fetch-{name}", trigger="scheduled"),
        project_cycle(now=cycle, daily=name in DAILY_REPORTS),
    ):
        value = callback(
            pywikibot.Site("zh", "wikipedia"),
            _utc_now(),
            **({"cycle": cycle} if name == "dyks" else {}),
        )
        save_inputs(
            runtime,
            name,
            cycle,
            (value, project_snapshot_references(), page_input_keys()),
            epoch=epoch,
        )


def _snapshot_records(value: object) -> TypeGuard[list[dict[str, str]]]:
    """Check the wire shape before establishing a publication scope.

    Returns:
        Whether all snapshot references have the required identities.
    """
    return isinstance(value, list) and all(
        isinstance(row, dict)
        and row.get("wiki")
        and row.get("project")
        and all(
            isinstance(k, str) and isinstance(v, str) for k, v in row.items()
        )
        for row in value
    )


def _publish_report(runtime: Path, name: str, cycle: dt.datetime) -> None:
    """Analyze retained inputs and verify publication.

    Raises:
        RuntimeError: The report did not confirm completion.
    """
    stored = load_inputs(runtime, name, cycle)
    if not isinstance(stored, tuple) or len(stored) != _HANDOFF_FIELDS:
        message = f"Malformed {name} report handoff."
        raise RuntimeError(message)
    inputs, snapshots, page_keys = stored
    if (
        not _snapshot_records(snapshots)
        or not isinstance(page_keys, pl.DataFrame)
        or page_keys.schema != pl.Schema(PAGE_INPUT_SCHEMA)
    ):
        message = f"Invalid {name} report provenance."
        raise RuntimeError(message)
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


def _live_article_observation(
    cycle: dt.datetime,
) -> tuple[BaseSite, pl.DataFrame, dt.datetime]:
    """Read the published Chinese cohort and its exact source instant.

    Returns:
        Wiki client, membership and UTC observation time.

    Raises:
        ValueError: Current project membership is missing.
    """
    site = pywikibot.Site("zh", "wikipedia")
    membership = query_pages_by_wikiproject(site, "电子游戏")
    observed_at = project_base.observed_at("zhwiki", cycle=cycle)
    if membership.is_empty() or observed_at is None:
        message = "Current article metadata requires project membership."
        raise ValueError(message)
    return site, membership, observed_at


def _refresh_english_directory(
    runtime: Path,
    cycle: dt.datetime,
    should_yield: Callable[[], bool],
    *,
    history_due: bool,
) -> None:
    """Use a bounded share of the article pass for the English list.

    Raises:
        ValueError: This cycle has no committed English membership.
    """
    if should_yield():
        return
    snapshot = current_snapshot(runtime, cycle.date(), cycle=cycle)
    if snapshot is None:
        message = "Missing English article observation for this cycle."
        raise ValueError(message)
    site = pywikibot.Site("en", "wikipedia")
    observed_at = parse_utc_timestamp(snapshot.manifest.get("calculated_at"))
    if observed_at is None:
        message = "Missing English Replica completion time."
        raise ValueError(message)
    members = snapshot.tables["members"]
    stop_at = _utc_now() + dt.timedelta(seconds=60 if history_due else 90)

    def expired() -> bool:
        return should_yield() or _utc_now() >= stop_at

    history_reconciliation.reconcile_history(
        runtime,
        site,
        members.rename({
            "rev_id": "page_revision",
            "talk_page_rev": "talk_revision",
        }),
        observed_at,
        should_yield=expired,
    )
    english_directory.refresh(
        site,
        members,
        observed_at,
        runtime,
        categories=snapshot.tables["categories"],
        should_yield=expired,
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

    with project_cycle(now=cycle):
        if not current_yield():
            with attempt():
                talk_revisions.refresh_inputs(
                    cycle,
                    membership_reader=revision_membership,
                    should_yield=partial(
                        should_yield,
                        min(
                            current_deadline,
                            _utc_now() + dt.timedelta(seconds=70),
                        ),
                    ),
                )
        observation = None
        with attempt():
            _refresh_english_directory(
                runtime, cycle, current_yield, history_due=history_due
            )
        if not current_yield():
            with attempt():
                observation = _live_article_observation(cycle)
        if observation is not None and not current_yield():
            site, membership, observed_at = observation
            metadata_deadline = min(
                current_deadline, _utc_now() + _LIVE_METADATA_WINDOW
            )
            with (
                attempt(),
                collection_run(ARTICLE_METADATA, trigger="scheduled"),
            ):
                history_reconciliation.reconcile_history(
                    runtime,
                    site,
                    membership,
                    observed_at,
                    should_yield=partial(should_yield, metadata_deadline),
                )
                quality_analysis.collect_live_metadata(
                    site,
                    membership,
                    runtime=runtime,
                    observed_at=observed_at,
                    should_yield=partial(should_yield, metadata_deadline),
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


def _revision_should_yield(
    runtime: Path, epoch: tuple[int, ...], deadline: float
) -> bool:
    """Check the shared guards before admitting another batch.

    Returns:
        Whether the worker must pause.
    """
    return (
        monotonic() >= deadline
        or not lifecycle.enabled(runtime)
        or restriction_identity(runtime) != epoch
    )


def _sweep_revision_wikis(
    runtime: Path,
    cycle: dt.datetime,
    scopes: list[tuple[str, str]],
    stop_at: float,
    epoch: tuple[int, ...],
) -> bool:
    """Advance the ordinary archive sweeps in their shared window.

    Returns:
        Whether every requested wiki sweep completed.

    Raises:
        ExceptionGroup: One or more project scans failed and will retry.
    """
    failures = []
    boundary = article_history_cycle(cycle)
    should_yield = partial(_revision_should_yield, runtime, epoch)
    unfinished = len(scopes)
    configure_pywikibot()
    for index, (language, project) in enumerate(scopes):
        if should_yield(stop_at):
            break
        started = monotonic()
        wiki_deadline = started + (stop_at - started) / (len(scopes) - index)
        wiki = f"{language}wiki"
        sweep = f"{PROJECT_REVISIONS}-sweep-{wiki}"
        archive = project_archive(runtime, wiki)
        if archive is None:
            return False
        try:
            members = project_base.members(
                wiki, project, cycle=cycle, runtime=runtime
            )
            complete = project_revisions.refresh(
                archive,
                pywikibot.Site(language, "wikipedia"),
                members,
                runtime=runtime,
                should_yield=partial(should_yield, wiki_deadline),
                publication_epoch=epoch,
            )
            if complete:
                record_completion(runtime, sweep, boundary)
            _LOGGER.info(
                "%s revision history sweep complete: %s.", wiki, complete
            )
        except Exception as error:  # ruff: ignore[blind-except] - Finish the other wiki before reporting errors.
            failures.append(error)
            continue
        unfinished -= bool(complete)
    if failures:
        message = "Some project revision batches will retry."
        raise ExceptionGroup(message, failures)
    return not unfinished


def _refresh_project_revisions(runtime: Path, cycle: dt.datetime) -> None:
    """Share idle time between migration, prose and wiki sweeps."""
    deadline = lifecycle.worker_deadline()
    stop_at = (
        deadline - _PROJECT_REVISION_CHECKPOINT_SECONDS
        if deadline is not None
        else monotonic() + _PROJECT_REVISION_DEFAULT_SECONDS
    )
    boundary = article_history_cycle(cycle)
    scopes = [
        (language, project)
        for language, project in PROJECT_DATA_SCOPES
        if not completed(
            runtime, f"{PROJECT_REVISIONS}-sweep-{language}wiki", boundary
        )
    ]
    if (_utc_now().minute // ARTICLE_REFRESH_MINUTES) % 2:
        scopes.reverse()
    epoch = restriction_identity(runtime)
    should_yield = partial(_revision_should_yield, runtime, epoch)
    revision_migration.advance(
        runtime, should_yield=partial(should_yield, stop_at)
    )
    history_stop = (monotonic() + stop_at) / 2 if scopes else stop_at
    prose_history.advance(
        runtime, should_yield=partial(should_yield, history_stop)
    )
    if scopes and _sweep_revision_wikis(
        runtime, cycle, scopes, stop_at, epoch
    ):
        prose_history.advance(
            runtime, should_yield=partial(should_yield, stop_at)
        )


def _fetch_website(name: str, cycle: dt.datetime) -> None:
    """Refresh website inputs under the shared writer leases."""
    if name == WEBSITE_PAGEVIEWS:
        sources.fetch_pageviews(cycle)
    elif name == WEBSITE_BADGES:
        article_badges.fetch(cycle)
    else:
        sources.fetch(cycle, newsletter=name == NEWSLETTER)


def _fetch(name: str, cycle: dt.datetime) -> None:
    """Invoke a dataset collector using the selected source boundary."""
    if name == PROJECT_REFRESH:
        project_data.run(now=cycle, repair_invalid=True)
    elif name == WEB_QUERY:
        article_query.run(cycle)
    elif name == ARTICLE_DATA:
        _refresh_article_data(Path.cwd(), cycle)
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
    }:
        _fetch_website(name, cycle)
    elif name in TASK_DEFINITIONS:
        _fetch_report(Path.cwd(), name, cycle)
    else:
        collect_article_inputs(name)


def _project_articles(runtime: Path, epoch: tuple[int, ...]) -> None:
    """Rebuild saved article views from a single visibility generation.

    Raises:
        ValueError: A restriction invalidated the projection.
    """
    with collection_run(ARTICLE_OUTPUT, trigger="scheduled"):
        quality_analysis.publish_saved_quality(runtime)
        if restriction_identity(runtime) != epoch:
            message = "Article visibility changed during projection."
            raise ValueError(message)


def _prepare_pages(runtime: Path, cycle: dt.datetime) -> None:
    """Publish HTTP views only from settled saved article projections.

    The shared article writer lease is held by the calling service.

    Raises:
        RuntimeError: A competing worker owns article projection.
        ValueError: The recovery worker lost its saved projections.
    """
    epoch = drain_pending(runtime)
    expected = lifecycle.expected_visibility()
    if expected is not None and str(epoch) != expected:
        message = "Article visibility changed before HTTP recovery."
        raise ValueError(message)
    if not quality_pages_ready(runtime):
        if expected is not None:
            message = "Article presets changed before HTTP recovery."
            raise ValueError(message)
        with collection_lease(runtime, job_name(ARTICLE_OUTPUT)) as acquired:
            if not acquired:
                message = "Article projection is already running."
                raise RuntimeError(message)
            _project_articles(runtime, epoch)
    prepare_pages(runtime, cycle, expected_epoch=epoch)


def _analyze(name: str, cycle: dt.datetime) -> None:
    """Calculate and publish outputs from committed inputs.

    Raises:
        ValueError: An interrupted mirror write needs reconciliation.
    """
    runtime = Path.cwd()
    if (
        name in {ARTICLE_OUTPUT, PAGE_CACHE}
        and completed(runtime, maintenance.PROJECT_REVISIONS_ACTIVE, cycle)
        and needs_visibility_refresh(runtime, cycle)
    ):
        message = "An interrupted mirror update blocks early recovery."
        raise ValueError(message)
    if name in TASK_DEFINITIONS:
        _publish_report(runtime, name, cycle)
    elif name == PAGE_CACHE:
        _prepare_pages(runtime, cycle)
    elif name == NEWSLETTER:
        output.publish_newsletter()
    elif name == "website":
        output.publish(cycle)
    else:
        _project_articles(runtime, drain_pending(runtime))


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
    lease = name if phase == "audit" else job_name(name)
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
        }[phase]
        try:
            with measure_work(phase, name, cycle):
                callback(name, cycle)
        except Exception:
            _LOGGER.exception("Workload %s failed in %s.", name, phase)
            raise
