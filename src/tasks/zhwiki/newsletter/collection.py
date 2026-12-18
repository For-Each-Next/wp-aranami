"""Acquire newsletter facts during scheduled background refreshes.

Use collect_source_facts for a complete observation. Refresh owns
persistence. Requests read saved facts through newsletter.schema.
"""

from __future__ import annotations

import datetime as dt
import re
from contextlib import suppress
from functools import partial
from typing import TYPE_CHECKING

import mwparserfromhell
import polars as pl
from mwparserfromhell.nodes import Comment, Template
from pywikibot.exceptions import IsRedirectPageError, NoPageError

from data.newsletter.publication import archive_window, issue_retired
from data.newsletter.schema import STAT_KEYS, valid_newsletter
from shared.newsletter import ROOT, SUFFIXES, Issue
from shared.support.regions import region_content
from shared.support.titles import page_url
from tasks.articles.history import prepared_news
from tasks.zhwiki.legacy.newsletter_figures import (
    legacy_dyk_history,
    prepare_dyk_series,
    source_for_issue,
)
from tasks.zhwiki.newsletter.annual import (
    apply_dyk_categories,
    collect_year_new_pages,
    enrich_year_dyk,
    prepare_dyk_years,
    prepare_history,
    prepare_quality_year_ends,
    prepare_year_dyk_current,
    prepare_year_dyk_quarters,
    prepare_year_history,
)
from tasks.zhwiki.newsletter.homepage import (
    collect_newsletter_homepage,
    newsletter_news,
)
from tasks.zhwiki.newsletter.layout import prepare_main_layout
from tasks.zhwiki.newsletter.newpages import collect_new_pages
from tasks.zhwiki.newsletter.publication import (
    read_publication_plan,
    reporting_start,
)
from tasks.zhwiki.newsletter.statistics import (
    collect_popularity,
    quality_statistics,
)
from tasks.zhwiki.newsletter.subpages import prepare_subpage_layout

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from data.homepage_metadata import NewsletterMetadata
    from shared.sources.wiki import WikiReader

_DYK_PAGE = "WikiProject:电子游戏/新条目推荐"
_TOPICS_PAGE = "WikiProject:电子游戏/话题"
_AWARDS_PAGE = "Module:ACGaward/list"
_MAX_COUNT = 10_000_000
_AWARD_PLACES = 5
_AWARD_THRESHOLD = 10
_LAYOUT_LOOKBACK = 4
_DYK_OVERVIEW_TOTAL = re.compile(
    r"\s*共[計计]\s*([0-9]{1,8}|[0-9]{1,3}(?:,[0-9]{3}){1,2})"
    r"\s*篇[條条]目(?=\s|<!--|$)",
)
_TOPIC_SUBPAGE = re.compile(
    r"WikiProject:\s*[电電]子[游遊][戏戲]/[话話][题題]/([^\[\]{}|\r\n]+)",
    re.IGNORECASE,
)
_SCORE = re.compile(
    r'^\s*\["([^"\\\n]+)"\]\s*=\s*(\d+(?:\.5)?),?\s*$',
    re.MULTILINE,
)


def _read_optional(read: Callable[[str], str], title: str) -> str | None:
    """Read optional sources, preserving transport failures.

    Returns:
        Source text, or none when the page does not exist.
    """
    try:
        return read(title)
    except NoPageError:
        return None


def _dyk_overview_count(text: str | None) -> int | None:
    """Read the cumulative headline from the managed DYK history.

    Returns:
        The observed total or none for an unavailable register.
    """
    if text is None:
        return None
    region = (
        region_content(text, "dyk")
        if 'begin="dyk"' in text
        else legacy_dyk_history(text)
    )
    if (match := _DYK_OVERVIEW_TOTAL.match(region or "")) is None:
        return None
    count = int(match[1].replace(",", ""))
    return count if count <= _MAX_COUNT else None


def _good_topic_count(text: str | None) -> int | None:
    """Count distinct transcluded subpages in the good-topic section.

    Returns:
        The observed total or none for an unsupported source layout.
    """
    sections = mwparserfromhell.parse(text or "").get_sections(
        levels=[3],
        matches=r"^\s*[专專][题題][优優]良[级級][话話][题題]\s*$",
        flat=True,
        include_headings=False,
    )
    if len(sections) != 1:
        return None
    entries = [
        node
        for node in sections[0].nodes
        if not isinstance(node, Comment) and str(node).strip()
    ]
    if len(entries) == 1 and str(entries[0]).strip() in {
        "\uff08暂无\uff09",
        "\uff08暫無\uff09",
    }:
        return 0
    subpages = set()
    for node in entries:
        if (
            not isinstance(node, Template)
            or (
                match := _TOPIC_SUBPAGE.fullmatch(
                    str(node.name).replace("_", " ").strip(),
                )
            )
            is None
        ):
            return None
        subpages.add(match[1])
    return len(subpages) if entries else None


