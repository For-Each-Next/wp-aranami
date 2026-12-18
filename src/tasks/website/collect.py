"""Refresh independent read-only Chinese project dashboard reports.

Successful reports retain their dates and refresh times across restarts.
Due selection precedes wiki clients. Page requests and saved status
never initiate source collection.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import logging
import math
from functools import cache, partial
from itertools import zip_longest
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict, TypeGuard

import polars as pl
import pywikibot

from data.articles import milestone_store as article_milestones
from data.articles.history_store import content_digest
from data.articles.storage import HISTORY_PATH, MILESTONES_PATH
from data.caching.extracts import ExtractCache
from data.newsletter.archive import (
    DEFAULT_PATH as DRAFT_ARCHIVE_PATH,
    NewsletterDraftArchive,
)
from data.newsletter.observations import OBSERVATIONS_PATH
from data.observations import membership_observed_at
from data.project_data import ACTIVATION_DATE
from data.runtime.progress import progress_work, report_progress
from data.website import (
    APPEARANCE_SECTIONS,
    FEATURED_SCHEDULE_DAYS,
    MAX_DAYS,
    REPORT_KEYS,
    SHOWCASE_LIMIT,
    SHOWCASE_SECTIONS,
    SNAPSHOT_SCHEMA,
    homepage_observations,
    is_homepage_appearance,
    ranking_sources,
    read_report_cache,
    read_timestamp,
    save_report_cache,
    valid_homepage_forecast,
    valid_report_data,
)
from shared.config import (
    HOMEPAGE_FORECAST_DAYS,
    PAGEVIEWS_START_HOUR,
    REFRESH_SECONDS,
    WEBSITE_REFRESH_INTERVALS,
)
from shared.identity import configure_pywikibot
from shared.newsletter import Issue
from shared.sources.quarry.projects import query_pages_by_wikiproject
from shared.sources.wiki import WikiReader
from shared.support.titles import page_url
from tasks.website import pageviews
from tasks.website.review_sources import ReviewSources, observe_review_sources
from tasks.zhwiki import (
    consistency,
    discussions,
    homepage,
    project_alerts,
    reviews,
)
from tasks.zhwiki.game_titles import refresh_game_titles
from tasks.zhwiki.newsletter.refresh import collect_newsletter
from tasks.zhwiki.review_milestones import retain_review_milestones

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

_LOGGER = logging.getLogger(__name__)
_REPORT_LABELS = {
    "reviews": "current content reviews",
    "project_alerts": "project maintenance alerts",
    "consistency": "source consistency checks",
    "recognized": "recognized Chinese content",
    "dyk": "DYK highlights",
    "pageviews": "popular articles",
    "news_history": "news and history",
    "newsletter": "quarterly newsletter drafts",
}
LIVE_REPORTS = frozenset(REPORT_KEYS) - {"newsletter", "pageviews"}
_BOLD_SUBJECT_CONTRACT = "displayed-bold-subjects:1"
_PRIOR_NEWS_CONTRACTS = (_BOLD_SUBJECT_CONTRACT, "displayed-bold-news:2")
_SUBJECT_CONTRACTS = {
    "dyk": _BOLD_SUBJECT_CONTRACT,
    "news_history": "displayed-bold-news:3",
}


def _display_titles(value: object) -> list[str]:
    """Extract title strings at the saved-report JSON parser boundary.

    Returns:
        Article titles and discussion headings eligible for display.
    """
    result = []
    if isinstance(value, dict):
        if value.get("date_kind") in {"scheduled", "estimated"}:
            return result
        for key, item in value.items():
            if key == "homepage_forecasts" or (
                key == "title" and "title_variants" in value
            ):
                continue
            if key in {"title", "subject_title"} and isinstance(item, str):
                result.append(item)
            elif isinstance(item, dict | list):
                result.extend(_display_titles(item))
    elif isinstance(value, list):
        for item in value:
            result.extend(_display_titles(item))
    return result


def enrich_project_assessments(
    records: list[dict[str, object]],
    membership: pl.DataFrame | None,
) -> list[dict[str, object]]:
    """Attach current project assessments without changing article rows.

    Args:
        records: Article records with canonical Chinese titles.
        membership: Shared project metadata, or none when unavailable.

    Returns:
        Records in their original order with nullable assessment fields.
        Exact duplicate metadata is collapsed. Conflicting assessments
        for a title are omitted, as are non-main namespace assessments.
        Unknown nonempty labels remain raw values for presentation.
        Original counts and dates retain their exact observed values.
    """
    if not records:
        return []
    schema = {
        "title": pl.String,
        "assessment_class": pl.String,
        "assessment_importance": pl.String,
    }
    metadata = pl.DataFrame(schema=schema)
    if membership is not None and {
        "full_title",
        "page_namespace",
    }.issubset(membership.columns):
        expressions = []
        for source, target in (
            ("pa_class", "assessment_class"),
            ("pa_importance", "assessment_importance"),
        ):
            column = (
                pl.col(source).cast(pl.String, strict=False)
                if source in membership.columns
                else pl.lit(None, dtype=pl.String)
            )
            expressions.append(
                pl
                .when(column.str.strip_chars().eq(""))
                .then(None)
                .otherwise(column)
                .alias(target),
            )
        metadata = (
            membership
            .filter(pl.col("page_namespace") == 0)
            .select(
                pl.col("full_title").cast(pl.String).alias("title"),
                *expressions,
            )
            .unique()
            .unique(subset="title", keep="none")
        )
    assessments = (
        pl
        .DataFrame(
            {"title": [record["title"] for record in records]},
            schema={"title": pl.String},
        )
        .with_row_index("_order")
        .join(metadata, on="title", how="left", validate="m:1")
        .sort("_order")
        .select("assessment_class", "assessment_importance")
        .to_dicts()
    )
    return [
        {**record, **assessment}
        for record, assessment in zip(records, assessments, strict=True)
    ]


def _article_list(value: object) -> TypeGuard[list[dict[str, object]]]:
    """Return whether an observation holds article records."""
    return isinstance(value, list) and all(
        isinstance(row, dict) for row in value
    )


def _items(data: dict[str, object]) -> list[dict[str, object]]:
    """Select the rows in a review or Pageviews observation.

    Returns:
        The list of source rows before enrichment.

    Raises:
        ValueError: The source returned an invalid list of records.
    """
    rows = data["items"]
    if not _article_list(rows):
        message = "A dashboard article section requires a list of records."
        raise ValueError(message)
    return rows


def report_intervals(
    values: Mapping[str, float] | None = None,
) -> dict[str, float]:
    """Validate independently configurable report refresh periods.

    Args:
        values: Optional report-key to interval-in-seconds overrides.

    Returns:
        Quarter-hour reviews, consistency checks, and main-page reports,
        with daily Pageviews and newsletters.

    Raises:
        ValueError: A report is unknown or an interval is not positive.
    """
    result = dict(WEBSITE_REFRESH_INTERVALS)
    for key, interval in (values or {}).items():
        if (
            key not in result
            or isinstance(interval, bool)
            or not isinstance(interval, int | float)
            or not math.isfinite(interval)
            or interval <= 0
        ):
            message = f"Invalid dashboard refresh interval: {key}."
            raise ValueError(message)
        result[key] = float(interval)
    return result


def _pageviews_due(
    data: object,
    attempted: dt.datetime | None,
    clock: dt.datetime,
) -> bool:
    """Check whether an older top list can retry in this cycle.

    Returns:
        Whether the latest eligible day can be tried in this cycle.
    """
    day = pageviews.eligible_day(clock).isoformat()
    current_slot = clock.timestamp() // REFRESH_SECONDS
    match data:
        case {"date": str(observed)} if observed >= day:
            return False
    return (
        attempted is None
        or attempted.timestamp() // REFRESH_SECONDS < current_slot
    )


class _ReportPlan(TypedDict):
    """Group the validated reports and their refresh selections."""

    caches: dict[str, dict | None]
    paths: dict[str, Path | None]
    identities: dict[str, str]
    due: list[str]
    attempted: list[str]


def _report_plan(  # ruff: ignore[too-many-arguments]
    cache_directory: Path | None,
    intervals: dict[str, float],
    days: int,
    clock: dt.datetime,
    *,
    retry_failed: bool = False,
    source_observed_at: dt.datetime | None = None,
) -> _ReportPlan:
    """Select independent due reports from validated persisted state.

    Returns:
        Cached results, private destinations, identities, and due keys.
    """
    caches = {}
    paths = {}
    identities = {}
    due = []
    for name in REPORT_KEYS:
        source_id = (
            "nomination-sources:discussions:recent-outcomes:20:review-archives"
            if name == "reviews"
            else "zhwiki-project-alert-discussions-and-recent-closures:8"
            if name == "project_alerts"
            else (
                "zhwiki-video-games-consistency:article-history-projection:"
                "numbered-notices:archive-hooks:quality-history-actions:3:"
                "section0-repairs:7:banner-order:3:reconciled-itn:2:"
                "nomination-workflows:1:project-list-repairs:1"
            )
            if name == "consistency"
            else (
                "zh:all-access:user:top1000:limit12:lookback7:script-extracts:"
                "monthly-and-yearly:1"
            )
            if name == "pageviews"
            else (
                "quarterly-newsletter:current-new-article-observation:"
                "shared-homepage:3:exact-project-spellings:2:"
                "annual-revision-timeline:game-releases:1:"
                "creation-cohort:1:annual-dyk-appearances:1:registry:2:uptrends:2"
            )
            if name == "newsletter"
            else (
                f"days:{days}:retained-appearances:"
                f"homepage-forecasts:{HOMEPAGE_FORECAST_DAYS}:script-extracts"
            )
            if name in APPEARANCE_SECTIONS
            else f"days:{days}:script-extracts"
        )
        if name in _SUBJECT_CONTRACTS:
            source_id += f":{_SUBJECT_CONTRACTS[name]}"
        if name == "recognized":
            source_id += f":main-page-schedule:{FEATURED_SCHEDULE_DAYS}"
        if name in {"newsletter", "recognized", "news_history"}:
            source_id += f":draft:{Issue.upcoming(clock.date()).value}"
        if name == "newsletter":
            source_id += f":day:{clock.date()}"
        if clock.date() >= ACTIVATION_DATE:
            source_id += f":project-boundary:{clock.date()}"
        identity = hashlib.sha256(
            f"dashboard:{name}:{source_id}:{intervals[name]}".encode(),
        ).hexdigest()
        filename = (
            f"{name}.parquet" if name == "consistency" else f"{name}.json"
        )
        directory = cache_directory
        path = directory / filename if directory else None
        record = read_report_cache(path, name, days, clock)
        paths[name], identities[name], caches[name] = path, identity, record
        successful = read_timestamp(record["observed_at"]) if record else None
        attempted = read_timestamp(record["attempted_at"]) if record else None
        if name in LIVE_REPORTS and source_observed_at is not None:
            expired = (
                record is None
                or successful != source_observed_at
                or record["config_id"] != identity
            )
        else:
            expired = (
                record is None
                or successful is None
                or record["config_id"] != identity
                or (clock - successful).total_seconds() >= intervals[name]
                or (
                    intervals[name] == REFRESH_SECONDS
                    and clock.timestamp() // REFRESH_SECONDS
                    > successful.timestamp() // REFRESH_SECONDS
                )
            )
        retry_ready = (
            retry_failed
            or record is None
            or not record["failed"]
            or record["attempt_config_id"] != identity
            or attempted is None
            or (clock - attempted).total_seconds() >= REFRESH_SECONDS
        )
        if name == "pageviews":
            upgrade = (
                record is not None
                and record["data"] is not None
                and bool(record["data"].get("items"))
                and "previous_month" not in record["data"]
                and record["config_id"] != identity
            )
            expired = (
                _pageviews_due(
                    record["data"] if record else None, attempted, clock
                )
                or upgrade
                or (
                    expired
                    and clock.hour >= PAGEVIEWS_START_HOUR
                    and (
                        record is None
                        or successful is None
                        or successful.date() < clock.date()
                        or record["failed"]
                        or record["config_id"] != identity
                    )
                )
            )
        if expired and retry_ready:
            due.append(name)

    return {
        "caches": caches,
        "paths": paths,
        "identities": identities,
        "due": due,
        "attempted": [],
    }


def _dashboard_snapshot(
    plan: _ReportPlan,
    intervals: dict[str, float],
    period: dict[str, str],
    stamp: str,
) -> dict[str, object]:
    """Assemble presentation data without creating source clients.

    Returns:
        Available results with original source metadata.
    """
    caches, identities = plan["caches"], plan["identities"]
    displays = dict.fromkeys(SHOWCASE_SECTIONS)
    forecasts = {}
    reports, sources, errors = {}, [], []
    popular = current_reviews = current_alerts = current_consistency = None
    for name in REPORT_KEYS:
        record = caches[name]
        data = record["data"] if record else None
        reports[name] = {
            "config_id": identities[name],
            "source_config_id": record["config_id"]
            if record and data is not None
            else None,
            "refresh_interval_seconds": intervals[name],
            "last_success_at": record["observed_at"] if record else None,
            "last_attempt_at": record["attempted_at"] if record else None,
            "failed": record["failed"] if record else False,
        }
        if data is not None and name != "newsletter":
            if name == "reviews":
                current_reviews = data
            elif name == "project_alerts":
                current_alerts = data
            elif name == "consistency":
                current_consistency = data
            elif name == "pageviews":
                popular = data
                sources.extend(
                    {"label": label, "url": url}
                    for url, label in ranking_sources(data).items()
                )
            else:
                displays.update(homepage_observations(data["homepage"]))
                forecasts.update(data.get("homepage_forecasts", {}))
                reports[name]["period"] = data["period"]
                sources.extend(data["sources"])
        if record and record["failed"]:
            errors.append({
                "section": name,
                "message": (
                    "Source temporarily unavailable; "
                    "last successful data retained."
                ),
            })
    return {
        "schema": SNAPSHOT_SCHEMA,
        "collection": {
            "attempted": len(plan["attempted"]),
            "failed": sum(
                reports[name]["failed"] for name in plan["attempted"]
            ),
        },
        "period": period.copy(),
        "updated_at": stamp,
        "reports": reports,
        "homepage": displays,
        "homepage_forecasts": forecasts,
        "reviews": current_reviews,
        "project_alerts": current_alerts,
        "consistency": current_consistency,
        "pageviews": popular,
        "newsletter": None,
        "sources": sources,
        "errors": errors,
    }


def _shared_homepage(plan: _ReportPlan) -> dict:
    """Reuse this pass's saved homepage reports without requests.

    Returns:
        A detached homepage mapping independent of the in-flight report
        status, which may not yet have a retained newsletter record.
    """
    displays = {}
    for name in APPEARANCE_SECTIONS:
        record = plan["caches"].get(name)
        data = record.get("data") if record else None
        if data is not None:
            displays.update(homepage_observations(data["homepage"]))
    return {"homepage": displays}


def _retained_events(
    membership: pl.DataFrame,
    cache: dict[str, pl.DataFrame],
    *,
    path: Path | None,
    all_members: bool = False,
) -> pl.DataFrame:
    """Read shared milestone data once within a dashboard pass.

    Args:
        membership: Complete current project membership.
        cache: Shared results belonging to this dashboard invocation.
        path: Required canonical milestones file.
        all_members: Keep the full saved inventory for historical
            recognition counts instead of scoping to current members.

    Returns:
        Saved events with the selected membership scope.

    Raises:
        RuntimeError: No canonical milestone path was supplied.
    """
    if "inventory" not in cache:
        if path is None:
            message = "Shared article milestone data is unavailable."
            raise RuntimeError(message)
        cache["inventory"] = article_milestones.read_events(
            path,
            required=True,
        )
    events = cache["inventory"]
    if all_members:
        return events
    return (
        events
        .join(
            membership.select(
                "page_id",
                pl.col("full_title").alias("_current_title"),
            ).unique("page_id"),
            on="page_id",
            how="inner",
        )
        .with_columns(pl.col("_current_title").alias("title"))
        .drop("_current_title")
    )


def _retain_appearances(
    current: list[dict],
    previous: list[dict],
    start: dt.date,
    *,
    continuing: bool,
    news: bool,
) -> list[dict]:
    """Carry confirmed displays across overlapping source refreshes.

    Args:
        current: Display observations from this refresh.
        previous: Last successful results for the same source.
        start: Start of the complete history window.
        continuing: The source window overlaps a previous collection.
        news: Prefer the earliest verified news start on each UTC day.

    Returns:
        Complete window rows and older showcase candidates.
    """
    rows = [
        row
        for row in current
        if not continuing or row.get("date_kind") != "window_start"
    ]
    for row in previous:
        if is_homepage_appearance(row):
            saved = row.copy()
            saved.pop("displayed_on", None)
            rows.append(saved)
    if not rows:
        return []
    positions = (
        pl
        .DataFrame(
            [
                (
                    row["title"],
                    row["date"],
                    row.get("kind"),
                    is_homepage_appearance(row),
                    (row.get("appeared_at") or "")[11:19] or None,
                )
                for row in rows
            ],
            schema={
                "title": pl.String,
                "date": pl.String,
                "kind": pl.String,
                "actual": pl.Boolean,
                "time": pl.String,
            },
            orient="row",
        )
        .with_row_index("position")
        .sort(
            "time", descending=not news, nulls_last=True, maintain_order=True
        )
        .unique(
            subset=["title", "date", "kind", "actual"],
            keep="first",
            maintain_order=True,
        )
        .sort(
            "date",
            "time",
            "title",
            descending=[True, True, False],
            nulls_last=True,
            maintain_order=True,
        )
    )
    recent = positions.filter(
        pl.col("date").is_null() | (pl.col("date") >= start.isoformat()),
    )
    # Six newer titles from this source outrank each discarded row.
    older = (
        positions
        .filter(pl.col("actual") & (pl.col("date") < start.isoformat()))
        .unique(subset="title", keep="first", maintain_order=True)
        .head(SHOWCASE_LIMIT)
    )
    return [rows[index] for index in (*recent["position"], *older["position"])]


def _collect_homepage_forecast(  # ruff: ignore[too-many-arguments]
    name: str,
    read: WikiReader,
    members: set[str],
    end: dt.date,
    *,
    now: dt.datetime,
    dyk_revisions: list[dict],
    previous_data: dict | None,
) -> dict:
    """Refresh homepage forecasts using the same source cycle.

    Returns:
        Pending DYK estimates and schedules for the next two UTC dates.
        A failure preserves dates covered by the previous forecast.
    """
    section = {
        "recognized": "upcoming",
        "dyk": "dyk",
        "news_history": "history",
    }[name]
    if section == "dyk":
        collect = partial(
            homepage.collect_dyk_forecast,
            dyk_revisions,
            members,
            read,
            now=now,
        )
    else:
        collect = partial(
            homepage.collect_upcoming
            if section == "upcoming"
            else homepage.collect_history_forecast,
            end,
            end + dt.timedelta(days=HOMEPAGE_FORECAST_DAYS),
            members,
            read,
        )
    sources = read.sources.copy()
    try:
        rows = collect(
            url=partial(page_url, read.site),
            resolve=read.resolve,
            resolve_many=read.resolve_many,
        )
    except Exception:
        _LOGGER.warning(
            "Could not refresh the homepage forecast for %s.",
            section,
            exc_info=True,
        )
    else:
        if valid_homepage_forecast(section, rows, end):
            return {section: rows}
        _LOGGER.warning("Invalid homepage forecast for %s.", section)
    finally:
        read.sources.clear()
        read.sources.update(sources)
    previous = (previous_data or {}).get("homepage_forecasts", {})
    return {
        section: [
            row
            for row in previous.get(section, [])
            if valid_homepage_forecast(section, [row], end)
        ],
    }


def _collect_featured_schedule(
    read: WikiReader,
    members: set[str],
    end: dt.date,
    previous_data: dict | None,
) -> dict:
    """Refresh Project activity's explicit Main Page assignments.

    Returns:
        A confirmed schedule or previously observed in-range entries.
        A failed first check leaves the schedule unavailable.
    """
    section = "featured_schedule"
    try:
        rows = homepage.collect_featured_schedule(
            end - dt.timedelta(days=1),
            end + dt.timedelta(days=FEATURED_SCHEDULE_DAYS),
            members,
            read,
            url=partial(page_url, read.site),
        )
    except Exception:
        _LOGGER.warning(
            "Could not refresh the Main Page schedule.",
            exc_info=True,
        )
    else:
        if valid_homepage_forecast(section, rows, end):
            return {section: rows}
        _LOGGER.warning("Invalid Main Page schedule.")
    previous = (previous_data or {}).get("homepage_forecasts", {})
    if section not in previous:
        return {}
    rows = [
        row
        for row in previous[section]
        if valid_homepage_forecast(section, [row], end)
    ]
    if rows or (
        previous_data and previous_data["period"]["end"] == end.isoformat()
    ):
        return {section: rows}
    return {}


def _previous_report(name: str, data: dict | None) -> dict | None:
    """Carry forward appearances from the current subject parser.

    Returns:
        Previous observations eligible for incremental collection.
        Verified anniversaries remain eligible during the ITN rebuild.
    """
    if (
        name in _SUBJECT_CONTRACTS
        and data is not None
        and data.get("subject_contract") != _SUBJECT_CONTRACTS[name]
    ):
        if (
            name == "news_history"
            and data.get("subject_contract") in _PRIOR_NEWS_CONTRACTS
        ):
            return {
                **data,
                "homepage": {"history": data["homepage"]["history"]},
            }
        return None
    return data


def _collect_report(  # ruff: ignore[complex-structure,too-many-arguments]
    name: str,
    read: WikiReader,
    membership: pl.DataFrame,
    members: set[str],
    period: dict[str, str],
    *,
    now: dt.datetime,
    cache_directory: Path | None = None,
    observations_path: Path | None = None,
    milestones_path: Path | None = None,
    history_path: Path | None = None,
    today_history_path: Path | None = None,
    article_history_cache: dict[str, pl.DataFrame],
    shared_homepage: dict | None = None,
    previous_data: dict | None = None,
    review_sources: ReviewSources | None = None,
) -> dict[str, object]:
    """Collect and validate one complete independent source result.

    Returns:
        Article lists and consistency findings with their source dates.

    Raises:
        ValueError: A collected result violates its source contract.
    """
    start, end = (
        dt.date.fromisoformat(period[key]) for key in ("start", "end")
    )
    today = end - dt.timedelta(days=1)
    days = (end - start).days
    if name == "newsletter":
        data = collect_newsletter(
            read,
            membership,
            now=now,
            observations_path=observations_path,
            article_history=_retained_events(
                membership,
                article_history_cache,
                path=milestones_path,
            ),
            quality_history=_retained_events(
                membership,
                article_history_cache,
                path=milestones_path,
                all_members=True,
            ),
            today_history_path=today_history_path,
            homepage_path=history_path,
            shared_homepage=shared_homepage,
        )
    elif name == "reviews":
        data = reviews.collect_reviews(
            read.site,
            members,
            membership=membership,
            resolve=read.resolve,
            resolve_many=read.resolve_many,
            cache_directory=cache_directory,
            now=now,
            should_yield=read.should_yield
            if review_sources is not None
            else None,
            observed=review_sources.reviews
            if review_sources is not None
            else None,
            retain=(
                partial(
                    retain_review_milestones,
                    membership=membership,
                    path=milestones_path,
                )
                if milestones_path is not None
                else None
            ),
        )
        data["items"] = enrich_project_assessments(_items(data), membership)
        data["discussions"] = discussions.collect_discussions(
            read.site,
            membership,
            now=now,
            closed_reviews=data.setdefault("closed_items", []),
            cache_directory=cache_directory,
            should_yield=read.should_yield
            if review_sources is not None
            else None,
            observed=review_sources.discussions
            if review_sources is not None
            else None,
        )
        reviews.retain_review_results(data, previous_data, now)
    elif name == "project_alerts":
        data = project_alerts.collect_alerts(
            read.site,
            membership,
            now=now,
            previous=previous_data,
            metadata_path=cache_directory / "project-alerts.parquet"
            if cache_directory
            else None,
        )
    elif name == "consistency":
        data = consistency.collect_consistency(
            read,
            membership,
            now=now,
            days=days,
            history_path=history_path,
            archive_path=history_path.with_name("homepage-archives.parquet")
            if history_path
            else None,
        )
        if history_path is not None:
            data["history_digest"] = content_digest(history_path)
    elif name == "pageviews":
        data = pageviews.collect_pageviews(
            today,
            members,
            site=read.site,
            latest=pageviews.eligible_day(now or dt.datetime.now(dt.UTC)),
            earliest=dt.date.fromisoformat(previous_data["date"])
            if previous_data is not None
            else None,
        )
        data = {
            **data,
            "items": enrich_project_assessments(_items(data), membership),
        }
    else:
        previous_data = _previous_report(name, previous_data)
        continuing = bool(
            previous_data and previous_data.get("appearance_history"),
        )
        since = start
        if continuing:
            previous_day = dt.date.fromisoformat(
                previous_data["period"]["end"],
            ) - dt.timedelta(days=1)
            since = max(start - dt.timedelta(days=1), min(today, previous_day))
        displays = {}
        history = cache(read.history) if name == "dyk" else read.history
        for section in APPEARANCE_SECTIONS[name]:
            previous_rows = (
                previous_data["homepage"].get(section)
                if previous_data
                else None
            )
            options = (
                {"history": history}
                if section in {"dyk", "news"}
                else {"read_at": read.at}
            )
            rows = getattr(homepage, "collect_" + section)(
                since if previous_rows is not None else start,
                end,
                members,
                read,
                url=partial(page_url, read.site),
                resolve=read.resolve,
                resolve_many=read.resolve_many,
                **options,
            )
            rows = _retain_appearances(
                rows,
                previous_rows or [],
                start,
                continuing=continuing and previous_rows is not None,
                news=section == "news",
            )
            displays[section] = (
                enrich_project_assessments(rows, membership)
                if section in SHOWCASE_SECTIONS
                else rows
            )
        data = {
            "period": period.copy(),
            "homepage": displays,
            "appearance_history": True,
            "sources": list(read.sources.values()),
            "homepage_forecasts": _collect_homepage_forecast(
                name,
                read,
                members,
                end,
                now=now,
                dyk_revisions=history("Template:Dyk", since, end)
                if name == "dyk"
                else [],
                previous_data=previous_data,
            ),
        }
        if name == "recognized":
            data["homepage_forecasts"].update(
                _collect_featured_schedule(read, members, end, previous_data),
            )
        if name in _SUBJECT_CONTRACTS:
            data["subject_contract"] = _SUBJECT_CONTRACTS[name]
    if not valid_report_data(name, data, days):
        message = f"Dashboard report validation failed: {name}."
        raise ValueError(message)
    return {**data}


def _section_map(value: object) -> TypeGuard[dict[str, list[dict]]]:
    """Return whether the article lists are grouped by section."""
    return isinstance(value, dict) and all(
        isinstance(key, str) and isinstance(rows, list)
        for key, rows in value.items()
    )


def _report_record_count(name: str, data: dict[str, object]) -> int:
    """Count retained records for a concise successful-refresh message.

    Args:
        name: Independently refreshed website report.
        data: Complete result already validated for that report.

    Returns:
        Record count without parsing output or querying sources.

    Raises:
        ValueError: The report has no record collection.
    """
    for field in ("issues", "items"):
        records = data.get(field)
        if isinstance(records, list | dict):
            return len(records)
    homepage = data.get("homepage")
    if _section_map(homepage):
        return sum(len(records) for records in homepage.values())
    message = f"Missing records for dashboard report {name}."
    raise ValueError(message)


def _card_lists(name: str, data: dict[str, object]) -> list[list[dict]]:
    """Select article cards, including forecasts shown to readers.

    Returns:
        Lists in report order, excluding the activity-only schedule.
    """
    if name in {"pageviews", "reviews"}:
        return [_items(data)]
    if name not in APPEARANCE_SECTIONS:
        return []
    return [
        rows
        for field in ("homepage_forecasts", "homepage")
        if _section_map(sections := data.get(field))
        for section, rows in sections.items()
        if section != "featured_schedule"
    ]


def _save_section(path: Path | None, name: str, record: dict) -> None:
    """Commit a section together with its completed introductions."""
    save_report_cache(path, record)
    _LOGGER.info(
        "Updated website %s: %d records.",
        _REPORT_LABELS[name],
        _report_record_count(name, record["data"]),
    )


def _checkpoint_failure(plan: _ReportPlan, name: str, record: dict) -> None:
    """Keep the previous result and record the failed attempt."""
    plan["caches"][name] = record
    try:
        save_report_cache(plan["paths"][name], record)
    except OSError, ValueError:
        _LOGGER.warning(
            "Dashboard retry state could not be saved: %s",
            name,
            exc_info=True,
        )


def _ordered_cards(
    plan: _ReportPlan,
    pending: dict[str, dict],
    *,
    include_ranking: bool,
) -> list[tuple[str, dict]]:
    """Return the first cards of every list before later entries."""
    lists = []
    for name in REPORT_KEYS:
        record = plan["caches"][name]
        if not record or not record["data"]:
            continue
        if name not in pending and not (
            name == "pageviews" and include_ranking
        ):
            continue
        lists.extend(
            [(name, row) for row in rows]
            for rows in _card_lists(name, record["data"])
        )
    return [
        card
        for batch in zip_longest(*lists)
        for card in batch
        if card is not None
    ]


def _mark_pending_reviews(
    extracts: ExtractCache, cards: list[tuple[str, dict]]
) -> None:
    """Keep nomination facts while their article cards await text."""
    rows = [row for name, row in cards if name == "reviews"]
    if not rows:
        return
    waiting = extracts.pending_originals(rows)
    for row in rows:
        if row["title"] in waiting:
            row["extract_pending"] = True
        else:
            row.pop("extract_pending", None)


def _refresh_introductions(
    plan: _ReportPlan,
    extracts: ExtractCache,
    pending: dict[str, dict],
    *,
    check_ranking: bool,
    live: bool,
) -> None:
    """Finish staged cards before advancing their saved observations."""
    cards = _ordered_cards(
        plan, pending, include_ranking=check_ranking or live
    )
    rows = [row for _, row in cards]
    ranked = [row["title"] for name, row in cards if name == "pageviews"]
    try:
        updated = extracts.enrich(rows, ranked=ranked)
        extracts.save()
    except Exception:
        _LOGGER.exception("Could not refresh introductions. Using saved text.")
        updated = extracts.cached(rows)
    changed = set(pending)
    for (name, row), fresh in zip(cards, updated, strict=True):
        if row != fresh:
            row.update(fresh)
            # A live pass can enrich the ranking in its own cache, but
            # only the hourly collector can replace the traffic report.
            if name == "pageviews" and check_ranking:
                changed.add(name)
    _mark_pending_reviews(extracts, cards)
    for name in sorted(changed):
        record = plan["caches"][name]
        if record is None:
            continue
        try:
            _save_section(plan["paths"][name], name, record)
        except OSError, ValueError:
            if name in pending:
                _checkpoint_failure(plan, name, pending[name])
            _LOGGER.exception(
                "Could not save %s introductions. Saved section retained.",
                name,
            )


def _check_ranking(
    plan: _ReportPlan,
    observed: dt.datetime,
    only_reports: frozenset[str] | None,
) -> bool:
    """Check saved cards independently of the daily traffic download.

    Returns:
        Whether an eligible pass has a newer project observation.
    """
    if only_reports is not None and "pageviews" not in only_reports:
        return False
    record = plan["caches"]["pageviews"]
    if not record or not record["data"] or not record["data"]["items"]:
        return False
    previous = read_timestamp(record["observed_at"])
    return (
        previous is not None
        and previous.timestamp() // REFRESH_SECONDS
        < observed.timestamp() // REFRESH_SECONDS
    )


def _load_membership(
    observed: dt.datetime,
    should_yield: Callable[[], bool] | None,
    *,
    pinned: bool,
) -> tuple[WikiReader, pl.DataFrame, set[str]]:
    """Open the site client only when a selected report is due.

    Returns:
        Reader, selected membership and mainspace members.

    Raises:
        ValueError: Membership is from a different capture.
    """
    configure_pywikibot()
    read = WikiReader(pywikibot.Site("zh", "wikipedia"))
    read.now = observed
    if should_yield is not None:
        read.should_yield = should_yield
    membership = query_pages_by_wikiproject(read.site, "电子游戏")
    if (
        pinned
        and membership_observed_at(read.site.dbName(), "电子游戏") != observed
    ):
        message = "Dashboard membership differs from its source cycle."
        raise ValueError(message)
    members = set(
        membership.filter(pl.col("page_namespace") == 0)[
            "full_title"
        ].to_list(),
    )
    return read, membership, members


def collect_dashboard(  # ruff: ignore[too-many-arguments,too-many-statements,too-many-branches,too-many-locals,complex-structure]
    today: dt.date,
    days: int = 100,
    *,
    cache_directory: Path | None = None,
    now: dt.datetime | None = None,
    refresh_intervals: Mapping[str, float] | None = None,
    observations_path: Path | None = OBSERVATIONS_PATH,
    milestones_path: Path | None = MILESTONES_PATH,
    history_path: Path | None = HISTORY_PATH,
    today_history_path: Path | None = Path(
        "cache/today-in-history",
    ),
    draft_archive_path: Path | None = DRAFT_ARCHIVE_PATH,
    only_reports: frozenset[str] | None = None,
    retry_failed: bool = False,
    source_observed_at: dt.datetime | None = None,
    should_yield: Callable[[], bool] | None = None,
) -> dict[str, object]:
    """Refresh due Chinese reports and preserve independent successes.

    Args:
        today: Current UTC date included in historical display windows.
        days: Number of historical UTC dates to retain.
        cache_directory: Private persisted report envelopes.
        now: Optional aware UTC clock used for due selection.
        refresh_intervals: Independent report intervals in seconds.
        observations_path: Prepared newsletter data, or none for memory.
        milestones_path: Required shared article milestone data.
        history_path: Canonical article history, or none in memory.
        today_history_path: Wiki-wide OTD cache, or none for memory.
        draft_archive_path: Independent daily JSON facts, or none.
        only_reports: The reports whose source acquisition may run.
            An empty set assembles the snapshot from saved reports.
        retry_failed: Let the caller schedule retries of due reports.
        source_observed_at: Replica completion for the selected cycle.
            An explicit timestamp pins all inputs in a scheduled pass.
        should_yield: Stop acquisition before the worker deadline.

    Returns:
        Schema-two snapshot with actual successful refresh timestamps,
        source periods, and explicit unavailable or failed reports.

    Raises:
        ValueError: The clock, window, or interval is invalid.
    """
    clock = now or dt.datetime.now(dt.UTC)
    if clock.tzinfo is None or not 1 <= days <= MAX_DAYS:
        message = (
            "Dashboard collection requires an aware clock and valid window."
        )
        raise ValueError(message)
    clock = clock.astimezone(dt.UTC)
    observed = source_observed_at or clock
    if observed.utcoffset() != dt.timedelta(0) or observed > clock:
        message = "Dashboard inputs require a completed UTC observation."
        raise ValueError(message)
    stamp = observed.isoformat()
    intervals = report_intervals(refresh_intervals)
    period = {
        "label": f"{today - dt.timedelta(days=days - 1)} - {today}",
        "start": (today - dt.timedelta(days=days - 1)).isoformat(),
        "end": (today + dt.timedelta(days=1)).isoformat(),
    }
    plan = _report_plan(
        cache_directory,
        intervals,
        days,
        clock,
        retry_failed=retry_failed,
        source_observed_at=source_observed_at,
    )
    if only_reports is not None:
        plan["due"] = [name for name in plan["due"] if name in only_reports]
    check_ranking = _check_ranking(plan, observed, only_reports)
    if not plan["due"] and not check_ranking:
        return _dashboard_snapshot(plan, intervals, period, stamp)
    # All source construction stays below persisted due selection.
    read = membership = members = None
    try:
        with progress_work("website-membership"):
            read, membership, members = _load_membership(
                observed, should_yield, pinned=source_observed_at is not None
            )
    except Exception as error:
        _LOGGER.exception(
            "Could not read website project membership (%s).",
            type(error).__name__,
        )
        membership = members = None
    extract_directory = (
        "pageview-extracts"
        if only_reports == {"pageviews"}
        else "article-extracts"
    )
    live = only_reports == LIVE_REPORTS
    extracts = (
        ExtractCache(
            cache_directory / extract_directory if cache_directory else None,
            observed,
            read.summary,
            membership=membership,
            should_yield=should_yield,
        )
        if read is not None
        and (check_ranking or plan["due"] != ["newsletter"])
        else None
    )
    if live and extracts is not None and cache_directory:
        extracts.use_ranking(cache_directory / "pageview-extracts")
    pending = {}
    article_history_cache = {}
    for name in plan["due"]:
        plan["attempted"].append(name)
        _LOGGER.info("Refreshing website %s data.", _REPORT_LABELS[name])
        previous = plan["caches"][name]
        record = {
            "schema": 2,
            "config_id": previous["config_id"]
            if previous
            else plan["identities"][name],
            "attempt_config_id": plan["identities"][name],
            "observed_at": previous["observed_at"] if previous else None,
            "attempted_at": clock.isoformat(),
            "failed": True,
            "data": previous["data"] if previous else None,
        }
        if (
            read is None
            or membership is None
            or members is None
            or (should_yield is not None and should_yield())
        ):
            # A failed shared acquisition has one diagnosis; each output
            # retains its own good data and failed-attempt checkpoint.
            _checkpoint_failure(plan, name, record)
            continue
        try:  # ruff: ignore[too-many-statements-in-try-clause]
            with progress_work("website-" + name.replace("_", "-")):
                data = _collect_report(
                    name,
                    read,
                    membership,
                    members,
                    period,
                    cache_directory=cache_directory,
                    now=observed,
                    observations_path=observations_path,
                    milestones_path=milestones_path,
                    history_path=history_path,
                    today_history_path=today_history_path,
                    article_history_cache=article_history_cache,
                    shared_homepage=_shared_homepage(plan)
                    if name == "newsletter"
                    else None,
                    previous_data=record["data"],
                    review_sources=observe_review_sources(
                        read.site, membership, observed
                    )
                    if name == "reviews" and source_observed_at is not None
                    else None,
                )
                report_progress("preparing")
                if name == "newsletter":
                    NewsletterDraftArchive(draft_archive_path).save(
                        data,
                        generated_at=observed,
                    )
                complete = {
                    **record,
                    "data": data,
                    "config_id": plan["identities"][name],
                    "observed_at": stamp,
                    "failed": False,
                }
                if extracts is not None and any(_card_lists(name, data)):
                    pending[name] = record
                else:
                    _save_section(plan["paths"][name], name, complete)
        except Exception as error:
            _LOGGER.log(
                logging.ERROR,
                "Could not refresh website %s (%s). Previous results "
                "were retained. Retrying at the next check.",
                _REPORT_LABELS[name],
                type(error).__name__,
                exc_info=True,
            )
            pending.pop(name, None)
            _checkpoint_failure(plan, name, record)
        else:
            plan["caches"][name] = complete
    if extracts is not None:
        with progress_work("website-introductions"):
            _refresh_introductions(
                plan, extracts, pending, check_ranking=check_ranking, live=live
            )
    time_left = should_yield is None or not should_yield()
    if (
        read is not None
        and members is not None
        and cache_directory is not None
        and any(name in LIVE_REPORTS for name in plan["due"])
        and time_left
    ):
        try:
            with progress_work("website-game-titles"):
                refresh_game_titles(
                    read.site,
                    [*members, *_display_titles(plan["caches"])],
                    path=cache_directory / "game-title-conversions.parquet",
                    now=observed,
                    should_yield=should_yield,
                )
        except Exception:
            _LOGGER.exception(
                "Could not refresh game title conversions; "
                "verified labels retained.",
            )
    return _dashboard_snapshot(plan, intervals, period, stamp)
