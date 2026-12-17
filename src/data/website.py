"""Validate and retain saved dashboard observations.

Collectors use the same bounded contracts as read-only HTTP consumers.
Each successful report keeps its observed dates across failed refreshes.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import re
from typing import TYPE_CHECKING, Literal, NotRequired, TypedDict
from urllib.parse import unquote, urlsplit

from data import consistency as consistency_records
from data.articles.homepage_data import NEWS_SOURCES
from data.caching import consistency as consistency_cache
from data.caching.extracts import MAX_EXTRACT_BYTES
from data.newsletter import schema as newsletter
from shared.config import HOMEPAGE_FORECAST_DAYS
from shared.pageview_sources import (
    CHINESE_PROJECT,
    comparison_periods,
    top_list_url,
)
from shared.review_sources import (
    DISCUSSION_TEXT_LIMIT,
    DISCUSSION_VARIANTS,
    FEATURED_SCHEDULE_DAYS,
    ITN_CANDIDATES,
)
from shared.support.files import atomic_writer, read_json_object
from shared.support.timestamps import parse_utc_timestamp

if TYPE_CHECKING:
    from pathlib import Path

MAX_SNAPSHOT_BYTES = 8 * 1024 * 1024


def read_snapshot(path: Path) -> dict[str, object]:
    """Return a bounded JSON snapshot without starting collection."""
    snapshot = read_json_object(path, MAX_SNAPSHOT_BYTES)
    _drop_retired_alerts(snapshot.get("project_alerts"))
    _drop_review_sizes(snapshot.get("reviews"))
    return snapshot


SNAPSHOT_SCHEMA = 2
REPORT_KEYS = (
    "reviews",
    "project_alerts",
    "consistency",
    "recognized",
    "dyk",
    "pageviews",
    "news_history",
    "newsletter",
)
APPEARANCE_SECTIONS = {
    "recognized": ("featured", "good"),
    "dyk": ("dyk",),
    "news_history": ("news", "history"),
}
SHOWCASE_SECTIONS = ("featured", "good", "news", "history", "dyk")
SHOWCASE_LIMIT = 6
_FORECAST_SECTIONS = {
    "recognized": ("upcoming", "featured_schedule"),
    "dyk": ("dyk",),
    "news_history": ("news", "history"),
}
_SECTION_RECORD_LIMIT = 10_000
_ASSESSMENT_MAX_BYTES = 192
_ACCOUNT_MAX_BYTES = 1000
_ALERT_REASON_MAX_BYTES = 4096
_SUBJECT_TITLE_MAX_BYTES = 1000
_PAGEVIEWS_LIMIT = 12
_PAGEVIEWS_SITE_LIMIT = 1000
_PROJECT_ACTIVITY_RETENTION_DAYS = 7
_URL_MAX_BYTES = 4096
MAX_DAYS = 365
REVIEW_TYPES = (
    "fac",
    "flc",
    "acc",
    "gan",
    "bpan",
    "pr",
    "ppr",
    "dykc",
    "reassess",
)
_REVIEW_ACTIVITY_TYPES = {"far": "fac", "flrc": "flc", "gar": "gan"}
REVIEW_RESULTS = frozenset({
    "passed",
    "failed",
    "ended",
    "withdrawn",
    "invalid",
})
PROJECT_ALERT_RESULTS = frozenset({
    "completed",
    "deleted",
    "ended",
    "failed",
    "invalid",
    "kept",
    "merged",
    "moved",
    "no_consensus",
    "passed",
    "redirected",
    "removed",
    "retained",
    "withdrawn",
})
_DELETION_DISCUSSIONS = frozenset({"afd", "cfd", "tfd", "rfd", "ffd", "mfd"})
PROJECT_ALERT_TYPES = frozenset({
    *_DELETION_DISCUSSIONS,
    "speedy",
    "copyvio",
    "notability",
    "substub",
    "rfc",
    "edit_request",
    "move",
    "merge",
    "split",
    "llmprod",
    "afc",
    "itnc",
})
PROJECT_ALERT_TAG_PLACEMENT_KINDS = frozenset({"split", "merge", "move"})


class ProjectAlertTarget(TypedDict):
    """A related page and its direction from the subject's viewpoint."""

    title: str
    url: str
    direction: Literal["to", "from", "with"]


class ProjectAlertTagPlacement(TypedDict):
    """The verified edit introducing a proposal's active tag."""

    timestamp: str
    editor: str | None
    revision_id: int


class ProjectAlert(TypedDict):
    """One discussion or fallback tag for a project subject.

    Openings retain source precision. Absent counts remain unknown.
    """

    page_id: int
    kind: str
    title: str
    url: str
    discussion_url: str | None
    discussion_kind: NotRequired[Literal["discussion", "talk"] | None]
    case_id: NotRequired[str | None]
    opening_kind: NotRequired[Literal["tag"] | None]
    started_at: NotRequired[str | None]
    started_on: NotRequired[str | None]
    nominator: NotRequired[str | None]
    tag_placement: NotRequired[ProjectAlertTagPlacement]
    source_url: NotRequired[str | None]
    source_revision_id: NotRequired[int | None]
    targets: NotRequired[list[ProjectAlertTarget] | None]
    reason: NotRequired[str | None]
    participant_count: NotRequired[int | None]
    delete_count: NotRequired[int | None]
    keep_count: NotRequired[int | None]
    relisted: NotRequired[bool]
    closed_at: NotRequired[str]
    closed_observed_at: NotRequired[str]
    result: NotRequired[str]
    recent_death: NotRequired[bool]
    candidate_status: NotRequired[Literal["open", "posted", "declined"]]


class ProjectAlertReport(TypedDict):
    """Keep board coverage distinct from a verified empty result."""

    items: list[ProjectAlert]
    closed_items: NotRequired[list[ProjectAlert]]
    itnc_unavailable: NotRequired[Literal[True]]


