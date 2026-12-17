"""Render localized views from validated, saved runtime observations.

The public application validates facts before calling these renderers.
Templates own HTML structure and escaping; context preparation localizes
observations without reading runtime files or starting source clients.
"""

from __future__ import annotations

import datetime as dt
import json
import secrets
from functools import lru_cache
from hashlib import sha256
from itertools import groupby, product
from math import ceil
from operator import itemgetter
from typing import TYPE_CHECKING, cast
from unicodedata import east_asian_width
from urllib.parse import unquote, urlencode, urlsplit

import polars as pl
from jinja2 import Environment, FileSystemLoader
from markupsafe import Markup, escape

from data.articles.homepage_data import RECENT_DEATHS
from data.articles.quality_pages import metadata_shards
from data.parquet_preview import PAGE_SIZE, PAGE_SIZES
from data.website import (
    APPEARANCE_SECTIONS,
    PROJECT_ALERT_TAG_PLACEMENT_KINDS,
    REVIEW_RESULTS,
    REVIEW_TYPES,
    recent_project_closure,
)
from shared.assessment_profiles import assessment_profile
from shared.config import HOMEPAGE_FORECAST_DAYS, routine_configuration
from shared.deployment import project_version, resource_root
from shared.newsletter import DRAFT_HEADINGS, ROOT as NEWSLETTER_ROOT, Issue
from shared.support.files import encode_json
from shared.support.timestamps import parse_aware_timestamp
from updater.edit_summary import EditSummary
from webservice import browser
from webservice.consistency import (
    ChecksView,
    consistency_groups,
    coverage_status,
    history_section,
    history_selection,
)
from webservice.consistency_preview import complete_repair_view
from webservice.consistency_review import editor_link
from webservice.job_history import (
    REPORTS_PAGE_SIZE,
    REPORTS_PAGE_SIZES,
    edit_summary,
)
from webservice.presentation import (
    Interface,
    article_extract,
    catalog,
    discussion_text,
    display_title,
    grouped_number,
    homepage_sections,
    local_url,
    maintenance_filter,
    maintenance_items,
    maintenance_page,
    maintenance_selection,
    observed_time,
    pageview_periods,
    readable_size,
    relative_date,
    relative_time,
    relative_units,
    timestamp,
    title_url,
    utc_time,
    wiki_link,
)
from webservice.quality_analysis import (
    ARTICLE_PAGE_SIZE,
    author_contribution_measurements,
    contribution_weights,
    contributor_edit_totals,
    edit_count_measurement,
    main_author_directory,
    prepare_author_articles,
    prepare_author_summaries,
    quality_analysis_context,
)
from webservice.quality_authorship import (
    article_count_label,
    grade_label,
    quality_authorship_context,
)
from webservice.quality_directory import (
    author_article_dialog_id,
    default_selection,
    directory_url,
    link_article,
    link_author,
)
from webservice.quality_figures import render_prepared_charts
from webservice.quality_history import (
    ENGLISH_ROUTE as ENGLISH_QUALITY_HISTORY_ROUTE,
    ROUTE as QUALITY_HISTORY_ROUTE,
    history_context,
)
from webservice.quality_site import (
    ENGLISH_MESSAGES,
    EnglishArticleInterface,
    article_title,
    project_url,
    source_wiki,
)
from webservice.status_view import (
    monitor_status_context,
    report_context,
    report_detail_context,
    task_name,
    uptime_context,
)

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

    from data.newsletter.enwiki import Archive, Edition
    from webservice.consistency import HistorySelection
    from webservice.presentation import Record
    from webservice.quality_history import (
        EventSelection,
        HistorySelection as QualityHistorySelection,
    )
    from webservice.quality_history_directory import QualityArticle

_CHECKS_PREVIEW_ARTICLES = 10
_SHOWCASE_TYPES = {
    "fa": "TFA",
    "fl": "TFL",
    "ga": "TGA",
    "dyk": "DYK",
    "news": "ITN",
    "history": "OTD",
}
_LONG_TITLE_WORD_LENGTH = 40
_PROJECT_ACTIVITY_GROUPS = {
    # Deletion and key issues.
    "afd": "AfD",
    "mfd": "XfD",
    "copyvio": "CV",
    "llmprod": "LLM",
    "speedy": "CSD",
    "notability": "N",
    "substub": "SUB",
    "rfc": "RfC",
    "edit_request": "ER",
    # Changes to scope and drafts.
    "split": "SPL",
    "merge": "MRG",
    "move": "RM",
    "afc": "AFC",
    # Article reviews and main-page appearances.
    "fac": "FAC",
    "far": "FAR",
    "flc": "FLC",
    "flrc": "FLRC",
    "acc": "ACR",
    "gan": "GAN",
    "gar": "GAR",
    "bpan": "BPAN",
    "pr": "PR",
    "ppr": "PPR",
    "reassess": "ASSESS",
    "dykc": "DYKN",
    "itnc": "ITNC",
    "tfa": "MP",
}
_LOCALLY_OPENED_REVIEWS = frozenset({"acc", "bpan", "ppr", "reassess"})
_REMOVAL_REVIEWS = frozenset({"far", "flrc", "gar"})
_PAGE_DELETION_ACTIVITY = frozenset({"cfd", "tfd", "rfd", "ffd", "mfd"})
_DELETION_ACTIVITY = _PAGE_DELETION_ACTIVITY | {"afd"}
_ACTIVITY_SHORTCUTS = Markup(
    '<small class="project-activity-shortcuts">{}</small>'
)
_ACTIVITY_TOOLTIP = Markup(
    '<span class="project-activity-tooltip">'
    '<button type="button" popovertarget="{id}" aria-describedby="{id}">'
    '{label}</button><span id="{id}" popover role="tooltip">{detail}</span>'
    "</span>"
)


def _recent_activity(day: str | None, now: dt.datetime) -> bool:
    """Match the three UTC calendar dates ending on the render date.

    Returns:
        Whether the activity has a known date in that range.
    """
    today = now.date()
    first = today - dt.timedelta(days=2)
    last = today.isoformat()
    return (
        day is not None
        and len(day) == len(last)
        and first.isoformat() <= day <= last
    )


def _review_status_key(item: Record, now: dt.datetime) -> str | None:
    """Describe an explicit review result or an expired vote.

    Returns:
        The result or ended message key for a closed review or vote.
    """
    result = item.get("result")
    if result in REVIEW_RESULTS:
        return (
            f"reviews.{result}"
            if result in {"passed", "failed"}
            else "reviews.ended"
        )
    if item["review_type"] not in {"dykc", "gan", "fac", "flc"}:
        return None
    deadline = parse_aware_timestamp(item.get("ends_at"))
    if deadline is not None and now >= deadline:
        return "reviews.ended"
    return None


# Known Chinese Wikipedia talk namespaces, verified against siteinfo on
# 9 November 2026. Legacy saved titles are canonical; local aliases also
# resolve without creating a source client during page rendering.
_DISCUSSION_NAMESPACE_PAIRS = (
    ("", ("Talk", "对话", "對話", "討論", "讨论")),
    (
        "User",
        (
            "User talk",
            "UT",
            "使用者对话",
            "使用者對話",
            "使用者討論",
            "使用者讨论",
            "用戶對話",
            "用戶討論",
            "用户对话",
            "用户讨论",
        ),
    ),
    (
        "Wikipedia",
        (
            "Wikipedia talk",
            "Project talk",
            "WT",
            "Wikipedia对话",
            "Wikipedia對話",
            "Wikipedia討論",
            "Wikipedia讨论",
            "专案讨论",
            "專案討論",
            "維基百科對話",
            "維基百科討論",
            "维基百科对话",
            "维基百科讨论",
        ),
    ),
    (
        "File",
        (
            "File talk",
            "Image talk",
            "图像对话",
            "图像讨论",
            "图片讨论",
            "圖像對話",
            "圖像討論",
            "圖片討論",
            "文件对话",
            "文件對話",
            "文件討論",
            "文件讨论",
            "档案对话",
            "档案讨论",
            "檔案對話",
            "檔案討論",
        ),
    ),
    ("MediaWiki", ("MediaWiki talk", "MediaWiki討論", "MediaWiki讨论")),
    (
        "Template",
        (
            "Template talk",
            "样板对话",
            "样板讨论",
            "模板对话",
            "模板對話",
            "模板討論",
            "模板讨论",
            "樣板對話",
            "樣板討論",
        ),
    ),
    (
        "Help",
        (
            "Help talk",
            "使用說明討論",
            "使用说明讨论",
            "帮助对话",
            "帮助讨论",
            "幫助對話",
            "幫助討論",
            "說明討論",
            "说明讨论",
        ),
    ),
    (
        "Category",
        ("Category talk", "分类对话", "分类讨论", "分類對話", "分類討論"),
    ),
    (
        "Portal",
        ("Portal talk", "主題對話", "主題討論", "主题对话", "主题讨论"),
    ),
    (
        "WikiProject",
        (
            "WikiProject talk",
            "PJT",
            "WPJT",
            "专题对话",
            "专题讨论",
            "專題對話",
            "專題討論",
            "維基專題對話",
            "維基專題討論",
            "维基专题对话",
            "维基专题讨论",
        ),
    ),
    ("Draft", ("Draft talk", "草稿討論", "草稿讨论")),
    ("MOS", ("MOS talk",)),
    ("TimedText", ("TimedText talk",)),
    (
        "Module",
        (
            "Module talk",
            "模块对话",
            "模块讨论",
            "模塊對話",
            "模塊討論",
            "模組對話",
            "模組討論",
            "模组对话",
            "模组讨论",
        ),
    ),
    ("Event", ("Event talk", "活动讨论", "活動討論")),
)
_DISCUSSION_SUBJECT_PREFIXES = {
    alias.casefold(): subject
    for subject, aliases in _DISCUSSION_NAMESPACE_PAIRS
    for alias in aliases
}
_DISCUSSION_WEEKS = ("week-1", "week-2", "week-3", "week-4")
_DISCUSSION_ARCHIVE_DAYS = 7 * len(_DISCUSSION_WEEKS)
_DASHBOARD_DISCUSSION_DAYS = 7
_DASHBOARD_HIGHLIGHT_MINIMUM = 4
_DASHBOARD_SECTION_GAP = 24
_DISCUSSION_NONARTICLES = (
    "projects",
    "drafts",
    "categories-templates",
    "other",
)
_DISCUSSION_GROUPS = (*_DISCUSSION_WEEKS, *_DISCUSSION_NONARTICLES)
_DIRECTORY_ARTICLE_FIELDS = {
    "article_revision_id",
    "assessment_date",
    "authorship",
    "creation_year",
    "grade",
    "importance",
    "listed_date",
    "listed_oldid",
    "listed_review_link",
    "page_id",
    "prose_characters",
    "source_bytes",
    "title",
}


@lru_cache(maxsize=64)
def _asset_url(name: str) -> str:
    """Identify an authored source asset by its immutable content.

    Args:
        name: Relative asset path supplied by a template or renderer.

    Returns:
        A local URL whose digest permits safe browser caching.
    """
    asset = resource_root("webservice") / "public_html" / name
    return f"/{name}?v={sha256(asset.read_bytes()).hexdigest()}"


@lru_cache(maxsize=1)
def _templates() -> Environment:
    """Load cached presentation templates with HTML autoescaping.

    Returns:
        A template environment rooted in the source directory.
    """
    environment = Environment(
        loader=FileSystemLoader(resource_root("webservice") / "templates"),
        autoescape=True,
        auto_reload=False,
    )
    environment.globals["asset_url"] = _asset_url
    environment.filters["grouped_number"] = grouped_number
    return environment


def _render(name: str, context: Record) -> str:
    """Render plain context values through an autoescaping template.

    Returns:
        A complete document or live fragments selected by the caller.
    """
    fallback = browser.fallback_url()
    if fallback is not None and name not in {
        "live.html",
        "quality_detail.html",
        "quality_history.html",
    }:
        model = _browser_model(name, context)
        return (
            browser.encode_page_data(model)
            if browser.data_only()
            else browser.render_document(model, fallback, _asset_url)
        )
    return _templates().get_template(name).render(context)


def _footer_html(context: Record) -> Markup:
    """Render the shared footer for the browser.

    Returns:
        Trusted markup with all dynamic values escaped by the template.
    """
    return Markup(  # ruff: ignore[unsafe-markup-use] - Escaped authored template.
        _templates().get_template("includes/footer.html").render(context),
    )


def _browser_model(name: str, context: Record) -> Record:
    """Prepare the localized view model for the browser renderer.

    Returns:
        Localized data and the versioned resources for the view.
    """
    if name in {"consistency.html", "maintenance.html"}:
        context = {
            **context,
            "userscript_notice": _authored_fragment(
                "consistency_userscript", context
            ),
        }
        if name == "maintenance.html":
            context["findings_html"] = _authored_fragment(
                "consistency", context
            )
            del context["consistency_findings"]
    if name == "attribution.html":
        context = {
            **context,
            "attribution_content": Markup(  # ruff: ignore[unsafe-markup-use] - Escaped authored template.
                _templates()
                .get_template(context["document_template"])
                .render(context),
            ),
        }
    if (
        name == "quality_analysis.html"
        and context["quality_analysis"]["matrix"]
    ):
        context = {
            **context,
            "quality_analysis": {
                key: value
                for key, value in context["quality_analysis"].items()
                if key
                not in {
                    "lengths",
                    "grade_lengths",
                    "importance_lengths",
                }
            },
        }
    return browser.page_data(
        name.removesuffix(".html"),
        {**context, "footer_html": _footer_html(context)},
        _asset_url,
    )


@lru_cache(maxsize=4)
def _messages(locale: str) -> Record:
    """Expose authored message namespaces to Jinja templates.

    Returns:
        Nested message keys containing localized plain text.
    """
    interface = Interface(locale)
    result = {}
    for key in catalog():
        namespace = result
        *parents, leaf = key.split(".")
        for parent in parents:
            if isinstance(namespace.get(parent), str):
                namespace[parent] = {"heading": namespace[parent]}
            namespace = namespace.setdefault(parent, {})
        if isinstance(namespace.get(leaf), dict):
            namespace[leaf]["heading"] = interface.text(key)
        else:
            namespace[leaf] = interface.text(key)
    return result


def _english_ordinal(value: int) -> str:
    """Format an English rank with grouped digits and an ordinal suffix.

    Args:
        value: Observed positive rank.

    Returns:
        An ordinal rank, grouped when it reaches one thousand.
    """
    suffix = (
        "th"
        if value % 100 in {11, 12, 13}
        else {1: "st", 2: "nd", 3: "rd"}.get(value % 10, "th")
    )
    return f"{grouped_number(value)}{suffix}"


_DISCUSSION_HOT_PARTICIPANTS = 3
_DISCUSSION_HOT_COMMENTS = 10


