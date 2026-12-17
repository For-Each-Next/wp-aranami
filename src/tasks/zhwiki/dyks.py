"""Prepare Chinese DYK observations and nomination differences.

Use prepare_report after reading the destination. Source collection,
retained-template interpretation, identities, and statistics stay here.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import quote, unquote

import mwparserfromhell
import polars as pl
from sqlalchemy.exc import SQLAlchemyError

from data.dyk import TALK_SCHEMA, DykChanges, PreparedDyk, previous_report
from data.observations import membership_observed_at
from data.reports import ReportResult, manifest_section
from data.runtime.report_membership import (
    load_membership,
    membership_changes,
    save_membership,
)
from shared.review_sources import COMMUNITY_SOURCES
from shared.sources.dyk import read_talk_pages
from shared.sources.quarry.heads import current_heads
from shared.sources.quarry.projects import (
    query_pages_by_wikiproject,
    query_tags,
)
from shared.sources.quarry.revisions import current_title_revisions
from shared.sources.revisions import read_retained_revision_contents
from shared.sources.wiki import template_aliases
from shared.support.regions import region_content
from shared.support.titles import page_url, title_sort_key
from tasks.zhwiki import dyk_milestones
from tasks.zhwiki.review_cache import cached_community
lazy from tasks.zhwiki.reviews import community_reviews

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping
    from typing import Literal

    from mwparserfromhell.nodes import Template
    from pywikibot.site import BaseSite

    from data.reports import ReportBundle

_LOGGER = logging.getLogger(__name__)
_STATUS_SCHEMA = {
    "title": pl.String,
    "class": pl.String,
    "dyk_dates": pl.List(pl.Date),
}


_PARSER_VERSION = "zhwiki-dyk:1"
_NOMINATION_BOARD = COMMUNITY_SOURCES["dykc"]
_AMBIGUOUS_ANCHOR = re.compile(r"[\x00-\x20\x7f#<>\[\]{}|\\]")


def _dated_pages(
    site: BaseSite,
    pages: pl.DataFrame,
    previous: pl.DataFrame | None = None,
    *,
    persist: bool = True,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Share exact-revision DYK evidence with the milestone inventory.

    Returns:
        Dated milestones and a checkpoint covering every checked talk,
        including revisions with no DYK events.

    Raises:
        ValueError: A required talk source is incomplete or changed.
    """
    if pages.is_empty():
        return (
            pl.DataFrame(
                schema={
                    "talk_page_id": pl.Int64,
                    "dyk_dates": pl.List(pl.Date),
                },
            ),
            pl.DataFrame(schema=TALK_SCHEMA),
        )
    aliases = {
        name: template_aliases(site, f"Template:{name}")
        for name in ("Article history", "DYKtalk")
    }
    digest = hashlib.sha256(
        json.dumps([_PARSER_VERSION, aliases], sort_keys=True).encode(),
    ).hexdigest()
    keys = ["page_id", "title", "talk_page_id", "talk_revision", "parser"]
    selected = pages.with_columns(pl.lit(digest).alias("parser")).select(keys)
    if (
        selected.drop_nulls().height != pages.height
        or selected["talk_page_id"].n_unique() != pages.height
        or selected.filter(pl.col("talk_revision") <= 0).height
    ):
        message = "DYK requires a unique, public talk head per article."
        raise ValueError(message)
    retained = dyk_milestones.load()
    current = dyk_milestones.current_pages(retained, pages)
    if previous is None:
        known = current
    else:
        # A negative observation is reusable without a milestone.
        # Positive observations also require their durable source.
        valid = previous.join(
            current.with_columns(pl.lit(value=True).alias("present")),
            on="talk_page_id",
            how="left",
        ).filter(~pl.col("has_events") | pl.col("present"))
        known = selected.join(valid, on=keys, how="semi")
    pending = selected.join(known, on="talk_page_id", how="anti")
    _LOGGER.info(
        "DYK talk pages: %d retained, %d to refresh.",
        pages.height - pending.height,
        pending.height,
    )
    if not pending.is_empty():
        required = dict(
            pending.select("talk_page_id", "talk_revision").iter_rows(),
        )
        snapshots = read_talk_pages(site, sorted(required))
        if (
            len(snapshots) != len(required)
            or {row.page_id: row.revision_id for row in snapshots} != required
        ):
            message = "DYK talk evidence differs from the Replica snapshot."
            raise ValueError(message)
        retained = dyk_milestones.retain_snapshots(
            site,
            pages,
            snapshots,
            aliases,
            persist=persist,
        )
        current = dyk_milestones.current_pages(retained, pages)
    checked = (
        selected
        .join(
            current.with_columns(pl.lit(value=True).alias("has_events")),
            on="talk_page_id",
            how="left",
        )
        .with_columns(pl.col("has_events").fill_null(value=False))
        .cast(pl.Schema(TALK_SCHEMA))
        .sort("talk_page_id")
    )
    return dyk_milestones.dated_pages(retained, pages), checked