def read_timestamp(value: object) -> dt.datetime | None:
    """Read a canonical UTC timestamp ending in ``Z`` or ``+00:00``.

    Args:
        value: Untrusted JSON field.

    Returns:
        UTC timestamp, or none for invalid values.
    """
    stamp = parse_utc_timestamp(value)
    if stamp is None:
        return None
    canonical = stamp.isoformat()
    zulu = canonical.removesuffix("+00:00") + "Z"
    return stamp if value in {canonical, zulu} else None


def recent_project_closure(value: object, now: dt.datetime) -> bool:
    """Check a closure against the current and six preceding UTC dates.

    Returns:
        Whether the closure has occurred and is still within the window.
    """
    closed = read_timestamp(value)
    return (
        closed is not None
        and closed <= now
        and (now.astimezone(dt.UTC).date() - closed.date()).days
        < _PROJECT_ACTIVITY_RETENTION_DAYS
    )


def _cache_wiki_url(value: object) -> bool:
    """Validate a bounded public Chinese Wikipedia URL.

    Args:
        value: Untrusted cached link.

    Returns:
        Whether the URL satisfies the presentation contract.
    """
    if (
        not isinstance(value, str)
        or len(value.encode()) > _URL_MAX_BYTES
        or re.search(
            r"[\x00-\x20\\]",
            value,
        )
    ):
        return False
    url = urlsplit(value)
    return (
        url.scheme == "https"
        and url.netloc == "zh.wikipedia.org"
        and (url.path.startswith("/wiki/") or url.path == "/w/index.php")
    )


def _cache_article(value: object) -> bool:
    """Validate a cached article identity and optional assessments.

    Args:
        value: Untrusted JSON record.

    Returns:
        Whether the article can safely be reused.
    """
    return (
        isinstance(value, dict)
        and isinstance(value.get("title"), str)
        and (
            bool(value["title"].strip())
            and _cache_wiki_url(value.get("url"))
            and (
                all(
                    value.get(field) is None
                    or (
                        isinstance(value[field], str)
                        and bool(value[field].strip())
                        and len(value[field].encode()) <= MAX_EXTRACT_BYTES
                        and re.search(r"[\x00-\x1f\x7f]", value[field]) is None
                    )
                    for field in (
                        "extract",
                        "extract_hant",
                        "extract_zh",
                        "extract_tw",
                        "extract_hk",
                    )
                )
            )
            and all(
                value.get(field) is None
                or (
                    isinstance(value[field], str)
                    and bool(value[field].strip())
                    and len(value[field].encode()) <= _ASSESSMENT_MAX_BYTES
                    and re.search(r"[\x00-\x1f\x7f]", value[field]) is None
                )
                for field in ("assessment_class", "assessment_importance")
            )
        )
    )


def ranking_sources(ranking: dict) -> dict[str, str]:
    """Return source URLs and labels for the selected traffic rows."""
    sources = {ranking["source_url"]: "Wikimedia daily top pageviews"}
    if "previous_month" in ranking:
        month = dt.date.fromisoformat(f"{ranking['previous_month']}-01")
        for field, _, period in comparison_periods(month):
            if any(field in row for row in ranking["items"]):
                sources[top_list_url(CHINESE_PROJECT, period)] = (
                    "Wikimedia monthly top pageviews"
                    if field == "monthly"
                    else "Topviews annual pageviews"
                )
    return sources


def _valid_comparisons(row: dict, previous: dt.date | None) -> bool:
    """Check period identities, site ranks and optional creation month.

    Returns:
        Whether each supplied value belongs to the expected period.
    """
    if previous is None:
        return not {"monthly", "yearly", "creation_month"}.intersection(row)
    for key, period, _ in comparison_periods(previous):
        if key not in row:
            continue
        entry = row[key]
        if (
            not isinstance(entry, dict)
            or set(entry) != {"date", "views", "site_rank"}
            or entry["date"] != period
        ):
            return False
        if (
            type(entry["views"]) is not int
            or not 0 <= entry["views"] < 2**64
            or type(entry["site_rank"]) is not int
            or not 1 <= entry["site_rank"] <= _PAGEVIEWS_SITE_LIMIT
        ):
            return False
    if "creation_month" in row:
        created = dt.date.fromisoformat(f"{row['creation_month']}-01")
        return (
            "yearly" in row
            and created.strftime("%Y-%m") == row["creation_month"]
            and created.year <= int(row["yearly"]["date"])
        )
    return True


def _valid_ranking_dates(data: dict, observed: dt.datetime) -> bool:
    """Return whether the periods match the successful UTC read."""
    today = observed.date()
    previous = today.replace(day=1) - dt.timedelta(days=1)
    return today - dt.timedelta(days=7) <= dt.date.fromisoformat(
        data["date"]
    ) < today and (
        "previous_month" not in data
        or data["previous_month"] == previous.strftime("%Y-%m")
    )


def _valid_popularity_cache(
    value: dict[str, object],
) -> bool:
    """Validate a complete measured daily ranking.

    Returns:
        Whether ranks, source identity, and measured counts are valid.
    """
    day = dt.date.fromisoformat(value["date"])
    month = None
    if "previous_month" in value:
        month = dt.date.fromisoformat(f"{value['previous_month']}-01")
        if month.strftime("%Y-%m") != value["previous_month"]:
            return False
    if (
        day.isoformat() != value["date"]  # ruff: ignore[too-many-boolean-expressions]
        or type(value["limit"]) is not int
        or value["limit"] not in {10, _PAGEVIEWS_LIMIT}
        or value["scope"] != "site_top_1000"
        or value["source_url"]
        != top_list_url(
            CHINESE_PROJECT, (f"{day:%Y}", f"{day:%m}", f"{day:%d}")
        )
        or not isinstance(value["items"], list)
        or len(value["items"]) > value["limit"]
    ):
        return False
    titles = set()
    previous = 2**64 - 1
    for index, row in enumerate(value["items"], start=1):
        if (
            not _cache_article(row)  # ruff: ignore[too-many-boolean-expressions]
            or not _valid_comparisons(row, month)
            or row["title"] in titles
            or type(row.get("views")) is not int
            or not 0 <= row["views"] <= previous
            or type(row.get("rank")) is not int
            or row["rank"] != index
            or (
                row.get("site_rank") is not None
                and (
                    type(row["site_rank"]) is not int
                    or not 1 <= row["site_rank"] <= _PAGEVIEWS_SITE_LIMIT
                )
            )
        ):
            return False
        titles.add(row["title"])
        previous = row["views"]
    return True


