"""Generate dashboard data and assets from committed inputs."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from polars.exceptions import PolarsError

from data.newsletter.archive import DEFAULT_PATH, NewsletterDraftArchive
from data.website import (
    read_dashboard,
    read_report_cache,
    read_timestamp,
    save_snapshot,
    validate_dashboard_snapshot,
)
from runtime.fetch.consistency_repairs import save_dashboard_snapshot
from runtime.fetch.website import DEFAULT_DAYS, DEFAULT_OUTPUT, REVIEWS_OUTPUT
from runtime.observability.collection_status import collection_run
from shared.config import WEBSITE_REFRESH_INTERVALS
from shared.toolforge.state import record_completion
from tasks.website.collect import collect_dashboard
lazy from webservice.newsletter_charts import prepare_newsletter_charts


def _record_reviews_output(snapshot: dict) -> None:
    """Checkpoint the included review observation after the save."""
    reviews = snapshot["reports"]["reviews"]
    observation = read_timestamp(reviews["last_success_at"])
    if observation is not None and not reviews["failed"]:
        record_completion(Path.cwd(), REVIEWS_OUTPUT, observation)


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
        if not validate_dashboard_snapshot(snapshot):
            message = "Dashboard inputs did not produce a valid snapshot."
            raise ValueError(message)
        save_dashboard_snapshot(DEFAULT_OUTPUT, snapshot)
        _record_reviews_output(snapshot)


def pageviews_pending() -> bool:
    """Check if the dashboard still needs an accepted top list.

    Returns:
        Whether the saved observation is missing from the dashboard.
    """
    record = read_report_cache(
        DEFAULT_OUTPUT.with_name("pageviews.json"),
        "pageviews",
        DEFAULT_DAYS,
        dt.datetime.now(dt.UTC),
    )
    if record is None or not record["observed_at"]:
        return False
    try:
        snapshot = read_dashboard(DEFAULT_OUTPUT)
    except FileNotFoundError, ValueError, PolarsError, RecursionError:
        return True
    return (
        snapshot["reports"]["pageviews"]["last_success_at"]
        != record["observed_at"]
    )


def publish_reviews(now: dt.datetime) -> None:
    """Replace the dashboard's reviews with their saved observation.

    Raises:
        ValueError: Saved reviews cannot produce a valid dashboard.
    """
    try:
        snapshot = read_dashboard(DEFAULT_OUTPUT)
    except FileNotFoundError, ValueError, PolarsError, RecursionError:
        publish(now)
        return
    with collection_run("website", trigger="scheduled"):
        clock = dt.datetime.now(dt.UTC)
        record = read_report_cache(
            DEFAULT_OUTPUT.with_name("reviews.json"),
            "reviews",
            DEFAULT_DAYS,
            clock,
        )
        if record is None or record["failed"]:
            message = "The saved reviews are unavailable."
            raise ValueError(message)
        snapshot["reports"]["reviews"] = {
            "config_id": record["attempt_config_id"],
            "source_config_id": record["config_id"],
            "refresh_interval_seconds": WEBSITE_REFRESH_INTERVALS["reviews"],
            "last_success_at": record["observed_at"],
            "last_attempt_at": record["attempted_at"],
            "failed": False,
        }
        snapshot["reviews"] = record["data"]
        snapshot["errors"] = [
            error
            for error in snapshot["errors"]
            if error["section"] != "reviews"
        ]
        snapshot["updated_at"] = clock.isoformat(timespec="seconds")
        if not validate_dashboard_snapshot(snapshot):
            message = "Saved reviews did not produce a valid dashboard."
            raise ValueError(message)
        save_snapshot(DEFAULT_OUTPUT, snapshot)
        _record_reviews_output(snapshot)


def repair(now: dt.datetime) -> None:
    """Regenerate damaged dashboard output from saved report inputs."""
    try:
        read_dashboard(DEFAULT_OUTPUT)
    except FileNotFoundError, ValueError, PolarsError, RecursionError:
        publish(now)
        read_dashboard(DEFAULT_OUTPUT)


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
        if record is None or record.get("failed") or record["data"] is None:
            message = "The newsletter source observations are unavailable."
            raise FileNotFoundError(message)
        observed = read_timestamp(record["observed_at"])
        NewsletterDraftArchive(DEFAULT_PATH).save(
            record["data"],
            generated_at=observed,
        )
        prepare_newsletter_charts(DEFAULT_OUTPUT.parents[2], record["data"])
