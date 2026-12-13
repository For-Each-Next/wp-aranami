"""Collect dashboard reports from the selected Replica observation."""

from __future__ import annotations

from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING

from data import project_base
from runtime.fetch.project_observations import project_cycle
from runtime.observability.collection_status import collection_run
from runtime.services.lifecycle import worker_deadline
from tasks.website.collect import LIVE_REPORTS, collect_dashboard
from tasks.zhwiki.homepage import saved_subjects

if TYPE_CHECKING:
    import datetime as dt

DEFAULT_OUTPUT = Path("data/parsed/dashboard.json")
DEFAULT_DAYS = 100
_CHECKPOINT_SECONDS = 90


def fetch(now: dt.datetime, *, newsletter: bool = False) -> None:
    """Refresh the live sections or the day's newsletter sources."""
    key = "fetch-newsletter-daily" if newsletter else "website-fetch"
    reports = frozenset({"newsletter"}) if newsletter else LIVE_REPORTS
    _fetch_reports(now, key, reports, newsletter=newsletter)


def fetch_pageviews(now: dt.datetime) -> None:
    """Refresh the homepage's daily top list from current membership."""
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
        RuntimeError: A source observation is missing or incomplete.
    """
    with (
        collection_run(key, trigger="scheduled"),
        project_cycle(daily=newsletter, now=now),
        saved_subjects(
            DEFAULT_OUTPUT.with_name("zhwiki-homepage-subjects.parquet")
            if "recognized" in reports
            else None
        ),
    ):
        observed = project_base.observed_at(
            "zhwiki", cycle=now, daily=newsletter
        )
        if observed is None:
            message = f"{key} requires the selected project observation."
            raise RuntimeError(message)
        deadline = worker_deadline()
        snapshot = collect_dashboard(
            now.date(),
            DEFAULT_DAYS,
            only_reports=reports,
            cache_directory=DEFAULT_OUTPUT.parent,
            draft_archive_path=None,
            retry_failed=True,
            source_observed_at=observed,
            should_yield=(
                (lambda: monotonic() >= deadline - _CHECKPOINT_SECONDS)
                if deadline is not None
                else None
            ),
        )
        sections = snapshot.get("reports")
        if not isinstance(sections, dict) or any(
            not isinstance(status := sections.get(report), dict)
            or status.get("failed") is not False
            for report in reports
        ):
            message = f"{key} retained one or more failed source checks."
            raise RuntimeError(message)