def _valid_estimated_appearance(
    row: dict[str, object],
    section: str,
    day: dt.date | None,
    end: dt.date,
) -> bool:
    """Require a display date and explicit provenance for DYK estimates.

    Returns:
        Whether the estimate has a matching UTC slot and date.
    """
    if section != "dyk" or day is None or day < end - dt.timedelta(days=1):
        return False
    instant = read_timestamp(row.get("scheduled_at"))
    return (
        instant is not None
        and instant.date() == day
        and row.get("schedule_basis") == "source-order-cadence-estimate"
    )


def _valid_bulletin_display(
    row: dict,
    section: str,
    day: dt.date | None,
    end: dt.date,
) -> bool:
    """Validate optional DYK or ITN display-time evidence.

    Returns:
        Whether the recorded clocks agree with their dates and source.
    """
    if "source_title" in row or "source_revision" in row:
        kind = row.get("date_kind")
        if not (
            section == "news"
            and day is not None
            and day < end
            and row.get("source_title") in NEWS_SOURCES
            and kind in {"appearance", "window_start", "observed"}
        ):
            return False
        revision = row.get("source_revision")
        if revision is not None and not (
            kind == "appearance"
            and type(revision) is int
            and 0 < revision < 2**63
        ):
            return False
    if "displayed_on" in row and not (
        section == "news"
        and day is not None
        and day < end
        and row["displayed_on"] == (end - dt.timedelta(days=1)).isoformat()
        and row.get("date_kind") in {"appearance", "window_start"}
    ):
        return False
    if "appeared_at" not in row:
        return True
    instant = read_timestamp(row["appeared_at"])
    return (
        section in {"dyk", "news"}
        and row.get("date_kind") == "appearance"
        and instant is not None
        and instant.date() == day
    )


def is_homepage_appearance(row: dict[str, object]) -> bool:
    """Identify showcase displays with recorded dates.

    Args:
        row: Validated display observation or projection.

    Returns:
        Whether the row has a display date beyond a carry-in baseline.
    """
    return bool(row.get("date")) and row.get("date_kind") in {
        None,
        "appearance",
        "observed",
    }


def homepage_observations(sections: dict) -> dict:
    """Select recorded appearances and carry-in observations.

    Returns:
        Observed sections without newsletter schedules or estimates.
    """
    return {
        section: [
            row
            for row in rows
            if row.get("date_kind") not in {"scheduled", "estimated"}
        ]
        if rows is not None
        else None
        for section, rows in sections.items()
        if section in SHOWCASE_SECTIONS
    }


def _valid_appearance_row(row: object, section: str, end: dt.date) -> bool:
    """Check one display or legacy forecast against its source period.

    Returns:
        Whether the source category and date metadata agree.
    """
    if not _cache_article(row) or "date" not in row:
        return False
    date = row["date"]
    day = dt.date.fromisoformat(date) if date is not None else None
    if day is not None and day.isoformat() != row["date"]:
        return False
    kind = row.get("date_kind")
    if kind not in {
        None,
        "appearance",
        "window_start",
        "observed",
        "scheduled",
        "estimated",
    } or not _valid_bulletin_display(row, section, day, end):
        return False
    if kind == "estimated":
        return _valid_estimated_appearance(row, section, day, end)
    if section == "upcoming":
        return (
            day is not None
            and end <= day < end + dt.timedelta(days=30)
            and kind == "scheduled"
            and row.get("kind") in {"fa", "fl", "ga"}
        )
    return True


def scheduled_revision(row: dict) -> int | None:
    """Return the revision pinned by an assignment's dated blurb."""
    url = row.get("source_url")
    if not _cache_wiki_url(url):
        return None
    match = re.fullmatch(r"oldid=([1-9][0-9]{0,18})", urlsplit(url).query)
    return int(match[1]) if match and int(match[1]) < 2**63 else None


def _valid_featured_schedule(rows: object, end: dt.date) -> bool:
    """Check one FA or FL slot and one GA slot per UTC day.

    Returns:
        Whether every in-range assignment has a blurb.
    """
    first = (end - dt.timedelta(days=1)).isoformat()
    stop = (end + dt.timedelta(days=FEATURED_SCHEDULE_DAYS)).isoformat()
    return (
        isinstance(rows, list)
        and len(rows) <= 2 * (FEATURED_SCHEDULE_DAYS + 1)
        and all(
            _valid_appearance_row(row, "featured_schedule", end)
            and row.get("kind") in {"fa", "fl", "ga"}
            and row.get("date_kind") == "scheduled"
            and isinstance(row["date"], str)
            and first <= row["date"] < stop
            and scheduled_revision(row) is not None
            for row in rows
        )
        and len({(row["date"], row["kind"] == "ga") for row in rows})
        == len(rows)
    )