def _wiki_overview_counts(
    read: Callable[[str, dt.datetime], str],
    boundary: dt.datetime,
) -> dict[str, int]:
    """Collect independent wiki counts at an exclusive UTC boundary.

    Returns:
        Observed DYK and good-topic counts.
    """
    counts = {}
    for key, title, extract in (
        ("dyk", _DYK_PAGE, _dyk_overview_count),
        ("topics", _TOPICS_PAGE, _good_topic_count),
    ):
        text = _read_optional(lambda page: read(page, boundary), title)
        if (count := extract(text)) is not None:
            counts[key] = count
    return counts


def _dyk_register(
    read: Callable[[str, dt.datetime], str],
    boundary: dt.datetime,
) -> pl.DataFrame | None:
    """Read dated entries once for the series and the article list.

    Returns:
        DYK events from a managed register, or none if unavailable.
    """
    text = _read_optional(lambda title: read(title, boundary), _DYK_PAGE)
    if text is None:
        return None
    region = region_content(text, "dyk")
    if region is None:
        return None
    rows = []
    for template in mwparserfromhell.parse(region).filter_templates():
        if not template.name.matches("PJ:VG/DYK/item"):
            continue
        if not template.has("1") or not template.has("date"):
            return None
        title = str(template.get("1").value).strip().replace("_", " ")
        for label in str(template.get("date").value).split("、"):
            if label.strip() == "日期不詳":
                continue
            day = dt.date.fromisoformat(label.strip())
            rows.append({"title": title, "date": day})
    # A cumulative headline alone cannot establish yearly appearances.
    if not rows and _dyk_overview_count(text) != 0:
        return None
    return pl.DataFrame(
        rows, schema={"title": pl.String, "date": pl.Date}
    ).with_columns(
        pl.lit("dyk").alias("kind"),
    )


def _dyk(
    register: pl.DataFrame | None,
    start: dt.date,
    through: dt.date,
) -> list[dict[str, str]] | None:
    """Select DYK subjects for the quarterly or annual list.

    Returns:
        Dated article records, or none for an unavailable source.
    """
    if register is None:
        return None
    return (
        register
        .filter(pl.col("date").is_between(start, through, closed="left"))
        .select("title", pl.col("date").dt.to_string("%Y-%m-%d"))
        .unique()
        .sort("date", "title")
        .to_dicts()
    )


def _scores(text: str | None) -> pl.DataFrame | None:
    """Read the audited Lua score table without executing it.

    Returns:
        Typed scores, or none when the literal table is invalid.
    """
    if text is None:
        return None
    stripped = re.sub(r"--[^\n]*", "", text).strip()
    if not stripped.startswith("return {") or not stripped.endswith("}"):
        return None
    body = stripped[len("return {") : -1]
    rows = [
        {"user": name, "score": float(score)}
        for name, score in _SCORE.findall(body)
    ]
    if _SCORE.sub("", body).strip():
        return None
    frame = pl.DataFrame(
        rows,
        schema={"user": pl.String, "score": pl.Float64},
    )
    if frame.get_column("user").n_unique() != frame.height:
        return None
    return frame


