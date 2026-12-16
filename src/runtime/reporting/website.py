"""Generate dashboard data and assets from committed inputs."""

from __future__ import annotations

import datetime as dt
import logging

from data import project_base
from data.caching.dashboard_visibility import ranking_cards
from data.newsletter.archive import DEFAULT_PATH, NewsletterDraftArchive
from data.website import (
    ranking_sources,
    read_dashboard,
    read_report_cache,
    read_timestamp,
    validate_dashboard_snapshot,
)
from runtime.fetch.consistency_repairs import save_dashboard_snapshot
from runtime.fetch.website import DEFAULT_DAYS, DEFAULT_OUTPUT
from runtime.observability.collection_status import collection_run
from tasks.website.collect import LIVE_REPORTS, collect_dashboard
lazy from webservice.newsletter_charts import prepare_newsletter_charts

_LOGGER = logging.getLogger(__name__)


def _completed(report: object, observed: dt.datetime) -> bool:
    """Return whether a live report matches the selected capture."""
    return (
        isinstance(report, dict)
        and report.get("failed") is False
        and read_timestamp(report.get("last_success_at")) == observed
    )


def _complete_ranking(
    snapshot: dict, cycle: dt.datetime, observed: dt.datetime
) -> dict | None:
    """Return a ranking with this cycle's verified introductions."""
    ranking = snapshot.get("pageviews")
    if not ranking or not ranking["items"]:
        return ranking
    cards = ranking_cards(
        DEFAULT_OUTPUT.parents[2], snapshot, cycle=cycle, observed=observed
    )
    return {**ranking, "items": cards} if cards is not None else None


def _select_ranking(
    snapshot: dict, cycle: dt.datetime, observed: dt.datetime
) -> None:
    """Publish traffic, its source and its introductions together."""
    candidate = snapshot.get("pageviews")
    if not candidate:
        return
    ready = _complete_ranking(snapshot, cycle, observed)
    if ready is not None:
        snapshot["pageviews"] = ready
        return

    _LOGGER.warning("Deferring a ranking with pending introductions.")
    try:
        previous = read_dashboard(DEFAULT_OUTPUT)
    except OSError, ValueError:
        previous = None
    report = snapshot["reports"]["pageviews"]
    previous_report = {}
    pending_sources = ranking_sources(candidate)
    snapshot["sources"] = [
        source
        for source in snapshot["sources"]
        if source["url"] not in pending_sources
    ]
    if (
        previous
        and read_timestamp(previous["updated_at"]) <= observed
        and previous["pageviews"] is not None
        and read_timestamp(previous["reports"]["pageviews"]["last_success_at"])
        <= read_timestamp(report["last_attempt_at"])
    ):
        ready = _complete_ranking(previous, cycle, observed)
        if ready is not None:
            previous_report = previous["reports"]["pageviews"]
            retained_sources = ranking_sources(ready)
            snapshot["sources"].extend(
                source
                for source in previous["sources"]
                if source["url"] in retained_sources
            )
    snapshot["pageviews"] = ready
    for field in ("source_config_id", "last_success_at"):
        report[field] = previous_report.get(field)


def publish(now: dt.datetime) -> None:
    """Assemble the saved dashboard and maintenance proposals.

    Raises:
        ValueError: The assembled dashboard is invalid.
    """
    with collection_run("website", trigger="scheduled"):
        snapshot = collect_dashboard(
            now.date(),
            DEFAULT_DAYS,
            only_reports=frozenset(),
            cache_directory=DEFAULT_OUTPUT.parent,
        )
        observed = project_base.observed_at("zhwiki", cycle=now)
        reports = snapshot.get("reports")
        if (
            observed is None
            or not isinstance(reports, dict)
            or any(
                not _completed(reports.get(name), observed)
                for name in LIVE_REPORTS
            )
        ):
            message = "Dashboard sections require one complete project cycle."
            raise ValueError(message)
        snapshot["updated_at"] = observed.isoformat()
        if not validate_dashboard_snapshot(snapshot):
            message = "Dashboard inputs did not produce a valid snapshot."
            raise ValueError(message)
        _select_ranking(snapshot, now, observed)
        if not validate_dashboard_snapshot(snapshot):
            message = "Selected dashboard ranking is invalid."
            raise ValueError(message)
        save_dashboard_snapshot(DEFAULT_OUTPUT, snapshot)


def publish_newsletter() -> None:
    """Generate the draft archive and charts from saved facts.

    Raises:
        FileNotFoundError: No successful newsletter record exists.
    """
    with collection_run("newsletter-daily", trigger="scheduled"):
        record = read_report_cache(
            DEFAULT_OUTPUT.with_name("newsletter.json"),
            "newsletter",
            DEFAULT_DAYS,
            dt.datetime.now(dt.UTC),
        )
        data = record.get("data") if record else None
        if (
            record is None
            or record.get("failed")
            or not isinstance(data, dict)
        ):
            message = "The newsletter source observations are unavailable."
            raise FileNotFoundError(message)
        observed = read_timestamp(record["observed_at"])
        NewsletterDraftArchive(DEFAULT_PATH).save(
            data,
            generated_at=observed,
        )
        prepare_newsletter_charts(DEFAULT_OUTPUT.parents[2], data)