def valid_homepage_forecast(section: str, rows: object, end: dt.date) -> bool:
    """Validate pending DYK slots and dated homepage schedules.

    Args:
        section: Forecast source section.
        rows: Saved forecast rows to validate.
        end: First UTC date after the observed display period.

    Returns:
        Whether all rows have the expected kind and date bounds.
    """
    status = "estimated" if section == "dyk" else "scheduled"
    try:
        if section == "featured_schedule":
            return _valid_featured_schedule(rows, end)
        first = end.isoformat()
        stop = (end + dt.timedelta(days=HOMEPAGE_FORECAST_DAYS)).isoformat()
        return (
            isinstance(rows, list)
            and len(rows) <= _SECTION_RECORD_LIMIT
            and all(
                _valid_appearance_row(row, section, end)
                and row.get("date_kind") == status
                and isinstance(row["date"], str)
                and (section == "dyk" or first <= row["date"] < stop)
                for row in rows
            )
        )
    except TypeError, ValueError, OverflowError:
        return False


def _valid_appearance_cache(
    name: str,
    value: dict[str, object],
    days: int,
) -> bool:
    """Validate one complete group of appearance records.

    Returns:
        Whether source periods and every article record are valid.
    """
    period = value["period"]
    start, end = (
        dt.date.fromisoformat(period[key]) for key in ("start", "end")
    )
    if (
        end - start != dt.timedelta(days=days)
        or start.isoformat() != period["start"]
        or end.isoformat() != period["end"]
        or not isinstance(period["label"], str)
    ):
        return False
    sections = APPEARANCE_SECTIONS[name]
    if name == "recognized" and "upcoming" in value["homepage"]:
        sections = (*sections, "upcoming")
    for section in sections:
        records = value["homepage"][section]
        if (
            not isinstance(records, list)
            or len(records) > _SECTION_RECORD_LIMIT
            or not all(
                _valid_appearance_row(row, section, end) for row in records
            )
        ):
            return False
    forecasts = value.get("homepage_forecasts", {})
    return (
        isinstance(forecasts, dict)
        and all(
            section in _FORECAST_SECTIONS[name]
            and valid_homepage_forecast(section, rows, end)
            for section, rows in forecasts.items()
        )
        and isinstance(value["sources"], list)
        and len(value["sources"]) <= _SECTION_RECORD_LIMIT
        and all(
            isinstance(row, dict)
            and isinstance(row.get("label"), str)
            and _cache_wiki_url(row.get("url"))
            for row in value["sources"]
        )
    )


def _valid_review_times(row: dict[str, object]) -> bool:
    """Validate observed review times while accepting older saved rows.

    Returns:
        Whether observed times are UTC timestamps or null, a known reply
        does not precede its start, and the latest comment is not older
        than a known reply. Missing additive fields remain valid.
    """
    started = read_timestamp(row.get("started_at"))
    replied = read_timestamp(row.get("replied_at"))
    latest = read_timestamp(row.get("latest_comment_at"))
    ends = read_timestamp(row.get("ends_at"))
    return (
        "started_at" in row
        and (row["started_at"] is None or started is not None)
        and (
            row.get("replied_at") is None
            or (
                replied is not None and (started is None or replied >= started)
            )
        )
        and (row.get("latest_comment_at") is None or latest is not None)
        and (latest is None or replied is None or latest >= replied)
        and (
            row.get("ends_at") is None
            or (ends is not None and (started is None or ends > started))
        )
        and (row.get("result") is None or row["result"] in REVIEW_RESULTS)
    )


def _valid_review_participants(row: dict[str, object]) -> bool:
    """Validate optional observed counts without changing older records.

    Returns:
        Whether a known count is positive and bounded, with at least two
        participants when another user's reply was observed.
    """
    count = row.get("participant_count")
    return count is None or (
        type(count) is int
        and 1 <= count <= _SECTION_RECORD_LIMIT
        and (row.get("replied_at") is None or count > 1)
    )


def _valid_discussion_metadata(row: dict[str, object]) -> bool:
    """Validate optional authors, comment counts and exact reply links.

    Returns:
        Whether bounded metadata can safely enrich older saved rows.
    """
    return (
        all(
            row.get(field) is None
            or (
                isinstance(row[field], str)
                and 0 < len(row[field].encode()) <= _ACCOUNT_MAX_BYTES
                and re.search(r"[\x00-\x1f\x7f]", row[field]) is None
            )
            for field in ("nominator", "replied_by", "latest_comment_by")
        )
        and (
            row.get("comment_count") is None
            or (
                type(row["comment_count"]) is int
                and 0 <= row["comment_count"] <= _SECTION_RECORD_LIMIT
            )
        )
        and (
            row.get("replied_url") is None
            or _cache_wiki_url(row["replied_url"])
        )
        and (
            row.get("latest_comment_url") is None
            or _cache_wiki_url(row["latest_comment_url"])
        )
    )


def _valid_discussion_variants(row: dict[str, object]) -> bool:
    """Check paired display labels while accepting pre-conversion rows.

    Returns:
        Whether each language has a title and a matching excerpt slot.
    """
    if "title_variants" not in row and "extract_variants" not in row:
        return True
    titles = row.get("title_variants")
    extracts = row.get("extract_variants")
    return (
        isinstance(titles, dict)
        and isinstance(extracts, dict)
        and titles.keys() == extracts.keys()
        and "zh" in titles
        and titles.keys() <= set(DISCUSSION_VARIANTS)
        and all(
            _alert_text(title, 4 * DISCUSSION_TEXT_LIMIT)
            and len(title) <= DISCUSSION_TEXT_LIMIT
            for title in titles.values()
        )
        and all(
            text is None or _alert_text(text, MAX_EXTRACT_BYTES)
            for text in extracts.values()
        )
        and extracts["zh"] == row.get("extract")
    )