def _awards(
    before: str | None,
    after: str | None,
    *,
    limit: int | None = _AWARD_PLACES,
    first_score: bool = False,
) -> tuple[list[dict[str, object]] | None, list[str] | None]:
    """Compare award totals, optionally limiting ranks with ties.

    Args:
        before: Award totals before the reporting period.
        after: Award totals after the reporting period.
        limit: Last included rank, or none for every positive scorer.
        first_score: Mark first points instead of award eligibility.

    Returns:
        The period ranking and first-time award recipients.
    """
    first, last = _scores(before), _scores(after)
    if first is None or last is None:
        return None, None
    changes = (
        last
        .rename({"score": "total"})
        .join(first.rename({"score": "previous"}), on="user", how="left")
        .with_columns(pl.col("previous").fill_null(0))
        .with_columns(
            (pl.col("total").floor() - pl.col("previous").floor())
            .cast(pl.Int64)
            .alias("gained"),
            pl.col("total").floor().cast(pl.Int64),
        )
    )
    winners = (
        changes
        .filter(pl.col("gained") > 0)
        .with_columns(
            pl.col("gained").rank(method="min", descending=True).alias("rank"),
        )
        .filter(
            pl.lit(value=True) if limit is None else pl.col("rank") <= limit,
        )
        .sort(["gained", "user"], descending=[True, False])
        .select("user", "gained", "total")
    )
    threshold = 1 if first_score else _AWARD_THRESHOLD
    newcomers = (
        changes
        .filter(
            (pl.col("previous") < threshold) & (pl.col("total") >= threshold),
        )
        .sort("user")
        .get_column("user")
        .to_list()
    )
    return winners.to_dicts(), newcomers


def _announcements(text: str | None) -> str | None:
    """Preserve the existing issue's announcement section.

    Returns:
        Editable prose, or none if no section exists.
    """
    if text is None:
        return None
    code = mwparserfromhell.parse(text)
    for section in code.get_sections(levels=[3], include_lead=False):
        headings = section.filter_headings(recursive=False)
        if headings and str(headings[0].title).strip() == "公告":
            section.remove(headings[0])
            return str(section).strip()
    return None


def _previous_layout(
    read: Callable[[str], str],
    issue: Issue,
    prepare: Callable[[str, Issue], dict | None],
    *,
    suffix: str = "",
) -> dict | None:
    """Read the nearest supported prior issue layout.

    Returns:
        Actual source preparation, or none without a supported layout.
    """
    candidate = issue
    subpage = f"/{suffix}" if suffix else ""
    for _ in range(_LAYOUT_LOOKBACK):
        try:
            candidate = Issue.parse(candidate.previous)
        except ValueError:
            break
        original = _read_optional(read, f"{ROOT}/{candidate.value}{subpage}")
        if original is not None:
            layout = prepare(original, candidate)
            if layout is not None:
                return layout
    return None


def _apply_article_history(  # ruff: ignore[too-many-arguments]
    facts: dict,
    events: pl.DataFrame,
    issue: Issue,
    through: dt.date,
    provenance: dict,
    *,
    url: Callable[[str], str],
) -> None:
    """Use recorded talk-page dates for quarterly newsletter facts."""
    prepared = prepare_history(events, issue.start, through)
    facts["quality_source"] = "article_history"
    undated = events.filter(pl.col("date").is_null()).group_by("kind").len()
    facts["history_undated"] = {
        **dict.fromkeys(("dyk", "news", "history", "quality"), 0),
        **dict(undated.iter_rows()),
    }
    facts["dyk"] = prepared["dyk"]
    facts["quality_changes"] = prepared["quality_changes"]
    for title, revision in (
        events
        .filter(
            pl.col("date").is_null()
            | pl.col("date").is_between(issue.start, through, closed="left"),
        )
        .select("title", "revision_id")
        .unique()
        .iter_rows()
    ):
        revision_url = f"https://zh.wikipedia.org/w/index.php?oldid={revision}"
        provenance[revision_url] = {
            "label": f"Talk:{title}",
            "url": revision_url,
        }
    if "homepage" in facts:
        news = prepared_news(
            events,
            issue.start,
            through,
            url=url,
        )
        facts["homepage"]["news"] = newsletter_news(facts, news)
        facts["homepage_sources"]["news"]["complete"] = True
    facts["available"] = True


def _retain_overview(
    facts: dict,
    prior: Mapping[str, object] | None,
    issue: Issue,
) -> None:
    """Reuse saved counts and timestamps for identical periods."""
    if not prior or prior.get("issue") != issue.value:
        return
    facts["previous_overview"].update(prior.get("previous_overview") or {})
    if (
        prior.get("observation_end") == facts["observation_end"]
        and prior.get("complete") == facts["complete"]
    ):
        facts["overview"].update(prior.get("overview") or {})
        facts["overview_observed_at"] = prior.get("overview_observed_at")


