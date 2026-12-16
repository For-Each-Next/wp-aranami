"""Verify presentation contracts and render synthetic browser fixtures.

Run without options for the offline tests. Use ``--render-fixtures``
with a destination directory to write localized browser-check pages.
"""

# Keep unittest exceptions and expected fixture counts.
# ruff: file-ignore[magic-value-comparison]

from __future__ import annotations

import argparse
import copy
import datetime as dt
import json
import re
import sys
import tempfile
import unittest
from hashlib import sha256
from html import unescape
from http import HTTPStatus
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import polars as pl
from analysis_fixtures import saved_analysis_fixture
from starlette.testclient import TestClient
from status_fixtures import (
    active_collection_record,
    executions,
    report_card_snapshot,
    status_snapshot,
)
from test_article_badges import badge_observation
from test_consistency_presentation import consistency_snapshot
from test_dataset_viewer import dataset_fixture
from test_enwiki_articles import (
    _checkpoint_facts,  # ruff: ignore[import-private-name] - Shared directory fixture.
    save_enwiki_fixture,
)
from test_quality_history import (
    ENGLISH_ROUTE as ENGLISH_HISTORY_ROUTE,
    save_english_quality_history,
    save_quality_history_members,
)
from test_quality_resources import (
    _contributor_fixture,  # ruff: ignore[import-private-name] - Shared paging fixture.
)
from test_review_cards import read_review_times

from data.articles import enwiki_directory, quality_pages
from data.articles.quality_analysis import QUALITY_GRADES
from data.consistency import repair_identity
from shared.config import routine_configuration
from shared.deployment import resource_root
from webservice.article_badges import (
    ROUTE as BADGE_ROUTE,
    BadgeSelection,
    badge_context,
)
from webservice.browser import (
    browser_document,
    fallback_url,
    read_quality_data,
)
from webservice.consistency import ChecksView, history_selection
from webservice.enwiki_articles import ROUTE as ENWIKI_ROUTE, article_context
from webservice.pages import (
    prepare_quality_view,
    render_about,
    render_article_badges,
    render_attribution,
    render_consistency_checks,
    render_consistency_history_fragment,
    render_dashboard,
    render_dataset,
    render_discussions,
    render_enwiki_articles,
    render_error,
    render_logs,
    render_maintenance,
    render_monitor,
    render_newsletter,
    render_prepared_quality,
    render_quality_analysis,
    render_quality_history,
    render_quality_table_page,
)
from webservice.presentation import (
    Interface,
    article_extract,
    assessment_code,
    assessment_rank,
    catalog,
    duration,
    homepage_sections,
    local_url,
    maintenance_items,
    maintenance_page,
    observed_time,
    pageviews_url,
    readable_size,
    relative_date,
    relative_time,
    select_locale,
    timestamp,
    title_url,
    utc_time,
    wiki_link,
    wiki_url,
)
from webservice.quality_directory import (
    default_selection,
    encode_directory_query,
    read_directory,
)
from webservice.quality_history import page_selection as history_page_selection
from webservice.quality_history_directory import (
    read_articles as read_history_articles,
)
from webservice.server import create_app


def _fixtures() -> dict[str, object]:
    """Build saved observations with hostile text and all sections.

    Returns:
        Independent website, routine, scheduler, and source fixtures.
    """
    config = {
        "version": "2026.1130.0",
        "routines": routine_configuration(),
    }
    status = status_snapshot()
    stamp = "2026-10-18T12:00:00Z"
    article = {
        "title": "Game & Characters / 中文",
        "url": "https://zh.wikipedia.org/wiki/Game",
        "extract": "简介 <script>never execute</script> & 中文。第二句。",
        "extract_hant": "簡介 <script>never execute</script> & 中文。第二句。",
        "extract_zh": "原文遊戲与音乐\uff0c保留原始简介。",
        "views": 723,
        "rank": 1,
        "site_rank": 681,
        "assessment_class": "GA",
        "assessment_importance": "High",
        "date": "2026-10-17",
        "kind": "fa",
    }
    snapshot = {
        "schema": 2,
        "updated_at": stamp,
        "reports": {
            key: {"last_success_at": stamp}
            for key in (
                "recognized",
                "dyk",
                "pageviews",
                "news_history",
            )
        },
        "homepage": {
            "featured": [
                {
                    **article,
                    "title": "Featured game",
                    "url": title_url("Featured game"),
                }
            ],
            "good": [{**article, "title": "Good game", "kind": "ga"}],
            "upcoming": [
                {
                    **article,
                    "title": "Scheduled game",
                    "date": "2026-10-20",
                    "date_kind": "scheduled",
                },
            ],
            "dyk": [
                {
                    **article,
                    "title": f"DYK game {index}",
                    "kind": "dyk",
                    "date": "2026-10-16" if index <= 3 else "2026-10-14",
                }
                for index in range(1, 14)
            ],
            "news": [
                {
                    **article,
                    "title": f"News game {index}",
                    "kind": "news",
                    "date": "2026-10-15",
                }
                for index in range(1, 8)
            ],
            "history": [
                {**article, "title": "Historic game", "kind": "history"},
            ],
        },
        "pageviews": {
            "date": "2026-10-17",
            "limit": 10,
            "scope": "site_top_1000",
            "items": [article],
        },
        "errors": [],
    }
    return {
        "config": config,
        "status": status,
        "snapshot": snapshot,
        "article": article,
    }


def _quality_documents(
    destination: Path,
    fixture: dict,
    analysis: dict,
    locale: str,
    now: dt.datetime,
) -> dict[str, str]:
    """Write deferred resources beside the localized quality fixtures.

    Returns:
        Quality-analysis pages with production resource links.
    """
    article_metadata = analysis["analysis"]["article_metadata"]
    article_metadata["1"]["creator"] = "Author_B"
    article_metadata["2"]["creator"] = "Author_A"
    documents = {}
    resources = {}
    prefix = f"/article-list/resources/{locale}/0/current/"
    documents["quality-analysis"] = render_quality_analysis(
        analysis,
        fixture["status"],
        fixture["config"],
        locale,
        now,
        resources=resources,
        resource_prefix=prefix,
        progressive=True,
    )
    documents["quality-analysis-eager"] = render_quality_analysis(
        analysis,
        fixture["status"],
        fixture["config"],
        locale,
        now,
        resources=resources,
        resource_prefix=prefix,
    )
    resource_directory = destination / prefix.lstrip("/")
    resource_directory.mkdir(parents=True, exist_ok=True)
    for name, content in resources.items():
        (resource_directory / name).write_text(content)
    return documents


def _quality_paging_documents(
    destination: Path,
    locale: str,
) -> dict[str, str]:
    """Render the main Article List and write its paged fragments.

    Returns:
        The initial document with localized default selections.
    """
    prefix = f"/article-list/resources/{locale}/0/current/"
    model, resources = prepare_quality_view(
        _contributor_fixture(),
        None,
        None,
        locale,
        navigation={},
        resource_prefix=prefix,
    )
    path = quality_pages.path_for(
        destination / ".quality-paging",
        locale,
    )
    quality_pages.save(path, model, (), resources=resources)
    prepared = read_quality_data(model)["context"]["quality_analysis"]
    route = prepared["directory_url"]
    name = route.removeprefix(prefix)
    selection = default_selection(prepared["matrix"])
    interface = Interface(locale)
    documents = {
        "quality-paging": render_prepared_quality(
            model,
            fallback_url(),
            progressive=True,
        ),
    }
    fragments = destination / locale / "fragments" / name
    fragments.mkdir(parents=True, exist_ok=True)

    def write_fragment(view: str, size: int, page: int, **period: str) -> None:
        suffix = "-day" if period else ""
        query = encode_directory_query({
            **selection,
            **period,
            "view": view,
            "page": page,
            "size": size,
        })
        result = read_directory(path, name, locale, query, html=True)
        with browser_document(None):
            fragment = render_quality_table_page(
                result,
                route,
                interface,
                local_url("/article-list/", lang=locale),
            )
        (fragments / f"{view}-{size}-{page}{suffix}.html").write_text(
            fragment,
        )

    for view in ("articles", "authors"):
        for size, page in ((10, 1), (10, 2), (100, 1)):
            write_fragment(view, size, page)
    write_fragment("authors", 20, 1)
    for size in (10, 20, 100):
        write_fragment(
            "authors",
            size,
            1,
            contribution_from="2026-01-02",
            contribution_to="2026-01-02",
        )
    return documents


def _consistency_history_documents(
    fixture: dict,
    locale: str,
) -> dict[str, str]:
    """Render initial, adjacent, and filtered checks pages.

    Returns:
        Localized fixture pages from the same saved history.
    """
    snapshot = consistency_snapshot()
    result = snapshot["consistency"]
    [first] = result["repair_inputs"].values()
    second = {
        **first,
        "page_id": 2,
        "talk_page_id": 102,
        "title": "Talk:Game 02",
        "revision_id": 202,
    }
    second["id"] = repair_identity(second)
    result["repair_inputs"][second["id"]] = second
    result["section0_repairs"][second["id"]] = result["section0_repairs"][
        first["id"]
    ]
    for item in result["items"]:
        if item["id"] == "homepage_history:2":
            item["repair_id"] = second["id"]
        if item["id"] == "homepage_history:13":
            item["expected_field"] = "dyk2date"
    view = ChecksView.from_snapshot(snapshot)
    documents = {}
    for name, parameters in (
        ("checks-history", {"page": ["1"]}),
        ("checks-history-page2", {"page": ["2"]}),
        ("checks-history-filtered", {"issue": ["dyk"]}),
    ):
        navigation = {
            "path": "/checks/",
            "languages": [
                {
                    "label": label,
                    "tag": tag,
                    "url": "/checks/?"
                    + urlencode(
                        {**parameters, "lang": tag.lower()},
                        doseq=True,
                    )
                    + "#consistency_history",
                    "current": tag.lower() == locale,
                }
                for tag, label in (
                    ("en", "English"),
                    ("zh-Hans", "简体中文"),
                    ("zh-Hant", "繁體中文"),
                )
            ],
        }
        documents[name] = render_consistency_checks(
            snapshot,
            fixture["status"],
            fixture["config"],
            locale,
            navigation=navigation,
            parameters=parameters,
        )
        documents[f"{name}-fragment"] = render_consistency_history_fragment(
            view,
            history_selection(parameters),
            locale,
            navigation,
        )
    return documents


def _browser_discussions(snapshot: dict, now: dt.datetime) -> dict:
    """Add synthetic discussions to the dashboard and archive.

    Args:
        snapshot: Browser snapshot with the dashboard's first topic.
        now: Frozen clock for the archive boundary fixtures.

    Returns:
        A separate copy with topics across every archive group.
    """
    project_talk = title_url("WikiProject talk:电子游戏")
    for title, replied_at, participants, comments in (
        ("New topic", "2026-10-18T11:00:00Z", 1, 1),
        ("Hot topic", "2026-10-16T12:00:00Z", 3, 10),
        ("Ordinary topic", "2026-10-12T12:00:00Z", 2, 9),
    ):
        snapshot["reviews"]["discussions"].append({
            **snapshot["reviews"]["discussions"][0],
            "title": title,
            "review_url": f"{project_talk}#{title.replace(' ', '_')}",
            "started_at": replied_at
            if comments == 1
            else "2026-10-07T03:04:00Z",
            "replied_at": replied_at,
            "participant_count": participants,
            "comment_count": comments,
            "section_bytes": 540 if comments == 1 else 35_000,
            "extract": "An observed opening comment.",
            "extract_zh": "已觀察到的開場留言。",
            "extract_hant": "已觀察到的開場留言。",
        })
    discussion_snapshot = copy.deepcopy(snapshot)
    older_discussion = snapshot["reviews"]["discussions"][-1]
    snapshot["reviews"]["discussions"].extend(
        {
            **older_discussion,
            "title": f"Older discussion {index}",
            "review_url": f"{project_talk}#Older_discussion_{index}",
            "replied_at": f"2026-10-12T{index:02}:00:00Z",
        }
        for index in range(1, 9)
    )
    discussion_rows = discussion_snapshot["reviews"]["discussions"]
    for subject, grade, days in (
        ("Older featured article", "FA", 6),
        ("Newer stub article", "Stub", 1),
        ("Second-week article", "GA", 10),
        ("Third-week article", "B", 17),
        ("Fourth-week article", "C", 28),
        ("Draft:Proposed game article", "Draft", 15),
        ("Category:Video game topics", "Category", 4),
        ("Template:Video game navigation", "Template", 3),
        ("Game title disambiguation", "Disambig", 5),
        ("Game title redirect", "Redirect", 8),
    ):
        discussion_rows.append({
            **discussion_rows[0],
            "title": "Discuss " + subject,
            "subject_title": subject,
            "subject_url": title_url(subject),
            "source_title": "Talk:" + subject,
            "review_url": title_url("Talk:" + subject) + "#Topic",
            "assessment_class": grade,
            "replied_at": (now - dt.timedelta(days=days)).isoformat(),
            "started_at": (now - dt.timedelta(days=40)).isoformat(),
            "extract": "A saved opening comment about this subject.",
            "extract_zh": "关于这一页面的已保存开场留言。",
            "extract_hant": "關於這一頁面的已儲存開場留言。",
        })
    return discussion_snapshot