def _valid_discussions(items: object) -> bool:
    """Validate saved topics without requiring another participant.

    Returns:
        Whether every bounded topic has valid activity and source links.
    """
    return (
        isinstance(items, list)
        and len(items) <= _SECTION_RECORD_LIMIT
        and all(
            _cache_article(row)
            and row.get("review_type") == "discussion"
            and _cache_wiki_url(row.get("review_url"))
            and _valid_review_times(row)
            and type(row.get("participant_count")) is int
            and 1 <= row["participant_count"] <= _SECTION_RECORD_LIMIT
            and _valid_discussion_metadata(row)
            and _valid_discussion_variants(row)
            and (
                (
                    row.get("subject_title") is None
                    and row.get("subject_url") is None
                )
                or (
                    isinstance(row["subject_title"], str)
                    and 0
                    < len(row["subject_title"].encode())
                    <= _SUBJECT_TITLE_MAX_BYTES
                    and re.search(r"[\x00-\x1f\x7f]", row["subject_title"])
                    is None
                    and _cache_wiki_url(row.get("subject_url"))
                )
            )
            for row in items
        )
    )


def _closure_fields(row: dict[str, object]) -> tuple[object, object]:
    """Read closure dates with their distinct provenance.

    Returns:
        The recorded closing time and the first observation time.
    """
    return row.get("closed_at"), row.get("closed_observed_at")


def _valid_activity_closure(row: dict[str, object]) -> bool:
    """Require a single closure time and same-wiki evidence.

    Returns:
        Whether the closure date and source link are valid.
    """
    actual, observed = _closure_fields(row)
    if actual is not None and observed is not None:
        return False
    closed = read_timestamp(observed if actual is None else actual)
    started = read_timestamp(row.get("started_at"))
    return (
        closed is not None
        and (started is None or started <= closed)
        and _cache_wiki_url(row.get("source_url"))
    )


def _valid_saved_review(row: object) -> bool:
    """Check a review with optional closure evidence.

    Returns:
        Whether the saved observations are usable by the dashboard.
    """
    return (
        _cache_article(row)
        and row.get("review_type") in REVIEW_TYPES
        and (
            "extract_pending" not in row
            or (row["extract_pending"] is True and not row.get("extract_zh"))
        )
        and (
            row.get("activity_kind") is None
            or _REVIEW_ACTIVITY_TYPES.get(row["activity_kind"])
            == row["review_type"]
        )
        and _cache_wiki_url(row.get("review_url"))
        and _valid_review_times(row)
        and _valid_review_participants(row)
        and _valid_discussion_metadata(row)
        and (
            _closure_fields(row) == (None, None)
            or (
                row.get("result") in REVIEW_RESULTS
                and _valid_activity_closure(row)
            )
        )
    )


def _valid_reviews_cache(value: dict[str, object]) -> bool:
    """Validate bounded review records and observed discussion dates.

    Returns:
        Whether every article and discussion link is safe to display.
    """
    items = value.get("items")
    closed = value.get("closed_items", [])
    return (
        isinstance(items, list)
        and isinstance(closed, list)
        and len(items) + len(closed) <= _SECTION_RECORD_LIMIT
        and all(_valid_saved_review(row) for row in items)
        and all(
            _valid_saved_review(row) and _closure_fields(row) != (None, None)
            for row in closed
        )
        and _valid_discussions(value.get("discussions", []))
    )


def _drop_review_sizes(value: object) -> None:
    """Discard retired section byte counts from a decoded report."""
    if not isinstance(value, dict):
        return
    for key in ("items", "closed_items", "discussions"):
        rows = value.get(key)
        if isinstance(rows, list):
            for row in rows:
                if isinstance(row, dict):
                    row.pop("section_bytes", None)


def _alert_text(value: object, limit: int) -> bool:
    """Check bounded, nonblank saved text without ASCII controls.

    Returns:
        Whether the value is safe display text of the required size.
    """
    return (
        isinstance(value, str)
        and bool(value.strip())
        and len(value.encode()) <= limit
        and re.search(r"[\x00-\x1f\x7f]", value) is None
    )


def _valid_alert_opening(row: dict[str, object]) -> bool:
    """Validate an opening recorded as a time, day, or month.

    Returns:
        Whether any saved opening date is canonical and unambiguous.
    """
    started_at = row.get("started_at")
    started_on = row.get("started_on")
    opening_kind = row.get("opening_kind")
    if opening_kind is not None and (
        opening_kind != "tag"
        or started_at is None
        or row.get("source_revision_id") is None
    ):
        return False
    if started_at is not None:
        return started_on is None and read_timestamp(started_at) is not None
    if started_on is None:
        return True
    if not isinstance(started_on, str):
        return False
    day = f"{started_on}-01" if started_on.count("-") == 1 else started_on
    return dt.date.fromisoformat(day).isoformat() == day


def _valid_alert_links(row: dict[str, object]) -> bool:
    """Check the discussion link and paired revision provenance.

    Returns:
        Whether the row has valid source links and evidence identity.
    """
    discussion = row["discussion_url"]
    discussion_kind = row.get("discussion_kind")
    source = row.get("source_url")
    revision = row.get("source_revision_id")
    return (
        discussion_kind in {None, "talk", "discussion"}
        and (
            (discussion is None and discussion_kind is None)
            or _cache_wiki_url(discussion)
        )
        and (
            (revision is None and source is None)
            or (
                type(revision) is int
                and revision > 0
                and _cache_wiki_url(source)
            )
        )
    )


def _valid_alert_targets(targets: object) -> bool:
    """Validate proposed related pages and their recorded direction.

    Returns:
        Whether every known related page has a safe, unique relation.
    """
    if targets is None:
        return True
    if not isinstance(targets, list) or len(targets) > _SECTION_RECORD_LIMIT:
        return False
    relations = set()
    for target in targets:
        if (
            not isinstance(target, dict)
            or not _alert_text(target.get("title"), _SUBJECT_TITLE_MAX_BYTES)
            or not _cache_wiki_url(target.get("url"))
            or target.get("direction") not in {"to", "from", "with"}
        ):
            return False
        relations.add((target["url"], target["direction"]))
    return len(relations) == len(targets)