def _discussion_subject(item: Record) -> tuple[str | None, str | None]:
    """Resolve a saved topic's subject using known wiki namespaces.

    Args:
        item: Topic observations, with optional saved subject metadata.

    Returns:
        The subject title and URL, or unknown values without identity.
        Unrecognized colon prefixes remain literal page-title content.
    """
    title = item.get("subject_title") or item.get("source_title")
    if not isinstance(title, str) or not title:
        return None, None
    prefix, separator, name = title.partition(":")
    subject = _DISCUSSION_SUBJECT_PREFIXES.get(
        prefix.replace("_", " ").strip().casefold(),
    )
    if separator and name and subject is not None:
        title = f"{subject}:{name}" if subject else name
        return title, title_url(title)
    return title, item.get("subject_url") or title_url(title)


def _discussion_activity(item: Record, now: dt.datetime) -> str:
    """Classify a discussion by its start time and observed activity.

    Args:
        item: Observed topic timestamps and whole-section counts.
        now: Aware render clock, shared with the displayed comment ages.

    Returns:
        The ordinary, recent, hot, or combined activity state. A start
        within 48 hours establishes recency. Hotness requires a recent
        comment and qualifying whole-section counts.
    """
    started = timestamp(item.get("started_at"))
    latest = timestamp(item.get("replied_at"))
    comments = item.get("comment_count")
    participants = item.get("participant_count")
    recent = (
        started is not None
        and started <= now
        and now - started <= dt.timedelta(days=2)
    )
    hot = (
        latest is not None
        and latest <= now
        and now - latest <= dt.timedelta(days=7)
        and type(comments) is int
        and comments >= _DISCUSSION_HOT_COMMENTS
        and type(participants) is int
        and participants >= _DISCUSSION_HOT_PARTICIPANTS
    )
    if recent:
        return "recent-hot" if hot else "recent"
    return "hot" if hot else "ordinary"


def _discussion_key(value: object) -> str | None:
    """Normalize a saved section or comment URL for exact identity.

    Args:
        value: Saved wiki URL, possibly absent or without a fragment.

    Returns:
        A host, page and fragment identity, or none for a bare page.
        Percent escapes and equivalent wiki spaces compare equally;
        a review of one section never excludes its entire talk page.
    """
    if not isinstance(value, str):
        return None
    parsed = urlsplit(value)
    if not parsed.fragment:
        return None
    return json.dumps([
        parsed.hostname,
        unquote(parsed.path).replace("_", " "),
        unquote(parsed.fragment).replace("_", " "),
    ])


def _discussion_selection(
    items: list[Record],
    now: dt.datetime,
    *,
    days: int,
    reviews: list[Record],
    grouped: bool = True,
) -> pl.DataFrame:
    """Select dated saved topics and assign exclusive display groups.

    Args:
        items: Saved general discussions with optional subject metadata.
        now: Shared aware UTC render clock.
        days: Inclusive elapsed-day activity window.
        reviews: Recognized reviews excluded by section or comment.
        grouped: Group topics by subject type and week.

    Returns:
        Topics ordered by newest comment with stable identity ties,
        within groups when requested.
        Assessments determine content type; missing class observations
        fall back to known subject namespaces. Unknown dates cannot
        establish activity, and future dates never qualify.
    """
    review_keys = [
        key
        for review in reviews
        for field in ("review_url", "latest_comment_url", "replied_url")
        if (key := _discussion_key(review.get(field))) is not None
    ]
    frame = (
        pl
        .DataFrame(
            [
                {
                    "index": index,
                    "subject": _discussion_subject(item)[0],
                    "assessment_class": item.get("assessment_class"),
                    "latest": item.get("replied_at"),
                    "title": item["title"],
                    "review_url": item["review_url"],
                    "topic_key": _discussion_key(item["review_url"]),
                    "comment_key": _discussion_key(item.get("replied_url")),
                }
                for index, item in enumerate(items)
            ],
            schema={
                "index": pl.UInt32,
                "subject": pl.String,
                "assessment_class": pl.String,
                "latest": pl.String,
                "title": pl.String,
                "review_url": pl.String,
                "topic_key": pl.String,
                "comment_key": pl.String,
            },
        )
        .with_columns(
            pl.col("latest").str.to_datetime(
                format="%+",
                time_zone="UTC",
                strict=False,
            ),
        )
        .filter(
            pl.col("latest").is_between(now - dt.timedelta(days=days), now),
            ~pl.col("topic_key").is_in(review_keys).fill_null(value=False),
            ~pl.col("comment_key").is_in(review_keys).fill_null(value=False),
        )
    )
    order = ["latest", "subject", "title", "review_url"]
    descending = [True, False, False, False]
    if not grouped:
        return frame.sort(order, descending=descending, nulls_last=True)

    profile = assessment_profile("zhwiki", "电子游戏")
    frame = frame.with_columns(
        profile.expression(
            "assessment_class",
            "class",
            preserve_unknown=False,
        ).alias("class"),
        profile.expression(
            "assessment_class",
            "class",
            field="is_article",
            preserve_unknown=False,
        ).alias("article"),
        pl.col("subject").str.extract(r"^([^:]+):").alias("namespace"),
    )
    namespace_group = (
        pl
        .when(pl.col("namespace") == "Draft")
        .then(pl.lit("drafts"))
        .when(pl.col("namespace").is_in(["WikiProject", "Portal"]))
        .then(pl.lit("projects"))
        .when(pl.col("namespace").is_in(["Category", "Template"]))
        .then(pl.lit("categories-templates"))
        .when(
            pl.col("namespace").is_in(
                [
                    name
                    for name, _aliases in _DISCUSSION_NAMESPACE_PAIRS
                    if name
                ],
            ),
        )
        .then(pl.lit("other"))
        .otherwise(pl.lit("article"))
    )
    kind = (
        pl
        .when(pl.col("class") == "Draft")
        .then(pl.lit("drafts"))
        .when(pl.col("class").is_in(["Project", "Portal"]))
        .then(pl.lit("projects"))
        .when(pl.col("class").is_in(["Category", "Template"]))
        .then(pl.lit("categories-templates"))
        .when(pl.col("article"))
        .then(pl.lit("article"))
        .when(pl.col("class").is_not_null() & (pl.col("class") != "Unknown"))
        .then(pl.lit("other"))
        .otherwise(namespace_group)
    )
    week = (
        pl
        .when(pl.col("latest") >= now - dt.timedelta(days=7))
        .then(pl.lit("week-1"))
        .when(pl.col("latest") >= now - dt.timedelta(days=14))
        .then(pl.lit("week-2"))
        .when(pl.col("latest") >= now - dt.timedelta(days=21))
        .then(pl.lit("week-3"))
        .otherwise(pl.lit("week-4"))
    )
    return frame.with_columns(
        pl
        .when(kind == "article")
        .then(week)
        .otherwise(kind)
        .cast(pl.Enum(_DISCUSSION_GROUPS))
        .alias("group"),
    ).sort(
        ["group", *order],
        descending=[False, *descending],
        nulls_last=True,
    )