def _enwiki_fragments(
    destination: Path, client: TestClient, locale: str, cells: list[str]
) -> None:
    """Record actual directory replies for the browser test actions."""
    default = {"cells": cells}
    lead = {"cells": ["B:Low"], "search": "Arcade series 01"}
    authors = {
        **lead,
        "view": "authors",
        "column": 3,
        "descending": True,
        "size": 10,
        "page": 1,
    }
    queries = {
        "next": {
            **default,
            "view": "articles",
            "column": 1,
            "descending": False,
            "size": 10,
            "page": 2,
        },
        "preload": {
            **default,
            "view": "articles",
            "column": 1,
            "descending": False,
            "size": 100,
            "page": 1,
        },
        "counterpart": {
            **default,
            "view": "articles",
            "column": 8,
            "descending": False,
            "size": 10,
            "page": 1,
        },
        "lead-summary": {**lead, "view": "summary", "author_totals": False},
        "lead-articles": {
            **lead,
            "view": "articles",
            "column": 8,
            "descending": False,
            "size": 10,
            "page": 1,
        },
        "lead-authors": authors,
        "lead-day": {
            **authors,
            "contribution_from": "2026-11-17",
            "contribution_to": "2026-11-17",
        },
        "lead-chart": {
            **lead,
            "view": "chart",
            "column": 4,
            "descending": True,
            "size": 10,
            "page": 1,
            "group": "grade",
            "value": "B",
            "measured": False,
        },
        "lead-details": {"view": "article", "page_id": 1, "value": "details"},
        "lead-history": {
            "view": "article",
            "page_id": 1,
            "revision_id": 1001,
            "value": "history",
        },
    }
    directory = destination / locale / "enwiki-fragments"
    directory.mkdir(parents=True, exist_ok=True)
    manifest = {}
    route = f"{ENWIKI_ROUTE}directory/{locale}"
    for name, controls in queries.items():
        as_json = controls["view"] == "summary" or name == "lead-history"
        filename = f"{name}.{'json' if as_json else 'html'}"
        response = client.get(
            route,
            params={"q": encode_directory_query(controls)},
            headers={"Accept": "application/json" if as_json else "text/html"},
        )
        assert response.status_code == HTTPStatus.OK, (name, response.text)
        (directory / filename).write_text(response.text)
        manifest[filename] = controls
    (directory / "manifest.json").write_text(json.dumps(manifest))


def _enwiki_documents(destination: Path) -> dict[str, dict[str, str]]:
    """Render the English page and its offline directory fixtures.

    Returns:
        The shared English article-list page in each interface locale.
    """
    bundle = save_enwiki_fixture(destination)
    created = dt.datetime(2026, 11, 16, tzinfo=dt.UTC)
    lead = {
        "editor": "177",
        "name": "Arcade Lead",
        "words": 348,
        "raw_bytes": 3400,
        "bytes": 3400,
        "share": 1.0,
    }
    days = [
        {
            "editor": lead["editor"],
            "day": dt.date(2026, 11, day),
            "words": words,
            "raw_bytes": size,
        }
        for day, words, size in ((16, 300, 3000), (17, 48, 400))
    ]
    total = {"editors": 1, "words": 348, "raw_bytes": 3400, "bytes": 3400}
    _checkpoint_facts(
        destination,
        {
            "details": [(1, 1001, "街机系列", "优良", created, True)],
            "attribution": [
                (
                    1,
                    1001,
                    False,
                    [lead],
                    3400,
                    total,
                    dict.fromkeys(total, 0),
                    days,
                )
            ],
        },
    )
    facts = {
        kind: enwiki_directory.read(destination, kind)
        for kind in ("details", "prose", "credits", "attribution")
    }
    now = dt.datetime.fromisoformat(bundle.manifest["calculated_at"])
    documents = {}
    with (
        TestClient(create_app(destination)) as client,
        patch("webservice.server.dt", wraps=dt) as clock,
    ):
        clock.datetime.now.return_value = now
        for locale in ("en", "zh-hans", "zh-hant"):
            # Keep the article with a Chinese link on page one.
            view = article_context(
                bundle,
                {"column": 1, "descending": False},
                Interface(locale),
                facts,
                now=now,
            )
            navigation = {"path": ENWIKI_ROUTE}
            document = render_enwiki_articles(
                view, locale, navigation, progressive=True
            )
            cells = sorted(
                re.findall(r'name="cell" value="([^"]+)" checked', document)
            )
            assert cells
            _enwiki_fragments(destination, client, locale, cells)
            documents[locale] = {
                "enwiki-articles": document,
                "enwiki-articles-eager": render_enwiki_articles(
                    view, locale, navigation
                ),
            }
    return documents


def _badge_documents(locale: str) -> dict[str, str]:
    """Return native badge pages for paging and filter checks."""
    observation = badge_observation()
    return {
        name: render_article_badges(
            badge_context(
                observation,
                selection,
                Interface(locale),
            ),
            locale,
            {"path": BADGE_ROUTE},
        )
        for name, selection in [
            ("article-badges", BadgeSelection()),
            ("article-badges2", BadgeSelection(page=2)),
            ("article-badges20", BadgeSelection(size=20)),
            ("article-badges100", BadgeSelection(size=100)),
            (
                "article-badges-empty",
                BadgeSelection(badges=(), editions=(), zh_status=()),
            ),
        ]
    }


def _quality_history_document(
    locale: str, runtime: Path, filters: dict[str, list[str]] | None = None
) -> str:
    """Render quarterly totals and annual recognition counts.

    Returns:
        A localized native document for the browser audit.
    """
    quality_history = {
        "annual": [
            {
                "year": year,
                "active": {
                    grade: {"FA": 4, "FL": 2, "AL": 1, "GA": 5}.get(grade, 0)
                    if year == 2026
                    else int(grade == "FA")
                    for grade in QUALITY_GRADES
                },
                "withdrawn": {
                    grade: int(grade == "Bplus" and year == 2026)
                    for grade in QUALITY_GRADES
                },
                "recognitions": {
                    grade: {"FA": 3, "FL": 2, "AL": 1, "GA": 5}.get(grade, 0)
                    if year == 2026
                    else int(grade == "FA")
                    for grade in QUALITY_GRADES
                },
            }
            for year in (2025, 2026)
        ],
        "quarterly": [
            {
                "date": f"{year}-{end}",
                "active": {
                    grade: {
                        "FA": (1, 2, 3, 4),
                        "FL": (0, 1, 1, 2),
                        "AL": (0, 0, 0, 1),
                        "GA": (2, 3, 8, 5),
                    }.get(grade, (0, 0, 0, 0))[quarter]
                    if year == 2026
                    else int(grade == "FA")
                    for grade in QUALITY_GRADES
                },
            }
            for year in (2025, 2026)
            for quarter, end in enumerate(("03-31", "06-30", "09-30", "12-31"))
        ],
        "events": [
            {
                "page_id": 109,
                "title": "Withdrawn game",
                "date": "2026-08-13",
                "action": "removed",
                "grade": "GA",
                "revision_id": 95405188,
            },
            {
                "page_id": 110,
                "title": "Recognized game",
                "date": "2026-01-03",
                "action": "added",
                "grade": "FL",
                "revision_id": 95405189,
            },
            {
                "page_id": 110,
                "title": "Recognized game",
                "date": "2025-01-03",
                "action": "added",
                "grade": "GA",
                "revision_id": 95405189,
            },
        ],
    }
    return render_quality_history(
        quality_history,
        history_page_selection(filters or {}),
        locale,
        {
            "path": "/quality-history/",
            "languages": [
                {
                    "url": local_url("/quality-history/", lang=language),
                    "tag": Interface(language).language_tag,
                    "label": label,
                    "current": language == locale,
                }
                for language, label in (
                    ("en", "English"),
                    ("zh-hans", "简体中文"),
                    ("zh-hant", "繁體中文"),
                )
            ],
        },
        articles=read_history_articles(
            runtime, wiki="zhwiki", today=dt.date(2026, 11, 20)
        ),
    )


def _native_article_documents(destination: Path) -> dict[str, dict[str, str]]:
    """Build the native article and quality history browser fixtures.

    Returns:
        Documents by interface language and fixture name.
    """
    runtime = destination / ".quality-history-runtime"
    save_quality_history_members(runtime)
    save_english_quality_history(runtime)
    client = TestClient(create_app(runtime))
    date_filters = {
        "grade": ["FL", "GA"],
        "view": ["added", "removed"],
        "date_from": ["2026-01-03"],
        "date_to": ["2026-08-13"],
    }
    selections = {
        "quality-history": {},
        "quality-history-article": {"sort": ["article"], "order": ["asc"]},
        "quality-history-filtered": date_filters,
        "quality-history-empty": {
            "grade": ["FL", "GA"],
            "view": ["added", "removed"],
            "date_from": ["2027-01-01"],
        },
        "quality-history-list-filtered": {
            **date_filters,
            "title": ["Arcade"],
            "workgroup": ["pokemon"],
        },
    }
    return {
        locale: documents
        | {
            name: _quality_history_document(locale, runtime, filters)
            for name, filters in selections.items()
        }
        | {
            name: client.get(
                ENGLISH_HISTORY_ROUTE,
                params={"lang": locale, **filters},
            ).text
            for name, filters in (
                ("quality-history-enwiki", {}),
                (
                    "quality-history-enwiki-filtered",
                    {
                        "title": "^Arcade Quest$",
                        "case_sensitive": "1",
                        "regex": "1",
                    },
                ),
            )
        }
        for locale, documents in _enwiki_documents(destination).items()
    }


