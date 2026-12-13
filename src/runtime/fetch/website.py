"""Collect sources for the website and the daily newsletter."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pywikibot

from data.website import read_report_cache, read_timestamp
from runtime.fetch.project_observations import project_cycle
from runtime.observability.collection_status import collection_run
from shared.config import WEBSITE_REFRESH_INTERVALS
from shared.identity import configure_pywikibot
from shared.toolforge.state import completed
from tasks.website.collect import REPORT_KEYS, collect_dashboard
from tasks.website.review_sources import observe_review_sources

DEFAULT_OUTPUT = Path("data/parsed/dashboard.json")
DEFAULT_DAYS = 100
REVIEWS_OUTPUT = "website-reviews-output"


def fetch(now: dt.datetime, *, newsletter: bool = False) -> None:
    """Refresh due website or newsletter sources."""
    key = "fetch-newsletter-daily" if newsletter else "website-fetch"
    reports = (
        frozenset({"newsletter"})
        if newsletter
        else frozenset(REPORT_KEYS) - {"newsletter", "pageviews"}
    )
    _fetch_reports(now, key, reports, newsletter=newsletter)


def fetch_pageviews(now: dt.datetime) -> None:
    """Refresh the homepage's top list independently."""
    _fetch_reports(now, "website-pageviews", frozenset({"pageviews"}))


def _fetch_reports(
    now: dt.datetime,
    key: str,
    reports: frozenset[str],
    *,
    newsletter: bool = False,
) -> None:
    """Collect selected reports using the workload's project inputs.

    Raises:
        RuntimeError: A selected report needs a subsequent source check.
    """
    with (
        collection_run(key, trigger="scheduled"),
        project_cycle(daily=newsletter, now=now),
    ):
        snapshot = collect_dashboard(
            now.date(),
            DEFAULT_DAYS,
            only_reports=reports,
            cache_directory=DEFAULT_OUTPUT.parent,
            draft_archive_path=None,
            retry_failed=True,
            check_review_sources="reviews" in reports and now.hour != 0,
        )
        if any(snapshot["reports"][report]["failed"] for report in reports):
            message = f"{key} retained one or more failed source checks."
            raise RuntimeError(message)


def refresh_reviews(now: dt.datetime) -> bool:
    """Refresh the website's review report when its source heads change.

    Use the normal website fetch and output leases. A failed projection
    retries from committed inputs before another source check.

    Returns:
        Whether to publish the saved website reports.

    Raises:
        RuntimeError: Review collection failed.
    """
    clock = dt.datetime.now(dt.UTC)
    record = read_report_cache(
        DEFAULT_OUTPUT.with_name("reviews.json"),
        "reviews",
        DEFAULT_DAYS,
        clock,
    )
    signature = None
    if record is not None and not record["failed"]:
        signature = record.get("review_source_signature")
        observed = read_timestamp(record["observed_at"])
        expires = dt.timedelta(seconds=WEBSITE_REFRESH_INTERVALS["reviews"])
        if observed is None or clock - observed >= expires:
            signature = None
        if signature and not completed(Path.cwd(), REVIEWS_OUTPUT, observed):
            return True

    configure_pywikibot()
    sources = observe_review_sources(pywikibot.Site("zh", "wikipedia"), clock)
    if sources.signature == signature:
        return False
    with (
        collection_run("website-fetch", trigger="scheduled"),
        project_cycle(now=now),
    ):
        snapshot = collect_dashboard(
            now.date(),
            DEFAULT_DAYS,
            only_reports=frozenset({"reviews"}),
            cache_directory=DEFAULT_OUTPUT.parent,
            draft_archive_path=None,
            review_sources=sources,
        )
        if snapshot["reports"]["reviews"]["failed"]:
            message = "The live review sources need a retry."
            raise RuntimeError(message)
    return True