class _Page:
    """Prepare localized template values from unchanged source facts."""

    def __init__(self, locale: str) -> None:
        """Use one negotiated locale throughout a complete response."""
        self.interface = Interface(locale)
        self.text = self.interface.text

    def context(self, heading: str, *, live: bool = False) -> Record:
        """Prepare metadata and shared navigation for a document.

        Returns:
            Shared page and footer values.
        """
        return {
            "heading": heading,
            "live": live,
            **self.uptime(),
            **self.localized_context(),
        }

    def localized_context(self) -> Record:
        """Prepare copy for a localized template.

        Returns:
            Translated labels and extract credits in the request locale.
        """
        before, after = self.text("extracts.attribution").split("{license}")
        return {
            "language_tag": self.interface.language_tag,
            "t": _messages(self.interface.message_locale),
            "extract_attribution": {"before": before, "after": after},
        }

    def uptime(
        self,
        status: Record | None = None,
        version: str | None = None,
        now: dt.datetime | None = None,
    ) -> Record:
        """Prepare the shared runtime footer and clock.

        Returns:
            Uptime and clock values for native or compatibility pages.
        """
        status = status or {}
        now = now or timestamp(status.get("as_of")) or dt.datetime.now(dt.UTC)
        uptime = uptime_context(
            self.interface,
            status,
            version or project_version(),
            now,
        )
        return {
            "footer": uptime["footer"],
            "clock": self.clock({"expires_at": uptime["clock_expires"]}, now),
        }

    def clock(self, schedule: Record, now: dt.datetime) -> Record:
        """Share server clock anchors between status views.

        Returns:
            Plain values for browser clocks and observed state expiry.
        """
        return {
            "server_time": now.isoformat(),
            "expires": schedule.get("expires_at"),
            "stale": self.text("ops.schedule_stale"),
            "messages": json.dumps({
                key: self.text(
                    key,
                    count="{count}",
                    seconds="{seconds}",
                    minutes="{minutes}",
                    hours="{hours}",
                    days="{days}",
                )
                for key in (
                    "duration.seconds",
                    "duration.minutes",
                    "duration.hours",
                    "duration.days",
                    "time.months_ago",
                    "time.months_ahead",
                    "time.years_ago",
                    "time.years_ahead",
                    "time.weeks_ago",
                    "time.weeks_ahead",
                    "time.minutes_ago",
                    "time.hours_ago",
                    "time.days_ago",
                    "time.minutes_ahead",
                    "time.hours_ahead",
                    "time.days_ahead",
                    "time.soon",
                    "time.just_now",
                    "time.minutes_ago_one",
                    "time.minutes_ahead_one",
                    "time.hours_ago_one",
                    "time.hours_ahead_one",
                    "time.days_ago_one",
                    "time.days_ahead_one",
                    "time.months_ago_one",
                    "time.months_ahead_one",
                    "time.years_ago_one",
                    "time.years_ahead_one",
                    "time.weeks_ago_one",
                    "time.weeks_ahead_one",
                )
            }),
        }

    def article(self, item: Record) -> Record:
        """Prepare a linked title and saved introduction.

        Returns:
            Localized plain observations and a safe upstream title link.
        """
        language, extract = article_extract(item, self.interface.locale)
        title = display_title(item["title"], self.interface.locale)
        return {
            "key": item["url"],
            "link": wiki_link(item["url"], title, title),
            "title_language": "zh"
            if self.interface.locale == "en"
            else self.interface.language_tag,
            "long_title": any(
                len(word) > _LONG_TITLE_WORD_LENGTH for word in title.split()
            ),
            "extract": extract,
            "extract_language": Interface(language).language_tag,
        }

    def _discussion_card(self, item: Record) -> Record:
        """Localize a discussion and retain its link targets.

        Returns:
            A subject, topic and opening for either reader page.
        """
        locale = self.interface.locale
        subject, url = _discussion_subject(item)
        card = self.article(
            {**item, "title": subject, "url": url} if subject else item
        )
        topic, language = discussion_text(
            item.get("title_variants"), locale
        ) or (display_title(item["title"], locale), card["title_language"])
        opening = discussion_text(item.get("extract_variants"), locale)
        if opening:
            card["extract"], card["extract_language"] = opening
        elif locale == "zh":
            card["extract"] = item.get("extract")
        card.update(
            discussion_link=wiki_link(item["review_url"], topic, topic),
            discussion_language=language,
            long_title=any(
                len(word) > _LONG_TITLE_WORD_LENGTH for word in topic.split()
            ),
        )
        return card

    def _rankings(
        self, item: Record, pageviews: Record, reference_year: int
    ) -> Iterator[Markup]:
        """Describe each period with separate count and rank links.

        Yields:
            Escaped, localized metadata in period order.
        """
        for date, observation, url in pageview_periods(item, pageviews):
            label = (
                self.text("pageviews.year", year=date)
                if date.isdigit()
                else self.interface.date(
                    date,
                    month_only=date.count("-") == 1,
                    compact=True,
                    reference_year=reference_year,
                )
            )
            views = self.text("pageviews.views", count=observation["views"])
            if url:
                views = Markup(
                    '<a href="{}" class="pageviews-number">{}</a>'
                ).format(url, views)
            period = escape(self.text("pageviews.period")).format(
                date=Markup('<time datetime="{}">{}</time>').format(
                    date, label
                ),
                views=views,
            )
            rank = observation.get("site_rank")
            if rank is None:
                yield period
                continue
            target = local_url(
                "https://pageviews.wmcloud.org/topviews/",
                project="zh.wikipedia.org",
                date=date,
                search=item["title"],
            ).replace("+", "%20")
            site_rank = self.text(
                "pageviews.site_rank",
                rank=_english_ordinal(rank)
                if self.interface.locale == "en"
                else grouped_number(rank),
            )
            yield escape(self.text("pageviews.ranked")).format(
                period=period,
                rank=Markup('<a class="site-rank" href="{}">{}</a>').format(
                    target, site_rank
                ),
            )

    def article_card(
        self,
        item: Record,
        pageviews: Record | None,
        section: str,
        now: dt.datetime,
    ) -> Record:
        """Prepare date, appearance, and popularity observations.

        Args:
            item: Saved observations, including the appearance kind.
            pageviews: Observed metadata for the popularity section.
            section: Showcase or popularity section.
            now: UTC clock for relative appearance dates.

        Returns:
            An article card preserving each observation's meaning.
        """
        card = self.article(item)
        source_type = (
            _SHOWCASE_TYPES.get(item.get("kind"))
            if section == "recognized"
            else None
        )
        card["showcase_type"] = (
            {
                "code": source_type,
                "description": self.text(
                    "homepage.type.itn_recent_deaths"
                    if source_type == "ITN"
                    and item.get("source_title") == RECENT_DEATHS
                    else f"homepage.type.{source_type.lower()}",
                ),
            }
            if source_type
            else None
        )
        if section == "recognized":
            card["key"] = (
                f"{item['url']}|{item.get('kind')}|{item.get('date')}"
            )
        if pageviews:
            card.update(
                rank=item["rank"],
                rankings=list(self._rankings(item, pageviews, now.year)),
            )
            return card
        date = item.get("date")
        date_kind = item.get("date_kind")
        card_date = None
        if date is not None:
            date_label = self.text(
                "date.with_relative",
                date=self.interface.date(date, compact=True),
                relative=relative_date(date, self.interface, now),
            )
            if date_kind in {"estimated", "scheduled"}:
                date_label = self.text(f"date.{date_kind}", date=date_label)
            card_date = {"value": date, "label": date_label}
        kind = {
            "fa": "appearance.featured",
            "fl": "appearance.featured",
            "featured": "appearance.featured",
            "ga": "appearance.good",
            "news": "homepage.news",
            "history": "homepage.history",
        }.get(item.get("kind"))
        card.update(
            date=card_date,
            kind=self.text(kind) if kind else None,
            date_note=self.text("date.observed")
            if date_kind == "observed"
            else None,
        )
        return card

    @staticmethod
    def source_updated(value: object) -> Record | None:
        """Prepare the section's observed source time.

        Args:
            value: Saved source observation timestamp, when available.

        Returns:
            Plain source metadata, or none without a saved observation.
        """
        return (
            {"time": observed_time(value, seconds=False)}
            if value is not None
            else None
        )

    def report_updated(self, snapshot: Record, *names: str) -> Record | None:
        """Use the dashboard section's latest successful source refresh.

        Returns:
            UTC display metadata, or none without a successful refresh.
        """
        reports = snapshot.get("reports") or {}
        stamps = (
            (reports.get(name) or {}).get("last_success_at") for name in names
        )
        latest = max(
            (
                (instant, stamp)
                for stamp in stamps
                if (instant := timestamp(stamp))
            ),
            default=None,
        )
        return self.source_updated(latest[1]) if latest else None

    def _review_counts(self, item: Record) -> Record | None:
        """Describe known participant and comment totals.

        Args:
            item: Saved counts, with unknown observations left unset.

        Returns:
            Known counts, even without a latest-comment timestamp.
        """
        participants = item.get("participant_count")
        comments = item.get("comment_count")
        if participants is None and comments is None:
            return None
        return {
            "participants": self.text(
                "reviews.participant_count", count=participants
            )
            if participants is not None
            else None,
            "comments": self.text("reviews.comments", count=comments)
            if comments is not None
            else None,
        }

    def _review_dates(
        self,
        item: Record,
        now: dt.datetime,
        *,
        discussion: bool,
    ) -> list[Record]:
        """Keep nomination and latest signed comment facts separate.

        Args:
            item: Saved review or discussion observations.
            now: Aware clock for elapsed labels and future-time guards.
            discussion: Use the discussion's existing comment fields.

        Returns:
            Valid start and latest-comment indicators. Legacy reviews
            use response facts only when comment fields are absent.
            Explicit unknown latest comments never fall back.
        """
        latest = (
            "latest_comment"
            if not discussion and "latest_comment_at" in item
            else "replied"
        )
        dates = []
        for field, event, author in (
            ("started_at", "started", "nominator"),
            (f"{latest}_at", "replied", f"{latest}_by"),
        ):
            value = item.get(field)
            instant = timestamp(value)
            if instant is None or instant > now:
                continue
            unit, count = relative_units(
                (now - instant).total_seconds(),
                include_weeks=False,
            )
            byline = item.get(author)
            label = self.text(
                "reviews.author_details"
                if byline
                else f"reviews.{event}_time",
                event=relative_time(
                    value,
                    self.interface,
                    now,
                    detailed=True,
                    include_weeks=False,
                ),
                time=utc_time(value),
                user=byline,
                action=self.text(f"reviews.{event}_action"),
            )
            dates.append({
                "value": value,
                "label": label,
                "event": event,
                "event_label": self.text(f"reviews.{event}_label"),
                "separator": self.text("reviews.time_separator"),
                "url": item.get(f"{latest}_url")
                if event == "replied"
                else None,
                "elapsed": self.text(f"reviews.age_{unit}", count=count)
                if count
                else self.text("reviews.age_just_now"),
            })
        return dates

    def reviews(
        self,
        snapshot: Record,
        now: dt.datetime,
        *,
        discussion: bool = False,
        dashboard: bool = False,
    ) -> Record | None:
        """Prepare complete review cards with observed elapsed time.

        Args:
            snapshot: Saved dashboard facts, possibly without reviews.
            now: Aware server time for duration calculations.
            discussion: Select saved active discussion topics.
            dashboard: Include older topics for homepage balancing.

        Returns:
            Activity entries or a localized empty state. A confirmed
            empty review list leaves out that dashboard section.
        """
        data = snapshot.get("reviews")
        minimum = None
        if discussion:
            data = (
                {"items": data["discussions"]}
                if data is not None and "discussions" in data
                else None
            )
            if data is not None and dashboard:
                items = data["items"]
                selected = _discussion_selection(
                    items,
                    now,
                    days=_DISCUSSION_ARCHIVE_DAYS,
                    grouped=False,
                    reviews=(snapshot.get("reviews") or {}).get("items", []),
                )
                minimum = selected.filter(
                    pl.col("latest")
                    >= now - dt.timedelta(days=_DASHBOARD_DISCUSSION_DAYS),
                ).height
                data = {
                    "items": [items[index] for index in selected["index"]],
                }
        elif data is not None:
            data = {
                "items": [
                    row
                    for row in data["items"]
                    if not row.get("extract_pending")
                ]
            }
        if data is not None and not data["items"] and not dashboard:
            return None
        cards = []
        for item in (data or {}).get("items", []):
            card = (
                self._discussion_card(item)
                if discussion
                else self.article(item)
            )
            review_type = item["review_type"]
            review_label = self.text(f"reviews.{review_type}")
            status = _review_status_key(item, now)
            status_label = self.text(status) if status else None
            activity = (
                _discussion_activity(item, now) if discussion else "ordinary"
            )
            card.update(
                key=item["review_url"],
                review_status={
                    "label": status_label,
                    "tone": "success"
                    if status == "reviews.passed"
                    else "subtle",
                }
                if status
                else None,
                discussion_activity={
                    "key": activity,
                    "label": self.text(
                        f"reviews.activity_{activity.replace('-', '_')}"
                    ),
                    "tone": "notice" if activity == "hot" else "progressive",
                }
                if activity != "ordinary"
                else None,
                review_link=wiki_link(
                    item["review_url"],
                    review_label,
                    f"{review_label} · {status_label}" if status else None,
                )
                if not discussion
                else None,
                review_dates=self._review_dates(
                    item,
                    now,
                    discussion=discussion,
                ),
                review_counts=self._review_counts(item),
            )
            cards.append(card)
        section = {
            "cards": cards,
            "is_review": True,
            "is_discussion": discussion,
            "key": "discussions" if discussion else "reviews",
            "empty": self.text("empty.section")
            if data is None
            else self.text("empty.period")
            if not cards
            else None,
            "updated": self.report_updated(snapshot, "reviews"),
        }
        if minimum is not None:
            section["dashboard_minimum"] = minimum
        return section

    def _activity_link(
        self, url: str | None, action: str, subject: str
    ) -> Markup:
        """Name a compact shortcut by its subject and full action.

        Returns:
            An escaped link with a descriptive accessible name.
        """
        label = self.text(f"activity.link.{action}")
        return wiki_link(
            url, self.text(f"activity.short.{action}"), f"{subject} · {label}"
        )

    def _activity_article(self, item: Record, *, recent: bool) -> Markup:
        """Use the saved title for actions on the Chinese Wikipedia.

        Returns:
            The subject link with talk, edit and history shortcuts.
        """
        title = item["title"]
        label = display_title(title, self.interface.locale)
        index = "https://zh.wikipedia.org/w/index.php"
        shortcuts = escape(self.text("activity.article_shortcuts")).format(
            talk=self._activity_link(
                title_url(f"Special:TalkPage/{title}"), "talk", label
            ),
            edit=self._activity_link(
                local_url(index, title=title, action="edit"), "edit", label
            ),
            history=self._activity_link(
                local_url(index, title=title, action="history"),
                "history",
                label,
            ),
        )
        return escape(self.text("activity.article_links")).format(
            article=Markup(
                '<{tag} class="project-activity-subject">{link}</{tag}>'
            ).format(
                tag="strong" if recent else "span",
                link=wiki_link(item["url"], label),
            ),
            shortcuts=_ACTIVITY_SHORTCUTS.format(shortcuts),
        )

    def _activity_byline(self, name: str) -> Markup:
        """Credit the observed user who opened or marked a case.

        Returns:
            The linked account, talk page and contributions.
        """
        shortcuts = escape(self.text("activity.user_shortcuts")).format(
            talk=self._activity_link(
                title_url(f"User talk:{name}"), "user_talk", name
            ),
            contributions=self._activity_link(
                title_url(f"Special:Contributions/{name}"),
                "contributions",
                name,
            ),
        )
        return escape(self.text("activity.byline")).format(
            user=wiki_link(title_url(f"User:{name}"), name),
            shortcuts=_ACTIVITY_SHORTCUTS.format(shortcuts),
        )

    def _activity_action(
        self, kind: str, action: Markup, targets: list[Record]
    ) -> Markup:
        """Describe a workflow and its proposed destinations.

        Returns:
            The action with linked targets in their saved directions.
        """
        if not targets:
            return action

        by_direction = {}
        for target in targets:
            by_direction.setdefault(target["direction"], []).append(
                wiki_link(
                    target["url"],
                    display_title(target["title"], self.interface.locale),
                )
            )
        clauses, other = [], []
        separator = escape(self.text("activity.targets_separator"))
        for direction, links in by_direction.items():
            key = f"activity.target.{kind}.{direction}"
            if key in catalog():
                clauses.append(
                    escape(self.text(key)).format(
                        targets=separator.join(links)
                    )
                )
            else:
                other.append(
                    escape(self.text(f"activity.target.{direction}")).format(
                        targets=separator.join(links),
                    )
                )
        joiner = escape(self.text("activity.target_actions_separator"))
        action = joiner.join(clauses) if clauses else action
        if other:
            action = escape(self.text("activity.result")).format(
                entry=action,
                status=separator.join(other),
            )
        return action

    def _activity_participants(
        self, item: Record, tooltip_id: str | None
    ) -> Markup | None:
        """Retain observed participation and signed deletion positions.

        Returns:
            The count and optional keyboard-operable breakdown.
        """
        count = item.get("participant_count")
        positions = [
            self.text(f"activity.position.{stance}", count=value)
            for stance in ("delete", "keep")
            if (value := item.get(f"{stance}_count")) is not None
        ]
        if count is None and not positions:
            return None
        if count is None:
            label = self.text("activity.positions")
        else:
            key = "participants_one" if count == 1 else "participants"
            label = self.text(f"activity.{key}", count=count)
        if not positions or tooltip_id is None:
            return escape(label)
        return _ACTIVITY_TOOLTIP.format(
            id=f"{tooltip_id}-participants",
            label=label,
            detail=self.text("activity.position_separator").join(positions),
        )

    def _activity_statement(
        self, kind: str, item: Record, tooltip_id: str | None, *, recent: bool
    ) -> Markup:
        """Describe the case and credit its observed initiator.

        Returns:
            The escaped subject, action and any byline.
        """
        action_key = (
            "activity.action.itnc_recent_death"
            if kind == "itnc" and item["recent_death"]
            else f"activity.action.{kind}"
        )
        target_kind = kind
        review = bool(item.get("review_url"))
        placement = item.get("tag_placement")
        key = "activity.review_unattributed" if review else "activity.entry"
        fields = {"article": self._activity_article(item, recent=recent)}
        name = placement["editor"] if placement else item.get("nominator")
        if name:
            fields["byline"] = self._activity_byline(name)
            if review:
                key = "activity.attributed"
                if kind in _LOCALLY_OPENED_REVIEWS:
                    action_key += "_opened"
            elif kind in {"split", "move"}:
                key = "activity.attributed"
                target_kind = f"{kind}_proposal"
                action_key = f"activity.action.{target_kind}"
            elif kind == "merge":
                key = "activity.merge_attributed"
                action_key = "activity.action.merge_proposal"
                target_kind = "merge_proposal"
                fields["proposal"] = escape(
                    self.text("activity.merge_proposal")
                )
            elif kind == "speedy" and item.get("opening_kind") == "tag":
                key = "activity.speedy_tag_attributed"
                action_key += "_attributed"
            elif (active := f"{action_key}_attributed") in catalog():
                key = "activity.attributed"
                action_key = active
            elif item.get("opening_kind") == "tag":
                key = "activity.tag_attributed"
            else:
                key = "activity.alert_attributed"
        fields["action"] = escape(self.text(action_key))
        if tooltip_id and (reason := item.get("reason")):
            field = "proposal" if "proposal" in fields else "action"
            fields[field] = _ACTIVITY_TOOLTIP.format(
                id=f"{tooltip_id}-reason",
                label=fields[field],
                detail=reason,
            )
        fields["action"] = self._activity_action(
            target_kind, fields["action"], item.get("targets") or []
        )
        return escape(self.text(key)).format(**fields)

    def _activity_sentence(
        self,
        kind: str,
        item: Record,
        status: str | None = None,
        *,
        tooltip_id: str | None = None,
        recent: bool = False,
    ) -> Markup:
        """Describe the workflow using its saved observations.

        Returns:
            An escaped sentence with the available source links.
        """
        sentence = self._activity_statement(
            kind, item, tooltip_id, recent=recent
        )
        review_url = item.get("review_url")
        if status:
            sentence = escape(self.text("activity.closed_result")).format(
                entry=sentence, status=self.text(status)
            )
        elif kind == "itnc":
            sentence = escape(self.text("activity.result")).format(
                entry=sentence, status=self.text("activity.under_discussion")
            )
        elif tooltip_id is None and (reason := item.get("reason")):
            sentence = escape(self.text("activity.result")).format(
                entry=sentence, status=reason
            )
        tag_only = (
            not review_url
            and not status
            and (
                item.get("opening_kind") == "tag" or item.get("tag_placement")
            )
            and item.get("discussion_kind") != "discussion"
        )
        outcome_url = item.get("source_url") if status else None
        discussion_url = (
            outcome_url or review_url or item.get("discussion_url")
        )
        if discussion_url or (tag_only and kind == "split"):
            key = "activity.no_discussion" if tag_only else "activity.see"
            label = self.text("activity.discussion")
            sentence = escape(self.text(key)).format(
                entry=sentence,
                source=wiki_link(discussion_url, label),
            )
        details = []
        if not review_url and (
            participants := self._activity_participants(item, tooltip_id)
        ):
            details.append(participants)
        if kind in _DELETION_ACTIVITY and item.get("relisted"):
            details.append(self.text("activity.relisted"))
        if details:
            sentence = escape(self.text("activity.result")).format(
                entry=sentence,
                status=escape(self.text("activity.position_separator")).join(
                    details
                ),
            )
        if kind in {"tfa", "tfl", "tga"} and (
            source_url := item.get("source_url")
        ):
            sentence = escape(self.text("activity.see")).format(
                entry=sentence,
                source=wiki_link(source_url, self.text("activity.blurb")),
            )
        return sentence

    def _activity_date(
        self,
        period: str | None,
        checked: str | None = None,
        *,
        tagged: bool = False,
    ) -> Record:
        """Preserve the precision and provenance of the displayed date.

        Returns:
            The UTC calendar value and its localized label.
        """
        if not (day := period or checked):
            return {
                "date": None,
                "date_label": self.text("activity.date_unknown"),
            }
        month_only = day.count("-") == 1
        label = (
            dt.date.fromisoformat(day).strftime("%d %b %Y")
            if self.interface.locale == "en" and not month_only
            else self.interface.date(day, month_only=month_only)
        )
        if not period:
            label = self.text("activity.checked_date", date=label)
        elif tagged:
            label = self.text("activity.tagged_date", date=label)
        return {"date": day, "date_label": label}

    def _activity_reviews(
        self,
        items: list[Record],
        now: dt.datetime,
        checked: str | None,
        observed: str | None,
    ) -> Iterator[tuple[str, Record]]:
        """Yield open reviews and then results by closing date."""
        ordered = []
        for item in items:
            started = timestamp(item.get("started_at"))
            if started and started > now:
                continue
            kind = item.get("activity_kind") or item["review_type"]
            closed, status = None, None
            if _review_status_key(item, now):
                result = item.get("result") or "voting_ended"
                if item.get("result"):
                    closed = (
                        item.get("closed_at")
                        or item.get("closed_observed_at")
                        or observed
                    )
                else:
                    closed = item.get("ends_at")
                if not recent_project_closure(closed, now):
                    continue
                if kind in _REMOVAL_REVIEWS:
                    result = {"passed": "retained", "failed": "removed"}.get(
                        result, result
                    )
                status = f"activity.outcome.{result}"
            opening = started.isoformat() if started is not None else ""
            ordered.append((
                closed is None,
                closed or opening,
                opening,
                kind,
                item,
                status,
            ))
        for opened, value, opening, kind, item, status in sorted(
            ordered, key=itemgetter(0, 1), reverse=True
        ):
            day = opening[:10] or None
            key = item["review_url"]
            if not opened:
                key = json.dumps((key, item.get("started_at"), value))
            yield (
                kind,
                {
                    "key": key,
                    "closed": not opened,
                    **self._activity_date(day, checked if opened else None),
                    "sentence": self._activity_sentence(
                        kind,
                        item,
                        status,
                        recent=opened and _recent_activity(day, now),
                    ),
                },
            )

    def _activity_alerts(
        self, items: list[Record], now: dt.datetime, checked: str | None
    ) -> Iterator[tuple[str, Record]]:
        """Yield open alerts and then recent closures, newest first."""
        openings = []
        today = now.date().isoformat()
        for item in items:
            tag = item.get("tag_placement")
            started = timestamp(
                tag["timestamp"] if tag else item.get("started_at")
            )
            period = item.get("started_on") or ""
            if started and started <= now:
                period = started.isoformat()
            elif period > today:
                period = ""
            closed = item.get("closed_at") or item.get("closed_observed_at")
            if closed is None or recent_project_closure(closed, now):
                openings.append((
                    closed is None
                    and item.get("candidate_status", "open") == "open",
                    closed or period,
                    period,
                    item,
                ))
        for opened, value, period, item in sorted(
            openings, key=itemgetter(0, 1), reverse=True
        ):
            day = period[:10] or None
            kind = item["kind"]
            discussion = (
                item.get("discussion_url")
                if item.get("discussion_kind") == "discussion"
                else ""
            )
            key = f"{kind}:{item['page_id']}:{discussion or ''}"
            if case_id := item.get("case_id"):
                key = json.dumps((kind, item["page_id"], discussion, case_id))
            status = None
            if not opened:
                key = json.dumps((key, item.get("started_at"), value))
                result = item.get("candidate_status") or item["result"]
                status = f"activity.outcome.{result}"
            tooltip_id = None
            if kind in _DELETION_ACTIVITY or (
                kind == "merge"
                and item.get("nominator")
                and item.get("opening_kind") != "tag"
            ):
                digest = sha256(f"{kind}:{key}".encode()).hexdigest()[:16]
                tooltip_id = f"project-activity-{digest}"
            yield (
                kind,
                {
                    "key": key,
                    "closed": not opened,
                    **self._activity_date(
                        day,
                        checked if opened else None,
                        tagged=opened
                        and item.get("opening_kind") == "tag"
                        and kind not in PROJECT_ALERT_TAG_PLACEMENT_KINDS
                        and kind != "notability",
                    ),
                    "sentence": self._activity_sentence(
                        kind,
                        item,
                        status,
                        tooltip_id=tooltip_id,
                        recent=opened and _recent_activity(day, now),
                    ),
                },
            )

    def _activity_featured_slots(
        self, forecasts: Record, now: dt.datetime
    ) -> Iterator[tuple[str, Record]]:
        """Yield Main Page assignments and their dated blurbs."""
        today = now.date().isoformat()
        last = (
            now.date() + dt.timedelta(days=HOMEPAGE_FORECAST_DAYS)
        ).isoformat()
        slots = forecasts.get("featured_schedule")
        legacy = slots is None
        if legacy:
            slots = forecasts.get("upcoming") or ()
        for item in sorted(slots, key=itemgetter("date", "title")):
            day = item["date"]
            kind = item.get("kind")
            if (
                kind not in {"fa", "fl", "ga"}
                or item.get("date_kind") != "scheduled"
                or day < today
                or (legacy and not today < day <= last)
            ):
                continue
            source = item.get("source_url")
            if source is None:
                display_day = Interface("zh-hans").date(day)
                section = "优良条目" if kind == "ga" else "典范条目"
                source = title_url(f"Wikipedia:{section}/{display_day}")
            yield (
                "tfa",
                {
                    "key": f"{day}:{kind}:{item['title']}",
                    **self._activity_date(day),
                    "sentence": self._activity_sentence(
                        _SHOWCASE_TYPES[kind].lower(),
                        {**item, "source_url": source},
                        recent=_recent_activity(day, now),
                    ),
                },
            )

    def project_activity(
        self,
        snapshot: Record,
        now: dt.datetime,
        forecasts: Record | None = None,
    ) -> Record:
        """Group saved nominations, alerts and scheduled slots.

        Returns:
            Localized project activity in workflow order.
        """
        review_report = snapshot.get("reviews") or {}
        alert_report = snapshot.get("project_alerts") or {}
        reviews, alerts = review_report.get("items"), alert_report.get("items")
        metadata = snapshot.get("reports") or {}
        observed = {
            source: (metadata.get(source) or {}).get("last_success_at")
            for source in ("reviews", "project_alerts")
        }
        checked = {}
        for source, stamp in observed.items():
            instant = timestamp(stamp)
            checked[source] = (
                instant.date().isoformat()
                if instant and instant <= now
                else None
            )
        groups = {}
        for entries in (
            self._activity_reviews(
                [*(reviews or []), *review_report.get("closed_items", [])],
                now,
                checked["reviews"],
                observed["reviews"],
            ),
            self._activity_alerts(
                [*(alerts or []), *alert_report.get("closed_items", [])],
                now,
                checked["project_alerts"],
            ),
            self._activity_featured_slots(forecasts or {}, now),
        ):
            for kind, entry in entries:
                group = "mfd" if kind in _PAGE_DELETION_ACTIVITY else kind
                groups.setdefault(group, []).append(entry)
        missing = (
            "activity.reviews_unavailable"
            if reviews is None
            else "activity.alerts_unavailable"
            if alerts is None
            else None
        )
        notice = self.text(missing) if missing else None
        empty = self.text("empty.section" if missing else "empty.period")
        if alert_report.get("itnc_unavailable"):
            unavailable = self.text("activity.itnc_unavailable")
            notice = f"{notice} {unavailable}" if notice else unavailable
            empty = notice
        shortcuts = [
            {
                "key": kind,
                "anchor": f"project-activity-{kind.replace('_', '-')}"
                if kind in groups
                else None,
                "abbreviation": abbreviation,
                "title": self.text(
                    f"reviews.{kind}"
                    if kind in REVIEW_TYPES
                    else f"activity.{kind}",
                ),
            }
            for kind, abbreviation in _PROJECT_ACTIVITY_GROUPS.items()
        ]
        return {
            "shortcuts": shortcuts if groups or not missing else [],
            "groups": [
                {**item, "entries": groups[item["key"]]}
                for item in shortcuts
                if item["anchor"]
            ],
            "empty": None if groups else empty,
            "notice": notice if groups else None,
            "updated": self.report_updated(
                snapshot, "reviews", "project_alerts", "recognized"
            ),
        }

    def highlights(
        self,
        snapshot: Record,
        now: dt.datetime,
        forecasts: Record | None,
    ) -> list[Record]:
        """Prepare visible article sections, omitting confirmed empties.

        Args:
            snapshot: Saved dashboard observations.
            now: Dashboard clock used to label relative dates.
            forecasts: Saved forecasts, when available.

        Returns:
            Ordered sections retaining unavailable and empty states.
        """
        sections = []
        for section in homepage_sections(snapshot, now, forecasts=forecasts):
            key = section["key"]
            views = snapshot.get("pageviews") if key == "pageviews" else None
            sections.append({
                "key": key,
                "title": self.text(
                    "pageviews.heading"
                    if key == "pageviews"
                    else f"homepage.{key}",
                ),
                "description": self.text(f"homepage.{key}_description")
                if key not in {"pageviews", "recognized", "dyk"}
                else None,
                "empty": self.text("pageviews.unavailable")
                if key == "pageviews" and views is None
                else self.text("empty.section")
                if section["items"] is None
                else self.text("empty.period")
                if not section["items"]
                else None,
                "identities": [
                    (item.get("page_id"), item["title"].replace("_", " "))
                    for item in section["items"] or []
                ],
                "cards": [
                    self.article_card(item, views, key, now)
                    for item in section["items"] or []
                ],
                "updated": self.report_updated(
                    snapshot,
                    *(APPEARANCE_SECTIONS if key == "recognized" else (key,)),
                ),
            })
        return sections

    def live_status(
        self,
        status: Record,
        config: Record,
        now: dt.datetime,
        *,
        history_page: int = 0,
        history_size: int = REPORTS_PAGE_SIZE,
    ) -> Record:
        """Prepare saved observations and shared live clocks.

        Args:
            status: Validated independent runtime observations.
            config: Current source and configured report definitions.
            now: Actual rendering clock for freshness and durations.
            history_page: History page, or zero to omit history.
            history_size: Maximum history rows per page.

        Returns:
            Localized status contexts without reading runtime files.
        """
        context = monitor_status_context(
            self.interface,
            status,
            config.get("version") or project_version(),
            now,
            revision=config.get("revision"),
        )
        context.update(
            report_context(
                self.interface,
                status,
                (config.get("routines") or routine_configuration())[
                    "routines"
                ],
                now,
                history_page=history_page,
                history_size=history_size,
            ),
        )
        context["clock"] = self.clock(
            {"expires_at": context.pop("clock_expires")},
            now,
        )
        return context