def _valid_alert_counts(row: dict[str, object]) -> bool:
    """Check observed participation and deletion positions.

    Returns:
        Whether each observed count is a bounded number of respondents.
    """
    participants = row.get("participant_count")
    counts = [row.get(field) for field in ("delete_count", "keep_count")]
    if not all(
        count is None
        or (type(count) is int and 0 <= count <= _SECTION_RECORD_LIMIT)
        for count in (participants, *counts)
    ):
        return False
    if row["kind"] not in _DELETION_DISCUSSIONS:
        return all(count is None for count in counts)
    return participants is None or all(
        count is None or count <= participants for count in counts
    )


def _valid_alert_tag_placement(row: dict[str, object]) -> bool:
    """Check the optional timestamp, account and revision of a tag edit.

    Returns:
        Whether a placement is absent or has usable provenance.
    """
    if "tag_placement" not in row:
        return True
    tag = row["tag_placement"]
    return (
        row["kind"] in PROJECT_ALERT_TAG_PLACEMENT_KINDS
        and isinstance(tag, dict)
        and read_timestamp(tag.get("timestamp")) is not None
        and "editor" in tag
        and (
            tag["editor"] is None
            or _alert_text(tag["editor"], _ACCOUNT_MAX_BYTES)
        )
        and type(tag.get("revision_id")) is int
        and tag["revision_id"] > 0
    )


def _valid_alert_details(row: dict[str, object]) -> bool:
    """Check additive evidence fields on a saved maintenance alert.

    Returns:
        Whether saved facts can be used by presentation readers.
    """
    return (
        _valid_alert_opening(row)
        and _valid_alert_links(row)
        and (
            "relisted" not in row
            or (
                row["kind"] in _DELETION_DISCUSSIONS
                and row["relisted"] is True
                and row.get("discussion_kind") == "discussion"
                and row.get("source_revision_id") is not None
            )
        )
        and _valid_alert_tag_placement(row)
        and _valid_alert_targets(row.get("targets"))
        and _valid_alert_counts(row)
        and all(
            row.get(field) is None or _alert_text(row[field], limit)
            for field, limit in (
                ("title", _SUBJECT_TITLE_MAX_BYTES),
                ("nominator", _ACCOUNT_MAX_BYTES),
                ("reason", _ALERT_REASON_MAX_BYTES),
            )
        )
    )


def _valid_alert_case(row: dict[str, object], case_id: object) -> bool:
    """Validate the identity of a signed merge with a shared anchor.

    Returns:
        Whether the row identifies one signed proposal.
    """
    return (
        (row["kind"], row.get("discussion_kind"), row.get("opening_kind"))
        == ("merge", "discussion", None)
        and isinstance(case_id, str)
        and re.fullmatch(r"[0-9a-f]{64}", case_id) is not None
        and all(
            row.get(field)
            for field in (
                "started_at",
                "nominator",
                "targets",
                "source_revision_id",
            )
        )
    )


def _valid_candidate(row: dict) -> bool:
    """Require one public board revision and a dated nomination.

    Returns:
        Whether a candidate points to the same live and saved section.
    """
    if row["kind"] != "itnc":
        return "candidate_status" not in row and "recent_death" not in row
    if (
        row.get("candidate_status") not in {"open", "posted", "declined"}
        or type(row.get("recent_death")) is not bool
        or len(row.get("started_on") or "") != len("YYYY-MM-DD")
        or row.get("discussion_kind") != "discussion"
        or row.get("source_revision_id") is None
    ):
        return False
    live = urlsplit(row["discussion_url"])
    source = urlsplit(row["source_url"])
    return (
        unquote(live.path) == f"/wiki/{ITN_CANDIDATES}"
        and unquote(source.path)
        == f"/wiki/Special:PermanentLink/{row['source_revision_id']}"
        and bool(live.fragment)
        and live.fragment == source.fragment
        and not (live.query or source.query or row.get("result"))
    )


def _valid_alert_row(row: object) -> bool:
    """Check an alert's source details and identity.

    Returns:
        Whether the row describes an identified case with valid links.
    """
    return (
        _cache_article(row)
        and type(row.get("page_id")) is int
        and row["page_id"] > 0
        and row.get("kind") in PROJECT_ALERT_TYPES
        and _valid_alert_details(row)
        and _valid_candidate(row)
        and (
            row.get("case_id") is None
            or _valid_alert_case(row, row["case_id"])
        )
    )


def _alert_lists(value: dict[str, object]) -> tuple[list, list] | None:
    """Return both alert lists within the pre-migration size limit."""
    items = value.get("items")
    closed = value.get("closed_items", [])
    if (
        not isinstance(items, list)
        or not isinstance(closed, list)
        or len(items) + len(closed) > _SECTION_RECORD_LIMIT
    ):
        return None
    return items, closed


def _drop_retired_alerts(value: object) -> None:
    """Omit obsolete topic rows from freshly decoded schema-two data."""
    if not isinstance(value, dict) or not (groups := _alert_lists(value)):
        return
    for rows in groups:
        rows[:] = [
            row
            for row in rows
            if not isinstance(row, dict)
            or not isinstance(row.get("kind"), str)
            or row["kind"] not in {"ftc", "ftrc", "gtc"}
        ]


def _valid_project_alerts(value: dict[str, object]) -> bool:
    """Check alert rows and distinguish separate discussions.

    Returns:
        Whether saved alerts are valid and unique per discussion.
    """
    if not (groups := _alert_lists(value)) or (
        "itnc_unavailable" in value and value["itnc_unavailable"] is not True
    ):
        return False
    items, closed = groups
    board = None
    identities: dict[tuple[int, str], dict[str | None, set[str | None]]] = {}
    for row in items:
        if not _valid_alert_row(row) or _closure_fields(row) != (None, None):
            return False
        if row["kind"] == "itnc":
            if value.get("itnc_unavailable") or board not in {
                None,
                row["source_revision_id"],
            }:
                return False
            board = row["source_revision_id"]
        case_id = row.get("case_id")
        discussion = (
            row["discussion_url"]
            if row.get("discussion_kind") == "discussion"
            else None
        )
        topics = identities.setdefault((row["page_id"], row["kind"]), {})
        if topics and (discussion is None or None in topics):
            return False
        cases = topics.setdefault(discussion, set())
        if cases and (case_id is None or None in cases or case_id in cases):
            return False
        cases.add(case_id)
    return all(
        _valid_alert_row(row)
        and row.get("result") in PROJECT_ALERT_RESULTS
        and _valid_activity_closure(row)
        for row in closed
    )


