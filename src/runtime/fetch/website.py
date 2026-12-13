"""Collect dashboard reports from the selected Replica observation."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from time import monotonic

from data import project_base, project_data
from runtime.fetch.project_observations import project_cycle
from runtime.observability.collection_status import collection_run
from runtime.services.lifecycle import worker_deadline
from tasks.website.collect import LIVE_REPORTS, collect_dashboard
from tasks.zhwiki.homepage import saved_subjects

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


def _observed_at(now: dt.datetime, *, newsletter: bool) -> dt.datetime | None:
    """Return the completion time of the selected membership source."""
    if not newsletter:
        return project_base.observed_at("zhwiki", cycle=now)
    # The frozen membership can predate the first live base of the day.
    # Reuse the immutable snapshot reader shared with project_cycle.
    snapshot = project_data.read_snapshot("zhwiki", "电子游戏", now.date())
    if snapshot is None:
        return None
    return dt.datetime.fromisoformat(str(snapshot.manifest["calculated_at"]))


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
        observed = _observed_at(now, newsletter=newsletter)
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