def render_dashboard(  # ruff: ignore[too-many-arguments]
    snapshot: Record | None,
    status: Record | None,
    config: Record | None,
    locale: str,
    now: dt.datetime | None = None,
    *,
    navigation: Record | None = None,
    forecasts: Record | None = None,
    observation_generation: str | None = None,
    article_counts: Record | None = None,
) -> str:
    """Render the dashboard from independent saved observations.

    Args:
        snapshot: Validated website snapshot, or unavailable data.
        status: Validated routine, schedule, and page observations.
        config: Current source version and routine definitions.
        locale: Negotiated interface language.
        now: Optional aware clock for deterministic elapsed time.
        navigation: Request route and language choices, when available.
        forecasts: Saved forecasts, when available.
        observation_generation: Validator for native reader refreshes.
        article_counts: Current catalog counts for the welcome banner.

    Returns:
        Complete escaped HTML document, including unavailable states.
    """
    now = (now or dt.datetime.now(dt.UTC)).astimezone(dt.UTC)
    page = _Page(locale)
    context = page.context(page.text("page.heading"), live=True)
    context["navigation"] = navigation
    if observation_generation is not None:
        context["observation_generation"] = observation_generation
        context["observation_locale"] = locale
    context.update(
        page.live_status(
            status or {},
            config or {},
            now,
        ),
    )
    context.update(
        _dashboard_content(page, snapshot, now, forecasts, article_counts)
    )
    return _render("dashboard.html", context)


def _dashboard_text_width(text: str) -> int:
    """Count the width of visible text.

    Returns:
        Half-em units, with full-width characters counted twice.
    """
    if isinstance(text, Markup):
        text = text.striptags()
    return sum(
        2 if east_asian_width(char) in {"W", "F"} else 1
        for char in " ".join(text.split())
    )


def _dashboard_card_height(card: Record, columns: int) -> int:
    """Estimate the heading, metadata and excerpt as wrapped lines.

    Returns:
        Card height in CSS pixels before its separator.
    """
    heading = _dashboard_text_width(card["link"])
    if topic := card.get("discussion_link"):
        heading += 3 + _dashboard_text_width(topic)
    if chip := card.get("review_status") or card.get("discussion_activity"):
        heading += 7 + _dashboard_text_width(chip["label"])
    metadata = (
        card.get("review_link"),
        *(
            date["event_label"] + date["separator"] + date["elapsed"]
            for date in card.get("review_dates", ())
        ),
        *(card.get("review_counts") or {}).values(),
        (card.get("showcase_type") or {}).get("description")
        or card.get("kind"),
        (card.get("date") or {}).get("label"),
        card.get("date_note"),
    )
    metadata_width = sum(
        2 + _dashboard_text_width(label) for label in metadata if label
    )
    small_text_columns = columns * 8 // 7
    excerpt_width = _dashboard_text_width(card.get("extract") or "")
    height = 24 * max(1, ceil(heading / columns))
    if rankings := card.get("rankings"):
        lines = sum(
            ceil(_dashboard_text_width(row) / small_text_columns)
            for row in rankings
        )
        height += 8 + 22 * lines + 4 * (len(rankings) - 1)
    if metadata_width:
        height += 8 + 22 * ceil(metadata_width / small_text_columns)
    if excerpt_width:
        height += 8 + 25 * ceil(excerpt_width / min(columns, 78))
    return height


def _dashboard_section_heights(section: Record) -> list[int]:
    """Estimate the height of each possible selection in list order.

    Returns:
        Section heights by card count, starting with the empty state.
    """
    # Half-em columns at the 90rem shell limit, inside the panels.
    highlight = not section.get("is_review")
    columns = 48 if highlight else 82
    heights = [74]
    height = 50
    for index, card in enumerate(section["cards"]):
        if index:
            height += 25
        height += _dashboard_card_height(card, columns)
        heights.append(height)
    return heights


def _visible_highlights(
    highlights: list[Record], counts: tuple[int, ...]
) -> Iterator[Record]:
    """Fill the ranking from articles outside the visible showcase.

    Yields:
        Selected sections in display order, preserving the original
        ranks and unavailable notices. Only the rendered cards count.
    """
    displayed = []
    for section, count in zip(highlights, counts, strict=True):
        identities = section.pop("identities")
        cards = section["cards"]
        if section["key"] == "recognized":
            displayed = identities[:count]
        elif section["key"] == "pageviews" and cards and displayed:
            cards = [
                card
                for card, (page_id, title) in zip(
                    cards, identities, strict=True
                )
                if not any(
                    page_id == other_id
                    if page_id and other_id
                    else title == name
                    for other_id, name in displayed
                )
            ]
            if not cards:
                continue
        section["cards"] = cards[:count]
        yield section


def _fit_dashboard(
    reviews: Record | None,
    discussions: Record,
    highlights: list[Record],
) -> list[Record]:
    """Keep mandatory rows and add entries to the shorter column.

    Returns:
        Visible highlights after fitting the discussion list.
    """
    topics = discussions.pop("dashboard_minimum", 0)
    counts = tuple(
        min(_DASHBOARD_HIGHLIGHT_MINIMUM, len(section["cards"]))
        for section in highlights
    )
    if highlights:
        discussion_heights = _dashboard_section_heights(discussions)
        review_height = (
            _dashboard_section_heights(reviews)[-1] + _DASHBOARD_SECTION_GAP
            if reviews
            else 0
        )
        highlight_heights = [
            _dashboard_section_heights(section) for section in highlights
        ]
        gaps = (len(highlights) - 1) * _DASHBOARD_SECTION_GAP
        highlight_height = gaps + sum(
            heights[count]
            for heights, count in zip(highlight_heights, counts, strict=True)
        )
        activity_height = review_height + discussion_heights[topics]
        if activity_height < highlight_height:
            topics = min(
                range(topics, len(discussion_heights)),
                key=lambda count: abs(
                    review_height
                    + discussion_heights[count]
                    - highlight_height
                ),
            )
        elif highlight_height < activity_height:

            def distance(prefixes: tuple[int, ...]) -> tuple[int, int]:
                height = gaps + sum(
                    heights[count]
                    for heights, count in zip(
                        highlight_heights, prefixes, strict=True
                    )
                )
                return abs(activity_height - height), sum(prefixes)

            counts = min(
                product(
                    *(
                        range(count, len(heights))
                        for heights, count in zip(
                            highlight_heights, counts, strict=True
                        )
                    )
                ),
                key=distance,
            )
    discussions["cards"] = discussions["cards"][:topics]
    return list(_visible_highlights(highlights, counts))