def _browser_project_alerts() -> dict[str, object]:
    """Build current and legacy project activity data for browser tests.

    Returns:
        Saved maintenance alerts with source links and observed counts.
    """
    game_alert = {
        "page_id": 109,
        "title": "Game & Characters / 中文",
        "url": "https://zh.wikipedia.org/wiki/Game",
    }
    deletion_log = title_url("Wikipedia:頁面存廢討論/記錄/2026/10/16")
    earlier_log = title_url("Wikipedia:頁面存廢討論/記錄/2026/10/08")
    split_target = "我的世界\uff1a基岩版"
    return {
        "closed_items": [
            {
                "page_id": 113,
                "title": "Platform game",
                "url": title_url("Platform game"),
                "kind": "afd",
                "started_at": "2026-10-08T06:00:00Z",
                "closed_at": "2026-10-16T18:00:00Z",
                "result": "kept",
                "relisted": True,
                "discussion_kind": "discussion",
                "discussion_url": f"{earlier_log}#Platform_game",
                "source_url": "https://zh.wikipedia.org/w/index.php?oldid=45#Platform_game",
                "source_revision_id": 45,
            },
        ],
        "items": [
            {
                **game_alert,
                "kind": "rfc",
                "discussion_url": "https://zh.wikipedia.org/wiki/Talk:Game",
            },
            {**game_alert, "kind": "substub"},
            {**game_alert, "kind": "notability"},
            {
                "page_id": 114,
                "title": "Category:Games",
                "url": title_url("Category:Games"),
                "kind": "cfd",
                "started_on": "2026-10-16",
                "discussion_kind": "discussion",
                "discussion_url": f"{deletion_log}#Category:Games",
            },
            {
                "page_id": 115,
                "title": "Template:Game list",
                "url": title_url("Template:Game list"),
                "kind": "tfd",
                "started_on": "2026-10-08",
                "discussion_kind": "discussion",
                "discussion_url": f"{earlier_log}#Template:Game_list",
            },
            {
                "page_id": 110,
                "title": "Arcade combat game",
                "url": title_url("Arcade combat game"),
                "kind": "afd",
                "started_at": "2026-10-08T04:00:00Z",
                "nominator": "ArcadeNominator",
                "discussion_kind": "discussion",
                "discussion_url": f"{earlier_log}#Arcade_combat_game",
                "participant_count": 3,
                "relisted": True,
                "delete_count": 1,
                "keep_count": 2,
            },
            {
                **game_alert,
                "kind": "afd",
                "started_at": "2026-10-16T08:00:00Z",
                "nominator": "DeletionNominator",
                "discussion_kind": "discussion",
                "discussion_url": f"{deletion_log}#Game",
                "source_url": "https://zh.wikipedia.org/w/index.php?oldid=42",
                "source_revision_id": 42,
                "reason": (
                    "提名者指出條目版本晚於同名草稿 <draft> & 原文。"
                    "兩者由同一位編者建立。部分段落的翻譯仍待改進。"
                    "提名者建議先在草稿中完善內容與參考來源。"
                    "修訂內容符合條目品質方針後再提請審閱。"
                ),
                "participant_count": 0,
                "delete_count": 0,
                "keep_count": 0,
            },
            {
                **game_alert,
                "kind": "merge",
                "started_on": "2026-10-14",
                "nominator": "MergeEditor",
                "reason": "無法滿足收錄標準。",
                "discussion_kind": "discussion",
                "discussion_url": f"{title_url('Talk:Music game')}#合併建議",
                "targets": [
                    {
                        "title": "Music game",
                        "url": title_url("Music game"),
                        "direction": "to",
                    },
                ],
            },
            {
                "page_id": 111,
                "title": "Draft:阿神",
                "url": title_url("Draft:阿神"),
                "kind": "merge",
                "started_at": "2026-08-11T01:16:20Z",
                "nominator": "張阿瓜",
                "opening_kind": "tag",
                "source_url": "https://zh.wikipedia.org/w/index.php?oldid=43",
                "source_revision_id": 43,
                "discussion_kind": "talk",
                "discussion_url": title_url("Draft talk:阿神"),
                "targets": [
                    {
                        "title": "阿神",
                        "url": title_url("阿神"),
                        "direction": "to",
                    },
                ],
            },
            {
                **game_alert,
                "kind": "split",
                "started_on": "2026-09",
                "discussion_kind": "discussion",
                "discussion_url": f"{title_url('Talk:Game')}#拆分建議",
                "targets": [
                    {
                        "title": "Game character list",
                        "url": title_url("Game character list"),
                        "direction": "to",
                    },
                ],
            },
            {
                "page_id": 112,
                "title": "我的世界",
                "url": f"{title_url('我的世界')}#{quote('基岩版')}",
                "kind": "split",
                "started_at": "2023-12-10T04:00:00Z",
                "nominator": "Kunjinkao",
                "opening_kind": "tag",
                "source_url": "https://zh.wikipedia.org/w/index.php?oldid=44",
                "source_revision_id": 44,
                "discussion_kind": "talk",
                "discussion_url": title_url("Talk:我的世界"),
                "targets": [
                    {
                        "title": split_target,
                        "url": title_url(split_target),
                        "direction": "to",
                    },
                ],
            },
            {
                "page_id": 116,
                "title": "Game composer",
                "url": title_url("Game composer"),
                "kind": "itnc",
                "started_on": "2026-10-08",
                "candidate_status": "posted",
                "recent_death": True,
                "discussion_kind": "discussion",
                "discussion_url": (
                    title_url("Wikipedia:新闻动态候选") + "#RD:_Game_composer"
                ),
                "source_url": (
                    title_url("Special:PermanentLink/46")
                    + "#RD:_Game_composer"
                ),
                "source_revision_id": 46,
            },
        ],
    }