def _year_assessment_options(
    issue: Issue,
    now: dt.datetime,
    current: pl.DataFrame | None,
    lookup: Callable[[dt.date], tuple[pl.DataFrame, str] | None] | None,
) -> dict[str, object]:
    """Select grades without rewriting closed-quarter history.

    Returns:
        Grade collection options with the actual observation timestamp.
        An unavailable closed-quarter snapshot stays unavailable.
    """
    if now.date() < issue.end:
        assessments, observed_at = current, now.isoformat()
    else:
        assessments, observed_at = (
            lookup(issue.end) or (None, None)
            if lookup is not None
            else (None, None)
        )
    return {
        "assessments": assessments,
        "assessment_observed_at": observed_at,
    }


def _year_review(  # ruff: ignore[too-many-arguments]
    historical: Callable[[str, dt.datetime], str] | None,
    issue: Issue,
    now: dt.datetime,
    through: dt.date,
    *,
    article_history: pl.DataFrame | None,
    quality_history: pl.DataFrame | None,
    current_counts: Mapping[str, int] | None,
    current_assessments: pl.DataFrame | None,
    creations: pl.DataFrame | None,
    dyk_projects: pl.DataFrame | None,
    assessments_at: (
        Callable[[dt.date], tuple[pl.DataFrame, str] | None] | None
    ),
    overview_at: (
        Callable[[dt.date], tuple[Mapping[str, int | None], str] | None] | None
    ),
    provenance: dict,
    metadata: tuple[WikiReader, NewsletterMetadata] | None,
    revision_counts: Callable[[dt.date, dt.date], pl.DataFrame] | None,
    source_for: Callable[[str], Mapping | None],
    annual_pageviews: Callable[[int, dt.date], dict | None] | None = None,
    revision_history: (
        Callable[[str, dt.date, dt.date], list[dict[str, object]]] | None
    ) = None,
) -> dict:
    """Collect January's preceding calendar year at one source cutoff.

    Returns:
        Annual observations with unavailable values kept as null.
    """
    start = dt.date(issue.year - 1, 1, 1)
    result = {
        "year": start.year,
        "period": f"{start}/{issue.end}",
        "observation_end": through.isoformat(),
        "complete": through == issue.end,
        "overview": dict.fromkeys(STAT_KEYS),
        "previous_overview": dict.fromkeys(STAT_KEYS),
        "overview_observed_at": None,
        "previous_overview_observed_at": None,
        "new_pages_quarters": None,
        "awards": None,
        "newcomers": None,
    }
    assessment_options = _year_assessment_options(
        issue,
        now,
        current_assessments,
        assessments_at,
    )
    history = prepare_year_history(
        article_history,
        issue,
        through,
        assessments=assessment_options["assessments"],
    )
    for source in history.pop("sources"):
        provenance[source["url"]] = source
    result.update(history)
    result["quality_year_ends"] = prepare_quality_year_ends(
        quality_history if quality_history is not None else article_history,
        through,
        assessments=assessment_options["assessments"],
    )
    result["dyk_new_quarters"] = prepare_year_dyk_quarters(
        article_history,
        issue,
        through,
    )
    result["dyk_current"] = prepare_year_dyk_current(
        article_history,
        issue,
        now.date(),
    )
    result["previous_dyk_count"] = None
    if article_history is not None:
        previous = prepare_history(
            article_history,
            dt.date(start.year - 1, 1, 1),
            start,
        )
        result["dyk_new_count"] = (
            article_history
            .filter(
                pl.col("kind") == "dyk",
            )
            .group_by("title")
            .agg(pl.col("date").min())
            .filter(
                pl.col("date").is_between(start, through, closed="left"),
            )
            .height
        )
        result["previous_dyk_count"] = len({
            row["title"] for row in previous["dyk"] or []
        })
    if overview_at is not None:
        for key, boundary in (
            ("previous_overview", start),
            ("overview", through),
        ):
            counts, observed = overview_at(boundary) or ({}, None)
            result[key].update(counts)
            result[f"{key}_observed_at"] = observed
    if through < issue.end and current_counts:
        result["overview"].update(current_counts)
        result["overview_observed_at"] = now.isoformat()
    dyk_history = article_history
    if creations is not None:
        result["new_pages_quarters"] = collect_year_new_pages(
            creations, issue, through, observed_at=now
        )
    if historical is not None:
        boundary = dt.datetime.combine(through, dt.time.min, dt.UTC)
        result["awards"], result["newcomers"] = _awards(
            _read_optional(
                lambda title: historical(
                    title,
                    dt.datetime.combine(start, dt.time.min, dt.UTC),
                ),
                _AWARDS_PAGE,
            ),
            _read_optional(
                lambda title: historical(title, boundary),
                _AWARDS_PAGE,
            ),
            limit=None,
            first_score=True,
        )
        if article_history is None:
            dyk_history = _dyk_register(historical, boundary)
            result["dyk"] = _dyk(dyk_history, start, through)
    result["dyk_years"] = prepare_dyk_years(dyk_history, through)
    result["dyk"] = enrich_year_dyk(
        result["dyk"],
        historical,
        through,
        assessment_options["assessments"],
        projects=dyk_projects,
        releases=(metadata[0], metadata[1].games) if metadata else None,
    )
    result["dyk_assessments_observed_at"] = (
        assessment_options["assessment_observed_at"]
        if assessment_options["assessments"] is not None
        else None
    )
    result["dyk_series"] = prepare_dyk_series(result, start.year)
    result["figure_source"] = source_for_issue(f"{start.year + 1}-01").identity
    result["figure_provenance"] = (
        pl
        .concat([
            source_for_issue(f"{start.year + 1}-01").read(
                metric,
                dt.date(start.year - 1, 12, 31),
            )
            for metric in ("quality_stock", "dyk_cumulative")
        ])
        .with_columns(pl.col("date", "audited_on").dt.to_string())
        .to_dicts()
    )
    result["quality_statistics"] = quality_statistics(
        assessment_options["assessments"],
        start.year,
        complete=through == issue.end,
        observed_on=dt.datetime.fromisoformat(
            assessment_options["assessment_observed_at"],
        ).date()
        if assessment_options["assessment_observed_at"]
        else None,
    )
    result["revision_ranking"] = (
        revision_counts(start, through).to_dicts()
        if revision_counts is not None
        else None
    )
    if historical is not None:
        result.update(
            collect_popularity(
                historical,
                issue,
                now,
                source_for=source_for,
                revision_history=revision_history,
                annual_pageviews=annual_pageviews,
            ),
        )
    result["dyk_projects_observed_at"] = (
        now.isoformat() if dyk_projects is not None else None
    )
    return result