def valid_report_data(  # ruff: ignore[too-many-return-statements]
    name: str,
    value: object,
    days: int,
) -> bool:
    """Validate one independent result before persisting or reusing it.

    Returns:
        Whether all required source data and original dates are valid.
    """
    if not isinstance(value, dict):
        return False
    try:
        if name == "newsletter":
            return newsletter.valid_newsletter(value)
        if name == "reviews":
            return _valid_reviews_cache(value)
        if name == "project_alerts":
            return _valid_project_alerts(value)
        if name == "consistency":
            return consistency_records.valid_result(value)
        if name == "pageviews":
            return _valid_popularity_cache(value)
        return _valid_appearance_cache(name, value, days)
    except KeyError, TypeError, ValueError, OverflowError:
        return False


def _valid_report_metadata(value: object) -> bool:
    """Validate refresh observations independently of report contents.

    Returns:
        Whether configuration, intervals, and UTC attempts are valid.
    """
    if not isinstance(value, dict):
        return False
    for key in ("config_id", "source_config_id"):
        identity = value.get(key)
        if key == "source_config_id" and identity is None:
            continue
        if (
            not isinstance(identity, str)
            or re.fullmatch(
                r"[0-9a-f]{64}",
                identity,
            )
            is None
        ):
            return False
    interval = value.get("refresh_interval_seconds")
    if (
        isinstance(interval, bool)
        or not isinstance(interval, int | float)
        or not math.isfinite(interval)
        or interval <= 0
        or type(value.get("failed")) is not bool
    ):
        return False
    for key in ("last_success_at", "last_attempt_at"):
        if key not in value or (
            value[key] is not None and read_timestamp(value[key]) is None
        ):
            return False
    success = read_timestamp(value["last_success_at"])
    attempt = read_timestamp(value["last_attempt_at"])
    return success is None or (attempt is not None and success <= attempt)


def _period_days(period: object) -> int:
    """Read a canonical bounded half-open display window.

    Returns:
        Window length, or zero when the period is invalid.
    """
    if not isinstance(period, dict) or not isinstance(
        period.get("label"),
        str,
    ):
        return 0
    try:
        start, end = (
            dt.date.fromisoformat(period[key]) for key in ("start", "end")
        )
    except KeyError, TypeError, ValueError:
        return 0
    days = (end - start).days
    return (
        days
        if start.isoformat() == period["start"]
        and end.isoformat() == period["end"]
        and 1 <= days <= MAX_DAYS
        else 0
    )


def _valid_dashboard_report(  # ruff: ignore[too-many-return-statements]
    name: str,
    snapshot: dict[str, object],
) -> bool:
    """Reuse private report validators for their public observations.

    Returns:
        Whether an independent report is absent or completely valid.
    """
    if (
        name in {"reviews", "project_alerts", "newsletter", "consistency"}
        and name not in snapshot["reports"]
    ):
        return snapshot.get(name) is None
    metadata = snapshot["reports"][name]
    if not _valid_report_metadata(metadata):
        return False
    if name in APPEARANCE_SECTIONS:
        sections = {
            key: snapshot["homepage"][key] for key in APPEARANCE_SECTIONS[name]
        }
        if name == "recognized" and "upcoming" in snapshot["homepage"]:
            sections["upcoming"] = snapshot["homepage"]["upcoming"]
        if all(value is None for value in sections.values()):
            return True
        period = metadata.get("period")
        days = _period_days(period)
        return bool(days) and valid_report_data(
            name,
            {"homepage": sections, "period": period, "sources": []},
            days,
        )
    data = snapshot[name]
    if data is None:
        return True
    if name == "pageviews":
        success = read_timestamp(metadata["last_success_at"])
        return (
            valid_report_data(name, data, 1)
            and success is not None
            and _valid_ranking_dates(data, success)
        )
    return valid_report_data(name, data, 1)


def _valid_dashboard_forecasts(snapshot: dict) -> bool:
    """Validate the forecast rows against their own source periods.

    Returns:
        Whether each section has complete, well-formed forecast rows.
    """
    forecasts = snapshot.get("homepage_forecasts", {})
    if not isinstance(forecasts, dict):
        return False
    expected = {
        section: name
        for name, sections in _FORECAST_SECTIONS.items()
        for section in sections
    }
    return all(
        section in expected
        and valid_homepage_forecast(
            section,
            rows,
            dt.date.fromisoformat(
                snapshot["reports"][expected[section]]["period"]["end"]
            ),
        )
        for section, rows in forecasts.items()
    )


def dashboard_forecasts(snapshot: dict | None) -> dict:
    """Read forecasts from the same validated dashboard generation.

    Returns:
        A homepage projection for readers, or an empty mapping.
    """
    forecasts = (snapshot or {}).get("homepage_forecasts")
    return {"homepage": forecasts} if forecasts else {}