def write_interface_fixtures(
    destination: Path,
    *,
    suffix: str = ".html",
) -> None:
    """Write localized synthetic pages for offline browser verification.

    The disposable output includes every review type and hostile or long
    text. It contains no runtime data and performs no external requests.

    Args:
        destination: Directory receiving localized browser-check pages.
        suffix: Filename suffix for native or browser documents.
    """
    fixture = _fixtures()
    fixture["status"] = report_card_snapshot()
    for index, run in enumerate(executions(25).values(), start=1000):
        run["run_id"] = f"{index:032x}"
        fixture["status"]["executions"][run["run_id"]] = run
    for index, task_id in enumerate(("website", "project-data"), start=2000):
        run = active_collection_record(task_id, index)
        run["progress"]["source"]["target"] = (
            "CurrentWebsiteSourceWithLongUnbrokenIdentifier" * 4
        )
        run["progress"]["source"]["references"][0]["value"] = run["progress"][
            "source"
        ]["target"]
        fixture["status"]["executions"][run["run_id"]] = run
    fixture["config"]["routines"] = routine_configuration()
    fixture["status"]["services"]["web"] = {
        **fixture["status"]["services"]["scheduler"],
        "service_id": "web",
        "schedules": {"routines": {}, "collections": {}},
    }
    snapshot = fixture["snapshot"]
    snapshot["consistency"] = consistency_snapshot()["consistency"]
    snapshot["consistency"]["items"] = snapshot["consistency"]["items"][:2]
    article = snapshot["pageviews"]["items"][0]
    article.update(
        title="LongUnbrokenArticleIdentifier" * 7,
        assessment_class=None,
        assessment_importance="unrecognized value",
        extract="A longer source introduction with context. " * 20,
        extract_zh="保留中文源文与标点的简介。" * 30,
        extract_hant="保留中文來源與標點的簡介。" * 30,
    )
    snapshot["pageviews"]["items"].extend(
        {
            **article,
            "title": "Good game" if rank == 2 else f"Popular game {rank}",
            "rank": rank,
            "extract": "An introduction to this popular article.",
            "extract_zh": "热门条目的简介。",
            "extract_hant": "熱門條目的簡介。",
        }
        for rank in range(2, 7)
    )
    snapshot["pageviews"]["previous_month"] = "2026-09"
    snapshot["pageviews"]["items"][0] = {
        **article,
        "creation_month": "2015-03",
        "monthly": {"date": "2026-09", "views": 17_221, "site_rank": 92},
        "yearly": {"date": "2025", "views": 683_228, "site_rank": 14},
    }
    snapshot["reports"]["reviews"] = {
        "last_success_at": "2026-10-18T12:00:00Z",
    }
    snapshot["reviews"] = {
        "items": [
            {
                **article,
                "title": f"Review {kind.upper()} game",
                "review_type": kind,
                "review_url": (
                    f"https://zh.wikipedia.org/wiki/Talk:Game#Review_{kind}"
                ),
                "started_at": {
                    "fac": "2026-06-08T12:00:00Z",
                    "flc": "2024-08-18T12:00:00Z",
                    "gan": "2026-10-14T12:00:00Z",
                    "bpan": "2026-10-18T09:00:00Z",
                    "pr": "2026-10-18T11:30:00Z",
                }.get(kind, "2026-10-07T03:04:00Z"),
                "replied_at": None
                if kind == "fac"
                else "2026-10-18T10:00:00Z",
                "participant_count": 1 if kind == "fac" else 3,
                "comment_count": 1 if kind == "fac" else 5,
                "section_bytes": 35_000 if kind == "fac" else 1000,
                "nominator": {
                    "fac": "OpeningEditor",
                    "dykc": "NominationEditor",
                }.get(kind),
                **(
                    {
                        "latest_comment_at": "2026-06-08T12:00:00Z",
                        "latest_comment_by": "OpeningEditor",
                        "latest_comment_url": "https://zh.wikipedia.org/wiki/Talk:Game#c-Solo",
                    }
                    if kind == "fac"
                    else {}
                ),
                "extract": "An article introduction for this review.",
                "extract_zh": "用于评审卡片的条目简介。",
                "extract_hant": "用於評審卡片的條目簡介。",
            }
            for kind in (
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
        ],
    }
    snapshot["reviews"]["discussions"] = [
        {
            "title": "LongUnbrokenDiscussionTopicIdentifier" * 5
            + "討論專題來源列表",
            "url": "https://zh.wikipedia.org/wiki/WikiProject_talk:电子游戏#Sources",
            "review_url": "https://zh.wikipedia.org/wiki/WikiProject_talk:电子游戏#Sources",
            "review_type": "discussion",
            "subject_title": "WikiProject:电子游戏",
            "subject_url": "https://zh.wikipedia.org/wiki/WikiProject:电子游戏",
            "assessment_class": "Project",
            "assessment_importance": "NA",
            "section_bytes": 35_000,
            "source_title": "WikiProject talk:电子游戏/"
            + "LongSourcePageIdentifier" * 5,
            "source_revision": 95405188,
            "started_at": "2026-10-17T03:04:00Z",
            "replied_at": "2026-10-18T10:00:00Z",
            "nominator": "LongOpeningEditorIdentifier" * 5,
            "replied_by": "LongLatestCommentAuthorIdentifier" * 5,
            "replied_url": "https://zh.wikipedia.org/wiki/WikiProject_talk:电子游戏#c-Latest-20261018100000",
            "participant_count": 12,
            "comment_count": 31,
            "extract": (
                "An opening discussion about improving the project's "
                "reliable-source list. This saved excerpt ends before "
                "later replies…"
            ),
            "extract_zh": (
                "我们需要完善专题的可靠来源列表\uff0c"
                "先整理当前仍然适用的出版物和编辑标准。"
                "讨论也包括新来源的审核方法\uff0c"
                "以及如何记录适用范围和限制…"
            ),
            "extract_hant": (
                "我們需要完善專題的可靠來源列表\uff0c"
                "先整理目前仍然適用的出版物和編輯標準。"
                "討論也包括新來源的審核方法\uff0c"
                "以及如何記錄適用範圍和限制…"
            ),
        },
    ]
    fixture["status"]["publications"]["target"]["title"] = (
        "WikiProject:电子游戏/" + "LongReportIdentifier" * 9
    )
    now = dt.datetime(2026, 10, 18, 12, 0, tzinfo=dt.UTC)
    discussion_snapshot = _browser_discussions(snapshot, now)
    snapshot["reports"]["project_alerts"] = {
        "last_success_at": "2026-10-17T11:00:00Z",
    }
    snapshot["project_alerts"] = _browser_project_alerts()
    events = [
        {
            "schema": 1,
            "kind": "routine_finished",
            "time": "2026-10-18T12:00:02Z",
            "routine": "pageviews",
            "dry": False,
            "outcome": "succeeded",
            "updated": 1,
            "duration_seconds": 73.7,
        },
        {
            "schema": 1,
            "kind": "routine_finished",
            "time": "2026-10-18T11:00:02Z",
            "routine": "pageviews",
            "dry": False,
            "outcome": "failed",
            "updated": None,
            "duration_seconds": 6.83,
        },
    ]
    logs = {
        "availability": "available",
        "files": [
            {
                "date": "2026-10-18",
                "name": "20261018.000.log",
                "stream": "diagnostics",
                "size": 1024,
            },
        ],
        "date": "2026-10-18",
        "events": events,
        "dates": ["2026-10-18"],
        "query": "",
    }
    for index, event in enumerate(events):
        event.update(
            event_id=f"{index:032x}",
            boot_id="1" * 32,
            run_id=f"{index:032x}",
            parent_run_id=None,
            attempt_id=None,
            level="INFO",
        )
    stored = destination / "data/parsed/assessments/zhwiki/Video games"
    stored.mkdir(parents=True, exist_ok=True)
    pl.DataFrame({
        "page_id": [1],
        "pa_class": ["GA"],
        "pa_importance": ["Mid"],
    }).write_parquet(stored / "assessments-20260808.parquet")
    analysis = saved_analysis_fixture(
        now,
        runtime=destination / ".quality-chart-runtime",
    )
    analysis["analysis"]["assessment_comparison"] = {
        "available": True,
        "category_observed_at": now.isoformat(),
        "pageassessments_observed_at": now.isoformat(),
        "rows": [
            {
                "page_id": 1,
                "title": analysis["analysis"]["selection"]["articles"][0][
                    "title"
                ],
                "category_grades": ["GA"],
                "pageassessments_grade": "FA",
                "kind": "grade_mismatch",
            },
        ],
    }
    newsletter_charts = destination / "newsletter/charts"
    newsletter_charts.mkdir(parents=True, exist_ok=True)
    (newsletter_charts / "fixture.png").write_bytes(
        (
            resource_root("webservice")
            / "public_html/assets/images/favicon.png"
        ).read_bytes(),
    )
    newsletter_chart = {
        "url": "/newsletter/charts/fixture.png",
        "source_url": "/newsletter/charts/fixture.py",
        "file_page_url": "/newsletter/charts/fixture.wikitext",
        "filename": "fixture 2026-11-22.png",
        "data_through": "2026-11-22",
        "language": "zh-cn",
        "label": "简体中文",
        "caption": "Chart 1 (zh-CN)",
        "title": "Annual chart preview",
    }
    native_articles = (
        _native_article_documents(destination) if suffix == ".html" else {}
    )
    for locale in ("en", "zh-hans", "zh-hant"):
        directory = destination / locale
        directory.mkdir(parents=True, exist_ok=True)
        documents = {
            **_quality_documents(
                destination,
                fixture,
                analysis,
                locale,
                now,
            ),
            **_quality_paging_documents(destination, locale),
            "home": render_dashboard(
                snapshot,
                fixture["status"],
                fixture["config"],
                locale,
                now,
                article_counts={"total": 17820, "high_quality": 1093},
            ),
            "discussions": render_discussions(
                discussion_snapshot,
                fixture["status"],
                fixture["config"],
                locale,
                now,
            ),
            "checks": render_consistency_checks(
                snapshot,
                fixture["status"],
                fixture["config"],
                locale,
            ),
            **_consistency_history_documents(fixture, locale),
            "consistency": render_maintenance(
                consistency_snapshot(),
                {"task": ["consistency_history"]},
                locale,
            ),
            "consistency-filtered": render_maintenance(
                consistency_snapshot(),
                {"task": ["consistency_history"], "q": ["No fixture matches"]},
                locale,
            ),
            "quarterly": render_maintenance(
                consistency_snapshot(),
                {"task": ["consistency_quarterly"]},
                locale,
            ),
            "monitor": render_monitor(
                fixture["status"],
                locale,
                config=fixture["config"],
                now=now,
            ),
            "monitor2": render_monitor(
                fixture["status"],
                locale,
                config=fixture["config"],
                now=now,
                history_page=2,
            ),
            "monitor-report": render_monitor(
                fixture["status"],
                locale,
                config=fixture["config"],
                now=now,
                report="pageviews",
            ),
            "monitor-run": render_monitor(
                fixture["status"],
                locale,
                config=fixture["config"],
                now=now,
                run_id="0" * 32,
            ),
            "logs": render_logs(
                logs,
                locale,
                status=fixture["status"],
                config=fixture["config"],
                now=now,
            ),
            "logs-filtered": render_logs(
                {**logs, "query": "No fixture matches", "events": []},
                locale,
                status=fixture["status"],
                config=fixture["config"],
                now=now,
            ),
            "dataset": render_dataset(
                dataset_fixture(),
                locale,
                status=fixture["status"],
                config=fixture["config"],
            ),
            "dataset2": render_dataset(
                {**dataset_fixture(), "page": 2},
                locale,
                status=fixture["status"],
                config=fixture["config"],
            ),
            "about": render_about(
                fixture["config"],
                locale,
                status=fixture["status"],
                now=now,
            ),
            "error": render_error("page.not_found", locale),
            "newsletter": render_newsletter(
                {
                    "issue": "2027-01",
                    "available": True,
                    "draft_history": {
                        "dates": [
                            "2026-01-01",
                            "2026-02-28",
                            "2026-10-29",
                            "2026-10-30",
                        ],
                        "selected_date": "2026-10-30",
                        "generated_at": "2026-10-31T00:04:05+00:00",
                    },
                    "pages": [
                        {
                            "title": "WikiProject:電子遊戲/簡訊/2027-01"
                            + suffix,
                            "url": "https://zh.wikipedia.org/wiki/Fixture",
                            "label": suffix.lstrip("/") or "主頁",
                            "text": "\n{{模板|標題}}\r\n"
                            + "長條目名稱" * 100
                            + "\n</textarea><script>literal</script>\n",
                            "charts": [newsletter_chart]
                            if suffix == "/專題"
                            else [],
                        }
                        for suffix in ("", "/特優內容", "/宣告", "/專題")
                    ],
                },
                locale,
            ),
        }
        if suffix == ".html":
            documents.update(
                native_articles[locale] | _badge_documents(locale)
            )
        for surface, path in {
            "contentcredits": "/assets/icons/credits.html",
            "maintenancecredits": "/assets/icons/maintenance/credits.html",
            "codex": "/codex-license.html",
            "gpl": "/assets/icons/gpl-2.0.html",
            "lgpl": "/assets/icons/lgpl-2.1.html",
        }.items():
            documents[surface] = render_attribution(
                path,
                locale,
                status=fixture["status"],
                config=fixture["config"],
                now=now,
            )
        for surface, document in documents.items():
            (directory / f"{surface}{suffix}").write_text(document)


class ReviewPresentationTests(unittest.TestCase):
    """Render review cards from saved observations in every language."""

    def setUp(self) -> None:
        """Create saved observations and a deterministic clock."""
        self.data = _fixtures()
        self.now = dt.datetime(2026, 10, 18, 12, 0, 30, tzinfo=dt.UTC)
        self.en = Interface("en")

    def test_voting_status_uses_deadline_and_observed_result(self) -> None:
        """Separate elapsed voting time from observed outcomes."""
        snapshot = self.data["snapshot"]
        future = (self.now + dt.timedelta(seconds=1)).isoformat()
        for kind in ("dykc", "gan", "fac", "flc"):
            for result, ends, expected in (
                (None, future, None),
                (None, self.now.isoformat(), "ended"),
                ("passed", future, "passed"),
                ("failed", future, "failed"),
                ("ended", future, "ended"),
                (None, None, None),
            ):
                snapshot["reviews"] = {
                    "items": [
                        {
                            **self.data["article"],
                            "review_type": kind,
                            "review_url": "https://zh.wikipedia.org/wiki/Review#Game",
                            "started_at": (
                                self.now - dt.timedelta(days=1)
                            ).isoformat(),
                            "ends_at": ends,
                            "result": result,
                        },
                    ],
                }
                for locale in ("en", "zh-hans", "zh-hant"):
                    with self.subTest(
                        kind=kind,
                        result=result,
                        ends=ends,
                        locale=locale,
                    ):
                        rendered = render_dashboard(
                            snapshot,
                            {},
                            {},
                            locale,
                            self.now,
                        )
                        interface = Interface(locale)
                        label = interface.text(f"reviews.{kind}")
                        if expected is None:
                            assert (
                                'href="https://zh.wikipedia.org/wiki/Review#Game">'
                                f"{label}</a>"
                            ) in rendered
                            assert 'class="cdx-info-chip ' not in rendered
                            continue
                        status = interface.text(f"reviews.{expected}")
                        assert f">{status}</span>" in rendered
                        assert (
                            'href="https://zh.wikipedia.org/wiki/Review#Game" '
                            f'title="{label} · {status}" '
                            f'aria-label="{label} · {status}">{label}</a>'
                        ) in rendered

    def test_times_omit_zone_labels_and_keep_source_instants(self) -> None:
        """Convert offset observations and preserve machine instants."""
        source = "2026-10-18T16:00:07+08:00"
        snapshot = self.data["snapshot"]
        snapshot["reviews"] = {
            "items": [
                {
                    **self.data["article"],
                    "review_type": "acc",
                    "review_url": "https://zh.wikipedia.org/wiki/Talk:Game",
                    "started_at": source,
                },
            ],
        }
        for locale in ("en", "zh-hans", "zh-hant"):
            with self.subTest(locale=locale):
                dashboard = render_dashboard(
                    snapshot,
                    self.data["status"],
                    self.data["config"],
                    locale,
                    self.now,
                )
                instant, detail, _ = read_review_times(dashboard)[0]
                assert instant == source
                assert "2026-10-18 08:00" in detail
                assert "2026-10-18 08:00:" not in detail
                documents = (
                    dashboard,
                    render_about(
                        self.data["config"],
                        locale,
                        status=self.data["status"],
                        now=self.now,
                    ),
                    render_monitor(
                        self.data["status"],
                        locale,
                        config=self.data["config"],
                        now=self.now,
                    ),
                )
                for document in documents:
                    visible = unescape(re.sub(r"<[^>]+>", "", document))
                    assert (
                        "UTC" not in visible
                        or 'id="recent-events"' in document
                    )
                    assert all(
                        "UTC" not in title
                        for title in re.findall(r'title="([^"]+)"', document)
                    )

    def test_review_cards_precede_highlights_in_every_language(self) -> None:
        """Show localized review cards with observed durations."""
        snapshot = self.data["snapshot"]
        snapshot["reports"]["reviews"] = {
            "last_success_at": "2026-10-18T12:00:00Z",
        }
        kinds = (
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
        snapshot["reviews"] = {
            "items": [
                {
                    **self.data["article"],
                    "title": f"Review {index} <&>",
                    "review_type": kind,
                    "review_url": f"https://zh.wikipedia.org/wiki/Talk:Game#Review_{index}",
                    "started_at": "2026-10-07T03:04:00Z"
                    if index == 0
                    else "2026-10-18T10:00:00Z"
                    if index == 1
                    else None,
                    "replied_at": "2026-10-16T12:00:30Z"
                    if index == 0
                    else "2026-10-18T10:00:00Z"
                    if index == 1
                    else None,
                }
                for index, kind in enumerate(kinds)
            ],
        }
        for locale in ("en", "zh-hans", "zh-hant", "zh"):
            with self.subTest(locale=locale):
                interface = Interface(locale)
                rendered = render_dashboard(snapshot, {}, {}, locale, self.now)
                assert rendered.index('id="reviews-heading"') < rendered.index(
                    'id="homepage-pageviews"',
                )
                section = rendered.split('id="reviews"', 1)[1].split(
                    "</section>",
                    1,
                )[0]
                assert (
                    '<h2 id="reviews-heading">'
                    f"{interface.text('reviews.heading')}</h2>" in section
                )
                assert section.count('class="article-card"') == 9
                assert '<ul class="reader-list" role="list">' in section
                for index, kind in enumerate(kinds):
                    row = section.split(
                        f'id="article-reviews-{index + 1}"',
                        1,
                    )[1].split("</article>", 1)[0]
                    heading, context = row.split("</h3>", 1)
                    assert f"Review {index} &lt;&amp;&gt;</a>" in heading
                    assert (
                        f'href="https://zh.wikipedia.org/wiki/Talk:Game#Review_{index}"'
                        in context
                    )
                    assert (
                        f">{interface.text(f'reviews.{kind}')}</a>" in context
                    )
                assert section.count('<ul class="reader-metadata"') == len(
                    kinds
                )
                assert "<img" not in section
                assert 'class="cdx-info-chip ' not in section
                assert (
                    '<span class="section-updated">'
                    f"{interface.text('page.updated')} "
                    '<time datetime="2026-10-18T12:00:00Z">'
                    "2026-10-18 12:00</time>"
                ) in section
                assert "highlights" not in section
                review_times = read_review_times(section)
                assert [
                    (value, elapsed) for value, _, elapsed in review_times
                ] == [
                    (
                        "2026-10-07T03:04:00Z",
                        interface.text("reviews.age_days", count=11),
                    ),
                    (
                        "2026-10-16T12:00:30Z",
                        interface.text("reviews.age_days", count=2),
                    ),
                    (
                        "2026-10-18T10:00:00Z",
                        interface.text("reviews.age_hours", count=2),
                    ),
                    (
                        "2026-10-18T10:00:00Z",
                        interface.text("reviews.age_hours", count=2),
                    ),
                ]
                for value, tooltip, _ in review_times:
                    assert utc_time(value) in tooltip
                    assert utc_time(value, seconds=True) not in tooltip
                assert "Review 0 &lt;&amp;&gt;" in section
                if locale != "zh":
                    assert (
                        "&lt;script&gt;never execute&lt;/script&gt;" in section
                    )
                assert "#Review_0" in section
                assert 'data-assessment="class"' not in rendered
                assert 'data-assessment="importance"' not in rendered
                assert 'href="#reviews"' in rendered

    def test_review_reply_boundaries_and_missing_observations(self) -> None:
        """Keep reply age units and tooltips tied to saved replies."""
        row = {
            **self.data["article"],
            "review_type": "fac",
            "review_url": "https://zh.wikipedia.org/wiki/Talk:Game#Review",
            "started_at": "2026-10-07T03:04:00Z",
        }
        snapshot = self.data["snapshot"]
        snapshot["reviews"] = {"items": [row]}
        for locale in ("en", "zh-hans", "zh-hant", "zh"):
            interface = Interface(locale)
            for hours in (-1, 0, 23, 24, 48, None):
                with self.subTest(locale=locale, hours=hours):
                    if hours is None:
                        row.pop("replied_at", None)
                    else:
                        row["replied_at"] = (
                            self.now - dt.timedelta(hours=hours)
                        ).isoformat()
                    rendered = render_dashboard(
                        snapshot,
                        {},
                        {},
                        locale,
                        self.now,
                    )
                    section = rendered.split('id="reviews"', 1)[1].split(
                        "</section>",
                        1,
                    )[0]
                    if hours is None or hours < 0:
                        assert section.count("<time") == 1
                        continue
                    assert section.count("<time") == 2
                    compact = interface.text(
                        "reviews.age_days"
                        if hours >= 24
                        else "reviews.age_hours"
                        if hours
                        else "reviews.age_just_now",
                        count=hours // 24 if hours >= 24 else hours,
                    )
                    tooltip = interface.text(
                        "reviews.replied_time",
                        event=relative_time(
                            row["replied_at"],
                            interface,
                            self.now,
                            detailed=True,
                            include_weeks=False,
                        ),
                        time=utc_time(row["replied_at"]),
                    )
                    assert read_review_times(section)[-1] == (
                        row["replied_at"],
                        tooltip,
                        compact,
                    )

    def test_review_months_and_metadata_labels(self) -> None:
        """Expose visible event labels and localized review metadata."""
        snapshot = self.data["snapshot"]
        snapshot["reviews"] = {
            "items": [
                {
                    **self.data["article"],
                    "review_type": "acc",
                    "review_url": "https://zh.wikipedia.org/wiki/Talk:Game#Review",
                    "started_at": "2026-02-05T14:15:00Z",
                    "replied_at": "2026-10-17T11:30:00Z",
                    "participant_count": 3,
                    "section_bytes": 67_000,
                },
            ],
        }
        for locale in ("en", "zh-hans", "zh-hant"):
            with self.subTest(locale=locale):
                interface = Interface(locale)
                output = render_dashboard(snapshot, {}, {}, locale, self.now)
                label = interface.text("reviews.acc")
                assert f">{label}</a>" in output
                assert interface.text("reviews.age_months", count=8) in output
                assert interface.text("reviews.age_days", count=1) in output
                metadata = re.search(
                    r'<ul class="reader-metadata" role="list">'
                    r"(.*?)</ul>",
                    output,
                    re.DOTALL,
                )
                assert metadata is not None
                items = re.findall(
                    r"<li\b[^>]*>(.*?)</li>",
                    metadata[1],
                    re.DOTALL,
                )
                assert len(items) == 5
                assert "#Review" in items[0]
                started, replied = read_review_times(metadata[1])
                assert started[2] == interface.text(
                    "reviews.age_months", count=8
                )
                assert replied[2] == interface.text(
                    "reviews.age_days", count=1
                )
                assert items[3] == interface.text(
                    "reviews.participant_count", count=3
                )
                assert items[4] == interface.text(
                    "reviews.section_size", size="67\u00a0kB"
                )

    def test_review_ages_keep_fixed_units_and_exact_timestamps(
        self,
    ) -> None:
        """Share compact age units while retaining exact hover times."""
        row = {
            **self.data["article"],
            "review_type": "fac",
            "review_url": "https://zh.wikipedia.org/wiki/Talk:Game#Review",
        }
        snapshot = self.data["snapshot"]
        snapshot["reviews"] = {"items": [row]}
        month = dt.timedelta(days=365.25 / 12)
        for locale in ("en", "zh-hans", "zh-hant", "zh"):
            interface = Interface(locale)
            for elapsed, unit, count, compact in (
                (dt.timedelta(seconds=0), "just_now", 0, "just now"),
                (dt.timedelta(seconds=59), "just_now", 0, "just now"),
                (dt.timedelta(minutes=1), "minutes", 1, "1m"),
                (dt.timedelta(minutes=59), "minutes", 59, "59m"),
                (dt.timedelta(hours=1), "hours", 1, "1h"),
                (dt.timedelta(hours=23), "hours", 23, "23h"),
                (dt.timedelta(days=1), "days", 1, "1d"),
                (dt.timedelta(days=7, seconds=-1), "days", 6, "6d"),
                (dt.timedelta(days=6, hours=2), "days", 6, "6d"),
                (dt.timedelta(days=7), "days", 7, "7d"),
                (dt.timedelta(days=14), "days", 14, "14d"),
                (month - dt.timedelta(seconds=1), "days", 30, "30d"),
                (month, "months", 1, "1mo"),
                (month + dt.timedelta(seconds=1), "months", 1, "1mo"),
                (2 * month, "months", 2, "2mo"),
                (dt.timedelta(days=132), "months", 4, "4mo"),
                (8 * month, "months", 8, "8mo"),
                (12 * month - dt.timedelta(seconds=1), "months", 11, "11mo"),
                (12 * month, "years", 1, "1yr"),
                (24 * month, "years", 2, "2yr"),
            ):
                with self.subTest(locale=locale, elapsed=elapsed):
                    instant = (self.now - elapsed).isoformat()
                    row.update(started_at=instant, replied_at=instant)
                    output = render_dashboard(
                        snapshot,
                        {},
                        {},
                        locale,
                        self.now,
                    )
                    review_times = read_review_times(output)
                    for event, (value, tooltip, elapsed_label) in zip(
                        ("started", "replied"),
                        review_times,
                        strict=True,
                    ):
                        assert value == instant
                        assert tooltip == interface.text(
                            f"reviews.{event}_time",
                            time=utc_time(instant),
                            event=relative_time(
                                instant,
                                interface,
                                self.now,
                                detailed=True,
                                include_weeks=False,
                            ),
                        )
                        if elapsed == dt.timedelta(days=6, hours=2):
                            assert {
                                "en": "(6d 2h ago)",
                                "zh-hant": "\uff086日2小時前\uff09",
                            }.get(locale, "\uff086日2小时前\uff09") in tooltip
                        assert utc_time(instant) in tooltip
                        assert utc_time(instant, seconds=True) not in tooltip
                        age = (
                            "just now"
                            if locale == "en" and unit == "just_now"
                            else f"{compact} ago"
                            if locale == "en"
                            else interface.text(
                                f"reviews.age_{unit}",
                                count=count,
                            )
                        )
                        assert elapsed_label == age

    def test_known_participant_counts_survive_missing_reply_times(
        self,
    ) -> None:
        """Keep participant totals independently of reply dates."""
        row = {
            **self.data["article"],
            "review_type": "fac",
            "review_url": "https://zh.wikipedia.org/wiki/Talk:Game#Review",
            "started_at": "2026-10-07T03:04:00Z",
        }
        snapshot = self.data["snapshot"]
        snapshot["reviews"] = {"items": [row]}
        for locale in ("en", "zh-hans", "zh-hant", "zh"):
            for replied, count in (
                ("2026-10-18T10:00:00Z", 3),
                ("2026-10-18T10:00:00Z", None),
                (None, 1),
            ):
                with self.subTest(locale=locale, replied=replied, count=count):
                    row.update(replied_at=replied, participant_count=count)
                    output = render_dashboard(
                        snapshot,
                        {},
                        {},
                        locale,
                        self.now,
                    )
                    if count is None:
                        assert 'class="review-participants"' not in output
                    else:
                        interface = Interface(locale)
                        visible = interface.text(
                            "reviews.participant_count", count=count
                        )
                        assert (
                            f'<li class="review-participants">{visible}</li>'
                            in output
                        )

    def test_empty_reviews_hide_section_and_missing_reviews_stay_unknown(
        self,
    ) -> None:
        """Distinguish empty reviews from unavailable data."""
        snapshot = self.data["snapshot"]
        snapshot["reviews"] = {"items": []}
        rendered = render_dashboard(snapshot, {}, {}, "en", self.now)
        assert 'id="reviews-heading"' not in rendered
        assert 'href="#reviews"' not in rendered
        snapshot["reviews"] = None
        rendered = render_dashboard(snapshot, {}, {}, "en", self.now)
        assert 'id="reviews-heading"' in rendered
        section = rendered.split('id="reviews"', 1)[1].split("</section>", 1)[
            0
        ]
        assert self.en.text("empty.section") in section


class ContentsNavigationTests(unittest.TestCase):
    """Keep every full page on the shared contents layout."""

    def test_all_pages_share_accessible_contents_navigation(self) -> None:
        """Keep desktop and mobile contents linked to their sections."""
        page_top_labels = {
            "en": "Page top",
            "zh-hans": "页顶",
            "zh-hant": "頁頂",
        }
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            write_interface_fixtures(directory)
            for fixture in directory.glob("*/*.html"):
                if fixture.stem.endswith("-fragment"):
                    assert "data-consistency-fragment" in fixture.read_text()
                    continue
                with self.subTest(fixture=fixture.relative_to(directory)):
                    output = fixture.read_text()
                    locale = fixture.parent.name
                    surface = fixture.stem
                    assert output.count('class="contents-panel"') == 1
                    assert (
                        output.count(
                            'class="contents-mobile navigation-tools"',
                        )
                        == 1
                    )
                    desktop = re.search(
                        r'<aside class="contents-panel">(.*?)</aside>',
                        output,
                        re.DOTALL,
                    )
                    mobile = re.search(
                        r'<div class="header-brand">\s*'
                        r'<details class="contents-mobile navigation-tools">'
                        r'(.*?)</details>\s*<a href="/" class="brand">',
                        output,
                        re.DOTALL,
                    )
                    assert desktop is not None
                    assert mobile is not None
                    targets = re.findall(r'href="#([^"]+)"', desktop[1])
                    assert targets[:1] == ["page-top"]
                    assert re.findall(r'href="#([^"]+)"', mobile[1]) == targets
                    for contents in (desktop[1], mobile[1]):
                        top_labels = re.findall(
                            r'href="#page-top">([^<]+)</a>',
                            contents,
                        )
                        assert top_labels == [page_top_labels[locale]]
                    assert output.count('id="page-top"') == 1
                    identifiers = set(re.findall(r'\bid="([^"]+)"', output))
                    assert set(targets) <= identifiers
                    if surface in {"checks", "consistency", "quarterly"}:
                        assert targets[1:] == re.findall(
                            r'<h2 id="([^"]+)">', output
                        )
                        assert len(targets) > 1
                    if surface == "quality-analysis" and locale == "zh-hans":
                        assert (
                            "中文维基百科电子游戏专题收录的条目与列表。"
                            in output
                        )
                    if surface == "home":
                        assert "discussions" in targets
                        assert 'id="article-discussions-1"' in output
                        assert "LongOpeningEditorIdentifier" in output
                        assert "LongLatestCommentAuthorIdentifier" in output


class PresentationTests(unittest.TestCase):
    """Exercise routes without network or runtime writes."""

    def setUp(self) -> None:
        """Create saved observations and a deterministic clock."""
        self.data = _fixtures()
        self.now = dt.datetime(2026, 10, 18, 12, 0, 30, tzinfo=dt.UTC)
        self.en = Interface("en")

    def test_locales_and_catalog(self) -> None:
        """Preserve language weights, scripts, and placeholders."""
        cases = {
            "": "en",
            "fr,de;q=0.9": "en",
            "*": "en",
            "en-US": "en",
            "zh": "zh",
            "zh-CN": "zh-hans",
            "zh-SG": "zh-hans",
            "zh-MY": "zh-hans",
            "zh-TW": "zh-tw",
            "zh-HK": "zh-hk",
            "zh-MO": "zh-hk",
            "zh-Hans-TW": "zh-hans",
            "zh-Hant-CN": "zh-hant",
            "en;q=0.3,zh-TW;q=0.9": "zh-tw",
            "zh-TW;q=0.8,en;q=0.8": "zh-tw",
            "en;q=invalid,zh-TW;q=0.5": "zh-tw",
            "en;q=0.7;q=1,zh-TW;q=0.2": "zh-tw",
            "zh-HK;q=0,en;q=0.001": "en",
            "../../en,zh-TW;q=0.2": "zh-tw",
        }
        for header, expected in cases.items():
            with self.subTest(header=header):
                assert select_locale(header) == expected
        assert Interface("zh-hant").language_tag == "zh-Hant"
        assert Interface("zh").text("column.article") == "条目"
        assert (
            self.en.text("quality_analysis.chart_article_count", count=12)
            == "12 articles and lists"
        )
        for translations in catalog().values():
            assert list(translations) == ["en", "zh-hans", "zh-hant"]
            parameters = sorted(
                re.findall(r"\{([a-z_][a-z0-9_]*)\}", translations["en"]),
            )
            for message in translations.values():
                assert message
                assert (
                    sorted(re.findall(r"\{([a-z_][a-z0-9_]*)\}", message))
                    == parameters
                )

    def test_percentile_placeholders_accept_digits_and_preserve_values(
        self,
    ) -> None:
        """Replace percentile names while preserving supplied values."""
        values = {
            "pages": 4,
            "measured": 3,
            "minimum": "0",
            "p25": "0",
            "p50": "1\N{THIN SPACE}234.5",
            "p75": "—",
            "maximum": "9\N{THIN SPACE}876",
        }
        key = "quality_analysis.violin_summary"
        for locale in ("en", "zh-hans", "zh-hant"):
            with self.subTest(locale=locale):
                interface = Interface(locale)
                assert interface.text(key, **values) == catalog()[key][
                    locale
                ].format(**values)
                assert interface.text(key) == catalog()[key][locale]
                partial = interface.text(key, p50="<span>{p75}</span>")
                assert "<span>{p75}</span>" in partial
                assert "{p25}" in partial

    def test_safe_html_and_links(self) -> None:
        """Escape data once and reject executable source links."""
        rendered = str(
            wiki_link(
                "https://zh.wikipedia.org/wiki/Test",
                '<script>"&',
                title='"data',
            ),
        )
        assert rendered == (
            '<a href="https://zh.wikipedia.org/wiki/Test" '
            'title="&#34;data" aria-label="&#34;data">'
            "&lt;script&gt;&#34;&amp;</a>"
        )
        for value in (
            "javascript:alert(1)",
            "https://evil.example/wiki/a",
            "//zh.wikipedia.org/wiki/a",
            "https://name:secret@zh.wikipedia.org/wiki/a",
            "https://zh.wikipedia.org:443/wiki/a",
            "https://zh.wikipedia.org\\@evil.example/wiki/a",
            "https://zh.wikipedia.org/other",
            None,
        ):
            assert wiki_url(value) is None
            assert str(wiki_link(value, "<unsafe>")) == "&lt;unsafe&gt;"
        assert (
            wiki_url(self.data["article"]["url"])
            == self.data["article"]["url"]
        )
        assert title_url("A & B") == "https://zh.wikipedia.org/wiki/A_%26_B"
        assert title_url("A", "enwiki") == "https://en.wikipedia.org/wiki/A"
        assert title_url("A", "unknown") is None
        assert local_url("/#backlog", q="a&b") == "/?q=a%26b#backlog"

    def test_dates_and_durations(self) -> None:
        """Retain UTC instants, precision, and unknown observations."""
        assert utc_time("2026-10-18T12:00:00Z") == "2026-10-18 12:00"
        assert utc_time("2026-10-18T20:00:07+08:00", seconds=True) == (
            "2026-10-18 12:00:07"
        )
        for seconds in (False, True):
            assert (
                utc_time(
                    "2026-10-18T20:00:07.123456+08:00",
                    seconds=seconds,
                    milliseconds=True,
                )
                == "2026-10-18 12:00:07.123"
            )
        assert utc_time("2026-10-18T12:00:07Z", milliseconds=True) == (
            "2026-10-18 12:00:07.000"
        )
        assert utc_time(None, milliseconds=True) == "—"
        assert utc_time(None) == "—"
        assert timestamp("2026-02-30T12:00:00Z") is None
        assert timestamp("2026-10-18T12:00:00") is None
        source = "2026-10-18T20:00:07.123456+08:00"
        assert observed_time(source, milliseconds=True) == {
            "value": source,
            "label": "2026-10-18 12:00:07.123",
            "known": True,
        }
        for unavailable in (None, "2026-10-18T12:00:00"):
            assert observed_time(unavailable) == {
                "value": unavailable,
                "label": "—",
                "known": False,
            }
        assert self.en.date("2020-03", month_only=True) == "March 2020"
        assert self.en.date("2026-10-31") == "October 31, 2026"
        assert self.en.date("2026-10-31", compact=True) == "Oct 31, 2026"
        assert self.en.date("2028-02-09", compact=True) == "Feb 9, 2028"
        assert (
            self.en.date(
                "2026-10-31",
                compact=True,
                reference_year=2026,
            )
            == "Oct 31"
        )
        assert (
            self.en.date(
                "2025-10-31",
                compact=True,
                reference_year=2026,
            )
            == "Oct 31, 2025"
        )
        assert Interface("zh-hant").date("2026-10-18") == "2026年10月18日"
        assert Interface("zh-hant").date("2026-10-18", compact=True) == (
            "2026年10月18日"
        )
        assert duration(0.25, self.en) == "0.25 sec"
        assert duration(59.999, self.en) == "1 min 0.00 sec"
        assert duration(65.1, self.en) == "1 min 5.10 sec"
        for seconds, expected in (
            (0, "0.00 sec"),
            (0.004, "0.00 sec"),
            (0.44, "0.44 sec"),
            (1, "1.00 sec"),
            (5.3, "5.30 sec"),
            (32.89, "32.89 sec"),
            (32.49, "32.49 sec"),
            (59.994, "59.99 sec"),
            (60, "1 min 0.00 sec"),
            (725.3, "12 min 5.30 sec"),
            (3600, "1 hr 0 min 0.00 sec"),
            (90061.25, "1 d 1 hr 1 min 1.25 sec"),
        ):
            for locale in ("en", "zh-hans", "zh-hant"):
                localized = (
                    expected
                    if locale == "en"
                    else expected
                    .replace(
                        " min ",
                        "分",
                    )
                    .replace(" hr ", "小时" if locale == "zh-hans" else "小時")
                    .replace(" d ", "日")
                    .replace(" sec", "秒")
                )
                assert duration(seconds, Interface(locale)) == localized
        for seconds, expected in (
            (0.44, "0 sec…"),
            (32.89, "32 sec…"),
            (59.999, "59 sec…"),
            (60, "1 min 0 sec…"),
            (725.3, "12 min 5 sec…"),
        ):
            assert duration(seconds, self.en, running=True) == expected
        assert duration(None, self.en) == "—"
        assert readable_size(1024) == "1.0 KiB"
        assert readable_size(10) == "10 B"

    def test_relative_times_use_whole_units_from_minutes_to_years(
        self,
    ) -> None:
        """Keep directions, unit boundaries, and timezones exact."""
        for seconds, expected in (
            (0, "(just now)"),
            (-59, "(just now)"),
            (59, "(within 1m)"),
            (-60, "(1m ago)"),
            (60, "(1m from now)"),
            (-3599, "(59m ago)"),
            (3599, "(59m from now)"),
            (-3600, "(1h ago)"),
            (3600, "(1h from now)"),
            (-7199, "(1h ago)"),
            (7199, "(1h from now)"),
            (-86399, "(23h ago)"),
            (86399, "(23h from now)"),
            (-86400, "(1d ago)"),
            (86400, "(1d from now)"),
            (-172799, "(1d ago)"),
            (172800, "(2d from now)"),
            (-604799, "(6d ago)"),
            (604799, "(6d from now)"),
            (-604800, "(1w ago)"),
            (604800, "(1w from now)"),
            (-1209600, "(2w ago)"),
            (1209600, "(2w from now)"),
            (-2629799, "(4w ago)"),
            (2629799, "(4w from now)"),
            (-2629800, "(1mo ago)"),
            (2629800, "(1mo from now)"),
            (-5259600, "(2mo ago)"),
            (5259600, "(2mo from now)"),
            (-31557599, "(11mo ago)"),
            (31557599, "(11mo from now)"),
            (-31557600, "(1yr ago)"),
            (31557600, "(1yr from now)"),
            (-63115200, "(2yr ago)"),
            (63115200, "(2yr from now)"),
        ):
            with self.subTest(seconds=seconds):
                value = (self.now + dt.timedelta(seconds=seconds)).isoformat()
                assert relative_time(value, self.en, self.now) == expected
        assert (
            relative_time(
                "2026-10-18T20:01:30+08:00",
                self.en,
                self.now,
            )
            == "(1m from now)"
        )
        for invalid in (None, "", "invalid", "2026-10-18T12:00:00"):
            assert not relative_time(invalid, self.en, self.now)
        for locale, past, future, future_days in (
            ("zh", "13分钟前", "3小时后", "2日后"),
            ("zh-hans", "13分钟前", "3小时后", "2日后"),
            ("zh-hant", "13分鐘前", "3小時後", "2日後"),
        ):
            interface = Interface(locale)
            assert (
                relative_time(
                    (self.now - dt.timedelta(minutes=13)).isoformat(),
                    interface,
                    self.now,
                )
                == f"\uff08{past}\uff09"
            )
            assert (
                relative_time(
                    (self.now + dt.timedelta(hours=3)).isoformat(),
                    interface,
                    self.now,
                )
                == f"\uff08{future}\uff09"
            )
            assert (
                relative_time(
                    (self.now + dt.timedelta(days=2)).isoformat(),
                    interface,
                    self.now,
                )
                == f"\uff08{future_days}\uff09"
            )

    def test_relative_age_units_follow_interface_language(self) -> None:
        """Use English abbreviations and Chinese time unit labels."""
        for locale in ("en", "zh-hans", "zh-hant"):
            interface = Interface(locale)
            for seconds, unit, english, hans, hant in (
                (60, "minutes", "m", "分钟", "分鐘"),
                (3600, "hours", "h", "小时", "小時"),
                (86400, "days", "d", "日", "日"),
                (604800, "weeks", "w", "周", "週"),
                (2629800, "months", "mo", "个月", "個月"),
                (31557600, "years", "yr", "年", "年"),
            ):
                suffix = (
                    english
                    if locale == "en"
                    else hans
                    if locale == "zh-hans"
                    else hant
                )
                for count in (1, 2):
                    age = (
                        f"{count}{suffix} ago"
                        if locale == "en"
                        else f"{count}{suffix}前"
                    )
                    if unit != "weeks":
                        assert (
                            interface.text(f"reviews.age_{unit}", count=count)
                            == age
                        )
                for direction in (-1, 1):
                    with self.subTest(
                        locale=locale,
                        suffix=suffix,
                        direction=direction,
                    ):
                        instant = (
                            self.now
                            + dt.timedelta(seconds=seconds * direction)
                        ).isoformat()
                        if locale == "en":
                            word = "ago" if direction < 0 else "from now"
                            expected = f"(1{suffix} {word})"
                        else:
                            word = (
                                "前"
                                if direction < 0
                                else "后"
                                if locale == "zh-hans"
                                else "後"
                            )
                            expected = f"\uff081{suffix}{word}\uff09"
                        assert (
                            relative_time(instant, interface, self.now)
                            == expected
                        )
            assert (
                relative_time(
                    (self.now + dt.timedelta(seconds=30)).isoformat(),
                    interface,
                    self.now,
                )
                == {
                    "en": "(within 1m)",
                    "zh-hans": "\uff081分钟内\uff09",
                    "zh-hant": "\uff081分鐘內\uff09",
                }[locale]
            )

    def test_assessment_aliases(self) -> None:
        """Rank equivalent grades together and leave unknowns last."""
        levels = (
            ("FA", "FL", "典范", "典範", "特色列表"),
            ("A", "AL", "甲", "甲级列表", "甲級列表"),
            ("GA", "优良", "優良"),
            ("Bplus", "乙上"),
            ("B", "BL", "乙", "乙级列表"),
            ("C", "CL", "丙", "丙級列表"),
            ("D", "丁"),
            ("Start", "List", "初", "列表"),
            ("Stub", "SL", "StubList", "小作品", "小列表"),
            ("Substub", "小小作品"),
        )
        for index, values in enumerate(levels):
            for value in values:
                assert assessment_rank(value, "class") == 10 - index
        for value in (
            None,
            "",
            "Unassessed",
            "未评级",
            "Disambig",
            "NA",
            "不适用",
            "custom",
        ):
            assert assessment_rank(value, "class") is None
            assert assessment_rank(value, "importance") is None
        assert assessment_code(" ga ", "class") == "GA"
        assert self.en.label({"zh-hant": "來源"}, "") == "來源"
        assert self.en.label(None, "Fallback") == "Fallback"

    @staticmethod
    def test_maintenance_sorting() -> None:
        """Keep nulls last, stable ties, and seeded reversal."""
        items = [
            {"page_id": 4, "title": "D", "oldest_issue_month": None},
            {"page_id": 1, "title": "B", "oldest_issue_month": "2020-01"},
            {"page_id": 3, "title": "A", "oldest_issue_month": "2018-05"},
            {"page_id": 2, "title": "A", "oldest_issue_month": "2018-05"},
            {"page_id": 5, "title": "AA"},
        ]
        for sort, order, expected in (
            ("oldest", "asc", [2, 3, 1, 5, 4]),
            ("oldest", "desc", [1, 2, 3, 5, 4]),
            ("title", "asc", [2, 3, 5, 1, 4]),
            ("title", "desc", [4, 1, 5, 2, 3]),
        ):
            assert [
                row["page_id"] for row in maintenance_items(items, sort, order)
            ] == expected
        random = maintenance_items(items, "random", "asc", "0123456789abcdef")
        assert random == maintenance_items(
            list(reversed(items)),
            "random",
            "asc",
            "0123456789abcdef",
        )
        assert list(reversed(random)) == maintenance_items(
            items,
            "random",
            "desc",
            "0123456789abcdef",
        )
        assert random != maintenance_items(
            items,
            "random",
            "asc",
            "fedcba9876543210",
        )
        assert [item["page_id"] for item in items] == [4, 1, 3, 2, 5]
        last_page_id = 101
        many = [
            {
                "page_id": index,
                "title": f"{index:03}",
                "assessment_class": "FA" if index == last_page_id else "Stub",
            }
            for index in range(1, 102)
        ]
        ordered = maintenance_items(many, "class", "desc")
        assert maintenance_page(ordered)["items"][0]["page_id"] == 101
        assert maintenance_page(ordered, "2")["items"][0]["page_id"] == 10
        assert maintenance_page(ordered, "9" * 1000)["page"] == 11
        assert maintenance_page([])["pages"] == 1

    def test_highlight_semantics(self) -> None:
        """Keep dates, scripts, and unavailable sections distinct."""
        self.data["snapshot"]["pageviews"]["items"] = [
            {
                **self.data["article"],
                "title": f"Popular game {index}",
                "rank": index,
            }
            for index in range(1, 14)
        ]
        sections = {
            row["key"]: row["items"]
            for row in homepage_sections(self.data["snapshot"])
        }
        assert list(sections) == ["recognized", "pageviews"]
        assert {item["title"] for item in sections["recognized"][:2]} == {
            "Featured game",
            "Good game",
        }
        assert len(sections["pageviews"]) == 13
        assert sections["pageviews"][-1]["title"] == "Popular game 13"
        assert sections["recognized"][4]["title"] == "DYK game 2"
        assert len(self.data["snapshot"]["pageviews"]["items"]) == 13
        article = self.data["article"]
        assert article_extract(article, "zh")[1] == article["extract_zh"]
        assert article_extract({"extract": "simplified"}, "zh")[1] is None
        assert (
            article_extract(article, "zh-hant")[1] == article["extract_hant"]
        )
        assert article_extract(article, "en")[1] == article["extract"]
        query = parse_qs(urlsplit(pageviews_url(article, "2026-10-17")).query)
        assert query["start"] == ["2026-09-18"]
        assert query["end"] == ["2026-10-17"]
        assert query["pages"] == [article["title"]]
        self._assert_card_dates_follow_dashboard_year()
        self._assert_popularity_period()
        self._assert_popularity_ordinals()
        self._assert_showcase_metadata_order()
        self._assert_highlight_labels_and_ranks()

    def _assert_card_dates_follow_dashboard_year(self) -> None:
        """Keep appearance years and compact popularity date labels."""
        snapshot = copy.deepcopy(self.data["snapshot"])
        examples = {
            "featured": ("Date showcase", "2026-12-31", "fa", "observed"),
            "upcoming": ("Date upcoming", "2027-01-01", "ga", "scheduled"),
            "dyk": ("Date DYK", "2026-10-31", "dyk", "observed"),
            "news": ("Date news", "2026-12-31", "news", "observed"),
        }
        for section, (title, date, kind, date_kind) in examples.items():
            snapshot["homepage"][section] = [
                {
                    **self.data["article"],
                    "title": title,
                    "date": date,
                    "kind": kind,
                    "date_kind": date_kind,
                },
            ]
        expected = {
            "Date showcase": "2026-12-31",
            "Date DYK": "2026-10-31",
            "Date news": "2026-12-31",
        }
        original = copy.deepcopy(snapshot)
        for clock in (
            dt.datetime(2026, 12, 31, 23, 59, 59, tzinfo=dt.UTC),
            dt.datetime(2027, 1, 1, tzinfo=dt.UTC),
        ):
            for locale in ("en", "zh-hans", "zh-hant"):
                with self.subTest(clock=clock, locale=locale):
                    output = render_dashboard(snapshot, {}, {}, locale, clock)
                    cards = re.findall(
                        r"<article\b[^>]*>(.*?)</article>",
                        output,
                        re.DOTALL,
                    )
                    assert ">Date upcoming</a>" not in output
                    for title, day in expected.items():
                        card = next(
                            body for body in cards if f">{title}</a>" in body
                        )
                        interface = Interface(locale)
                        label = interface.text(
                            "date.with_relative",
                            date=interface.date(day, compact=True),
                            relative=relative_date(day, interface, clock),
                        )
                        assert f'<time datetime="{day}">{label}</time>' in card
        assert snapshot == original

    def test_news_labels_follow_the_saved_bulletin(self) -> None:
        """Keep recent deaths distinct in HTML and the Vue model."""
        news = [
            {
                "title": name,
                "url": f"https://zh.wikipedia.org/wiki/{name}",
                "date": "2026-10-18",
                "date_kind": "appearance",
                **source,
            }
            for name, source in (
                ("A", {"source_title": "Template:Itn/Recentdeaths"}),
                ("B", {"source_title": "Template:Itn/Ongoing"}),
                ("C", {"source_title": "Template:Itn"}),
                ("D", {}),
            )
        ]
        snapshot = {"homepage": {"news": news}}
        for locale, recent in (
            ("en", "In the news (recent deaths)"),
            ("zh-hans", "新闻动态\uff08最近逝世\uff09"),
            ("zh-hant", "新聞動態\uff08最近逝世\uff09"),
        ):
            with self.subTest(locale=locale):
                ordinary = Interface(locale).text("homepage.type.itn")
                expected = [recent, ordinary, ordinary, ordinary]
                html = render_dashboard(snapshot, {}, {}, locale, self.now)
                assert (
                    re.findall(r'<li class="homepage-type">([^<]+)</li>', html)
                    == expected
                )
                with browser_document("/", data_only=True):
                    model = json.loads(
                        render_dashboard(snapshot, {}, {}, locale, self.now)
                    )
                assert [
                    card["showcase_type"]["description"]
                    for section in model["context"]["sections"]
                    if section["key"] == "recognized"
                    for card in section["cards"]
                ] == expected

    def test_news_date_label_uses_whole_utc_calendar_days(self) -> None:
        """Keep the News date visible across UTC midnight."""
        day = "2026-11-24"
        news = {
            **self.data["article"],
            "title": "俠盜獵車手VI",
            "date": day,
            "kind": "news",
            "date_kind": "observed",
        }
        snapshot = {"homepage": {"news": [news]}}
        end_of_day = dt.datetime(2026, 11, 24, 23, 59, 59, tzinfo=dt.UTC)
        scheduled = {"news": [{**news, "date_kind": "scheduled"}]}
        cases = (
            (
                end_of_day - dt.timedelta(days=1),
                scheduled,
                ("1d from now", "1日后", "1日後"),
            ),
            (end_of_day, None, ("today", "今日", "今日")),
            (
                end_of_day + dt.timedelta(seconds=1),
                None,
                ("1d ago", "1日前", "1日前"),
            ),
            (
                end_of_day + dt.timedelta(days=8),
                None,
                ("8d ago", "8日前", "8日前"),
            ),
        )
        for clock, forecasts, relative_labels in cases:
            for locale, relative in zip(
                ("en", "zh-hans", "zh-hant"),
                relative_labels,
                strict=True,
            ):
                with self.subTest(locale=locale, clock=clock):
                    interface = Interface(locale)
                    label = interface.text(
                        "date.with_relative",
                        date=interface.date(day, compact=True),
                        relative=relative,
                    )
                    if forecasts:
                        label = interface.text("date.scheduled", date=label)
                    output = render_dashboard(
                        snapshot,
                        {},
                        {},
                        locale,
                        clock,
                        forecasts=forecasts,
                    )
                    assert f'<time datetime="{day}">{label}</time>' in output
                    with browser_document("/?render=html", data_only=True):
                        model = json.loads(
                            render_dashboard(
                                snapshot,
                                {},
                                {},
                                locale,
                                clock,
                                forecasts=forecasts,
                            ),
                        )
                    (highlight,) = next(
                        section["cards"]
                        for section in model["context"]["sections"]
                        if section["key"] == "recognized"
                    )
                    assert highlight["date"] == {
                        "value": day,
                        "label": label,
                    }

    def _assert_showcase_metadata_order(self) -> None:
        """Lead showcase metadata with kind and retain date evidence."""
        snapshot = copy.deepcopy(self.data["snapshot"])
        snapshot["homepage"]["upcoming"] = []
        for section in ("good", "dyk", "news", "history"):
            snapshot["homepage"][section] = []
        snapshot["homepage"]["featured"] = [
            {
                **self.data["article"],
                "title": "Metadata game",
                "date": "2026-10-13",
                "date_kind": "observed",
            },
        ]
        for locale in ("en", "zh-hans", "zh-hant"):
            interface = Interface(locale)
            output = render_dashboard(snapshot, {}, {}, locale, self.now)
            card = next(
                body
                for body in re.findall(
                    r"<article\b[^>]*>(.*?)</article>",
                    output,
                    re.DOTALL,
                )
                if ">Metadata game</a>" in body
            )
            metadata = re.search(
                r'<ul class="reader-metadata" role="list">'
                r"(.*?)</ul>",
                card,
                re.DOTALL,
            )[1]
            items = re.findall(r"<li\b([^>]*)>(.*?)</li>", metadata, re.DOTALL)
            assert len(items) == 3
            assert items[0][0] == ' class="homepage-type"'
            assert interface.text("homepage.type.tfa") == unescape(items[0][1])
            label = interface.text(
                "date.with_relative",
                date=interface.date("2026-10-13", compact=True),
                relative=relative_date("2026-10-13", interface, self.now),
            )
            assert f'<time datetime="2026-10-13">{label}</time>' in items[1][1]
            assert interface.text("date.observed") == items[2][1]

    def _assert_popularity_ordinals(self) -> None:
        """Show English metric phrases with correct ordinal endings."""
        snapshot = copy.deepcopy(self.data["snapshot"])
        item = snapshot["pageviews"]["items"][0]
        for rank, ordinal in (
            (1, "1st"),
            (2, "2nd"),
            (3, "3rd"),
            (11, "11th"),
            (12, "12th"),
            (13, "13th"),
            (14, "14th"),
            (21, "21st"),
            (111, "111th"),
            (1000, "1\N{THIN SPACE}000th"),
        ):
            item["site_rank"] = rank
            item["views"] = 1 if rank == 1 else 10_110
            output = render_dashboard(snapshot, {}, {}, "en", self.now)
            site_rank = re.search(
                r'<a\b[^>]*class="site-rank"[^>]*>(.*?)</a>',
                output,
            )
            assert site_rank is not None
            assert site_rank[1] == f"{ordinal} site-wide"
            views = re.search(
                r'<a\b[^>]*class="pageviews-number"[^>]*>(.*?)</a>',
                output,
            )
            assert views is not None
            assert views[1] == (
                "1 view" if rank == 1 else "10\N{THIN SPACE}110 views"
            )

    def _assert_highlight_labels_and_ranks(self) -> None:
        """Keep observed appearance labels and project ranks."""
        snapshot = copy.deepcopy(self.data["snapshot"])
        homepage = snapshot["homepage"]
        for section in ("upcoming", "news", "history", "dyk"):
            homepage[section] = []
        expectations = {
            "featured": (
                ("Featured once", "fa", "B", "homepage.type.tfa"),
                ("Featured list once", "fl", "GA", "homepage.type.tfl"),
                (
                    "Unspecified featured once",
                    "ga",
                    "Stub",
                    "appearance.featured",
                ),
            ),
            "good": (("Good once", "fa", "FA", "homepage.type.tga"),),
        }
        for section, items in expectations.items():
            homepage[section] = [
                {
                    **self.data["article"],
                    "title": title,
                    "kind": kind,
                    "assessment_class": assessment,
                    "date_kind": "scheduled"
                    if section == "upcoming"
                    else "observed",
                }
                for title, kind, assessment, _ in items
            ]
        original = copy.deepcopy(snapshot)
        for locale in ("en", "zh-hans", "zh-hant", "zh"):
            interface = Interface(locale)
            output = render_dashboard(snapshot, {}, {}, locale, self.now)
            cards = re.findall(
                r"<article\b[^>]*>(.*?)</article>",
                output,
                re.DOTALL,
            )
            for items in expectations.values():
                for title, _, _assessment, label in items:
                    card = next(
                        body for body in cards if f">{title}</a>" in body
                    )
                    assert interface.text(label) in unescape(card)
                    assert "<img" not in card
                    assert 'data-assessment="' not in card
            popular = output.split('id="homepage-pageviews"', 1)[1].split(
                "</section>",
                1,
            )[0]
            assert (
                '<ol class="reader-list ranking-list" role="list">' in popular
            )
            ranks = re.findall(
                r'<li class="article-card"[^>]+ value="(\d+)"', popular
            )
            assert ranks == [str(rank) for rank in range(1, 5)]
        assert snapshot == original

    def _assert_popularity_period(self) -> None:
        """Keep the refresh time separate from the measured day."""
        popularity = self.data["snapshot"]["pageviews"]
        popularity["date"] = "2025-10-31"
        popularity["items"][0]["views"] = 10_110
        self.data["snapshot"]["reports"]["pageviews"] = {
            "last_success_at": "2025-11-01T03:42:08Z",
        }
        for locale, views_label, rank_label in (
            (
                "en",
                "Oct 31, 2025: 10\N{THIN SPACE}110 views",
                " (14th site-wide)",
            ),
            (
                "zh-hans",
                "2025年10月31日浏览量\uff1a10\N{THIN SPACE}110次",
                "\uff08全站第14名\uff09",
            ),
            (
                "zh-hant",
                "2025年10月31日瀏覽量\uff1a10\N{THIN SPACE}110次",
                "\uff08全站第14名\uff09",
            ),
        ):
            for rank in (14, None):
                with self.subTest(locale=locale, rank=rank):
                    popularity["items"][0]["site_rank"] = rank
                    output = render_dashboard(
                        self.data["snapshot"],
                        self.data["status"],
                        self.data["config"],
                        locale,
                        self.now,
                    )
                    section = output.split('id="homepage-pageviews"', 1)[
                        1
                    ].split("</section>", 1)[0]
                    metadata = re.search(
                        r'<ul class="reader-metadata" role="list">(.*?)</ul>',
                        section,
                        re.DOTALL,
                    )[1]
                    assert metadata.count('datetime="2025-10-31"') == 1
                    assert (
                        f"{Interface(locale).text('page.updated')} "
                        '<time datetime="2025-11-01T03:42:08Z">'
                        "2025-11-01 03:42</time>" in section
                    )
                    assert 'class="pageviews-number"' in metadata
                    assert ('class="site-rank"' in metadata) == (
                        rank is not None
                    )
                    items = re.findall(r"<li>(.*?)</li>", metadata, re.DOTALL)
                    assert len(items) == 1
                    label = unescape(re.sub(r"<[^>]+>", "", items[0]))
                    assert label == views_label + (rank_label if rank else "")

    def test_daily_monthly_and_annual_rankings(self) -> None:
        """Link each source period and preview window independently."""
        snapshot = self.data["snapshot"]
        popularity = snapshot["pageviews"]
        popularity.update(date="2026-12-14", previous_month="2026-11")
        article = popularity["items"][0]
        article.update(
            creation_month="2015-08",
            views=3867,
            site_rank=33,
            monthly={"date": "2026-11", "views": 98_765, "site_rank": 22},
            yearly={"date": "2025", "views": 683_228, "site_rank": 42},
        )
        now = dt.datetime(2026, 12, 16, tzinfo=dt.UTC)
        output = render_dashboard(snapshot, {}, {}, "zh-hant", now)
        body = output.split('class="reader-list ranking-list"', 1)[1]
        rows = re.findall(r"<li>(.*?)</li>", body.split("</ul>", 1)[0])
        assert [re.sub(r"<[^>]+>", "", row) for row in rows] == [
            "12月14日瀏覽量\uff1a3\u2009867次\uff08全站第33名\uff09",
            "11月瀏覽量\uff1a98\u2009765次\uff08全站第22名\uff09",
            "2025年瀏覽量\uff1a683\u2009228次\uff08全站第42名\uff09",
        ]
        windows = (
            ("2026-11-15", "2026-12-14", "2026-12-14"),
            ("2025-12", "2026-11", "2026-11"),
            ("2015-08", "2026-11", "2025"),
        )
        for row, (start, end, period) in zip(rows, windows, strict=True):
            views, rank = [
                urlsplit(unescape(url))
                for url in re.findall(r'href="([^"]+)"', row)
            ]
            assert views.netloc == rank.netloc == "pageviews.wmcloud.org"
            assert views.path == "/"
            assert rank.path == "/topviews/"
            params = parse_qs(views.query)
            assert params["start"] == [start]
            assert params["end"] == [end]
            assert params["pages"] == [article["title"]]
            assert params["project"] == ["zh.wikipedia.org"]
            assert parse_qs(rank.query) == {
                "project": ["zh.wikipedia.org"],
                "date": [period],
                "search": [article["title"]],
            }

        del article["monthly"], article["creation_month"]
        output = render_dashboard(snapshot, {}, {}, "zh-hant", now)
        assert "11月瀏覽量" not in output
        assert "2025年</time>瀏覽量\uff1a683\u2009228次\uff08" in output
        assert output.count('class="pageviews-number"') == 1
        assert output.count('class="site-rank"') == 2

    def test_all_localized_dashboards(self) -> None:
        """Build escaped article pages with direct section headings."""
        for locale, extract in (
            ("en", "简介"),
            ("zh-hans", "简介"),
            ("zh-hant", "簡介"),
        ):
            output = render_dashboard(
                self.data["snapshot"],
                self.data["status"],
                self.data["config"],
                locale,
                self.now,
            )
            assert (
                f"{extract} &lt;script&gt;never execute&lt;/script&gt;"
                " &amp; 中文" in output
            )
            assert output.count('<script src="/live.js?v=') == 1
            assert "DYK game 1" in output
            assert "DYK game 2" not in output
            assert "News game 7" not in output
            assert output.count('class="article-extract"') == 5
            assert 'class="extract-attribution"' not in output
            for key in ("pageviews", "recognized"):
                assert f'<h2 id="homepage-{key}">' in output
            for removed in (
                'id="homepage-heading"',
                'id="tool-status"',
                'id="backlog"',
                'class="backlog-task"',
                'commandfor="report-details-pageviews"',
            ):
                assert removed not in output
            assert 'href="/maintenance/"' not in output
            assert 'href="/monitor/"' in output
            assert 'href="/about/"' in output
        generic = render_dashboard(
            self.data["snapshot"],
            self.data["status"],
            self.data["config"],
            "zh",
            self.now,
        )
        assert 'lang="zh">原文遊戲与音乐' in generic
        missing = render_dashboard(None, None, None, "en", self.now)
        assert "Preparing data. Check back shortly." in missing
        assert "temporarily unavailable" in missing

    def test_confirmed_empty_sections_are_omitted(self) -> None:
        """Omit empty headings and retain unavailable observations."""
        empty = self.data["snapshot"]
        empty["homepage"] = {key: [] for key in empty["homepage"]}
        empty["pageviews"]["items"] = []
        output = render_dashboard(empty, None, None, "en", self.now)
        assert 'id="homepage"' not in output
        assert 'id="backlog"' not in output
        empty["homepage"]["news"] = None
        assert 'id="homepage-recognized"' in render_dashboard(
            empty,
            None,
            None,
            "en",
            self.now,
        )

    def test_about_logs_and_errors(self) -> None:
        """Share navigation and escape log controls in every locale."""
        for locale in ("en", "zh-hans", "zh-hant"):
            assert "2026.1130.0" in render_about(self.data["config"], locale)
            assert 'role="alert"' in render_error("page.not_found", locale)
            output = render_logs(
                {
                    "files": [
                        {
                            "date": "2026-10-18",
                            "name": "20261018.000.log",
                            "stream": "diagnostics",
                            "size": 1024,
                        },
                    ],
                    "date": "2026-10-18",
                    "query": '"><script>bad</script>',
                    "events": [],
                    "truncated": True,
                },
                locale,
            )
            assert output.count('<script src="/live.js?v=') == 1
            assert "<script>bad</script>" not in output
            assert "&lt;script&gt;bad&lt;/script&gt;" in output
            assert 'id="recent-events"' not in output
            assert 'class="log-query"' not in output
            assert "<pre" not in output
            assert "1.0 KiB" in output
            assert 'file=20261018.000.log"' in output
            assert "file=20261018.000.log&amp;download=1" in output
            assert " download>" not in output
            assert (
                '<caption class="visually-hidden">'
                + Interface(locale).text("logs.archive")
                + "</caption>"
            ) in output
            assert Interface(locale).text("logs.empty") in render_logs(
                {"files": []},
                locale,
            )

    @staticmethod
    def test_interface_assets_are_self_contained() -> None:
        """Ship local assets without a remote browser dependency."""
        root = resource_root("webservice")
        generation = "a" * 64
        for output, reader_page in (
            (
                render_dashboard(
                    None, None, None, "en", observation_generation=generation
                ),
                True,
            ),
            (
                render_discussions(
                    None, None, None, "en", observation_generation=generation
                ),
                True,
            ),
            (render_monitor(None, "en"), False),
            (render_logs({"files": []}, "en"), False),
            (render_about(None, "en"), False),
        ):
            assets = re.findall(
                r'<(?:link|script)\b[^>]*(?:href|src)="([^"]+)"',
                output,
            )
            paths = [urlsplit(asset).path for asset in assets]
            assert paths.index("/codex.css") < paths.index("/styles.css")
            assert ("/components.js" in paths) == (
                'id="log-activity"' in output or 'id="recent-events"' in output
            )
            assert paths.count("/observations.js") == (1 if reader_page else 0)
            assert all(asset.startswith("/") for asset in assets)
            for asset in assets:
                parsed = urlsplit(asset)
                source = root / "public_html" / parsed.path.lstrip("/")
                assert source.is_file()
                assert parse_qs(parsed.query) == {
                    "v": [sha256(source.read_bytes()).hexdigest()],
                }
        output = render_maintenance(
            consistency_snapshot(),
            {"task": ["consistency_history"]},
            "en",
        )
        assert (
            output.count('<script type="module" src="/components.js?v=') == 1
        )
        assert not list(root.rglob("*.php"))
        assert set(root.rglob("*.js")) == {
            root / "public_html" / "app.js",
            root / "public_html" / "consistency-repair.user.js",
            root / "public_html" / "components.js",
            root / "public_html" / "live.js",
            root / "public_html" / "newsletter.js",
            root / "public_html" / "navigation.js",
            *(
                root / "public_html" / f"{name}.js"
                for name in (
                    "paged_tables",
                    "article_query",
                    "consistency_history",
                    "copy",
                    "dashboard",
                    "datasets",
                    "heading_links",
                    "history",
                    "number_format",
                    "observations",
                    "page_fragments",
                    "quality_activity",
                    "quality_authorship",
                    "quality_analysis",
                    "quality_chart_controls",
                    "quality_coverage",
                    "quality_dates",
                    "quality_history",
                    "quality_matrix",
                    "quality_search_characters",
                    "table_columns",
                    "table_pager",
                    "wiki_link_titles",
                    "wikitext",
                )
            ),
        }
        assert not list(root.rglob("*.mjs"))

    @staticmethod
    def test_newsletter_page_model_only_includes_footer_status() -> None:
        """Keep full monitoring payloads off newsletter navigations."""
        fixture = _fixtures()
        status = fixture["status"]
        status["services"]["web"] = {
            **status["services"].pop("scheduler"),
            "service_id": "web",
        }
        with browser_document("?render=html"):
            output = render_newsletter(
                {"issue": "2027-01", "available": False, "pages": []},
                "en",
                status=status,
                config=fixture["config"],
                now=dt.datetime(2026, 10, 18, 12, 0, 30, tzinfo=dt.UTC),
            )
        _, _, bootstrap = output.partition('id="aranami-page">')
        encoded, _, _ = bootstrap.partition("</script>")
        model = json.loads(encoded)
        context = model["context"]
        assert context["footer"]["started"]
        assert context["clock"]["expires"]
        assert (
            not {"server", "routines", "datasets", "publications"}
            & context.keys()
        )
        assert [urlsplit(url).path for url in model["scripts"]] == [
            "/navigation.js",
            "/newsletter.js",
            "/live.js",
        ]


if __name__ == "__main__":
    if "--render-fixtures" in sys.argv:
        fixture_parser = argparse.ArgumentParser(
            description="Write synthetic localized browser-check pages.",
        )
        fixture_parser.add_argument(
            "--render-fixtures",
            type=Path,
            required=True,
        )
        destination = fixture_parser.parse_args().render_fixtures
        write_interface_fixtures(destination)
        with browser_document("?render=html"):
            write_interface_fixtures(destination, suffix=".vue.html")
    else:
        unittest.main()