def _issue_facts(  # ruff: ignore[complex-structure, too-many-arguments, too-many-statements]
    read: WikiReader,
    issue: Issue,
    now: dt.datetime,
    current_counts: Mapping[str, int] | None,
    *,
    members: set[str] | None,
    member_ids: set[int] | None,
    article_history: pl.DataFrame | None,
    quality_history: pl.DataFrame | None,
    metadata: NewsletterMetadata | None,
    homepage_appearances: pl.DataFrame | None,
    homepage_archive_through: dt.date | None,
    homepage_anniversaries: pl.DataFrame | None,
    shared_homepage: Mapping | None,
    homepage_list_titles: set[str] | None,
    withheld_news: Callable[[set[int]], set[int]] | None,
    homepage_trending: bool,
    overview_at: (
        Callable[[dt.date], tuple[Mapping[str, int | None], str] | None] | None
    ),
    current_assessments: pl.DataFrame | None,
    creations: pl.DataFrame | None,
    dyk_projects: pl.DataFrame | None,
    assessments_at: (
        Callable[[dt.date], tuple[pl.DataFrame, str] | None] | None
    ),
    prior: Mapping[str, object] | None,
    revision_counts: Callable[[dt.date, dt.date], pl.DataFrame] | None,
    annual_pageviews: Callable[[int, dt.date], dict | None] | None,
) -> dict:
    """Prepare elapsed-quarter observations for one newsletter issue.

    Returns:
        Bounded facts, original drafts, and source evidence.
    """
    provenance = {}

    def remember(title: str, text: str) -> str:
        """Retain each revision, including both boundary reads.

        Returns:
            The unchanged source text.
        """
        sources = read.sources
        if title in sources:
            source = sources[title]
            provenance[source["url"]] = source.copy()
        return text

    def current(title: str) -> str:
        """Read a target's current draft and record provenance.

        Returns:
            The unchanged editorial source.
        """
        return remember(title, read(title))

    def historical(title: str, boundary: dt.datetime) -> str:
        """Read historical source and record its revision.

        Returns:
            The source text at the exclusive boundary.
        """
        return remember(title, read.at(title, boundary))

    def source_for(title: str) -> dict | None:
        """Read the original reader's metadata for its last exact read.

        Returns:
            A source copy, or none when metadata is unavailable.
        """
        source = read.sources.get(title)
        return source.copy() if source is not None else None

    def historical_revisions(
        title: str,
        start: dt.date,
        end: dt.date,
    ) -> list[dict[str, object]]:
        """Retain exact revisions from a bounded publication window.

        Returns:
            Historical rows with every source revision in provenance.
        """
        rows = read.history(title, start, end)
        for row in rows:
            revision = row["revision"]
            url = f"https://zh.wikipedia.org/w/index.php?oldid={revision}"
            provenance[url] = {"label": title, "url": url}
        return rows

    existing = {
        suffix: _read_optional(
            current,
            f"{ROOT}/{issue.value}" + (f"/{suffix}" if suffix else ""),
        )
        for suffix in SUFFIXES
    }
    # Layouts are parsed metadata, not a prior rendered newsletter.
    # Bootstrap extraction is needed only before metadata exists.
    main_layout = (
        prior["main_layout"]
        if prior is not None and "main_layout" in prior
        else _previous_layout(current, issue, prepare_main_layout)
    )
    retained_layouts = (prior or {}).get("subpage_layouts") or {}
    subpage_layouts = {
        suffix: retained_layouts[suffix]
        if suffix in retained_layouts
        else _previous_layout(
            current,
            issue,
            partial(prepare_subpage_layout, kind=kind),
            suffix=suffix,
        )
        for suffix, kind in (
            ("特優內容", "quality"),
            ("宣告", "announcements"),
        )
    }
    observation_end = max(issue.start, min(issue.end, now.date()))
    facts = {
        "issue": issue.value,
        "period": f"{issue.start.isoformat()}/{issue.end.isoformat()}",
        "updated_at": now.isoformat(),
        "observation_end": observation_end.isoformat(),
        "complete": observation_end == issue.end,
        "available": False,
        "overview": dict.fromkeys(STAT_KEYS),
        "overview_observed_at": None,
        "previous_overview": dict.fromkeys(STAT_KEYS),
        "quality": None,
        "quality_changes": None,
        "new_pages": None,
        "new_pages_data": None,
        "announcements": _announcements(existing["宣告"]),
        "dyk": None,
        "awards": None,
        "newcomers": None,
        "existing": existing,
        "main_layout": main_layout,
        "subpage_layouts": subpage_layouts,
        "sources": [],
    }
    _retain_overview(facts, prior, issue)
    if observation_end > issue.start:
        start = dt.datetime.combine(issue.start, dt.time.min, dt.UTC)
        end = dt.datetime.combine(observation_end, dt.time.min, dt.UTC)
        if overview_at is not None:
            baseline, _ = overview_at(issue.start) or ({}, None)
            facts["previous_overview"].update(baseline)
            latest, observed = overview_at(observation_end) or (
                {},
                facts["overview_observed_at"],
            )
            facts["overview"].update(latest)
            facts["overview_observed_at"] = observed
        if not facts["complete"] and current_counts:
            facts["overview"].update(current_counts)
            facts["overview_observed_at"] = now.isoformat()
        facts["previous_overview"].update(
            _wiki_overview_counts(historical, start),
        )
        facts["overview"].update(_wiki_overview_counts(historical, end))
        if article_history is None:
            facts["dyk"] = _dyk(
                _dyk_register(historical, end),
                issue.start,
                observation_end,
            )
        if creations is not None:
            facts["new_pages_data"] = collect_new_pages(
                creations, issue, through=observation_end, observed_at=now
            )
        facts["awards"], facts["newcomers"] = _awards(
            _read_optional(
                lambda title: historical(title, start),
                _AWARDS_PAGE,
            ),
            _read_optional(lambda title: historical(title, end), _AWARDS_PAGE),
        )
        facts["available"] = (
            any(count is not None for count in facts["overview"].values())
            or any(
                facts[name] is not None
                for name in ("dyk", "quality_changes", "awards")
            )
            or facts["new_pages_data"] is not None
        )
    elif current_counts and issue.start <= now.date() < issue.end:
        if overview_at is not None:
            baseline, _ = overview_at(issue.start) or ({}, None)
            facts["previous_overview"].update(baseline)
        facts["overview"].update(current_counts)
        facts["overview"].update(
            _wiki_overview_counts(
                historical,
                dt.datetime.combine(issue.start, dt.time.min, dt.UTC),
            ),
        )
        facts["overview_observed_at"] = now.isoformat()
        facts["available"] = True
    if members is not None and now.date() >= issue.start:
        facts.update(
            collect_newsletter_homepage(
                issue,
                through=observation_end,
                members=members,
                member_ids=member_ids,
                now=now,
                appearances=homepage_appearances,
                archive_through=homepage_archive_through,
                anniversary_sources=homepage_anniversaries,
                saved_homepage=shared_homepage,
                prior=prior,
                list_titles=homepage_list_titles,
                withheld_news=withheld_news,
                trending_reader=read if homepage_trending else None,
            ),
        )
        facts["available"] |= any(
            rows is not None for rows in facts["homepage"].values()
        )
    if article_history is not None and observation_end > issue.start:
        _apply_article_history(
            facts,
            article_history,
            issue,
            observation_end,
            provenance,
            url=partial(page_url, read.site),
        )
    if issue.month == 1:
        review = _year_review(
            historical,
            issue,
            now,
            max(dt.date(issue.year - 1, 1, 1), min(issue.end, now.date())),
            article_history=article_history,
            quality_history=quality_history,
            current_counts=current_counts,
            current_assessments=current_assessments,
            creations=creations,
            dyk_projects=dyk_projects,
            assessments_at=assessments_at,
            overview_at=overview_at,
            provenance=provenance,
            metadata=(read, metadata) if metadata is not None else None,
            revision_counts=revision_counts,
            annual_pageviews=annual_pageviews,
            source_for=source_for,
            revision_history=historical_revisions,
        )
        if review["dyk"]:
            feature_page = f"{ROOT}/{issue.value}/專題"
            with suppress(IsRedirectPageError, NoPageError):
                if apply_dyk_categories(
                    review,
                    current(feature_page),
                    issue.year - 1,
                    read.site,
                ):
                    review["dyk_category_source"] = source_for(feature_page)
        facts["year_review"] = review
    facts["sources"] = list(provenance.values())
    return facts