def _dashboard_content(
    page: _Page,
    snapshot: Record | None,
    now: dt.datetime,
    forecasts: Record | None,
    article_counts: Record | None,
) -> Record:
    """Prepare the saved homepage sections.

    Returns:
        Reader content and its availability notice.
    """
    counts = None
    if article_counts is not None:
        count_link = Markup('<a href="{url}" title="{label}">{count}</a>')
        locale = page.interface.locale
        counts = escape(page.text("page.article_counts")).format(
            total=count_link.format(
                url=local_url("/article-list/", lang=locale),
                label=page.text("quality_analysis.heading"),
                count=grouped_number(article_counts["total"]),
            ),
            high_quality=count_link.format(
                url=local_url(QUALITY_HISTORY_ROUTE, lang=locale),
                label=page.text("page.high_quality_articles"),
                count=grouped_number(article_counts["high_quality"]),
            ),
        )
    saved = snapshot or {}
    reviews = page.reviews(saved, now)
    discussions = page.reviews(
        saved, now, discussion=True, dashboard=True
    ) or {"cards": [], "empty": page.text("empty.period")}
    sections = _fit_dashboard(
        reviews, discussions, page.highlights(saved, now, forecasts)
    )
    if not discussions["cards"] and not discussions["empty"]:
        discussions["empty"] = page.text("empty.period")
    return {
        "tagline": escape(page.text("page.tagline")).format(
            project=wiki_link(
                title_url("WikiProject:电子游戏"),
                page.text("page.project_name"),
            )
        ),
        "notice": page.text("notice.preparing")
        if snapshot is None
        else page.text("notice.partial")
        if snapshot.get("errors")
        else None,
        "sections": sections,
        "article_counts": counts,
        "project_activity": page.project_activity(
            snapshot or {}, now, forecasts
        ),
        "reviews": reviews,
        "discussions": discussions,
        "discussions_url": local_url(
            "/discussions/",
            lang=page.interface.locale,
        ),
    }


def render_discussions(  # ruff: ignore[too-many-arguments]
    snapshot: Record | None,
    status: Record | None,
    config: Record | None,
    locale: str,
    now: dt.datetime | None = None,
    *,
    navigation: Record | None = None,
    observation_generation: str | None = None,
) -> str:
    """Render four weeks of general discussions in exclusive groups.

    Args:
        snapshot: Validated saved dashboard data, or unavailable data.
        status: Saved runtime observations for the shared page footer.
        config: Current routine configuration.
        locale: Negotiated interface language.
        now: Optional aware clock for deterministic activity windows.
        navigation: Current route and localized language links.
        observation_generation: Validator for native reader refreshes.

    Returns:
        Complete HTML with four weekly article subsections followed by
        groups for other namespaces. Each group orders topics by newest
        comment with stable identity ties.
    """
    now = (now or dt.datetime.now(dt.UTC)).astimezone(dt.UTC)
    page = _Page(locale)
    context = page.context(page.text("discussions.heading"), live=True)
    context.update(page.live_status(status or {}, config or {}, now))
    context["navigation"] = navigation
    if observation_generation is not None:
        context["observation_generation"] = observation_generation
        context["observation_locale"] = locale
    context.update(_discussion_content(page, snapshot, now))
    return _render("discussions.html", context)


def _discussion_content(
    page: _Page,
    snapshot: Record | None,
    now: dt.datetime,
) -> Record:
    """Group saved discussions by topic and age.

    Returns:
        The four-week sections and saved availability information.
    """
    data = (snapshot or {}).get("reviews")
    items = (data or {}).get("discussions")
    groups = []
    if items is not None:
        selected = _discussion_selection(
            items,
            now,
            days=_DISCUSSION_ARCHIVE_DAYS,
            reviews=data.get("items", []),
        )
        indices = dict(
            selected
            .group_by("group", maintain_order=True)
            .agg("index")
            .iter_rows(),
        )
        sections = {}
        for key in _DISCUSSION_GROUPS:
            section = page.reviews(
                {
                    **(snapshot or {}),
                    "reviews": {
                        "discussions": [
                            items[index] for index in indices.get(key, [])
                        ],
                    },
                },
                now,
                discussion=True,
            ) or {"cards": [], "empty": page.text("empty.period")}
            sections[key] = {
                **section,
                "key": f"discussion-{key}",
                "is_discussion": True,
                "is_review": True,
                "title": page.text(f"discussions.{key.replace('-', '_')}"),
            }
        groups = [
            {
                "key": f"discussion-{group}",
                "title": page.text(f"discussions.{group}"),
                "sections": [sections[key] for key in keys],
            }
            for group, keys in (
                ("articles", _DISCUSSION_WEEKS),
                ("nonarticles", _DISCUSSION_NONARTICLES),
            )
        ]
    return {
        "groups": groups,
        "unavailable": page.text("empty.section") if items is None else None,
        "updated": page.source_updated(
            (snapshot or {})
            .get("reports", {})
            .get("reviews", {})
            .get("last_success_at"),
        ),
    }


def render_reader_observations(  # ruff: ignore[too-many-arguments] - Native fragment inputs.
    path: str,
    snapshot: Record,
    locale: str,
    now: dt.datetime,
    *,
    forecasts: Record | None = None,
    article_counts: Record | None = None,
) -> str:
    """Render a native reader update from saved data.

    Returns:
        The same escaped content and contents links as the full page.
    """
    page = _Page(locale)
    if path == "/":
        name = "dashboard.html"
        content = _dashboard_content(
            page, snapshot, now, forecasts, article_counts
        )
    else:
        name = "discussions.html"
        content = _discussion_content(page, snapshot, now)
    return (
        _templates()
        .get_template(name)
        .render(
            **page.localized_context(),
            **content,
            observation_fragment=True,
        )
    )


def render_enwiki_articles(
    directory: Record,
    locale: str,
    navigation: Record,
    *,
    progressive: bool = False,
) -> str:
    """Render the localized English Wikipedia article directory.

    Returns:
        A localized native HTML document.
    """
    page = _Page(locale)
    interface = EnglishArticleInterface(locale)
    context = page.context(page.text("nav.enwiki_articles"))
    context.update(
        directory,
        navigation=navigation,
        t=_directory_messages(interface),
        progressive_quality=progressive,
        quality_history_url=local_url(
            ENGLISH_QUALITY_HISTORY_ROUTE, lang=interface.message_locale
        ),
    )
    analysis = cast("dict", context["quality_analysis"])
    if analysis["available"] and "charts" not in analysis:
        analysis["charts"] = _quality_chart_markup(
            render_prepared_charts(analysis, interface)
        )
    return _render("quality_analysis_enwiki.html", context)


def _directory_messages(interface: Interface) -> Record:
    """Localize the shared directory's messages.

    Returns:
        Template copy with the source wiki's prose labels.
    """
    messages = _messages(interface.locale)
    if source_wiki(interface) == "enwiki":
        return {
            **messages,
            "quality_analysis": {
                **messages["quality_analysis"],
                **{
                    key: interface.text(f"quality_analysis.{key}")
                    for key in ENGLISH_MESSAGES
                },
            },
        }
    return messages


def render_article_badges(
    badges: Record, locale: str, navigation: Record
) -> str:
    """Render the standalone cross-language badge report.

    Returns:
        A localized native HTML document.
    """
    page = _Page(locale)
    context = page.context(page.text("quality_analysis.badges"), live=True)
    context.update(navigation=navigation, badges=badges)
    return _render("article_badges.html", context)


def render_quality_history(
    data: Record | None,
    filters: EventSelection | QualityHistorySelection,
    locale: str,
    navigation: Record,
    *,
    articles: list[QualityArticle] | None = None,
) -> str:
    """Render the current article list and retained Article history.

    Returns:
        A localized native history page with article and event links.
    """
    page = _Page(locale)
    history = history_context(data, filters, page.interface, articles=articles)
    heading = (
        "quality_history.enwiki_heading"
        if history["english"]
        else "quality_analysis.guide_quality"
    )
    context = page.context(page.text(heading), live=False)
    context.update(navigation=navigation, history=history)
    return _render("quality_history.html", context)


def render_quality_analysis(  # ruff: ignore[too-many-arguments] - Shared page-renderer contract.
    data: Record,
    status: Record | None,
    config: Record | None,
    locale: str,
    now: dt.datetime | None = None,
    *,
    navigation: Record | None = None,
    resources: dict[str, str] | None = None,
    resource_prefix: str = "/article-list/resources/en/0/current/",
    progressive: bool = False,
) -> str:
    """Render precomputed article metrics and complete native tables.

    Args:
        data: Saved current article analysis and authorship.
        status: Saved runtime observations for the shared footer.
        config: Current version and routine definitions.
        locale: Negotiated interface language.
        now: Optional aware clock for deterministic status display.
        navigation: Current route and localized language links.
        resources: Optional output for the separate catalog and details.
        resource_prefix: URL prefix for this preset's resources.
        progressive: Mount saved results after the shell paints.

    Returns:
        Saved chart data, measurement coverage and article rows.
    """
    context = _quality_analysis_view(data, status, config, locale, now)
    context["navigation"] = navigation
    context["progressive_quality"] = progressive
    if resources is not None:
        _quality_resources(context, resources, resource_prefix)
    analysis = context["quality_analysis"]
    if browser.fallback_url() is None and analysis["available"]:
        analysis["charts"] = _quality_chart_markup(
            render_prepared_charts(analysis, Interface(locale)),
        )
    return _render("quality_analysis.html", context)


def prepare_quality_view(  # ruff: ignore[too-many-arguments]
    data: Record,
    status: Record | None,
    config: Record | None,
    locale: str,
    *,
    navigation: Record,
    resource_prefix: str,
) -> tuple[str, dict[str, str]]:
    """Prepare the Article List view and its linked resources.

    Returns:
        A saved model with initial figures and table resources.
    """
    context = _quality_analysis_view(
        data,
        status,
        config,
        locale,
        None,
        paged=True,
    )
    context["navigation"] = navigation
    resources: dict[str, str] = {}
    analysis = data.get("analysis", data)
    _quality_resources(
        context,
        resources,
        resource_prefix,
        directory=analysis["selection"]["articles"]
        if analysis.get("selection")
        else None,
        article_metadata=analysis.get("article_metadata"),
    )
    model = _browser_model("quality_analysis.html", context)
    if context["quality_analysis"]["available"]:
        model["native_charts"] = render_prepared_charts(
            context["quality_analysis"],
            Interface(locale),
        )
    return browser.encode_data(model), resources


def _quality_chart_markup(charts: dict) -> dict:
    """Mark locally generated SVG strings for safe inline display.

    Returns:
        The figures and their length cells as trusted SVG fragments.
    """
    return {
        key: {name: Markup(svg) for name, svg in value.items()}  # ruff: ignore[unsafe-markup-use] - Locally rendered SVG.
        if key == "lengths"
        else Markup(value)  # ruff: ignore[unsafe-markup-use] - Locally rendered SVG.
        for key, value in charts.items()
    }


def render_prepared_quality(
    saved: str,
    fallback: str | None,
    *,
    navigation: Record | None = None,
    progressive: bool = False,
    status: Record | None = None,
) -> str:
    """Adapt saved Article List data to the requested representation.

    Returns:
        The native document or requested Vue representation.
    """
    model = browser.read_quality_data(saved)
    context = model["context"]
    analysis = context["quality_analysis"]
    interface = Interface(analysis["locale"])
    context["heading"] = interface.text("quality_analysis.heading")
    context["t"] = _messages(interface.locale)
    if navigation is not None:
        context["navigation"] = navigation
    if status is not None or "label" not in context.get("footer", {}):
        context.update(_Page(interface.locale).uptime(status))
    if fallback is None:
        context = browser.restore_markup(model)
        context["progressive_quality"] = progressive
        if analysis["available"]:
            analysis["charts"] = _quality_chart_markup(model["native_charts"])
        return _render("quality_analysis.html", context)
    fields = {
        "heading",
        "language_tag",
        "t",
        "live",
        "footer",
        "clock",
        "extract_attribution",
        "navigation",
        "quality_analysis",
        "quality_authorship",
    }
    assets = browser.page_data(
        "quality_analysis",
        {"live": context["live"]},
        _asset_url,
    )
    model = {
        **assets,
        "context": {
            **assets["context"],
            **{key: value for key, value in context.items() if key in fields},
            "footer_html": _footer_html(context),
        },
        "markup": [
            *(path for path in model["markup"] if path and path[0] in fields),
            ["footer_html"],
        ],
    }
    return (
        browser.encode_page_data(model)
        if browser.data_only()
        else browser.render_document(model, fallback, _asset_url)
    )


def refresh_page_footer(content: str, status: Record, locale: str) -> str:
    """Update the common footer of cached native HTML at delivery.

    Returns:
        The prepared document with the current localized runtime status.
    """
    before, opening, previous = content.rpartition("<footer>")
    _, closing, after = previous.partition("</footer>")
    if not opening or not closing:
        return content
    footer = _footer_html({
        "t": _messages(locale),
        **_Page(locale).uptime(status),
    })
    return f"{before}{footer}{after}"


def _quality_analysis_view(  # ruff: ignore[too-many-arguments]
    data: Record,
    status: Record | None,
    config: Record | None,
    locale: str,
    now: dt.datetime | None,
    *,
    paged: bool = False,
) -> Record:
    """Prepare one localized statistics view for HTML or Vue.

    Returns:
        Localized labels, saved measurements and chart inputs.
    """
    now = (now or dt.datetime.now(dt.UTC)).astimezone(dt.UTC)
    page = _Page(locale)
    context = page.context(page.text("quality_analysis.heading"), live=True)
    context.update(page.uptime(status, (config or {}).get("version"), now))
    analysis = data.get("analysis", data)
    authorship = dict(data.get("authorship", {}))
    selection = analysis.get("selection")
    if selection:
        defaults = selection["defaults"][int(bool(analysis.get("all_grades")))]
        analysis = {
            **analysis,
            **defaults,
            "coverage": defaults["coverage"][0],
            "years": [
                {"year": row["year"], "pages": row["pages"], "grades": row}
                for row in defaults["years"]
            ],
            "articles": selection["articles"],
        }
        authorship = {
            **authorship,
            "authors": selection["authors"],
        }
    authorship["authors"] = main_author_directory(
        analysis.get("articles", []),
        authorship.get("authors", []),
    )
    context.update(
        quality_analysis_context(analysis, page.interface, paged=paged),
    )
    if selection:
        context["quality_analysis"]["selected_page_ids"] = [
            row["page_id"] for row in defaults["articles"]
        ]
    context.update(
        quality_authorship_context(authorship, page.interface, now),
    )
    authors = context["quality_authorship"]["authors"]
    if paged and selection:
        prepare_author_summaries(
            authors,
            set(context["quality_analysis"]["selected_page_ids"]),
            page.interface,
            contribution_weights(analysis["articles"], page.interface),
        )
    else:
        prepare_author_articles(
            authors,
            analysis,
            page.interface,
        )
    if authors:
        ids = set(
            context["quality_analysis"].get(
                "selected_page_ids",
                (row["page_id"] for row in analysis.get("articles", ())),
            )
        )
        edits = contributor_edit_totals(
            analysis.get("article_metadata", {}), ids
        )
        for author in authors:
            author.update(
                edit_count_measurement(author["name"], edits, len(ids))
            )
    return context


