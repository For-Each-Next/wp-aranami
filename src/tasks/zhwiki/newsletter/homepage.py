"""Prepare newsletter homepage lists from already retained observations.

The newsletter consumes shared appearance evidence and saved dashboard
facts. Homepage popularity is read from exact template revisions.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
from operator import itemgetter
from typing import TYPE_CHECKING
from urllib.parse import quote

import mwparserfromhell
import polars as pl
from pywikibot.exceptions import Error

from data.articles import homepage_data
from data.newsletter.schema import (
    UPTRENDS_REPORT,
    UPTRENDS_TEMPLATE,
    news_source,
    news_source_revision,
    recent_death_revisions,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from shared.newsletter import Issue
    from shared.sources.wiki import WikiReader

_SECTIONS = ("featured", "good", "news", "history")
_FIELDS = {
    "maindateFA": "featured",
    "maindateGA": "good",
    "itndate": "news",
    "otddate": "history",
}
_MAX_ROWS = 5000
_UPTRENDS_LIMIT = 10
_UPTRENDS_DAY = re.compile(r"<!--\s*(\d{4})/(\d{1,2})/(\d{1,2})\s*-->")
_REPORT_DAY = re.compile(r"\{\{/header\|date=(\d{4})年(\d{1,2})月(\d{1,2})日")
_REPORT_ROW = re.compile(
    r"^\|[ \t]*\d+[ \t]*\|\|[ \t]*\[\[([^|\]#\r\n]+)",
    re.MULTILINE,
)
_LOGGER = logging.getLogger(__name__)


def _article_url(title: str) -> str:
    """Build a URL for an already canonical retained article title.

    Returns:
        The fixed local wiki article route without source requests.
    """
    return "https://zh.wikipedia.org/wiki/" + quote(
        title.replace(" ", "_"),
        safe=":/",
    )


def _prior_section(
    prior: Mapping | None,
    section: str,
    issue: Issue,
    through: dt.date,
) -> tuple[list[dict], list[dict], bool]:
    """Reuse retained quarter rows and their actual coverage boundary.

    Returns:
        Copied rows, source revisions and complete-period coverage.
    """
    if not prior or prior.get("issue") != issue.value:
        return [], [], False
    rows = (prior.get("homepage") or {}).get(section)
    evidence = (prior.get("homepage_sources") or {}).get(section) or {}
    if rows is None:
        return [], [], False
    complete = (
        evidence.get("complete", True)
        and evidence.get("period", {}).get("start") == str(issue.start)
        and evidence.get("period", {}).get("end", "") >= str(through)
    )
    return (
        [
            dict(row)
            for row in rows
            if issue.start.isoformat() <= row["date"] < str(through)
        ],
        [dict(row) for row in evidence.get("sources", [])],
        bool(complete),
    )


def _uptrends_titles(text: str) -> list[str]:
    """Read one mainspace link per displayed homepage bullet.

    Returns:
        The ten or fewer display targets in source order.

    Raises:
        ValueError: An edition differs from the homepage bullet format.
    """
    source = mwparserfromhell.parse(text)
    for tag in source.filter_tags(recursive=False):
        if tag.tag.matches("noinclude"):
            source.remove(tag)
    titles = []
    for line in str(source).splitlines():
        if not line.startswith("*"):
            continue
        links = mwparserfromhell.parse(line[1:]).filter_wikilinks(
            recursive=False,
        )
        if len(links) != 1:
            message = "Expected one article per homepage popularity row."
            raise ValueError(message)
        title = str(links[0].title).strip().lstrip(":").split("#", 1)[0]
        if not title:
            message = "A homepage popularity row has no article title."
            raise ValueError(message)
        titles.append(title)
    if not 1 <= len(titles) <= _UPTRENDS_LIMIT:
        message = "The homepage popularity list has an unsupported shape."
        raise ValueError(message)
    return titles


def _edition_revision(revision: Mapping) -> tuple[dt.datetime, int]:
    """Read a bounded revision identity and publication timestamp.

    Returns:
        The UTC revision timestamp and its positive identity.

    Raises:
        ValueError: The source lacks an exact UTC revision identity.
    """
    stamp, identifier = revision["timestamp"], revision["revision"]
    if (
        not isinstance(stamp, dt.datetime)
        or stamp.utcoffset() is None
        or type(identifier) is not int
        or not 0 < identifier < 2**63
    ):
        message = "Expected an exact dated homepage popularity revision."
        raise ValueError(message)
    return stamp.astimezone(dt.UTC), identifier


def _uptrends_reports(
    read: WikiReader,
    start: dt.date,
    through: dt.date,
) -> dict[dt.date, list[tuple[dt.datetime, int, set[str]]]]:
    """Read public ranking revisions indexed by their traffic date.

    Returns:
        Verified ranking editions, newest first for each traffic day.
    """
    reports: dict[dt.date, list[tuple[dt.datetime, int, set[str]]]] = {}
    try:
        for revision in read.history(UPTRENDS_REPORT, start, through):
            text = revision["text"]
            if match := _REPORT_DAY.search(text):
                day = dt.date(*map(int, match.groups()))
                titles = {title.strip() for title in _REPORT_ROW.findall(text)}
                reports.setdefault(day, []).append((
                    *_edition_revision(revision),
                    titles,
                ))
    except (Error, KeyError, OSError, TypeError, ValueError) as error:
        _LOGGER.warning(
            "Could not read homepage popularity rankings (%s).",
            type(error).__name__,
        )
    for editions in reports.values():
        editions.sort(key=itemgetter(0, 1), reverse=True)
    return reports


def _uptrends_rows(
    read: WikiReader,
    start: dt.date,
    through: dt.date,
    members: set[str],
) -> list[dict]:
    """Select project appearances by template publication date.

    Returns:
        The earliest verified display of each subject per UTC day.

    Raises:
        ValueError: An edition or its revision identity is unavailable.
    """
    editions = []
    for revision in read.history(UPTRENDS_TEMPLATE, start, through):
        stamp, revision_id = _edition_revision(revision)
        if not start <= stamp.date() < through:
            continue
        text = revision["text"]
        match = _UPTRENDS_DAY.search(text)
        traffic_day = dt.date(*map(int, match.groups())) if match else None
        editions.append((
            stamp,
            revision_id,
            traffic_day,
            _uptrends_titles(text),
        ))
    if not editions:
        message = "No dated homepage popularity editions were available."
        raise ValueError(message)
    read.resolve_many(
        title for _, _, _, titles in editions for title in titles
    )
    reports = _uptrends_reports(read, start, through)
    rows = {}
    for stamp, revision, traffic_day, titles in sorted(
        editions,
        key=itemgetter(0, 1),
    ):
        day = stamp.date().isoformat()
        candidates = reports.get(traffic_day, []) if traffic_day else []
        for subject in titles:
            title = read.resolve(subject)
            if title not in members or (title, day) in rows:
                continue
            row = {
                "title": title,
                "date": day,
                "url": _article_url(title),
                "source_revision": revision,
            }
            shown = subject.replace("_", " ")
            report = next(
                (
                    identifier
                    for published, identifier, listed in candidates
                    if published <= stamp
                    and (shown in listed or title in listed)
                ),
                None,
            )
            if report is not None:
                row["report_revision"] = report
            rows[title, day] = row
    return list(rows.values())


def _collect_trending(  # ruff: ignore[too-many-arguments]
    read: WikiReader,
    issue: Issue,
    through: dt.date,
    members: set[str],
    *,
    now: dt.datetime,
    prior: Mapping | None,
    withheld: Callable[[set[int]], set[int]] | None,
) -> tuple[list[dict] | None, dict]:
    """Read the bounded quarter's homepage popularity display.

    Returns:
        Project rows, exact sources and source coverage. Fall back to
        visible previous observations.
    """
    previous, _, prior_complete = _prior_section(
        prior,
        "trending",
        issue,
        through,
    )
    try:
        rows = _uptrends_rows(read, issue.start, through, members)
    except (Error, KeyError, OSError, TypeError, ValueError) as error:
        _LOGGER.warning(
            "Could not read homepage popularity for %s (%s).",
            issue.value,
            type(error).__name__,
        )
        rows = [row for row in previous if row["title"] in members]
        complete = prior_complete
    else:
        complete = True
        saved = {
            (row["source_revision"], row["title"]): row["report_revision"]
            for row in previous
            if "report_revision" in row
        }
        for row in rows:
            revision = saved.get((row["source_revision"], row["title"]))
            if revision is not None:
                row.setdefault("report_revision", revision)
    revisions = {
        row[field]
        for row in rows
        for field in ("source_revision", "report_revision")
        if field in row
    }
    blocked = withheld(revisions) if withheld is not None else set()
    rows = [row for row in rows if row["source_revision"] not in blocked]
    for row in rows:
        if row.get("report_revision") in blocked:
            row.pop("report_revision")
    complete = (
        complete
        and not blocked
        and all("report_revision" in row for row in rows)
    )
    sources = [
        news_source({
            "source_title": UPTRENDS_TEMPLATE,
            "source_revision": revision,
        })
        for revision in sorted({row["source_revision"] for row in rows})
    ]
    return (rows if rows or complete else None), {
        "period": {"start": str(issue.start), "end": str(through)},
        "updated_at": now.astimezone(dt.UTC).isoformat(),
        "sources": sources,
        "complete": complete,
    }


def _visible_news(
    rows: list[dict],
    sources: list[dict],
    withheld: Callable[[set[int]], set[int]],
) -> tuple[list[dict], list[dict]]:
    """Recheck the quarter's bulletins together before date selection.

    Returns:
        Visible candidates and their remaining source references.
    """
    proofs = [(source, news_source_revision(source)) for source in sources]
    needed = {
        row["source_revision"] for row in rows if row.get("source_revision")
    }
    needed.update(revision for _, revision in proofs if revision is not None)
    blocked = withheld(needed)
    return (
        [row for row in rows if row.get("source_revision") not in blocked],
        [source for source, revision in proofs if revision not in blocked],
    )


def _section_rows(section: str, rows: list[dict]) -> list[dict]:
    """Select a single observed row for each title and UTC day.

    Returns:
        The earliest proven news start with its exact revision, or
        the latest retained row for other homepage sections.

    Raises:
        ValueError: The section exceeds its retained row limit.
    """
    schema = dict.fromkeys(("title", "date", "url"), pl.String)
    if section in {"featured", "good"}:
        schema["kind"] = pl.String
    elif section == "news":
        schema["date_kind"] = pl.String
        schema["source_revision"] = pl.Int64
    candidates = pl.from_dicts(rows, schema=schema)
    if section == "news":
        candidates = candidates.filter(
            pl.col("date_kind").is_in(["appearance", "window_start"]),
        ).sort(
            pl.col("date_kind") != "appearance",
            "source_revision",
            nulls_last=True,
            maintain_order=True,
        )
    selected = candidates.unique(
        subset=["title", "date"],
        keep="first" if section == "news" else "last",
    ).sort("date", "title", descending=[True, False])
    if selected.height > _MAX_ROWS:
        message = "Newsletter homepage appearances exceed their limit."
        raise ValueError(message)
    return selected.to_dicts()


def newsletter_news(facts: dict, notices: list[dict]) -> list[dict]:
    """Join talk dates to display revisions and add recent deaths.

    Args:
        facts: Quarterly homepage evidence for the selected project.
        notices: Recorded news notices for this reporting period.

    Returns:
        News by descending display date, with one row per article and
        date even when both the talk page and bulletin attest to it.
    """
    sources = facts["homepage_sources"]["news"]["sources"]
    deaths = recent_death_revisions(sources)
    rows = {(row["title"], row["date"]): row for row in notices}
    for row in facts["homepage"]["news"] or []:
        revision = row.get("source_revision")
        if not revision or row.get("date_kind") != "appearance":
            continue
        key = row["title"], row["date"]
        if key in rows:
            rows[key] = {**rows[key], "source_revision": revision}
        elif revision in deaths:
            rows[key] = row
    return sorted(rows.values(), key=itemgetter("date"), reverse=True)


def collect_newsletter_homepage(  # ruff: ignore[too-many-arguments,too-many-branches,complex-structure]
    issue: Issue,
    *,
    through: dt.date,
    members: set[str],
    now: dt.datetime,
    member_ids: set[int] | None = None,
    appearances: pl.DataFrame | None = None,
    archive_through: dt.date | None = None,
    anniversary_sources: pl.DataFrame | None = None,
    saved_homepage: Mapping | None = None,
    prior: Mapping | None = None,
    list_titles: set[str] | None = None,
    withheld_news: Callable[[set[int]], set[int]] | None = None,
    trending_reader: WikiReader | None = None,
) -> dict:
    """Project the issue quarter from shared saved homepage evidence.

    Args:
        issue: Selected publication month and reporting boundaries.
        through: Exclusive completed UTC date within the issue quarter.
        members: Current canonical project article titles.
        now: Aware preparation timestamp, separate from source dates.
        member_ids: Stable current project article identities.
        appearances: Shared durable actual homepage appearance ledger.
        archive_through: Completed shared FA/GA archive date.
        anniversary_sources: Retained daily anniversary subject records.
        saved_homepage: Existing dashboard snapshot with typed slots.
        prior: Previously prepared facts for the same quarter.
        list_titles: Known current article-list titles for FA/FL labels.
        withheld_news: Visibility check for retained bulletin revisions.
        trending_reader: Read-only homepage popularity history provider.

    Returns:
        Actual quarterly lists and their retained evidence. Missing
        coverage remains unavailable. Only the popularity reader needs
        to fetch exact revisions. Forecasts are projected separately.

    Raises:
        ValueError: The supplied UTC bounds or row count is invalid.
    """
    if (
        now.tzinfo is None
        or now.utcoffset() is None
        or not isinstance(members, set)
        or not issue.start <= through <= issue.end
        or through > now.astimezone(dt.UTC).date()
    ):
        message = "Newsletter homepage projection needs observed UTC bounds."
        raise ValueError(message)
    if through == issue.start:
        return {"homepage": dict.fromkeys(_SECTIONS), "homepage_sources": {}}
    displays, observations = {}, {}
    shared = (saved_homepage or {}).get("homepage") or {}
    retained = (
        appearances
        if appearances is not None
        else pl.DataFrame(schema=homepage_data.SCHEMA)
    )
    retained = retained.filter(
        (pl.col("source_kind") == "homepage")
        & pl.col("date").is_between(issue.start, through, closed="left")
        & (
            pl.col("page_id").is_in(member_ids)
            if member_ids is not None
            else pl.col("title").is_in(members)
        ),
    )
    for section in _SECTIONS:
        rows, sources, complete = _prior_section(
            prior,
            section,
            issue,
            through,
        )
        known_kinds = {
            (row["title"], row["date"]): row.get("kind") for row in rows
        }
        for row in shared.get(section) or []:
            if (
                row.get("date_kind") not in {"scheduled", "estimated"}
                and issue.start.isoformat()
                <= (row.get("date") or "")
                < str(through)
                and row["title"] in members
            ):
                copied = {key: row[key] for key in ("title", "date", "url")}
                if section in {"featured", "good"}:
                    copied["kind"] = row.get("kind") or (
                        "ga" if section == "good" else "fa"
                    )
                elif section == "news" and row.get("date_kind") in {
                    "appearance",
                    "window_start",
                }:
                    copied["date_kind"] = row["date_kind"]
                    copied["source_revision"] = row.get("source_revision")
                    if (
                        row["date_kind"] == "appearance"
                        and row.get("source_title")
                        in homepage_data.NEWS_SOURCES
                        and row.get("source_revision")
                    ):
                        sources.append(news_source(row))
                rows.append(copied)
                known_kinds[row["title"], row["date"]] = copied.get("kind")
        selected = retained.filter(
            pl.col("field").is_in([
                name for name, slot in _FIELDS.items() if slot == section
            ]),
        )
        for row in selected.iter_rows(named=True):
            day = row["date"].isoformat()
            copied = {
                "title": row["title"],
                "date": day,
                "url": _article_url(row["title"]),
            }
            if section == "featured":
                copied["kind"] = known_kinds.get((row["title"], day)) or (
                    "fl" if row["title"] in (list_titles or set()) else "fa"
                )
            elif section == "good":
                copied["kind"] = "ga"
            elif section == "news":
                copied["date_kind"] = "appearance"
                copied["source_revision"] = row["source_revision"]
            rows.append(copied)
            sources.append({
                "label": row["source_title"],
                "url": row["source_url"],
            })
        if section in {"featured", "good"}:
            complete |= (
                archive_through is not None
                and archive_through >= through - dt.timedelta(days=1)
            )
        if section == "history" and anniversary_sources is not None:
            daily = anniversary_sources.filter(
                pl.col("date").is_between(issue.start, through, closed="left")
                & pl.col("subjects").is_not_null(),
            )
            complete |= (
                daily["date"].n_unique() == (through - issue.start).days
            )
            subjects = (
                daily
                .select("date", "subjects")
                .explode("subjects", empty_as_null=False)
                .unnest("subjects")
            )
            subjects = (
                subjects
                .filter(
                    pl.col("target_page_id").is_in(member_ids)
                    if member_ids is not None
                    else pl.col("target_title").is_in(members),
                )
                .select("date", pl.col("target_title").alias("title"))
                .unique()
            )
            rows.extend(
                {
                    "title": row["title"],
                    "date": row["date"].isoformat(),
                    "url": _article_url(row["title"]),
                }
                for row in subjects.iter_rows(named=True)
            )
            sources.extend(
                {
                    "label": row["source_title"],
                    "url": f"https://zh.wikipedia.org/w/index.php?oldid={row['revision_id']}",
                }
                for row in daily.iter_rows(named=True)
            )
        if section == "news" and withheld_news is not None:
            rows, sources = _visible_news(rows, sources, withheld_news)
        rows = _section_rows(section, rows)
        displays[section] = rows if rows or complete else None
        observations[section] = {
            "period": {"start": str(issue.start), "end": str(through)},
            "updated_at": now.astimezone(dt.UTC).isoformat(),
            "sources": (
                pl
                .from_dicts(
                    sources,
                    schema={"label": pl.String, "url": pl.String},
                )
                .unique(maintain_order=True)
                .to_dicts()
                if displays[section] is not None
                else []
            ),
            "complete": complete,
        }
    if trending_reader is not None:
        displays["trending"], observations["trending"] = _collect_trending(
            trending_reader,
            issue,
            through,
            members,
            now=now,
            prior=prior,
            withheld=withheld_news,
        )
    return {"homepage": displays, "homepage_sources": observations}