def _prime_issues(
    read: WikiReader,
    issues: list[Issue],
    now: dt.datetime,
) -> None:
    """Batch current drafts and dated sources at their exact cutoffs."""
    targets = []
    windows = []
    for issue in issues:
        prefix = f"{ROOT}/{issue.value}"
        targets.extend(
            f"{prefix}/{suffix}" if suffix else prefix for suffix in SUFFIXES
        )
        start = dt.datetime.combine(issue.start, dt.time.min, dt.UTC)
        end = dt.datetime.combine(
            min(issue.end, now.date()), dt.time.min, dt.UTC
        )
        if end > start:
            windows.extend(
                (title, boundary)
                for title in (_DYK_PAGE, _TOPICS_PAGE, _AWARDS_PAGE)
                for boundary in (start, end)
            )
        if issue.month == 1:
            year = dt.datetime(issue.year - 1, 1, 1, tzinfo=dt.UTC)
            windows.extend((_AWARDS_PAGE, point) for point in (year, end))
    read.prime(targets)
    read.prime_history(dict.fromkeys(windows))


def collect_source_facts(  # ruff: ignore[too-many-arguments]
    read: WikiReader,
    *,
    now: dt.datetime,
    current_counts: Mapping[str, int] | None = None,
    members: set[str] | None = None,
    member_ids: set[int] | None = None,
    article_history: pl.DataFrame | None = None,
    quality_history: pl.DataFrame | None = None,
    metadata: NewsletterMetadata | None = None,
    homepage_appearances: pl.DataFrame | None = None,
    homepage_archive_through: dt.date | None = None,
    homepage_anniversaries: pl.DataFrame | None = None,
    shared_homepage: Mapping | None = None,
    homepage_list_titles: set[str] | None = None,
    withheld_news: Callable[[set[int]], set[int]] | None = None,
    homepage_trending: bool = False,
    overview_at: (
        Callable[[dt.date], tuple[Mapping[str, int | None], str] | None] | None
    ) = None,
    current_assessments: pl.DataFrame | None = None,
    creations: pl.DataFrame | None = None,
    current_observed_at: dt.datetime | None = None,
    dyk_projects: pl.DataFrame | None = None,
    assessments_at: (
        Callable[[dt.date], tuple[pl.DataFrame, str] | None] | None
    ) = None,
    prior_facts: Mapping[str, object] | None = None,
    revision_counts: Callable[[dt.date, dt.date], pl.DataFrame] | None = None,
    annual_pageviews: Callable[[int, dt.date], dict | None] | None = None,
) -> dict:
    """Prepare quarterly drafts and the current year's annual feature.

    Args:
        read: Current-page reader with historical ``at`` support.
        now: Aware collection time, separate from source dates.
        current_counts: Fresh counts used only for open quarters.
        members: Current article titles from the project database query.
            When supplied, collect quarter-specific homepage history.
        member_ids: Project article IDs for anniversary scope joins.
        article_history: Events recorded on project talk pages.
            Complete snapshots supply DYK and quality events directly.
        quality_history: Full Parquet-backed milestone inventory for
            annual recognition counts, including former project members.
            Defaults to supplied article_history for existing callers.
        metadata: Retained game release measurements.
        homepage_appearances: Already retained actual homepage ledger.
        homepage_archive_through: Completed shared FA/GA archive date.
        homepage_anniversaries: Saved daily anniversary subjects.
        shared_homepage: Current saved homepage snapshot, without reads.
        homepage_list_titles: Known current list identities.
        withheld_news: Check visibility of saved news revisions.
        homepage_trending: Read exact homepage popularity revisions.
        overview_at: Read retained database counts for an exclusive UTC
            date boundary with their actual observation timestamp.
            Missing snapshots leave their counts unknown.
        current_assessments: Project grades for annual statistics.
        creations: Current article IDs, grades and UTC first edits for
            every active draft, including closed quarters.
        current_observed_at: Actual membership capture time, separate
            from draft preparation; defaults to the collection time.
        dyk_projects: Complete current article memberships with
            ``full_title`` and ``project`` columns for annual groups.
            Their observation time remains separate from the historical
            source cutoff, including for completed years.
        assessments_at: Read retained assessment rows for an exact UTC
            date with their actual observation time. Missing historical
            snapshots leave historical annual statistics unavailable.
        revision_counts: Exact history ranking for an annual
            UTC interval. Missing readers leave revisions unavailable.
        annual_pageviews: Read prepared calendar-year Pageviews through
            an exclusive date boundary. Missing observations remain
            unknown.
        prior_facts: Previously validated saved issues. Retain their
            overview counts only for identical reporting boundaries.

    Returns:
        Saved issue facts and original editorial drafts for the website.

    Raises:
        ValueError: The clock is naive or collected data exceeds bounds.
    """
    if now.tzinfo is None or now.utcoffset() is None:
        message = "Newsletter collection requires an aware timestamp."
        raise ValueError(message)
    if current_counts is not None and any(
        key not in STAT_KEYS
        or type(value) is not int
        or not 0 <= value <= _MAX_COUNT
        for key, value in current_counts.items()
    ):
        message = "Current newsletter counts must be bounded observations."
        raise ValueError(message)
    now = now.astimezone(dt.UTC)
    observed = current_observed_at or now
    if (
        observed.tzinfo is None
        or observed.utcoffset() is None
        or observed > now
    ):
        message = "Membership observations must precede draft preparation."
        raise ValueError(message)
    now = observed.astimezone(dt.UTC)
    lifecycle = read_publication_plan(read, now.date())
    active = [Issue.parse(key) for key in lifecycle["active"]]
    _prime_issues(read, active, now)
    prior = (prior_facts or {}).get("issues", {})
    result = {
        "lifecycle": lifecycle,
        "issues": {
            key: facts
            for key, facts in prior.items()
            if not issue_retired(key, now.date())
            and key not in lifecycle["active"]
            and reporting_start(Issue.parse(key)) <= now.date()
            and (
                (window := archive_window(lifecycle, key)) is None
                or now.date() < window[1]
            )
        },
    }
    result["issues"].update({
        issue.value: _issue_facts(
            read,
            issue,
            now,
            current_counts,
            members=members,
            member_ids=member_ids,
            article_history=article_history,
            quality_history=quality_history,
            metadata=metadata,
            homepage_appearances=homepage_appearances,
            homepage_archive_through=homepage_archive_through,
            homepage_anniversaries=homepage_anniversaries,
            shared_homepage=shared_homepage,
            homepage_list_titles=homepage_list_titles,
            withheld_news=withheld_news,
            homepage_trending=homepage_trending,
            overview_at=overview_at,
            current_assessments=current_assessments,
            creations=creations,
            dyk_projects=dyk_projects,
            assessments_at=assessments_at,
            prior=prior.get(issue.value),
            revision_counts=revision_counts,
            annual_pageviews=annual_pageviews,
        )
        for issue in active
    })
    if not valid_newsletter(result):
        message = "Newsletter facts failed bounded snapshot validation."
        raise ValueError(message)
    return result