def validate_dashboard_snapshot(value: object) -> bool:
    """Validate the public saved dashboard without creating clients.

    Public readers and private cache readers share the article, ranking,
    and date contracts. Missing observations remain null;
    successful empty collections remain valid and distinguishable.

    Args:
        value: Decoded schema-two dashboard envelope.

    Returns:
        Whether the complete snapshot can be displayed safely.
    """
    if (
        not isinstance(value, dict)  # ruff: ignore[too-many-boolean-expressions]
        or type(value.get("schema")) is not int
        or value["schema"] != SNAPSHOT_SCHEMA
        or not _period_days(value.get("period"))
        or read_timestamp(value.get("updated_at")) is None
        or not isinstance(value.get("reports"), dict)
        or not isinstance(value.get("homepage"), dict)
    ):
        return False
    collection = value.get("collection")
    if "collection" in value and (
        not isinstance(collection, dict)
        or set(collection) != {"attempted", "failed"}
        or any(
            type(collection[key]) is not int for key in ("attempted", "failed")
        )
        or not 0
        <= collection["failed"]
        <= collection["attempted"]
        <= len(REPORT_KEYS)
    ):
        return False
    try:  # ruff: ignore[too-many-statements-in-try-clause]
        reports_valid = all(
            _valid_dashboard_report(name, value) for name in REPORT_KEYS
        ) and _valid_dashboard_forecasts(value)
        sources, errors = value["sources"], value["errors"]
        popular = value.get("pageviews")
        traffic = ranking_sources(popular) if popular and reports_valid else {}
        sources_valid = (
            isinstance(sources, list)
            and len(sources) <= _SECTION_RECORD_LIMIT
            and all(
                isinstance(source, dict)
                and isinstance(source.get("label"), str)
                and (
                    _cache_wiki_url(source.get("url"))
                    or source.get("url") in traffic
                )
                for source in sources
            )
        )
        errors_valid = (
            isinstance(errors, list)
            and len(errors) <= _SECTION_RECORD_LIMIT
            and all(
                isinstance(error, dict)
                and isinstance(error.get("section"), str)
                and isinstance(error.get("message"), str)
                for error in errors
            )
        )
    except (
        KeyError,
        TypeError,
        ValueError,
        AttributeError,
        OverflowError,
        RecursionError,
    ):
        return False
    return reports_valid and sources_valid and errors_valid


def read_dashboard(path: Path) -> dict[str, object]:
    """Read a dashboard only after validating its saved observations.

    Returns:
        A complete validated dashboard document.

    Raises:
        ValueError: Saved dashboard data violates its contract.
    """
    value = read_snapshot(path)
    if not validate_dashboard_snapshot(value):
        message = "Invalid saved dashboard."
        raise ValueError(message)
    return value


def read_report_cache(
    path: Path | None,
    name: str,
    days: int | None,
    now: dt.datetime,
) -> dict[str, object] | None:
    """Read a bounded validated report and its persisted attempt state.

    Args:
        path: Private report cache, or none to disable persistence.
        name: Stable independent report key.
        days: Configured historical window length, or none to accept the
            saved window of an appearance report.
        now: UTC clock for rejecting future metadata.

    Returns:
        Validated envelope with original successful source data.
    """
    if path is None:
        return None
    try:  # ruff: ignore[too-many-statements-in-try-clause]
        record = (
            consistency_cache.read(path)
            if name == "consistency"
            else read_snapshot(path)
        )
        required = {
            "schema",
            "config_id",
            "attempt_config_id",
            "observed_at",
            "attempted_at",
            "failed",
            "data",
        }
        if not isinstance(record, dict) or not required.issubset(record):
            return None
        attempted = read_timestamp(record.get("attempted_at"))
        observed = read_timestamp(record.get("observed_at"))
        data = record["data"]
        if name == "project_alerts":
            _drop_retired_alerts(data)
        elif name == "reviews":
            _drop_review_sizes(data)
        window = (
            days
            if days is not None
            else _period_days((data or {}).get("period"))
        )
        if (
            record.get("schema") != SNAPSHOT_SCHEMA  # ruff: ignore[too-many-boolean-expressions]
            or any(
                not isinstance(record[field], str)
                or re.fullmatch(r"[0-9a-f]{64}", record[field]) is None
                for field in ("config_id", "attempt_config_id")
            )
            or attempted is None
            or attempted > now
            or type(record.get("failed")) is not bool
            or (
                data is None
                and (
                    record.get("observed_at") is not None
                    or not record["failed"]
                )
            )
            or (
                data is not None
                and (
                    observed is None
                    or observed > attempted
                    or not window
                    or not valid_report_data(name, data, window)
                    or (
                        name == "pageviews"
                        and not _valid_ranking_dates(data, observed)
                    )
                )
            )
        ):
            return None
    except OSError, ValueError, TypeError, AttributeError, RecursionError:
        return None
    return record


def save_report_cache(path: Path | None, record: dict[str, object]) -> None:
    """Persist one complete result without altering other report caches.

    Args:
        path: Private destination, or none to disable persistence.
        record: Validated successful result or failed-attempt fallback.

    Raises:
        OSError: The destination is unsafe or cannot be replaced.
    """
    if path is None:
        return
    if (
        path.parent.is_symlink()
        or path.is_symlink()
        or (
            path.exists()
            and not (
                path.is_dir() if path.name == "consistency" else path.is_file()
            )
        )
    ):
        message = "Dashboard report cache must not follow symbolic links."
        raise OSError(message)
    if path.name in {"consistency", "consistency.parquet"}:
        consistency_cache.save(path, record)
    else:
        save_snapshot(path, record)


def save_snapshot(path: Path, snapshot: dict[str, object]) -> None:
    """Atomically replace a bounded public presentation snapshot.

    Args:
        path: Destination outside the webservice's public directory.
        snapshot: Collected JSON-compatible presentation values.

    Raises:
        OSError: The destination is linked or cannot be replaced.
        ValueError: The snapshot exceeds the reader's size limit.
    """
    content = json.dumps(
        snapshot,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode()
    if len(content) > MAX_SNAPSHOT_BYTES:
        message = "The dashboard snapshot exceeds its eight MiB limit."
        raise ValueError(message)
    if path.is_symlink() or path.parent.is_symlink():
        message = "Dashboard snapshots require regular paths."
        raise OSError(message)
    path.parent.mkdir(parents=True, exist_ok=True)
    with atomic_writer(path, mode=0o640) as stream:
        stream.write(content)