def _quality_resources(
    context: dict,
    resources: dict[str, str],
    prefix: str,
    *,
    directory: list[dict] | None = None,
    article_metadata: dict | None = None,
) -> None:
    """Separate the saved directory and popup evidence from a page."""
    analysis = context["quality_analysis"]
    matrix = analysis["matrix"]
    selected_ids = analysis.get("selected_page_ids")
    if directory is not None:
        author_data = _paged_author_profiles(
            context["quality_authorship"]["authors"],
            set(selected_ids or []),
            Interface(analysis["locale"]),
            directory,
        )
        saved = {
            "articles": [
                {
                    key: value
                    for key, value in article.items()
                    if key in _DIRECTORY_ARTICLE_FIELDS
                    or key.startswith("authorship_")
                }
                for article in directory
            ],
            **author_data,
            "metadata_shards": [
                _quality_resource_name(resources, "metadata", shard)
                if shard
                else None
                for shard in metadata_shards(article_metadata or {})
            ],
            **{
                key: matrix[key]
                for key in ("first_year", "last_year")
                if key in matrix
            },
            "grades": [grade["value"] for grade in matrix["grades"]],
            "importance": [level["value"] for level in matrix["importance"]],
            "cells": matrix["cells"],
            "comparison": matrix["assessment_comparison"],
        }
        analysis["directory_url"] = prefix + _quality_resource_name(
            resources,
            "directory",
            saved,
        )
        analysis["articles"] = [
            link_article(row, analysis["directory_url"])
            for row in analysis["articles"]
        ]
        analysis["html_pages"] = True
        _initial_author_page(context, author_data["author_profiles"])
        matrix = {
            key: matrix[key]
            for key in (
                "grades",
                "grade_groups",
                "distribution_grades",
                "importance",
                "labels",
                "first_year",
                "last_year",
                "length_scale_maximum",
            )
            if key in matrix
        }
        matrix.update(cells=[], total=len(selected_ids or []))
        analysis["matrix"] = matrix
        analysis.pop("selected_page_ids", None)
        analysis.pop("assessment_comparison", None)
        return
    _quality_author_resources(context, resources, prefix, selected_ids)
    if matrix:
        analysis["metadata_url"] = prefix + _quality_resource_name(
            resources,
            "catalog",
            matrix,
        )
        analysis["matrix"] = {
            key: matrix[key]
            for key in ("grades", "importance", "first_year", "last_year")
            if key in matrix
        }


def _paged_author_profiles(
    authors: list[dict],
    selected_ids: set[int],
    interface: Interface,
    directory: list[dict],
) -> dict:
    """Retain saved contributor profiles for page requests.

    Returns:
        Private profiles, article memberships and ranked measurements.
    """
    memberships = {}
    contributions = {}
    profiles = {}
    details = {}
    weights = contribution_weights(directory, interface)
    order = {row["page_id"]: index for index, row in enumerate(directory)}
    for author in authors:
        name = author["name"]
        page_ids = [row["page_id"] for row in author["articles"]]
        memberships[name] = page_ids
        recorded = author["contributions"]
        if weights is not None:
            scored = [
                (
                    (page_id, prose, size),
                    None if prose is None else prose * weights[page_id],
                )
                for page_id, prose, size in recorded
            ]
            scored.sort(
                key=lambda entry: (
                    entry[1] is not None,
                    entry[1] or 0,
                    -order[entry[0][0]],
                ),
                reverse=True,
            )
            recorded = [row for row, _ in scored]
            details[name] = {
                "scores": [score for _, score in scored],
                "totals": {
                    "credit": len(page_ids),
                    **article_count_label(len(page_ids), interface),
                    **author_contribution_measurements(recorded, None),
                },
            }
        contributions[name] = recorded
        credit = len(selected_ids.intersection(page_ids))
        popup = (
            f"quality-author-user-{author['user_id']}"
            if author["user_id"]
            else author["popup_id"]
        )
        profiles[popup] = {
            **{
                key: value
                for key, value in author.items()
                if key not in {"articles", "contributions"}
            },
            "popup_id": popup,
            "credit": credit,
            **article_count_label(credit, interface),
        }
    return {
        "authors": memberships,
        "contributions": contributions,
        "author_profiles": profiles,
        "author_details": details,
    }


def _initial_author_page(context: dict, profiles: dict) -> None:
    """Limit the initial model to the default contributor page."""
    analysis = context["quality_analysis"]
    path = analysis["directory_url"]
    options = {"view": "authors", **default_selection(analysis["matrix"])}
    authors = [author for author in profiles.values() if author["credit"]]
    context["quality_authorship"].update(
        authors=[
            {**link_author(author, path, options), "number": index}
            for index, author in enumerate(authors[:ARTICLE_PAGE_SIZE], 1)
        ],
        total=len(authors),
        url=directory_url(path, options),
    )


def _author_dialog_context(
    author: dict, controls: dict, interface: Interface
) -> dict:
    """Localize the title and identify the selected article-list dialog.

    Returns:
        The popup anchor, title and any project-wide profile.
    """
    profile = controls.get("significant")
    title = author["info_title" if profile else "dialog_title"]
    if controls.get("significant_only"):
        title = interface.text(
            "quality_authorship.author_significant_articles",
            name=author["name"],
        )
    return {
        "dialog_id": author_article_dialog_id(author, controls),
        "dialog_title": title,
        "author_info": author if profile else None,
    }