def _quarter_dates(first: date, today: date) -> Iterator[date]:
    """Yield an initial zero-count boundary, quarter ends, and today.

    Args:
        first: First date included in the statistics.
        today: Inclusive final date of the report.

    Yields:
        Chronological statistics sampling dates.
    """
    start = date(first.year, ((first.month - 1) // 3) * 3 + 1, 1)
    boundary = start - timedelta(days=1)
    while boundary <= today:
        yield boundary
        start = boundary + timedelta(days=1)
        next_month = start.month + 3
        following = (
            date(start.year + 1, 1, 1)
            if next_month > 12  # ruff: ignore[magic-value-comparison]
            else date(start.year, next_month, 1)
        )
        boundary = following - timedelta(days=1)
    if today != start - timedelta(days=1):
        yield today


def build_statistics(
    frame: pl.DataFrame,
    today: date,
) -> tuple[tuple[str, int], ...]:
    """Count each article once, at its earliest valid DYK date.

    Args:
        frame: Report rows containing sorted or unsorted date lists.
        today: UTC date limiting the cumulative statistics.

    Returns:
        Quarterly and current-date pairs of ISO dates and counts.
    """
    events = (
        frame
        .select(
            pl.col("dyk_dates").list.min().alias("first"),
        )
        .drop_nulls()
        .filter(pl.col("first") <= today)
        .group_by("first")
        .len(name="count")
        .sort("first")
        .with_columns(pl.col("count").cum_sum())
    )
    if events.is_empty():
        return ()
    sample_dates = pl.DataFrame(
        {"date": list(_quarter_dates(events.item(0, "first"), today))},
        schema={"date": pl.Date},
    )
    statistics = sample_dates.join_asof(
        events,
        left_on="date",
        right_on="first",
        strategy="backward",
    ).select(
        pl.col("date").dt.to_string("%Y-%m-%d"),
        pl.col("count").fill_null(0),
    )
    return tuple((day, count) for day, count in statistics.iter_rows())


def _article_items(
    text: str,
    range_name: Literal["dyk", "dykn"],
) -> Iterator[tuple[str, Template]]:
    """Read normalized article identities and templates from one range.

    Args:
        text: Original or updated report page content.
        range_name: Completed-DYK or nomination range to inspect.

    Yields:
        Article titles and listing templates.
    """
    content = region_content(text, range_name)
    if content is None:
        return
    for line in content.splitlines():
        if not line.lstrip().startswith("#"):
            continue
        row = mwparserfromhell.parse(line)
        for template in row.filter_templates(recursive=False):
            if not template.name.matches("PJ:VG/DYK/item"):
                continue
            if not template.has("1"):
                continue
            title = str(template.get("1").value)
            normalized = title.replace("_", " ").lstrip(":").strip()
            if normalized:
                yield normalized, template


def article_members(
    text: str,
    *,
    range_name: Literal["dyk", "dykn"] | None = None,
) -> dict[str, int | None]:
    """Read unique members from managed DYK ranges.

    Args:
        text: Original or updated report page content.
        range_name: Select completed DYKs or nominations, or omit to
            read both ranges.

    Returns:
        Article titles with unknown page IDs, excluding unmanaged
        templates and the hidden statistics payload.

    Raises:
        ValueError: If a present report range is ambiguous or invalid.
    """  # ruff: ignore[docstring-extraneous-exception]
    members: dict[str, int | None] = {}
    for name in ("dyk", "dykn") if range_name is None else (range_name,):
        members.update(
            dict.fromkeys(title for title, _ in _article_items(text, name)),
        )
    return members


def _range_members(
    text: str,
    range_name: Literal["dyk", "dykn"],
    identities: Mapping[str, int | None],
) -> dict[str, int | None]:
    """Enrich one range with validated cached or source identities.

    Args:
        text: Report content defining membership in the range.
        range_name: Completed-DYK or nomination range to inspect.
        identities: IDs belonging to this exact report content.

    Returns:
        Range members with supplied IDs when available.
    """
    return {
        title: identities.get(title)
        for title in article_members(
            text,
            range_name=range_name,
        )
    }


def _completed_dates(text: str) -> dict[str, set[date]]:
    """Read distinct known completion dates regardless of their order.

    Args:
        text: Report content containing the completed-DYK range.

    Returns:
        Normalized article titles and distinct generated ISO dates.
        Unknown and invalid date labels are excluded.
    """
    dates: dict[str, set[date]] = {}
    for title, template in _article_items(text, "dyk"):
        labels = (
            str(template.get("date").value).split("、")
            if template.has("date")
            else []
        )
        article_dates = dates.setdefault(title, set())
        for label in labels:
            try:
                completed = date.fromisoformat(label.strip())
            except ValueError:
                continue
            article_dates.add(completed)
    return dates


def _published_status_rows(
    text: str,
    range_name: Literal["dyk", "dykn"],
) -> pl.DataFrame | None:
    """Read visible DYK statuses without interpreting hidden statistics.

    Args:
        text: Published report containing both managed ranges.
        range_name: Completed entries or current candidates.

    Returns:
        Typed status rows, or none for invalid dates.
    """
    rows = []
    for title, template in _article_items(text, range_name):
        dates = []
        if range_name == "dyk":
            if not template.has("date"):
                return None
            for label in str(template.get("date").value).split("、"):
                if label.strip() == "日期不詳":
                    dates.append(None)
                else:
                    try:
                        dates.append(date.fromisoformat(label.strip()))
                    except ValueError:
                        return None
        rows.append({
            "title": title,
            "class": str(template.get("2").value).strip()
            if template.has("2")
            else "",
            "dyk_dates": dates,
        })
    return (
        pl
        .DataFrame(rows, schema=_STATUS_SCHEMA)
        .with_columns(pl.col("dyk_dates").list.sort(nulls_last=True))
        .sort("title")
    )


def _published_statuses_match(
    text: str,
    completed: pl.DataFrame,
    nominations: pl.DataFrame,
) -> bool:
    """Recognize unchanged revision-backed states before page rendering.

    Args:
        text: Published report whose visible facts remain authoritative.
        completed: Current completed articles and revision-keyed dates.
        nominations: Current candidate titles and assessments.

    Returns:
        Whether published members, grades, and dates match source facts.
        Chart sampling dates do not cause a new wiki edit.
    """
    content = region_content(text, "dyk")
    if content is None or not content.lstrip().startswith(
        f"共計{completed.height:,}篇條目",
    ):
        return False
    for name, source in (("dyk", completed), ("dykn", nominations)):
        published = _published_status_rows(text, name)
        if published is None:
            return False
        current = source.select(
            pl.col("title").str.replace_all("_", " ").str.strip_chars(),
            pl.col("class").cast(pl.String).fill_null("").str.strip_chars(),
            (
                pl.col("dyk_dates").list.sort(nulls_last=True)
                if name == "dyk"
                else pl.lit([], dtype=pl.List(pl.Date)).alias("dyk_dates")
            ),
        ).sort("title")
        if not published.equals(current):
            return False
    return True


@dataclass(frozen=True)
class _DykState:
    """Keep parsed membership and known completion dates."""

    completed: Mapping[str, int | None]
    nominated: Mapping[str, int | None]
    dates: Mapping[str, set[date]]


def _read_state(text: str, identities: Mapping[str, int | None]) -> _DykState:
    """Interpret existing source ranges and their validated identities.

    Returns:
        Complete membership and completion-date observations.
    """
    return _DykState(
        _range_members(text, "dyk", identities),
        _range_members(text, "dykn", identities),
        _completed_dates(text),
    )


def _gained_dates(
    previous: _DykState,
    current: _DykState,
) -> dict[str, int | None]:
    """Find repeated completed members with newly observed dates.

    Returns:
        Current titles and IDs that gained a known completion date.
    """
    previous_titles = {
        identifier: title
        for title, identifier in previous.completed.items()
        if identifier is not None
    }
    updated = {}
    for title, identifier in current.completed.items():
        old_title = previous_titles.get(identifier)
        if (
            old_title is None
            and title in previous.completed
            and (identifier is None or previous.completed[title] is None)
        ):
            old_title = title
        if old_title is not None and current.dates.get(
            title,
            set(),
        ) - previous.dates.get(old_title, set()):
            updated[title] = identifier
    return updated


def _compare_states(previous: _DykState, current: _DykState) -> DykChanges:
    """Derive nomination outcomes from parsed source observations.

    Repeated nominees pass only after gaining a known completion date.
    An unchanged historical completion implies no nomination outcome.

    Returns:
        Current counts and stable-identity-aware nomination outcomes.
    """
    new, departed = membership_changes(previous.nominated, current.nominated)
    passed, removed = membership_changes(previous.completed, current.completed)
    added_articles = len(passed)
    updated = _gained_dates(previous, current)
    _, unrelated = membership_changes(updated, previous.nominated)
    passed = sorted(
        set(passed) | (updated.keys() - set(unrelated)),
        key=title_sort_key,
    )
    _, failed = membership_changes(
        {title: previous.nominated[title] for title in departed},
        current.completed,
    )
    return DykChanges(
        len(current.completed),
        len(current.nominated),
        tuple(new),
        tuple(passed),
        tuple(failed),
        tuple(removed),
        added_articles=added_articles,
        removed_nominees=len(departed),
    )


def compare_reports(
    original_text: str,
    text: str,
    *,
    previous_members: Mapping[str, int | None] | None = None,
    current_members: Mapping[str, int | None] | None = None,
) -> DykChanges:
    """Interpret retained reports and return nomination outcomes.

    Args:
        original_text: Previously published managed ranges.
        text: Current managed ranges supplied for comparison.
        previous_members: Validated identities for original content.
        current_members: Known identities for current content.

    Returns:
        Counts and nomination outcomes without formatted links.
    """
    previous = (
        article_members(original_text)
        if previous_members is None
        else previous_members
    )
    current = (
        article_members(text) if current_members is None else current_members
    )
    return _compare_states(
        _read_state(original_text, previous),
        _read_state(text, current),
    )


def _discussion_targets(
    changes: DykChanges, rows: list[dict[str, object]], board_url: str
) -> tuple[tuple[str, str, str], ...]:
    """Match changed nominees to unambiguous sections on the board.

    Returns:
        Validated local section targets by outcome and article title.
    """
    by_title: dict[str, list[dict[str, object]]] = {}
    for row in rows:
        if isinstance(title := row.get("title"), str):
            by_title.setdefault(title, []).append(row)
    targets = []
    prefix = board_url + "#"
    for kind, titles, result in (
        ("new", changes.new, None),
        ("passed", changes.passed, "passed"),
        ("failed", changes.failed, "failed"),
    ):
        for title in titles:
            candidates = by_title.get(title, ())
            if len(candidates) != 1 or candidates[0].get("result") != result:
                continue
            link = candidates[0].get("review_url")
            if not isinstance(link, str) or not link.startswith(prefix):
                continue
            fragment = link.removeprefix(prefix)
            try:
                anchor = unquote(fragment, errors="strict")
            except UnicodeDecodeError:
                continue
            if (
                anchor
                and not _AMBIGUOUS_ANCHOR.search(anchor)
                and quote(anchor, safe="") == fragment
            ):
                targets.append((kind, title, "WP:DYKN#" + anchor))
    return tuple(targets)


def _nomination_board(
    site: BaseSite,
) -> tuple[int, list[dict[str, object]]] | None:
    """Reuse a checked parse or read the board's saved public text.

    Returns:
        A pinned revision and candidates when checked evidence exists.
    """
    if current_heads(site) is None:
        return None
    head = current_title_revisions(site, [_NOMINATION_BOARD]).get(
        _NOMINATION_BOARD
    )
    if not head or not head["text_visible"] or head["redirect"]:
        return None
    revision = head["revision_id"]
    saved = cached_community(site, Path("data/parsed"), datetime.now(UTC))
    cached = saved.get("dykc")
    if cached is not None and cached[0] == revision:
        return cached
    body = read_retained_revision_contents(site, {revision: head}).get(
        revision
    )
    if body is None:
        return None
    return revision, community_reviews(
        body.text, "dykc", url=partial(page_url, site)
    )


def _nomination_discussions(site: BaseSite, changes: DykChanges) -> DykChanges:
    """Attach exact discussion fragments from the retained board.

    Returns:
        Changes with links supported by the pinned public board.
    """
    if site.dbName() != "zhwiki" or not (
        changes.new or changes.passed or changes.failed
    ):
        return changes
    try:
        board = _nomination_board(site)
        if board is None:
            return changes
        revision, rows = board
        targets = _discussion_targets(
            changes, rows, page_url(site, _NOMINATION_BOARD)
        )
    except OSError, SQLAlchemyError, ValueError, pl.exceptions.PolarsError:
        _LOGGER.warning("DYK discussion links unavailable.", exc_info=True)
        return changes
    if not targets:
        return changes
    return replace(changes, discussions=targets, discussion_revision=revision)


def _facts(
    completed: pl.DataFrame,
    nominations: pl.DataFrame,
) -> _DykState:
    """Return normalized membership and dates from saved rows."""
    return _DykState(
        dict(completed.select("title", "page_id").iter_rows()),
        dict(nominations.select("title", "page_id").iter_rows()),
        {
            row["title"]: {
                value for value in row["dyk_dates"] if value is not None
            }
            for row in completed.iter_rows(named=True)
        },
    )


def _matches(
    bundle: ReportBundle,
    completed: pl.DataFrame,
    nominations: pl.DataFrame,
) -> bool:
    """Return whether the retained visible status is still current."""
    return bundle.tables["completed"].select(
        "title", "class", "dyk_dates"
    ).equals(
        completed.select("title", "class", "dyk_dates")
    ) and bundle.tables["nominations"].select("title", "class").equals(
        nominations.select("title", "class")
    )


def prepare_tables(
    completed: pl.DataFrame,
    nominations: pl.DataFrame,
    today: date,
    *,
    previous: ReportBundle | None = None,
) -> tuple[pl.DataFrame, pl.DataFrame, tuple[tuple[str, int], ...]]:
    """Order DYK observations and calculate cumulative counts.

    Returns:
        Ordered completed rows, nominees, and statistics observations.
    """
    completed = completed.with_columns(
        pl.col("dyk_dates").list.sort(nulls_last=True),
        pl.col("dyk_dates").list.max().alias("latest_date"),
    ).sort(["latest_date", "title"], descending=[True, True], nulls_last=True)
    if (
        previous is not None
        and manifest_section(previous.manifest, "metadata")["report_date"]
        == today.isoformat()
        and previous.tables["completed"]["dyk_dates"].equals(
            completed["dyk_dates"],
        )
    ):
        statistics = tuple(
            (day, count)
            for day, count in previous.tables["statistics"].iter_rows()
        )
    else:
        statistics = build_statistics(completed, today)
    return completed, nominations.sort("title"), statistics


def _observations(
    site: BaseSite,
    project: str,
    bundle: ReportBundle | None,
    *,
    persist: bool,
) -> tuple[pl.DataFrame, pl.DataFrame, pl.DataFrame]:
    """Collect nominations and dates from one pinned project view.

    Returns:
        Completed articles, current candidates and talk dependencies.

    Raises:
        ValueError: A selected source revision is no longer public.
    """
    source = query_pages_by_wikiproject(site, project)
    members = source.filter(pl.col("pa_importance") != "不适用").select(
        pl.col("full_title").alias("title"),
        pl.col("pa_class").alias("class"),
        pl.col("pa_importance").alias("importance"),
        "page_id",
        "talk_page_id",
        "talk_revision",
        *(["talk_deleted"] if "talk_deleted" in source.columns else []),
    )
    tagged = query_tags(
        site,
        members,
        [
            ("DYK", "talk", "cat", "推薦的新條目"),
            ("DYKN", "talk", "cat", "新條目推薦候選"),
        ],
    )
    completed = tagged.filter(pl.col("tags").list.contains("DYK")).drop("tags")
    if (
        "talk_deleted" in completed.columns
        and completed.filter(
            (pl.col("talk_deleted").fill_null(1) & 1) != 0,
        ).height
    ):
        message = "DYK requires public talk source revisions."
        raise ValueError(message)
    dates, checked = _dated_pages(
        site,
        completed,
        bundle.tables["talk-sources"] if bundle is not None else None,
        persist=persist,
    )
    nominations = tagged.filter(pl.col("tags").list.contains("DYKN")).drop(
        "tags"
    )
    return (
        completed.join(dates, on="talk_page_id", how="inner"),
        nominations,
        checked,
    )


def prepare_report(  # ruff: ignore[too-many-arguments] - Preserve caller inputs and explicit preview isolation.
    original_text: str,
    site: BaseSite,
    today: date,
    *,
    project: str,
    report_title: str,
    original_revision: int | None = None,
    persist: bool = True,
    observed_at: datetime | None = None,
) -> PreparedDyk:
    """Collect DYK observations and interpret retained report state.

    Args:
        original_text: Destination content containing managed ranges.
        site: Chinese wiki supplying read-only source observations.
        today: UTC date ending the statistics timeline.
        project: WikiProject supplying source membership.
        report_title: Destination identity for membership caches.
        original_revision: Exact preloaded destination revision.
        persist: Retain new authoritative facts; disable for previews.
        observed_at: Actual completion of the selected Replica query.

    Returns:
        Complete data, identities, and change metadata for rendering.

    Raises:
        ValueError: Invalid managed ranges or inconsistent source cycle.
    """
    bundle = previous_report(site.dbName(), report_title, project)
    matched = bundle is not None and bundle.wikitext == original_text
    if matched:
        baseline = _facts(
            bundle.tables["completed"],
            bundle.tables["nominations"],
        )
    else:
        for name in ("dyk", "dykn", "dyk-chart-x", "dyk-chart-y"):
            if region_content(original_text, name) is None:
                message = f"Missing managed-region markers for {name!r}."
                raise ValueError(message)
        baseline = _read_state(
            original_text,
            load_membership(site, report_title, original_revision),
        )
    completed, nominations, checked = _observations(
        site,
        project,
        bundle,
        persist=persist,
    )
    selected = membership_observed_at(site.dbName(), project)
    if selected is not None:
        if observed_at is not None and selected != observed_at:
            message = "The DYK source cycle changed during collection."
            raise ValueError(message)
        observed_at = selected
    completed, nominations, statistics = prepare_tables(
        completed,
        nominations,
        today,
        previous=bundle,
    )
    content_unchanged = (
        _matches(bundle, completed, nominations)
        if matched
        else _published_statuses_match(original_text, completed, nominations)
    )
    current = _facts(completed, nominations)
    changes = _nomination_discussions(site, _compare_states(baseline, current))
    _LOGGER.info(
        "Prepared DYK data: %d completed articles, %d active nominees; "
        "%d new, %d passed and %d failed nominees.",
        changes.articles,
        changes.nominees,
        len(changes.new),
        len(changes.passed),
        len(changes.failed),
    )
    result = ReportResult(
        family="dyk",
        tables={
            "completed": completed,
            "nominations": nominations,
            "talk-sources": checked,
            "statistics": pl.DataFrame(
                statistics,
                schema={"date": pl.String, "count": pl.Int64},
                orient="row",
            ),
        },
        metadata={"report_date": today.isoformat(), "project": project},
        provenance={
            "wiki": site.dbName(),
            **(
                {"observed_at": observed_at.isoformat()}
                if observed_at is not None
                else {}
            ),
            "sources": [
                "project-assessments",
                "category-membership",
                "talk-revisions",
            ],
            **(
                {"nomination_board_revision": changes.discussion_revision}
                if changes.discussion_revision is not None
                else {}
            ),
        },
        calculated_at=datetime.now(UTC),
    )
    return PreparedDyk(
        completed,
        nominations,
        statistics,
        {**current.completed, **current.nominated},
        {**baseline.completed, **baseline.nominated},
        changes,
        result,
        content_unchanged,
    )


def record_publication(  # ruff: ignore[too-many-arguments]
    prepared: PreparedDyk,
    site: BaseSite,
    title: str,
    original_revision: int | None,
    published_revision: int | None,
    *,
    confirmed: bool,
    dry: bool,
) -> None:
    """Advance identity caches for confirmed or previewed revisions.

    Args:
        prepared: Source facts and previously validated identities.
        site: Destination wiki identity.
        title: Caller-selected destination.
        original_revision: Exact revision used to prepare this report.
        published_revision: Exact confirmed destination revision.
        confirmed: Publication confirmed unchanged content or a save.
        dry: Preview may seed only the original identities.
    """
    if dry:
        members = {
            member: identifier or prepared.members.get(member)
            for member, identifier in prepared.previous_members.items()
        }
        save_membership(site, title, original_revision, members)
    elif confirmed and (
        original_revision != published_revision
        or prepared.members != prepared.previous_members
    ):
        save_membership(site, title, published_revision, prepared.members)