def render_quality_table_page(  # ruff: ignore[complex-structure, too-many-arguments] - Shared native response modes.
    result: dict,
    path: str,
    interface: Interface,
    return_url: str,
    *,
    status: Record | None = None,
    english_directory: Record | None = None,
) -> str:
    """Render the requested rows or one standalone detail.

    Returns:
        A directory fragment or a standalone detail page.
    """
    controls = result["controls"]
    view = controls["view"]
    context = {
        "t": _directory_messages(interface),
        "language_tag": interface.language_tag,
        "return_url": return_url,
        "english_directory": english_directory,
    }
    if view == "article":
        article = result["article"]
        authorship = controls["value"] == "authorship"
        kind = "authorship" if authorship else "article"
        return _render(
            "quality_detail.html",
            {
                **context,
                **_Page(interface.locale).uptime(status),
                "article": article,
                "authorship_only": authorship,
                "dialog_title": article[f"{kind}_popup_title"],
            },
        )
    page = result["page"]
    size = controls.get("size", ARTICLE_PAGE_SIZE)
    start = (page - 1) * size
    total = result["total"]
    rows = result["rows"]
    context.update(
        view=view,
        rows=rows,
        page=page,
        size=size,
        total=total,
        start=start,
    )
    if view in {"author", "authors"}:
        page_count = max(1, (total + size - 1) // size)
        context.update(
            **_Page(interface.locale).uptime(status),
            paging_label=interface.text(
                "reports.page_status",
                start=start + 1 if total else 0,
                end=start + len(rows),
                total=total,
            ),
            page_links={
                key: directory_url(path, {**controls, "page": target})
                for key, target in (
                    ("first", 1 if page > 1 else None),
                    ("previous", page - 1 if page > 1 else None),
                    ("next", page + 1 if page < page_count else None),
                    ("last", page_count if page < page_count else None),
                )
                if target is not None
            },
        )
    if view == "author":
        for number, row in enumerate(rows, start + 1):
            row["display_number"] = number
        if english_directory:
            rows = [link_article(row, path) for row in rows]
        context.update(
            controls=controls,
            path=path,
            quality_analysis={
                "project_url": project_url(interface),
            },
            articles=rows,
            **_author_dialog_context(result["author"], controls, interface),
        )
        return _render("quality_detail.html", context)
    if view == "authors":
        context["controls"] = controls
        context["details"] = {
            key: result[key] for key in ("period_incomplete",) if key in result
        }
        context["rows"] = [link_author(row, path, controls) for row in rows]
    elif view == "coverage":
        context["rows"] = _coverage_table_rows(result, interface)
        context["details"] = {
            key: result[key]
            for key in (
                "available",
                "category_observed_at",
                "pageassessments_observed_at",
                "directory_generation",
            )
            if key in result
        }
    else:
        counterparts = result.get("counterparts", {})
        for index, row in enumerate(rows):
            if title := counterparts.get(row["page_id"]):
                row.update(
                    counterpart_label=title.replace("_", " "),
                    counterpart_url=title_url(title, "enwiki"),
                )
            if view == "chart" and not english_directory:
                row["article_popup_id"] += "-chart"
            else:
                rows[index] = link_article(row, path)
        context["details"] = {
            key: result[key]
            for key in ("suggestions", "advanced")
            if key in result
        }
    return _render("quality_table_page.html", context)


def _coverage_table_rows(result: dict, interface: Interface) -> list[dict]:
    """Localize the requested coverage or comparison rows.

    Returns:
        Title links, localized cells and any comparison detail records.
    """
    kind = result["controls"]["value"]
    dimension = "date" if kind == "dates" else kind
    labels = _messages(interface.locale)["quality_coverage"]
    rows = []
    for row in result["rows"]:
        title = row["title"].replace("_", " ")
        article = row.get("article")
        if kind == "total":
            grade = row["pageassessments_grade"]
            values = [
                " / ".join(
                    grade_label(code, interface)
                    for code in row["category_grades"]
                )
                or "—",
                grade_label(grade, interface) if grade else "—",
                labels.get(row["kind"], row["kind"]),
            ]
        else:
            status = row.get(f"{dimension}_status") or "pending"
            values = [
                labels.get(f"{dimension}_{status}")
                or labels.get(f"lookup_{status}")
                or labels["lookup_unrecorded"],
            ]
        rows.append({
            "article": article,
            "url": title_url(title, source_wiki(interface)),
            "title": article_title(title, interface),
            "values": values,
            "diagnostic_url": row.get("diagnostic_url"),
            "diagnostic_label": labels.get(f"{dimension}_diagnostic"),
        })
    return rows


def _quality_resource_name(resources: dict, kind: str, value: dict) -> str:
    """Store a saved JSON resource and return its digest-addressed name.

    Returns:
        An immutable name for the encoded value.
    """
    content = json.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    name = f"{kind}-{sha256(content.encode()).hexdigest()}.json"
    resources[name] = content
    return name


def _quality_author_resources(
    context: dict,
    resources: dict,
    prefix: str,
    selected_ids: list[int] | None,
) -> None:
    """Prepare native details for previews without a saved directory."""
    analysis = context["quality_analysis"]
    defaults = set(selected_ids) if selected_ids is not None else None
    return_url = local_url(
        "/article-list/",
        lang=analysis["locale"],
        render="html",
        **({"all_grades": "1"} if analysis["all_grades"] else {}),
    )
    number = 0
    for author in context["quality_authorship"]["authors"]:
        author["page_ids"] = [
            article["page_id"]
            for article in author["articles"]
            if article.get("page_id") is not None
        ]
        if defaults is not None:
            visible = 0
            for article in author["articles"]:
                article["default_selected"] = (
                    article.get("page_id") in defaults
                )
                visible += int(article["default_selected"])
                article["display_number"] = visible
            author["credit"] = visible
            author["default_selected"] = bool(visible)
            number += int(bool(visible))
            author["number"] = number
            author.update(
                article_count_label(visible, Interface(analysis["locale"])),
            )
        user_id = author["user_id"]
        if user_id:
            author["popup_id"] = f"quality-author-user-{user_id}"
        detail_scopes = {
            "main": "detail_url",
            "profile": "significant_detail_url",
        }
        if "selected_significant_articles" in author:
            detail_scopes["selected_significant"] = (
                "selected_significant_detail_url"
            )
        for scope, field in detail_scopes.items():
            filename, content, dialog_id = _quality_author_detail(
                context,
                author,
                return_url,
                scope=scope,
            )
            resources[filename] = content
            author[field] = prefix + filename + "#" + dialog_id
        author.pop("articles")
        author.pop("significant_articles")
        author.pop("selected_significant_articles", None)
        author.pop("project_totals")


def _quality_author_detail(
    context: dict,
    author: dict,
    return_url: str,
    *,
    scope: str,
) -> tuple[str, str, str]:
    """Render the chosen article list as a standalone detail page.

    Returns:
        The resource filename, its native HTML and the dialog anchor.
    """
    kind, suffix, controls = {
        "main": ("", "", {}),
        "profile": ("significant_", "-significant", {"significant": True}),
        "selected_significant": (
            "selected_significant_",
            "-significant-articles",
            {"significant_only": True},
        ),
    }[scope]
    dialog = _author_dialog_context(
        author, controls, Interface(context["quality_analysis"]["locale"])
    )
    dialog_id = dialog["dialog_id"]
    content = _render(
        "quality_detail.html",
        {
            **context,
            "articles": author[f"{kind}articles"],
            **dialog,
            "return_url": return_url,
        },
    )
    user_id = author["user_id"]
    if user_id:
        return f"author-{user_id}{suffix}.html", content, dialog_id
    digest = sha256(content.encode()).hexdigest()
    return f"author-{dialog_id}-{digest}.html", content, dialog_id


def render_live_update(
    status: Record,
    config: Record,
    locale: str,
) -> Record:
    """Prepare operational fragments and their visible content identity.

    Args:
        status: Validated saved runtime observations.
        config: Current source version and report definitions.
        locale: Authored browser locale.

    Returns:
        Localized fragments and a key independent of elapsed time.
    """
    page = _Page(locale)
    now = timestamp(status.get("as_of")) or dt.datetime.now(dt.UTC)
    context = page.live_status(status, config, now)
    context["t"] = _messages(locale)
    html = _render("live.html", context)
    stable_html = html.replace(
        f'data-server-time="{context["clock"]["server_time"]}"',
        'data-server-time=""',
    )
    if context["footer"]["started"]:
        for view in ("footer", "server"):
            stable_html = stable_html.replace(
                f">{escape(context[view]['label'])}</span>",
                "></span>",
                1,
            )
    return {
        "html": html,
        "view_key": sha256(stable_html.encode()).hexdigest(),
        "updates": {},
    }


def render_consistency_checks(  # ruff: ignore[too-many-arguments]
    snapshot: Record | ChecksView | None,
    status: Record | None,
    config: Record | None,
    locale: str,
    *,
    navigation: Record | None = None,
    parameters: dict[str, list[str]] | None = None,
) -> str:
    """Render independent maintenance checks grouped by issue type.

    Args:
        snapshot: Validated checks index or saved observations.
        status: Saved runtime observations for the shared footer.
        config: Application version and routine configuration.
        locale: Negotiated interface language.
        navigation: Request route and language choices.
        parameters: Homepage History filters and paging controls.

    Returns:
        Escaped issue lists with evidence links, coverage and update
        time, independent of maintenance-category counts.

    Raises:
        ValueError: The page selection is duplicated or malformed.
    """  # ruff: ignore[docstring-extraneous-exception]
    selection = history_selection(parameters or {})
    view = (
        snapshot
        if isinstance(snapshot, ChecksView)
        else ChecksView.from_snapshot(snapshot)
    )
    page = _Page(locale)
    context = page.context(page.text("consistency.heading"), live=True)
    context.update(
        page.live_status(status or {}, config or {}, dt.datetime.now(dt.UTC)),
    )
    coverage = coverage_status(view.worklists.snapshot, page.interface)
    coverage["updated"] = page.source_updated(coverage.get("observed_at"))
    sections = []
    for group in consistency_groups(
        None, page.interface, worklists=view.worklists
    ):
        if not group["items"]:
            continue
        if group["ordered"]:
            sections.append(history_section(selection, page.interface, view))
            continue
        sections.append({
            "key": group["key"],
            "label": group["label"],
            "ordered": False,
            "findings": list(
                view.findings(
                    group["items"][:_CHECKS_PREVIEW_ARTICLES],
                    page.interface,
                )
            ),
            "worklist_url": local_url(
                "/checks/", task=group["key"], lang=locale
            )
            if group["count"] > _CHECKS_PREVIEW_ARTICLES
            else None,
            "worklist_label": page.text(
                "consistency.view_all_findings",
                count=group["count"],
            ),
        })
    context.update(
        navigation=navigation,
        consistency_status=coverage,
        consistency_sections=sections,
    )
    if browser.fallback_url() is not None:
        context["consistency_sections"] = [
            {
                "key": section["key"],
                "label": section["label"],
                "html": _authored_fragment(
                    "consistency_history"
                    if section["ordered"]
                    else "consistency_group",
                    {**context, "section": section},
                ),
            }
            for section in sections
        ]
    return _render("consistency.html", context)


def _authored_fragment(name: str, context: Record) -> Markup:
    """Reuse the Jinja worklist in the Vue view.

    Returns:
        The template fragment with its dynamic values escaped.
    """
    return Markup(  # ruff: ignore[unsafe-markup-use] - Escaped authored template.
        _templates().get_template(f"includes/{name}.html").render(context)
    )


def render_consistency_history_fragment(
    view: ChecksView,
    selection: HistorySelection,
    locale: str,
    navigation: Record,
    *,
    portion: Record | None = None,
) -> str | None:
    """Render only the checks history section and its language links.

    Returns:
        Escaped HTML for the selected section, or None when unavailable.
    """
    if not view.worklists.groups.get("history"):
        return None
    page = _Page(locale)
    return (
        _templates()
        .get_template("includes/consistency_history.html")
        .render({
            **page.localized_context(),
            "section": history_section(
                selection,
                page.interface,
                view,
                portion=portion,
            ),
            "history_fragment": True,
            "navigation": navigation,
        })
    )


def render_consistency_repair(
    repair: Record | None,
    plan: Record | None,
    locale: str,
    navigation: Record,
    *,
    expired: bool = False,
) -> str:
    """Render one complete repair or a localized unavailable state.

    Returns:
        A native page with escaped Article history and review actions.
    """
    page = _Page(locale)
    context = page.context(page.text("consistency.repair.complete_heading"))
    context.update(
        proposal=complete_repair_view(repair, plan, page.interface)
        if repair is not None and plan is not None
        else None,
        navigation=navigation,
        checks_url=local_url("/checks/", lang=locale) + "#consistency_history",
        message=page.text(
            "consistency.repair.complete_expired"
            if expired
            else "consistency.repair.complete_unavailable",
        ),
    )
    return _render("consistency_repair.html", context)


def render_maintenance(  # ruff: ignore[too-many-arguments]
    snapshot: Record | ChecksView | None,
    params: Mapping[str, list[str]],
    locale: str,
    *,
    navigation: Record | None = None,
    status: Record | None = None,
    config: Record | None = None,
    now: dt.datetime | None = None,
) -> str:
    """Render a saved consistency-check list with stable pagination.

    Duplicate or invalid query controls propagate ValueError.

    Args:
        snapshot: Validated checks index or saved observations.
        params: Parsed controls with repeated values retained.
        locale: Negotiated interface language.
        navigation: Request-specific language links and active location.
        status: Saved service state for the shared uptime footer.
        config: Source version and routine definitions.
        now: Optional clock for deterministic uptime.

    Returns:
        Complete escaped HTML with stable sorting and pagination links.

    Raises:
        LookupError: The selected check task does not exist.
        RuntimeError: Check observations are unavailable.
    """
    selection = maintenance_selection(params)
    page = _Page(locale)
    if not selection["task"].startswith("consistency_"):
        message = "Check task not found."
        raise LookupError(message)
    worklist_path = "/checks/"
    view = (
        snapshot
        if isinstance(snapshot, ChecksView)
        else ChecksView.from_snapshot(snapshot)
    )
    if view.worklists.snapshot is None:
        message = "Check data is unavailable."
        raise RuntimeError(message)
    groups = {
        group["key"]: group
        for group in consistency_groups(
            None, page.interface, worklists=view.worklists
        )
    }
    if selection["task"] not in groups:
        message = "Check task not found."
        raise LookupError(message)
    if selection["sort"] == "random" and "seed" not in selection:
        selection["seed"] = secrets.token_hex(8)
    selected = groups[selection["task"]]
    items = maintenance_filter(selected["items"], selection)
    if not selected["ordered"]:
        items = maintenance_items(
            items,
            selection["sort"],
            selection["order"],
            selection.get("seed", ""),
        )
    portion = maintenance_page(
        items,
        selection["page"],
        int(selection.get("limit", "10")),
    )
    if navigation:
        navigation = {
            **navigation,
            "languages": [
                {
                    **language,
                    "url": local_url(
                        worklist_path,
                        **selection,
                        lang=language["tag"].lower(),
                    ),
                }
                for language in navigation["languages"]
            ],
        }
    context = page.context(
        page.text("nav.checks"),
        live=True,
    )
    context.update(
        page.live_status(
            status or {},
            config or {},
            now or dt.datetime.now(dt.UTC),
        ),
    )
    coverage = coverage_status(view.worklists.snapshot, page.interface)
    coverage["updated"] = page.source_updated(coverage["observed_at"])
    context.update(
        navigation=navigation,
        worklist_path=worklist_path,
        worklist_page=portion["page"],
        worklist_pages=portion["pages"],
        worklist_total=len(items),
        selection=selection,
        consistency_findings=list(
            view.findings(portion["items"], page.interface)
        ),
        consistency_status=coverage,
        category_heading=selected["label"],
        task_choices=[
            {
                "url": local_url(
                    worklist_path,
                    **{**selection, "task": key, "page": "1"},
                ),
                "label": group["label"],
                "current": key == selection["task"],
            }
            for key, group in groups.items()
        ],
        clear_url=local_url(
            worklist_path,
            task=selection["task"],
        ),
        range_label=page.text(
            "consistency.page_range"
            if selected.get("target_type") == "project"
            else "backlog.range",
            start=portion["offset"] + 1 if items else 0,
            end=portion["offset"] + len(portion["items"]),
            count=grouped_number(len(items)),
        ),
        start=portion["offset"] + 1,
        first=local_url(
            worklist_path,
            **{**selection, "page": 1},
        )
        if portion["page"] > 1
        else None,
        previous=local_url(
            worklist_path,
            **{**selection, "page": portion["page"] - 1},
        )
        if portion["page"] > 1
        else None,
        following=local_url(
            worklist_path,
            **{**selection, "page": portion["page"] + 1},
        )
        if portion["page"] < portion["pages"]
        else None,
        last=local_url(
            worklist_path,
            **{**selection, "page": portion["pages"]},
        )
        if portion["page"] < portion["pages"]
        else None,
    )
    return _render("maintenance.html", context)


def _newsletter_edit(
    draft: Record,
    issue: Issue,
    data_through: str | None,
    label: str,
) -> Record:
    """Prepare review actions for the displayed newsletter draft.

    Args:
        draft: Newsletter page and its reviewed source text.
        issue: Managed publication issue.
        data_through: Inclusive date of the draft's saved observations.
        label: Localized editor action title.

    Returns:
        Manual editor URL and, for managed pages, the browser handoff.
    """
    title = draft["title"]
    text = draft["text"].replace("\r\n", "\n").replace("\r", "\n")
    day = dt.date.fromisoformat(data_through) if data_through else None
    reference = (
        f"{day.year}年{day.month}月{day.day}日资料" if day else "简讯资料"
    )
    summary = f"[[toolforge:aranami/newsletter/|{reference}]]"
    query = urlencode({
        "action": "edit",
        "summary": EditSummary.with_attribution(summary),
    })
    edit: Record = {
        "edit_url": f"{title_url(title)}?{query}",
        "edit_handoff": None,
    }
    suffix = draft["label"].lstrip("/")
    suffix = "" if suffix == "主頁" else suffix
    expected = f"{NEWSLETTER_ROOT}/{issue.value}"
    if suffix:
        expected += f"/{suffix}"
    if title != expected or suffix not in issue.draft_suffixes:
        return edit
    if (
        not text.strip()
        or len(text.encode("utf-8")) > 1024 * 1024
        or "\0" in text
    ):
        return edit
    action = {
        "type": "edit_newsletter",
        "title": title,
        "text": text,
        "edit_summary": EditSummary.with_attribution(summary, userscript=True),
    }
    action["id"] = sha256(encode_json(action)).hexdigest()
    edit["edit_handoff"] = editor_link({"schema": 2, "action": action}, label)
    return edit


def render_newsletter(  # ruff: ignore[too-many-arguments]
    value: Record,
    locale: str,
    *,
    status: Record | None = None,
    config: Record | None = None,
    now: dt.datetime | None = None,
    navigation: Record | None = None,
) -> str:
    """Present saved newsletter drafts by issue and data date.

    Args:
        value: Issue, reporting period, drafts, source observations,
            and optional daily draft history.
        locale: Negotiated interface language; wikitext stays Chinese.
        status: Saved monitor observations for the shared footer.
        config: Current application version for the footer.
        now: Optional server clock for observed uptime.
        navigation: Request route and language choices, when available.

    Returns:
        Escaped HTML with native issue/date selection and copy controls.
    """
    page = _Page(locale)
    context = page.context(page.text("newsletter.heading"), live=True)
    now = now or dt.datetime.now(dt.UTC)
    context.update(page.uptime(status, (config or {}).get("version"), now))
    labels = {
        "主頁": "main",
        "宣告": "announcements",
        "特優內容": "quality",
        "專題": "feature",
        "訪談": "interview",
    }
    draft_order = {label: index for index, label in enumerate(DRAFT_HEADINGS)}
    automatic = value.get("automatic_issue", value["issue"])
    previous = Issue.parse(str(automatic)).previous
    choices = value.get("issue_choices", [previous, automatic])
    history = value.get("draft_history") or {}
    issue = Issue.parse(str(value["issue"]))
    dates = sorted(history.get("dates") or [])
    data_through = history.get("selected_date") or value.get("data_through")
    drafts = [
        {
            **draft,
            "heading_id": DRAFT_HEADINGS[draft["label"].lstrip("/") or "主頁"],
            "heading": page.text(
                "newsletter.page."
                + labels[draft["label"].lstrip("/") or "主頁"],
            ),
            **_newsletter_edit(
                draft,
                issue,
                draft.get("data_through") or data_through,
                page.text("newsletter.edit_page"),
            ),
        }
        for draft in sorted(
            value["pages"],
            key=lambda draft: draft_order[
                draft["label"].lstrip("/") or "主頁"
            ],
        )
        if value["available"]
    ]
    context.update(
        introduction=escape(page.text("newsletter.intro")).format(
            newsletter=wiki_link(
                title_url("WikiProject:电子游戏/简讯"),
                page.text("newsletter.name"),
            ),
        ),
        navigation=navigation,
        available=value["available"],
        locale=page.interface.locale,
        selected_issue=value["issue"],
        archived_issue=value["issue"] not in choices,
        archive_choices=[
            {
                "value": archived,
                "current": archived == value["issue"],
                "url": local_url(
                    "/newsletter/",
                    issue=archived,
                    lang=page.interface.locale,
                ),
            }
            for archived in value.get("archive_issues", ())
        ],
        draft_history={
            "dates": dates,
            "selected": history.get("selected_date"),
            "form_date": history.get("selected_date")
            or (dates[-1] if dates else ""),
            "minimum": f"{issue.year - 1}-01-01"
            if issue.month == 1
            else issue.start.isoformat(),
            "maximum": (issue.end - dt.timedelta(days=1)).isoformat(),
            "generated": observed_time(history.get("generated_at")),
        },
        issue_choices=[
            {
                "value": choice,
                "checked": choice == value["issue"],
                "label": page.text(
                    "newsletter.choice.current"
                    if choice == automatic
                    else "newsletter.choice.previous"
                    if choice == previous
                    else "newsletter.choice.annual"
                    if str(choice).endswith("-01") and choice != value["issue"]
                    else "newsletter.choice.selected",
                ),
            }
            for choice in choices
        ],
        drafts=drafts,
        newsletter_helper=any(draft["edit_handoff"] for draft in drafts),
    )
    return _render("newsletter.html", context)


def render_enwiki_newsletter(
    archive: Archive, issue: Edition | None, locale: str, navigation: Record
) -> str:
    """Render an uploaded newsletter or its index as native HTML.

    Returns:
        Stable headings and links to the original destinations.
    """
    page = _Page(locale)
    source = "https://en.wikipedia.org/wiki/Wikipedia:WikiProject_Video_games/Newsletter/"
    simplified = page.interface.message_locale == "zh-hans"

    def label(key: str) -> str:
        """Format an issue title from its publication month.

        Returns:
            The localized month and year with the edition suffix.
        """
        month = page.interface.date(f"{key[:4]}-{key[4:6]}", month_only=True)
        return page.text("enwiki_newsletter.month", month=month)

    heading = page.text("nav.enwiki_newsletter")
    if issue:
        heading = f"{heading} · {label(issue.date)}"
    context = page.context(heading)
    context.update(
        navigation=navigation,
        archive=archive,
        issue=issue,
        source=source,
        issue_label=label,
        years={
            year: list(items)
            for year, items in groupby(
                archive.issues, key=lambda entry: entry.date[:4]
            )
        },
        text_language="zh-Hans" if simplified else "zh-Hant",
        convert=lambda value: (
            display_title(value, "zh-hans") if simplified else value
        ),
    )
    if issue:
        position = archive.issues.index(issue)
        context.update(
            previous_issue=archive.issues[position - 1] if position else None,
            next_issue=archive.issues[position + 1]
            if position + 1 < len(archive.issues)
            else None,
            credit=escape(page.text("enwiki_newsletter.credit")).format(
                model=archive.model,
                original=wiki_link(
                    f"{source}{issue.date}?oldid={issue.revision}",
                    page.text("enwiki_newsletter.original"),
                ),
                license=Markup(
                    '<a href="https://creativecommons.org/licenses/by-sa/4.0/"'
                    ' rel="license">CC BY-SA 4.0</a>'
                ),
            ),
        )
    return _render("enwiki_newsletter.html", context)


def render_about(
    config: Record | None,
    locale: str,
    *,
    status: Record | None = None,
    now: dt.datetime | None = None,
    navigation: Record | None = None,
) -> str:
    """Explain the tool and credit its sources and artwork.

    Args:
        config: Current application version.
        locale: Negotiated interface language.
        status: Saved web heartbeat for the shared footer.
        now: Optional clock for deterministic uptime.
        navigation: Request route and language choices, when available.

    Returns:
        An informative About page with a live footer uptime.
    """
    page = _Page(locale)
    context = page.context(page.text("nav.about"), live=True)
    context["navigation"] = navigation
    context.update(
        page.uptime(
            status,
            (config or {}).get("version"),
            now or dt.datetime.now(dt.UTC),
        ),
    )
    context.update(
        introduction=escape(page.text("about.intro")).format(
            name="荒波",
            wikipedia=wiki_link(
                title_url("中文维基百科"),
                page.text("about.wikipedia"),
            ),
            project=wiki_link(
                title_url("WikiProject:电子游戏"),
                page.text("about.project"),
            ),
        ),
        contact=escape(page.text("about.contact")).format(
            source=Markup(
                '<a href="https://github.com/For-Each-Next/wp-aranami">'
                "GitHub</a>",
            ),
            user=wiki_link(
                "https://zh.wikipedia.org/wiki/User_talk:For_Each_..._Next",
                "For Each ... Next",
            ),
        ),
    )
    return _render("about.html", context)


def render_attribution(  # ruff: ignore[too-many-arguments]
    path: str,
    locale: str = "zh-hant",
    navigation: Record | None = None,
    *,
    status: Record | None = None,
    config: Record | None = None,
    now: dt.datetime | None = None,
) -> str:
    """Present credits and unchanged licenses in the shared page shell.

    Args:
        path: One established public attribution or license URL.
        locale: Negotiated interface language for navigation and labels.
        navigation: Request route and language choices, when available.
        status: Saved service observations for the shared uptime footer.
        config: Application version and routine configuration.
        now: Optional clock for deterministic freshness checks.

    Returns:
        Complete HTML with original attribution and license wording.

    Raises:
        LookupError: The URL is not an authored attribution document.
    """
    documents = {
        "/assets/icons/credits.html": "content",
        "/assets/icons/maintenance/credits.html": "maintenance",
        "/codex-license.html": "codex",
        "/assets/icons/gpl-2.0.html": "gpl",
        "/assets/icons/lgpl-2.1.html": "lgpl",
    }
    if path not in documents:
        message = "Attribution document not found."
        raise LookupError(message)
    document = documents[path]
    page = _Page(locale)
    context = page.context(page.text(f"credits.title.{document}"), live=True)
    context.update(
        page.live_status(
            status or {},
            config or {},
            now or dt.datetime.now(dt.UTC),
        ),
    )
    context.update(
        navigation=navigation,
        document=document,
        document_template=f"attribution/{document}.html",
    )
    return _render("attribution.html", context)


def _dataset_cell(item: object, interface: Interface) -> Record:
    """Project a saved value for display in a preview row.

    Returns:
        A display cell with a machine-readable value for typed dates.
    """
    if isinstance(item, dt.datetime):
        day, _, time = str(item).partition(" ")
        return {
            "value": f"{interface.table_date(day)} {time}",
            "datetime": item.isoformat(),
        }
    if isinstance(item, dt.date):
        day = item.isoformat()
        return {"value": interface.table_date(day), "datetime": day}
    return {
        "value": json.dumps(item, ensure_ascii=False, default=str)
        if isinstance(item, list | dict)
        else item,
    }


def render_dataset(
    data: Record | None,
    locale: str,
    *,
    navigation: Record | None = None,
    status: Record | None = None,
    config: Record | None = None,
) -> str:
    """Present original snapshot metadata and a bounded member preview.

    Args:
        data: Validated detail facts, or none for selection help.
        locale: Selected interface language.
        navigation: Current route and language choices.
        status: Saved observations for the common page footer.
        config: Public source version and routine configuration.

    Returns:
        Escaped metadata and one page of rows without source requests.
    """
    page = _Page(locale)
    context = page.context(page.text("data.heading"), live=True)
    context.update(
        page.live_status(status or {}, config or {}, dt.datetime.now(dt.UTC)),
    )
    value = None
    if data is not None:
        manifest = cast("dict", data.get("manifest") or {})
        storage = data["storage"] or {}
        metadata = manifest.get("metadata", {})
        fields = [
            ("file", data["file"]),
            ("contract", storage.get("contract")),
            (
                "written_at",
                utc_time(storage["written_at"], seconds=True)
                if storage.get("written_at")
                else None,
            ),
            ("schema", manifest.get("schema", storage.get("schema"))),
            (
                "generation",
                manifest.get("generation", storage.get("generation")),
            ),
            ("row_count", grouped_number(data["row_count"])),
            ("column_count", grouped_number(len(data["columns"]))),
        ]
        if manifest:
            fields.extend([
                ("wiki", data["wiki"]),
                ("project", data["project"]),
                (
                    "snapshot_date",
                    page.interface.date(metadata["snapshot_date"]),
                ),
                (
                    "boundary_date",
                    page.interface.date(metadata["boundary_date"]),
                ),
                (
                    "observed_at",
                    utc_time(manifest["calculated_at"], seconds=True)
                    if manifest.get("calculated_at")
                    else None,
                ),
                ("started_at", utc_time(manifest["started_at"], seconds=True)),
                (
                    "finished_at",
                    utc_time(manifest["finished_at"], seconds=True),
                ),
                ("application_version", manifest.get("application_version")),
                ("sha256", manifest["sha256"]),
            ])
        if data.get("size_bytes") is not None:
            fields.append(("size_bytes", grouped_number(data["size_bytes"])))
        current = data.get("page", 1)
        page_count = data.get("page_count", 1)
        size = data["preview_limit"]
        offset = (current - 1) * size
        selector = data.get("requested_file", data["file"])
        filters = {"file": selector, "lang": locale}
        if size != PAGE_SIZE:
            filters["size"] = size
        value = {
            **data,
            "file": selector,
            "facts": [
                {"label": page.text(f"data.field.{key}"), "value": item}
                for key, item in fields
            ],
            "label": page.text(
                "reports.page_status",
                start=grouped_number(offset + 1 if data["rows"] else 0),
                end=grouped_number(offset + len(data["rows"])),
                total=grouped_number(data["row_count"]),
            ),
            "offset": offset,
            "page": current,
            "page_count": page_count,
            "size": size,
            "size_choices": PAGE_SIZES,
            "first": local_url(
                "/data/",
                page=1,
                **filters,
            )
            if current > 1
            else None,
            "last": local_url(
                "/data/",
                page=page_count,
                **filters,
            )
            if current < page_count
            else None,
            "previous": local_url(
                "/data/",
                page=current - 1,
                **filters,
            )
            if current > 1
            else None,
            "next": local_url(
                "/data/",
                page=current + 1,
                **filters,
            )
            if current < page_count
            else None,
            "cells": [
                [
                    _dataset_cell(row[name], page.interface)
                    for name in data["columns"]
                ]
                for row in data["rows"]
            ],
        }
    context.update(navigation=navigation, dataset=value)
    return _render("dataset.html", context)


def render_logs(  # ruff: ignore[too-many-arguments]
    data: Record,
    locale: str,
    *,
    status: Record | None = None,
    config: Record | None = None,
    now: dt.datetime | None = None,
    navigation: Record | None = None,
) -> str:
    """Render log archive links for online reading and activity filters.

    Args:
        data: Validated daily-file listing and selection.
        locale: Negotiated interface language.
        status: Saved monitor observations for the shared footer.
        config: Current source version and routine definitions.
        now: Optional clock for deterministic uptime.
        navigation: Request route and language choices.

    Returns:
        A file archive without interpreting diagnostic text.
    """
    page = _Page(locale)
    context = page.context(page.text("logs.heading"), live=True)
    context.update(navigation=navigation)
    context.update(_log_archive(data, page.interface))
    context.update(page.uptime(status, (config or {}).get("version"), now))
    return _render("logs.html", context)


def render_monitor(  # ruff: ignore[too-many-arguments]
    status: Record | None,
    locale: str,
    *,
    config: Record | None = None,
    now: dt.datetime | None = None,
    navigation: Record | None = None,
    history_page: int = 1,
    history_size: int = REPORTS_PAGE_SIZE,
    report: str | None = None,
    run_id: str | None = None,
) -> str | None:
    """Render operational status and on-wiki report activity.

    Args:
        status: Saved jobs and report executions.
        locale: Negotiated interface language.
        config: Current source version and routine definitions.
        now: Optional clock for deterministic freshness checks.
        navigation: Request route and language choices.
        history_page: One-based page of execution records.
        history_size: Maximum execution records on each page.
        report: Configured report whose saved results are requested.
        run_id: Optional retained report execution to display.

    Returns:
        The monitor, selected report details, or none when unavailable.
    """
    page = _Page(locale)
    status = status or {}
    config = config or {}
    now = now or dt.datetime.now(dt.UTC)
    options = {"lang": locale}
    if history_size != REPORTS_PAGE_SIZE:
        options["size"] = history_size
    if report is not None or run_id is not None:
        detail = report_detail_context(
            page.interface,
            status,
            (config.get("routines") or routine_configuration())["routines"],
            now,
            report=report,
            run_id=run_id,
        )
        if detail is None:
            return None
        detail["return_url"] = local_url(
            f"/monitor/#{detail['identifier']}",
            page=max(1, history_page),
            **options,
        )
        context = page.context(detail["task"], live=True)
        context.update(page.uptime(status, config.get("version"), now))
        context.update(navigation=navigation, report_detail=detail)
        return _render("monitor.html", context)
    context = page.context(page.text("nav.monitor"), live=True)
    context.update(navigation=navigation)
    context.update(
        page.live_status(
            status,
            config,
            now,
            history_page=max(1, history_page),
            history_size=history_size,
        ),
    )
    events = context["events"]
    count = context["history_total"]
    last = max(1, (count + history_size - 1) // history_size)
    offset = context["history_offset"]
    current = offset // history_size + 1
    for event in events:
        event["detail_url"] = local_url(
            "/monitor/",
            run_id=event["run_id"],
            page=current,
            **options,
        )
    context.update(
        history_pagination={
            "page": current,
            "page_count": last,
            "total": count,
            "size": history_size,
            "size_choices": REPORTS_PAGE_SIZES,
            "label": page.text(
                "reports.page_status",
                start=grouped_number(offset + 1 if count else 0),
                end=grouped_number(offset + len(events)),
                total=grouped_number(count),
            ),
            **{
                key: local_url("/monitor/", page=target, **options)
                + "#recent-events"
                if target is not None
                else None
                for key, target in (
                    ("first", 1 if current > 1 else None),
                    ("previous", current - 1 if current > 1 else None),
                    ("next", current + 1 if current < last else None),
                    ("last", last if current < last else None),
                )
            },
        },
    )
    return _render("monitor.html", context)


def _log_archive(data: Record, interface: Interface) -> Record:
    """Prepare structured activity and safe per-segment viewing links.

    Returns:
        The selected day's activity summaries and file links.
    """
    files = data.get("files", [])
    selected_date = data.get("date") or (files[0]["date"] if files else "")
    run_id = data.get("run_id")
    return {
        "archive_dates": sorted({row["date"] for row in files}, reverse=True),
        "files": [
            {
                "name": row["name"],
                "size_label": readable_size(row["size"]),
                "stream_label": interface.text(f"logs.stream_{row['stream']}"),
                "view_url": local_url(
                    "/logs/",
                    date=row["date"],
                    stream=row["stream"],
                    file=row["name"],
                ),
                "download_url": local_url(
                    "/logs/",
                    date=row["date"],
                    stream=row["stream"],
                    file=row["name"],
                    download=1,
                ),
            }
            for row in files
            if row["date"] == selected_date
        ],
        "selected_date": selected_date,
        "query": data.get("query", ""),
        "run_id": run_id or "",
        "log_availability": data.get("availability", "missing"),
        "log_truncated": data.get("truncated", False),
        "activity": [
            _activity_row(
                event, interface, selected_date, filtered=bool(run_id)
            )
            for event in data.get("events", [])
        ],
    }


def _activity_row(
    event: Record,
    interface: Interface,
    day: str,
    *,
    filtered: bool,
) -> Record:
    """Summarize one validated event.

    Returns:
        Its timestamp, affected task or target, results and run link.
    """
    kind = event["kind"]
    target = event.get("title")
    if not target:
        identifier = (
            event.get("routine")
            or event.get("task_id")
            or event.get("dataset_id")
        )
        if identifier:
            target = task_name(interface, identifier)
        elif service := event.get("service"):
            key = f"observability.service_name.{service}"
            target = interface.text(key) if key in catalog() else service
        elif stream := event.get("stream"):
            target = interface.text(f"logs.stream_{stream}")
    label = interface.text(
        f"reports.stage.{event['stage']}"
        if kind == "routine_stage"
        else f"logs.kind.{kind}",
    )
    observed = observed_time(event["time"])
    if observed["known"]:
        observed["label"] = observed["label"].split(" ", 1)[-1]
    return {
        "id": event["event_id"],
        "time": observed,
        "label": label,
        "target": target,
        "notes": _activity_notes(event, interface),
        "run_url": local_url(
            "/logs/#log-activity",
            date=day,
            run_id=event["run_id"],
            lang=interface.message_locale,
        )
        if event.get("run_id") and not filtered
        else None,
    }


def _activity_notes(event: Record, interface: Interface) -> list[str]:
    """Localize the results of one lifecycle event.

    Returns:
        Short observations and recorded counts.
    """
    kind = event["kind"]
    notes = []
    if outcome := event.get("outcome"):
        domain = (
            "publication" if kind == "publication_finished" else "execution"
        )
        notes.append(interface.text(f"observability.{domain}.{outcome}"))
        if kind == "routine_finished" and (
            outcome == "succeeded" or event.get("updated")
        ):
            notes.append(edit_summary(event.get("updated"), interface))
    if status := event.get("status"):
        notes.append(interface.text(f"logs.result.{status}"))
    for value, message in (
        ("failures", "failed_count"),
        ("deferred", "deferred_count"),
        ("dropped", "dropped_count"),
        ("tasks", "task_count"),
    ):
        if event.get(value) or (value == "tasks" and value in event):
            notes.append(interface.text(f"logs.{message}", count=event[value]))
    if event["level"] != "INFO" and not notes:
        notes.append(interface.text(f"logs.{event['level'].lower()}"))
    if event.get("dry"):
        notes.append(interface.text("logs.preview"))
    return notes


def render_error(message_key: str, locale: str) -> str:
    """Show a localized failure with working site navigation.

    Returns:
        An escaped HTML document with a localized alert.
    """
    page = _Page(locale)
    context = page.context(page.text("page.heading"))
    context["message"] = page.text(message_key)
    return _render("error.html", context)
