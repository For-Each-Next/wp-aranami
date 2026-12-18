"""Verify compact pages and atomic quality-resource reads."""

# Counts and URL segments describe explicit protocol fixtures.
# ruff: file-ignore[magic-value-comparison]

from __future__ import annotations

import datetime as dt
import json
import unittest
from base64 import urlsafe_b64encode
from hashlib import sha256
from html import unescape
from http import HTTPStatus
from math import isclose
from pathlib import Path
from re import escape, findall
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING
from unittest.mock import patch

from matplotlib.cbook import violin_stats
from matplotlib.mlab import GaussianKDE
from starlette.testclient import TestClient
from test_quality_analysis import analysis_fixture
from test_quality_authorship import (
    _directory,  # ruff: ignore[import-private-name] - Reuse the hostile-source fixture.
)

from data.articles import quality_pages
from data.articles.quality_selection import quartiles, violin_groups
from data.revision_invalidations import notify
from webservice.browser import PAGE_DATA_TYPE
from webservice.http import encoded_response
from webservice.pages import (
    prepare_quality_view,
    render_quality_analysis,
)
from webservice.presentation import Interface
from webservice.quality_analysis import (
    author_contribution_measurements,
    contribution_weights,
    main_author_directory,
    prose_length_maximum,
    prose_length_position,
    quality_analysis_context,
)
from webservice.quality_directory import catalog_cells, directory_url
from webservice.server import create_app

if TYPE_CHECKING:
    from collections.abc import Callable

_NOW = dt.datetime(2026, 11, 14, 12, tzinfo=dt.UTC)
_PREFIX = "/article-list/resources/en/all/current/"


def _catalog_fixture(count: int = 100) -> dict:
    """Provide a larger cohort with saved attribution.

    Returns:
        Saved summaries, matrix cells and article/author observations.
    """
    analysis = analysis_fixture()
    articles = [
        {
            **analysis["articles"][0],
            "page_id": index,
            "title": f"Catalog-only article {index} " + "Long title " * 20,
        }
        for index in range(1, count + 1)
    ]
    defaults = {
        **analysis,
        "articles": articles,
        "coverage": [{**analysis["coverage"], "total": len(articles)}],
        "years": [{"year": 2026, "pages": count, "FA": count}],
    }
    authorship = _directory()
    for article in articles[:2]:
        article.update(
            authorship_available=True,
            authorship_editors=[
                {
                    "editor": "1",
                    "name": authorship["authors"][0]["name"],
                    "share": 0.6,
                    "bytes": 720,
                    "characters": 600,
                    "prose_characters": 550,
                    "raw_bytes": 800,
                },
            ],
        )
    return {
        "analysis": {
            **analysis,
            "selection": {
                "articles": articles,
                "authors": authorship["authors"],
                "defaults": [defaults, defaults, defaults],
                "cells": [],
                "last_year": 2026,
            },
        },
        "authorship": authorship,
    }


def _resource(content: str) -> str:
    """Name one immutable catalog fixture.

    Returns:
        The exact URL basename for these content bytes.
    """
    return f"catalog-{sha256(content.encode()).hexdigest()}.json"


def _coverage_fixture() -> dict:
    """Provide missing evidence and an article outside the directory.

    Returns:
        A catalog with attempted and unrecorded lookups to compare.
    """
    data = _catalog_fixture()
    analysis = data["analysis"]
    articles = analysis["selection"]["articles"]
    analysis["article_metadata"] = {
        "3": {
            "authorship_status": "retry",
            "length_status": "retry",
            "date_status": "failed",
            "date_failure_revision": 203,
        },
    }
    analysis["assessment_comparison"] = {
        "available": True,
        "category_observed_at": _NOW.isoformat(),
        "rows": [
            {
                "page_id": 1,
                "title": articles[0]["title"],
                "category_grades": ["FA", "GA"],
                "pageassessments_grade": "FA",
                "kind": "grade_mismatch",
            },
            {
                "page_id": 101,
                "title": "Only found in categories",
                "category_grades": ["FA"],
                "pageassessments_grade": None,
                "kind": "only_categories",
            },
        ],
    }
    for row in articles[2:4]:
        row.update(assessment_date=None, prose_characters=None)
    articles[2]["article_revision_id"] = 303
    articles[3]["article_revision_id"] = None
    return data


def _contributor_fixture() -> dict:
    """Provide twelve contributors and one significant-only article.

    Returns:
        Saved authors, article measurements and the initial cohort.
    """
    data = _catalog_fixture(count=13)
    selection = data["analysis"]["selection"]
    metadata = data["analysis"].setdefault("article_metadata", {})
    articles = selection["articles"]
    authors = []
    for number, article in enumerate(articles, 1):
        article["authorship_available"] = True
        article["authorship_editors"] = [
            {
                "editor": "1",
                "name": "Paged Editor 01",
                "share": 0.6 if number <= 12 else 0.2,
                "bytes": 901,
                "raw_bytes": 1001,
                "prose_characters": 600 if number <= 12 else 100,
            },
        ]
        if 1 < number <= 12:
            name = f"Paged Editor {number:02}"
            article["authorship_editors"].append({
                "editor": str(number),
                "name": name,
                "share": 0.4,
                "bytes": 700,
                "raw_bytes": 1000,
                "prose_characters": 1000 - 30 * number,
            })
            authors.append({
                "name": name,
                "last_active": None,
                "grades": {"FA": 1},
                "articles": [article],
            })
        days = {}
        for editor in article["authorship_editors"]:
            day = (
                "2026-01-02"
                if number in {2, 13} and editor["editor"] == "1"
                else "2026-01-03"
            )
            days[editor["name"]] = [
                [day, editor["prose_characters"], editor["raw_bytes"]]
            ]
        if number == 1:
            days["Paged Editor 01"] = [
                ["2026-01-01", 400, 600],
                ["2026-01-02", 200, 401],
            ]
        metadata.setdefault(str(number), {})["contribution_days"] = days
    articles[11]["listed_date"] = "2025-07-01"
    articles[12]["listed_date"] = "2025-02-01"
    selection["authors"] = [
        {
            "name": "Paged Editor 01",
            "last_active": None,
            "grades": {"FA": 12},
            "articles": articles[:12],
        },
        *authors,
    ]
    return data


def _next_quality_page(content: str, interface: Interface) -> str:
    """Find the localized forward link in a native quality pager.

    Returns:
        The decoded URL of the only matching link.
    """
    next_label = escape(interface.text("backlog.next"))
    [url] = findall(
        rf'<a [^>]*aria-label="{next_label}" [^>]*rel="next" href="([^"]+)"',
        content,
    )
    return unescape(url)


def _check_contributor_directory(
    client: TestClient,
    url: str,
    interface: Interface,
) -> None:
    """Check localized pages, sorting and cohort restriction."""
    author_row = r'<tr data-matrix-author="([^"]+)"'
    first = client.get(url)
    assert first.status_code == HTTPStatus.OK
    assert first.headers["Content-Type"].startswith("text/html")
    assert interface.text("quality_authorship.authors") in first.text
    assert 'data-page="1" data-total="12" data-size="10"' in first.text
    assert findall(author_row, first.text) == [
        f"Paged Editor {number:02}" for number in range(1, 11)
    ]
    assert "<dialog " not in first.text
    assert "data-page-ids=" not in first.text
    second = client.get(_next_quality_page(first.text, interface))
    assert second.status_code == HTTPStatus.OK
    assert 'data-page="2" data-total="12" data-size="10"' in second.text
    assert findall(author_row, second.text) == [
        "Paged Editor 11",
        "Paged Editor 12",
    ]
    path = url.partition("?")[0]
    controls = {
        "view": "authors",
        "cells": ["FA:High"],
    }
    ranked = client.get(directory_url(path, {**controls, "column": 1}))
    assert ranked.status_code == HTTPStatus.OK
    assert findall(author_row, ranked.text) == [
        f"Paged Editor {number:02}" for number in range(12, 2, -1)
    ]
    legacy = client.get(
        directory_url(
            path,
            {**controls, "first": 2025, "last": 2025, "unknown": False},
        ),
    )
    assert legacy.status_code == HTTPStatus.OK
    assert findall(author_row, legacy.text) == findall(author_row, first.text)
    [detail_url] = findall(
        r'href="([^"]+)" data-quality-detail="quality-author-user-1"',
        legacy.text,
    )
    detail = client.get(unescape(detail_url))
    assert detail.status_code == HTTPStatus.OK
    assert 'data-page="1" data-total="12" data-size="10"' in detail.text


def _check_contributor_detail(
    client: TestClient,
    url: str,
    interface: Interface,
    total: int,
) -> None:
    """Follow native detail pages and check their rows and dialogs."""
    first = client.get(url)
    assert first.status_code == HTTPStatus.OK
    assert first.headers["Content-Type"].startswith("text/html")
    dialog = url.rsplit("#", 1)[1]
    assert f'<dialog id="{dialog}"' in first.text
    assert f'data-page="1" data-total="{total}" data-size="10"' in first.text
    assert findall(r'<tr data-matrix-page="(\d+)"', first.text) == [
        str(number) for number in range(1, 11)
    ]
    assert f'id="{dialog}-quality-article-10-details"' in first.text
    assert f'id="{dialog}-quality-article-11-details"' not in first.text
    assert "Catalog-only article 11 " not in first.text
    next_page = client.get(_next_quality_page(first.text, interface))
    assert next_page.status_code == HTTPStatus.OK
    assert (
        f'data-page="2" data-total="{total}" data-size="10"' in next_page.text
    )
    assert findall(r'<tr data-matrix-page="(\d+)"', next_page.text) == [
        str(number) for number in range(11, total + 1)
    ]
    assert f'id="{dialog}-quality-article-{total}-details"' in next_page.text
    assert f'id="{dialog}-quality-article-10-details"' not in next_page.text


def _check_filtered_contributors(client: TestClient, url: str) -> None:
    """Check filtered counts and an independent contributor profile."""
    leaderboard = client.get(url)
    assert leaderboard.status_code == HTTPStatus.OK
    assert set(
        findall(r'<tr data-matrix-author="([^"]+)"', leaderboard.text)
    ) == {"Paged Editor 01", "Paged Editor 02"}
    [detail_url] = findall(
        r'href="([^"]+)" data-quality-detail="quality-author-user-1"',
        leaderboard.text,
    )
    detail = client.get(unescape(detail_url))
    assert detail.status_code == HTTPStatus.OK
    assert findall(r'<tr data-matrix-page="(\d+)"', detail.text) == ["2"]
    [profile_url] = findall(
        r'href="([^"]+)"[^>]*data-quality-detail="quality-author-user-1-significant"',
        leaderboard.text,
    )
    _check_contributor_detail(
        client, unescape(profile_url), Interface("en"), 13
    )
    profile = client.get(unescape(profile_url)).text
    assert "<dd data-author-main>12<small " in profile
    assert "<dd data-author-prose>7.3<small " in profile

    legacy = client.get(
        directory_url(
            url.partition("?")[0],
            {
                "view": "author",
                "value": "quality-author-user-1",
                "significant": True,
                "search": "Unrelated title",
                "author": "Another editor",
                "role": "all",
                "creator_only": True,
                "cells": ["C:Low"],
                "expression": 'category("Unrelated group")',
                "page": 2,
            },
        ),
    )
    assert legacy.status_code == HTTPStatus.OK
    assert 'data-page="2" data-total="13" data-size="10"' in legacy.text
    assert findall(r'<tr data-matrix-page="(\d+)"', legacy.text) == [
        "11",
        "12",
        "13",
    ]
    [controls] = findall(r"data-controls='([^']+)'", legacy.text)
    assert json.loads(unescape(controls)) == {
        "view": "author",
        "value": "quality-author-user-1",
        "significant": True,
        "page": 2,
    }


def _check_coverage_pages(
    client: TestClient,
    query: Callable[..., str],
) -> None:
    """Check lookup statuses and both comparison entry types."""
    for kind in ("authorship", "length"):
        result = client.get(query(view="coverage", value=kind)).json()
        assert [row[f"{kind}_status"] for row in result["rows"][:2]] == [
            "retry",
            "pending",
        ]
    authorship = client.get(query(view="coverage", value="authorship")).json()
    assert authorship["rows"][0]["diagnostic_url"].endswith(
        "/wiki/Special:PermanentLink/303",
    )
    assert authorship["rows"][1]["diagnostic_url"].endswith(
        "/w/index.php?curid=4&action=history",
    )
    dates_url = query(view="coverage", value="dates")
    dates = client.get(dates_url).json()
    assert [row["date_status"] for row in dates["rows"]] == [
        "failed",
        "pending",
    ]
    assert dates["rows"][0]["diagnostic_url"].endswith("/Special:Diff/203")
    assert "diagnostic_url" not in dates["rows"][1]
    html = client.get(dates_url, headers={"Accept": "text/html"}).text
    assert 'href="https://zh.wikipedia.org/wiki/Special:Diff/203"' in html
    compared = client.get(query(view="coverage", value="total")).json()
    assert compared["category_observed_at"] == _NOW.isoformat()
    both, category_only = compared["rows"]
    assert both["category_grades"] == ["FA", "GA"]
    assert both["pageassessments_grade"] == "FA"
    assert both["article"][11]["available"]
    assert category_only["article"][:2] == [101, "Only found in categories"]
    assert category_only["article"][11] is None


def _check_contributor_search(
    client: TestClient,
    query: Callable[..., str],
    author: str,
) -> None:
    """Search alternatives by attribution or public edit history."""
    for filters, expected in (
        ({"author": f"Unknown | {author.replace(' ', '_')}"}, [2, 1]),
        ({"author": "Past_Editor", "role": "significant"}, []),
        ({"author": "Unknown | past_editor", "role": "all"}, [100]),
    ):
        assert [
            row[0] for row in client.get(query(**filters)).json()["rows"]
        ] == expected


def _check_popup_generation(article: dict, html: str) -> None:
    """Match both initial representations to their own revisions."""
    popup = article["popup"]
    assert popup["created"]["value"] == "2009-09-10T01:02:03Z"
    assert popup["authorship"]["range_end"]["url"].endswith("oldid=601")
    saved = [
        json.loads(value)
        for value in findall(r"data-article-popup='([^']+)'", html)
    ]
    assert saved[-1]["created"] == popup["created"]
    assert saved[-1]["authorship"]["range_end"]["url"].endswith("oldid=602")


def _check_directory_html(
    client: TestClient,
    query: Callable[..., str],
) -> None:
    """Read paged article links and chart and coverage views."""
    accept = {"Accept": "text/html"}
    article = client.get(query(page=2), headers=accept)
    assert article.status_code == HTTPStatus.OK
    assert article.headers["Content-Type"].startswith("text/html")
    assert (
        'data-quality-page="articles" data-page="2" data-total="100"'
        in article.text
    )
    assert findall(
        r'<tr data-analysis-row data-page-id="(\d+)"',
        article.text,
    ) == [str(number) for number in range(90, 80, -1)]
    assert "<dialog " not in article.text
    assert len(findall(r"data-article-popup='[^']+'", article.text)) == 10
    links = findall(
        r'href="([^"]+)" [^>]*'
        r'data-quality-detail="(quality-article-\d+-details)"',
        article.text,
    )
    assert [popup for _, popup in links] == [
        f"quality-article-{number}-details" for number in range(90, 80, -1)
    ]
    assert "Catalog-only article 80 " not in article.text
    native = client.get(unescape(links[-1][0]))
    assert native.status_code == HTTPStatus.OK
    assert '<dialog id="quality-article-81-details"' in native.text
    assert "Catalog-only article 81 " in native.text
    chart = client.get(
        query(view="chart", group="grade", value="FA", page=2),
        headers=accept,
    )
    assert chart.status_code == HTTPStatus.OK
    assert chart.text.count("<tr data-chart-article=") == 10
    assert 'id="quality-article-20-details-chart"' in chart.text
    assert 'id="quality-article-21-details-chart"' not in chart.text
    coverage = client.get(
        query(view="coverage", value="authorship", page=2),
        headers=accept,
    )
    assert coverage.status_code == HTTPStatus.OK
    assert coverage.headers["Content-Type"].startswith("text/html")
    assert (
        'data-quality-page="coverage" data-page="2" data-total="98"'
        in coverage.text
    )
    assert coverage.text.count("<tr>") == 10
    assert "Catalog-only article 13 " in coverage.text
    assert "Catalog-only article 23 " not in coverage.text


class QualityResourcePresentationTests(unittest.TestCase):
    """Keep saved results while deferring optional payloads."""

    @staticmethod
    def test_same_banner_and_milestone_date_needs_no_tooltip() -> None:
        """Show matching dates once in the table cell."""
        data = _catalog_fixture(count=3)
        analysis = data["analysis"]
        date = "2024-07-11"
        analysis["selection"]["articles"][0]["listed_date"] = date
        edited = "2024-06-01T09:10:11Z"
        analysis["article_metadata"] = {
            "1": {"banner_grade_date": date, "latest_at": edited}
        }
        for locale, label, edit_label in (
            ("zh-hans", date, "2024-06-01 09:10"),
            ("en", "11 Jul 2024", "1 Jun 2024 09:10"),
        ):
            output = render_quality_analysis(data, None, None, locale, _NOW)
            cell = output.split(f'<td data-sort="{date}">', 1)[1].split(
                "</td>",
                1,
            )[0]
            assert cell.strip() == f'<time datetime="{date}">{label}</time>'
            assert (
                'data-sort="2024-06-01T09:10:11+00:00"><time '
                f'datetime="{edited}">{edit_label}</time>'
            ) in output

    @staticmethod
    def test_article_metadata_is_separate_from_directory_contributors() -> (
        None
    ):
        """Keep both launchers and display the normalized totals."""
        data = _catalog_fixture(count=3)
        analysis = data["analysis"]
        row = analysis["selection"]["articles"][0]
        row["listed_date"] = "2024-04-06"
        row["authorship_eligible_bytes"] = 983
        row["authorship_summary"] = {
            "other": {
                "editors": 94,
                "bytes": 5,
                "raw_bytes": 100,
                "prose_characters": 0,
            },
            "total": {
                "editors": 95,
                "bytes": 983,
                "raw_bytes": 28_000,
                "prose_characters": 4000,
            },
        }
        analysis["article_metadata"] = {
            "1": {
                "created_at": "2007-01-01T00:00:00Z",
                "latest_at": "2024-06-01T09:10:11Z",
                "banner_grade_date": "2024-02-03",
                "english_title": "Example_game",
                "english_grade": "GA",
                "years": [
                    {"year": 2008, "edits": 20},
                    {"year": 2024, "edits": 3},
                ],
            },
        }
        resources = {}
        output = render_quality_analysis(
            data,
            None,
            None,
            "zh-hans",
            _NOW,
            resources=resources,
        )
        assert "按品质和评级时间筛选条目" not in output
        assert "article-list-guide" not in output
        assert '<h2 id="quality-authors">贡献者清单</h2>' in output
        assert (
            '<p class="section-description">本表列出电子游戏领域编者' in output
        )
        assert "寻求协助。" in output
        assert "加权贡献" in output
        assert "人工核查名单见" not in output
        assert "小提琴图的高度按" not in output
        assert "资料观测时间" not in output
        assert '<svg class="analysis-more-authors"' in output
        coverage_openers = findall(
            r'<button type="button"[^>]*hidden\s+data-coverage-open="[^"]+"'
            r"[^>]*>[\s\S]*?</button>",
            output,
        )
        assert len(coverage_openers) == 4
        assert all(
            'aria-controls="analysis-coverage-dialog"' in opener
            and 'aria-label="' in opener
            and '#circle-ellipsis"></use>' in opener
            for opener in coverage_openers
        )
        date_cell = output.split('<td data-sort="2024-02-03">', 1)[1].split(
            "</td>",
            1,
        )[0]
        assert all(
            part in date_cell
            for part in (
                '<time datetime="2024-02-03">',
                'class="analysis-date-source" role="img" tabindex="0"',
                'aria-label="条目里程碑登记的日期为2024-04-06。"',
                '#message-notice"></use>',
            )
        )
        assert not any(part in date_cell for part in ("<a", "aria-haspopup"))
        info = output.split('<dialog id="quality-article-1-details"', 1)[
            1
        ].split("</dialog>", 1)[0]
        assert "https://en.wikipedia.org/wiki/Example_game" not in info
        assert "英语维基百科" not in info
        assert 'datetime="2007-01-01T00:00:00Z"' in info
        assert 'datetime="2024-06-01T09:10:11Z"' in info
        assert "高峰编辑年份" not in info
        assert 'class="analysis-activity" data-quality-edit-activity' in info
        assert 'data-prose-label="篇幅字数"' in info
        assert 'class="analysis-article-contributors"' in info
        assert '<th scope="row"><strong>95名编者</strong></th>' in info
        proof = output.split('<dialog id="quality-article-1-authorship"', 1)[
            1
        ].split("</dialog>", 1)[0]
        assert '<td class="analysis-number">-</td>' in proof
        assert '<th scope="col">编者</th>' in proof
        assert "重大贡献者的贡献占比" not in proof
        assert '<td class="analysis-number">合计</td>' in proof
        assert '<th scope="row"><strong>95名编者</strong></th>' in proof
        assert "100.0%" in proof
        assert "未归属" not in proof
        author = resources["author-1.html"]
        assert 'class="analysis-article-contributors"' in author

        row["authorship_summary"]["other"] = dict.fromkeys(
            ("editors", "bytes", "raw_bytes", "prose_characters"),
            0,
        )
        rows = quality_analysis_context(
            {**analysis, "articles": [row]},
            Interface("zh-hans"),
        )["quality_analysis"]["articles"][0]["authorship"]["summary_rows"]
        assert [entry["label"] for entry in rows] == ["95名编者"]

    @staticmethod
    def test_length_scale_anchors_and_endpoints() -> None:
        """Preserve the linear body and compressed length tail."""
        for length, position in [
            (0, 0),
            (10_000, 360),
            (25_000, 900),
            (50_000, 950),
        ]:
            assert isclose(prose_length_position(length, 100_000), position)
        assert isclose(prose_length_position(100_000, 100_000), 1000)
        assert isclose(prose_length_position(100_001, 100_000), 1000)

    @staticmethod
    def test_length_scale_uses_the_complete_observed_catalog() -> None:
        """Use observed lengths, excluding empty histogram bins."""
        data = {
            "selection": {
                "cells": [
                    {"histogram": [{"value": 9000, "count": 1}]},
                    {
                        "histogram": [
                            {"value": 100_000, "count": 1},
                            {"value": 999_999, "count": 0},
                        ],
                    },
                ],
            },
            "articles": [{"prose_characters": 500_000}],
        }
        assert prose_length_maximum(data) == 100_000
        assert prose_length_maximum({"selection": {"cells": []}}) == 25_000
        assert (
            prose_length_maximum({
                "articles": [
                    {"prose_characters": None},
                    {"prose_characters": 0},
                ],
            })
            == 25_000
        )
        assert (
            prose_length_maximum({
                "articles": [
                    {"prose_characters": 50_000},
                ],
            })
            == 50_000
        )

    @staticmethod
    def test_length_coordinates_do_not_follow_group_maxima() -> None:
        """Keep the tail fixed when another group's chart is removed."""
        data = analysis_fixture()
        data["articles"][0]["prose_characters"] = 100_000
        data["lengths"] = [
            {
                "group": "grade",
                "grade": grade,
                "importance": None,
                "pages": 3,
                "measured": 3,
                "median_characters": 50_000,
                "density": [
                    {"position": 50_000, "density": 1.0},
                    {"position": maximum, "density": 0.25},
                ],
            }
            for grade, maximum in (("FA", 75_000), ("GA", 100_000))
        ]
        interface = Interface("en")
        together = quality_analysis_context(data, interface)[
            "quality_analysis"
        ]
        median = round(prose_length_position(50_000, 100_000), 2)
        assert [row["median_x"] for row in together["lengths"]] == [
            median,
            median,
        ]
        assert together["length_scale_maximum"] == 100_000
        data["lengths"] = data["lengths"][:1]
        filtered = quality_analysis_context(data, interface)[
            "quality_analysis"
        ]
        assert filtered["lengths"] == together["lengths"][:1]

    @staticmethod
    def test_extrema_markers_keep_missing_and_zero_distinct() -> None:
        """Draw singleton endpoints but no missing-data bars."""
        for value in (None, 0, 52_318):
            data = _catalog_fixture()["analysis"]
            data["selection"]["cells"] = [
                {
                    "grade": "FA",
                    "importance": "High",
                    "year": 2026,
                    "histogram": []
                    if value is None
                    else [{"value": value, "count": 1}],
                },
            ]
            data["lengths"] = [
                {
                    "group": "grade",
                    "grade": "FA",
                    "importance": None,
                    "pages": 1,
                    "measured": int(value is not None),
                    "median_characters": value,
                },
            ]
            result = quality_analysis_context(data, Interface("en"))[
                "quality_analysis"
            ]
            length = result["lengths"][0]
            if value is None:
                assert length["extrema"] == []
                assert length["quartiles"] == []
                assert length["mean_x"] is None
            else:
                expected = 0 if value == 0 else 1000
                assert length["extrema"] == [
                    {"kind": "minimum", "value": value, "x": expected},
                    {"kind": "maximum", "value": value, "x": expected},
                ]
                assert length["median_x"] == expected
                assert length["mean_x"] == expected

    @staticmethod
    def test_mean_weights_observed_lengths_and_excludes_empty_bins() -> None:
        """Include observed zeroes and frequency-weighted lengths."""
        cells = [
            {
                "grade": "FA",
                "importance": "High",
                "year": 2026,
                "histogram": [
                    {"value": 0, "count": 1},
                    {"value": 1000, "count": 2},
                    {"value": 100_000, "count": 0},
                ],
            },
        ]
        result = quartiles(cells, ["FA"], 2026, include_density=True)
        (reference,) = violin_stats(
            [[0, 1000, 1000]],
            lambda values, coordinates: GaussianKDE(values).evaluate(
                coordinates,
            ),
        )
        peak = reference["vals"].max()
        for row in result:
            assert isclose(row["mean"], 2000 / 3)
            assert row["maximum"] == 1000
            for point, coordinate, value in zip(
                row["density"],
                reference["coords"],
                reference["vals"],
                strict=True,
            ):
                assert isclose(point["position"], coordinate)
                assert isclose(point["density"], value / peak)

    @staticmethod
    def test_missing_listing_dates_are_unlinked_in_every_directory() -> None:
        """Never replace a missing rating date with a revision link."""
        data = _catalog_fixture()
        data["analysis"]["selection"]["articles"][0]["listed_date"] = None
        data["authorship"]["authors"][0]["articles"][0]["date"] = None
        for locale, label in (
            ("en", "Date not obtained"),
            ("zh-hans", "未取得日期"),
            ("zh-hant", "未取得日期"),
        ):
            resources = {}
            output = render_quality_analysis(
                data,
                None,
                None,
                locale,
                _NOW,
                resources=resources,
            )
            detail = resources["author-1.html"]
            missing_cell = (
                '<td data-sort=""><span class="context">' + label + "</span>"
            )
            assert missing_cell in output
            assert missing_cell in detail
            assert 'oldid=777"' not in detail
            catalog = next(
                json.loads(content)
                for name, content in resources.items()
                if name.endswith(".json")
            )
            assert catalog["labels"]["unknown_listing"] == label

    @staticmethod
    def test_catalog_and_author_details_leave_the_initial_document() -> None:
        """Retain ten rows and native links in every locale."""
        data = _catalog_fixture()
        for locale in ("en", "zh-hans", "zh-hant"):
            resources = {}
            prefix = f"/article-list/resources/{locale}/all/current/"
            interface = Interface(locale)
            output = render_quality_analysis(
                data,
                None,
                None,
                locale,
                _NOW,
                resources=resources,
                resource_prefix=prefix,
            )
            legacy = render_quality_analysis(
                data,
                None,
                None,
                locale,
                _NOW,
            )
            assert len(output.encode()) < len(legacy.encode())
            assert "data-metadata='" not in output
            assert f'data-metadata-url="{prefix}catalog-' in output
            assert output.count("<tr data-analysis-row ") == 10
            assert "Catalog-only article 100 " in output
            assert "Catalog-only article 90 " not in output
            assert '<dialog id="quality-author-user-1"' not in output
            assert 'data-quality-detail="quality-author-user-1"' in output
            assert "data-page-ids='[1, 2]'" in output
            assert "data-quality-load-status" in output
            catalog = next(
                json.loads(content)
                for name, content in resources.items()
                if name.endswith(".json")
            )
            assert len(catalog["extra"]) == 90
            assert catalog["extra"][-1][0] == 90
            detail = resources["author-1.html"]
            assert f"{prefix}author-1.html#quality-author-user-1" in output
            assert '<dialog id="quality-author-user-1"' in detail
            assert 'aria-labelledby="quality-author-user-1-heading"' in detail
            assert "Catalog-only article 1 " in detail
            significant = resources["author-1-significant.html"]
            assert 'id="quality-author-user-1-significant"' in significant
            assert (
                'class="quality-author-info analysis-detail-grid"'
                in significant
            )
            assert (
                interface.text("quality_authorship.basic_info") in significant
            )
            assert (
                interface.text("quality_authorship.significant_article_list")
                in significant
            )
            assert (
                'data-quality-detail="quality-author-user-1-significant"'
                in output
            )
            assert 'data-sort="1100"' in output
            assert 'data-sort="1600"' in output
            assert "quality-author-user-1-quality-article-1-details" in detail
            assert 'href="/article-list/?lang=' in detail
            assert '#quality-authors"' in detail
            assert '<script src="/live.js?' in detail
            assert "<script>" not in detail
            assert 'data-matrix-page="1"' in detail
            assert f"lang={locale}" in unescape(detail)

    @staticmethod
    def test_initial_author_counts_and_details_use_the_default_cohort() -> (
        None
    ):
        """Keep counts accurate before the optional catalog arrives."""
        data = _catalog_fixture()
        selection = data["analysis"]["selection"]
        selection["defaults"][0]["articles"] = [selection["articles"][0]]
        resources = {}
        output = render_quality_analysis(
            data,
            None,
            None,
            "en",
            _NOW,
            resources=resources,
        )
        assert "data-selected-page-ids='[1]'" in output
        assert "data-page-ids='[1, 2]'" in output
        assert 'data-sort="1" class="analysis-number"><a href=' in output
        assert '>1<small class="analysis-unit" data-unit="article">' in output
        assert 'data-matrix-author="Unknown activity"' not in output
        detail = resources["author-1.html"]
        assert 'data-matrix-page="2" data-matrix-grade=' in detail
        assert findall(
            r'<tr data-matrix-page="(\d+)"[^>]* hidden data-cohort="0">',
            detail,
        ) == ["2"]
        for value in (550, 800):
            assert detail.count(f'data-sort="{value}"') == 2
        significant = resources["author-1-significant-articles.html"]
        assert 'id="quality-author-user-1-significant-articles"' in significant
        assert "data-significant-count><a href=" in output
        assert findall(
            r'<tr data-matrix-page="(\d+)"[^>]* hidden data-cohort="0">',
            significant,
        ) == ["2"]
        profile = resources["author-1-significant.html"]
        assert "data-quality-unfiltered" in profile
        assert "<dd data-author-main>2<small " in profile
        assert "<dd data-author-prose>1.1<small " in profile
        assert 'data-matrix-page="2"' in profile
        assert 'hidden data-cohort="0"' not in profile
        assert 'data-sort="550"' in output
        assert 'data-sort="800"' in output

    @staticmethod
    def test_missing_authorship_differs_from_observed_empty_and_boundary() -> (
        None
    ):
        """Keep missing data distinct from no share reaching 10%."""
        for locale in ("en", "zh-hans", "zh-hant"):
            interface = Interface(locale)
            for available, share, expected in (
                (False, None, "authorship_unavailable"),
                (True, None, "no_top_editors"),
                (True, 0.1, None),
                (True, 0.10001, None),
            ):
                data = analysis_fixture()
                article = data["articles"][0]
                article["authorship_available"] = available
                article["authorship_editors"] = (
                    [
                        {
                            "editor": "1",
                            "name": "Detail editor",
                            "share": share,
                            "bytes": 10,
                        },
                    ]
                    if share is not None
                    else []
                )
                data["articles"] = [article]
                context = quality_analysis_context(data, interface)
                proof = context["quality_analysis"]["articles"][0][
                    "authorship"
                ]
                assert proof["available"] == available
                assert bool(proof["editors"]) == (
                    share is not None and share >= 0.1
                )
                output = render_quality_analysis(
                    data,
                    None,
                    None,
                    locale,
                    _NOW,
                )
                assert 'aria-controls="quality-article-1-details"' in output
                assert (
                    'aria-controls="quality-article-1-authorship"' in output
                ) == available
                assert (
                    interface.text("quality_analysis.no_top_editors") in output
                ) == (expected == "no_top_editors")

    @staticmethod
    def test_contribution_types_use_main_names_and_observed_major_shares() -> (
        None
    ):
        """Derive contributor roles from saved byte shares."""
        data = _catalog_fixture()
        articles = data["analysis"]["selection"]["articles"]
        proof = {
            "authorship_available": True,
            "authorship_editors": [
                {
                    "editor": str(index),
                    "name": name,
                    "share": share,
                    "prose_characters": 500,
                }
                for index, (name, share) in enumerate(
                    (
                        ("Main author", 0.6),
                        ("Significant author", 0.2),
                        ("Boundary editor", 0.1),
                        ("Minor editor", 0.05),
                    ),
                    1,
                )
            ],
        }
        articles[-1].update(proof)
        articles[20].update(proof)
        articles[-2].update({**proof, "authorship_available": False})
        for locale in ("en", "zh-hans", "zh-hant"):
            interface = Interface(locale)
            context = quality_analysis_context(
                {**data["analysis"], "articles": articles},
                interface,
            )["quality_analysis"]
            first, missing = context["articles"][:2]
            assert first["main_authors"] == ["Main author"]
            assert first["significant_authors"] == [
                "Main author",
                "Significant author",
                "Boundary editor",
            ]
            assert missing["main_authors"] == []
            assert missing["significant_authors"] == []
            assert not missing["authorship"]["available"]
            resources = {}
            output = render_quality_analysis(
                data,
                None,
                None,
                locale,
                _NOW,
                resources=resources,
                resource_prefix=(
                    f"/article-list/resources/{locale}/all/current/"
                ),
            )
            choices = [
                tag
                for tag in findall(r"<input\b[^>]*>", output)
                if 'name="contribution-role"' in tag
            ]
            assert len(choices) == 3
            assert all('type="radio"' in tag for tag in choices)
            assert [findall(r'\bvalue="([^"]+)"', tag) for tag in choices] == [
                ["main"],
                ["significant"],
                ["all"],
            ]
            assert [" checked" in tag for tag in choices] == [
                True,
                False,
                False,
            ]
            for role in ("main", "significant", "participated"):
                assert (
                    interface.text(f"quality_analysis.contribution_{role}")
                    in output
                )
            assert "data-main-authors='[\"Main author\"]'" in output
            assert "data-significant-authors" in output
            assert "data-author-ranks" not in output
            assert "data-analysis-author-rank" not in output
            assert "data-analysis-filter-note" not in output
            assert "Minor editor" not in output
            catalog = next(
                json.loads(content)
                for name, content in resources.items()
                if name.endswith(".json")
            )
            extra = next(row for row in catalog["extra"] if row[0] == 21)
            assert extra[8] == ["Main author"]
            assert extra[11]["available"]
            assert [editor["name"] for editor in extra[11]["editors"]] == [
                "Main author",
                "Significant author",
                "Boundary editor",
            ]

    @staticmethod
    def test_main_threshold_anonymous_and_directory_use_the_same_proof() -> (
        None
    ):
        """Apply the prose threshold and distinguish missing counts."""
        data = analysis_fixture()
        row = data["articles"][0]
        data["articles"] = [row]
        row.update(
            authors=["Primary at 25", "Boundary at 33", "Above 33"],
            authorship_available=True,
            authorship_editors=[
                {
                    "editor": str(index),
                    "name": name,
                    "share": share,
                    "prose_characters": 500,
                }
                for index, (name, share) in enumerate(
                    (
                        ("Primary at 25", 0.25),
                        ("Boundary at 33", 0.33),
                        ("Above 33", 0.33001),
                    ),
                    1,
                )
            ]
            + [
                {
                    "editor": "0|192.0.2.1",
                    "name": None,
                    "share": 0.45,
                    "prose_characters": 500,
                },
            ],
        )
        candidates = [
            {
                "name": name,
                "credit": 1,
                "grades": {"FA": 1},
                "articles": [{"page_id": row["page_id"], "grade": "FA"}],
            }
            for name in (
                "Primary at 25",
                "Boundary at 33",
                "Above 33",
                "192.0.2.1",
            )
        ]
        row["authorship_editors"].append({
            "editor": "4",
            "name": "Short edit",
            "share": 0.4,
            "characters": 2_000,
            "prose_characters": 499,
        })
        editors = row["authorship_editors"]
        directory = main_author_directory([row], candidates)
        assert [author["name"] for author in directory] == ["Above 33"]
        assert directory[0]["credit"] == 1
        for locale in ("en", "zh-hans", "zh-hant"):
            interface = Interface(locale)
            first = quality_analysis_context(data, interface)[
                "quality_analysis"
            ]["articles"][0]
            assert first["main_authors"] == ["Above 33", "192.0.2.1"]
            assert first["contributors"][1] == {
                "name": "192.0.2.1",
                "label": interface.text("quality_analysis.anonymous_user"),
                "url": None,
            }
            assert "Boundary at 33" in first["significant_authors"]
            assert "Short edit" in first["significant_authors"]
            output = render_quality_analysis(data, None, None, locale, _NOW)
            cell = output.split(
                '<td data-sort="Above 33, '
                + interface.text("quality_analysis.anonymous_user")
                + '">',
                1,
            )[1]
            cell = cell.split("</td>", 1)[0]
            assert (
                "<span>"
                + interface.text("quality_analysis.anonymous_user")
                + "</span>"
                in cell
            )
            assert "192.0.2.1" not in cell
            assert ">Boundary at 33</a>" not in cell
            row["authorship_editors"] = [
                {**editors[2], "prose_characters": None},
            ]
            pending = quality_analysis_context(data, interface)[
                "quality_analysis"
            ]["articles"][0]
            assert pending["authorship"]["available"]
            assert not pending["authorship"]["main_available"]
            assert pending["main_authors"] == []
            assert pending["significant_authors"] == ["Above 33"]
            row["authorship_editors"] = []
            empty = quality_analysis_context(data, interface)[
                "quality_analysis"
            ]["articles"][0]
            assert empty["authorship"]["available"]
            assert empty["contributors"] == []
            empty_output = render_quality_analysis(
                data,
                None,
                None,
                locale,
                _NOW,
            )
            assert (
                '<span class="context">'
                + interface.text("quality_analysis.no_main_contributors")
                + "</span>"
                in empty_output
            )
            row["authorship_available"] = False
            assert main_author_directory([row], candidates) == []
            missing_output = render_quality_analysis(
                data,
                None,
                None,
                locale,
                _NOW,
            )
            assert (
                '<span class="context">'
                + interface.text("quality_analysis.main_unavailable")
                + "</span>"
                in missing_output
            )
            row.update(authorship_available=True, authorship_editors=editors)

    @staticmethod
    def test_annual_legend_and_columns_follow_selected_grades() -> None:
        """Keep bar legends and selected zero-count columns exact."""
        data = _catalog_fixture()
        selection = data["analysis"]["selection"]
        for defaults in selection["defaults"]:
            defaults["years"] = [
                {"year": 2025, "pages": 0, "FA": 0, "FL": 0, "GA": 0},
                {"year": 2026, "pages": 5, "FA": 2, "FL": 3, "GA": 0},
            ]
            defaults["grade_totals"] = [
                {"grade": "FA", "pages": 2},
                {"grade": "GA", "pages": 0},
            ]
        for locale in ("en", "zh-hans", "zh-hant"):
            output = render_quality_analysis(
                data,
                None,
                None,
                locale,
                _NOW,
                resources={},
            )
            legend = output.split('<ul class="analysis-legend"', 1)[1]
            legend = legend.split("</ul>", 1)[0]
            assert 'class="analysis-grade-FA"' in legend
            assert 'class="analysis-grade-GA"' not in legend
            assert 'class="analysis-grade-B"' not in legend
            assert legend.count("<li>") == 1
            color = quality_analysis_context(
                analysis_fixture(),
                Interface(locale),
            )["quality_analysis"]["years"][1]["segments"][0]["color"]
            assert f'fill="{color}"' in legend
            assert 'class="analysis-year-data"' not in output
            assert 'class="analysis-year-scroll"' in output
            assert 'data-year-count="5"' in output
            assert "Scroll horizontally to inspect more years" not in output
            context = quality_analysis_context(
                data["analysis"],
                Interface(locale),
            )["quality_analysis"]
            assert [
                grade["value"] for grade in context["year_chart_grades"]
            ] == [
                "FA",
                "GA",
                "Bplus",
            ]
            assert "analysis-grade-B" not in legend

    @staticmethod
    def test_grouped_chart_requests_apply_exact_grade_filters() -> None:
        """Open a grouped chart without expanding its applied cells."""
        data = _catalog_fixture(count=3)
        articles = data["analysis"]["selection"]["articles"]
        articles[1]["grade"] = "FL"
        articles[2]["grade"] = "GA"
        model, resources = prepare_quality_view(
            data, None, None, "en", navigation={}, resource_prefix=_PREFIX
        )
        path = json.loads(model)["context"]["quality_analysis"][
            "directory_url"
        ]
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            quality_pages.save(
                quality_pages.path_for(runtime, "en"),
                model,
                (),
                resources=resources,
            )
            with TestClient(create_app(runtime)) as client:
                for cells, expected in (
                    (["FA:High", "FL:High", "GA:High"], {1, 2}),
                    (["FL:High"], {2}),
                    (["FA:High"], {1}),
                ):
                    response = client.get(
                        directory_url(
                            path,
                            {
                                "view": "chart",
                                "group": "grade",
                                "value": "FA",
                                "cells": cells,
                            },
                        )
                    )
                    assert response.status_code == HTTPStatus.OK
                    assert {
                        row[0] for row in response.json()["rows"]
                    } == expected

    @staticmethod
    def test_quartiles_use_weighted_selected_histograms_and_keep_zero() -> (
        None
    ):
        """Keep exact extrema, weighted quartiles and missing data."""
        cells = [
            {
                "grade": "FA",
                "importance": "High",
                "year": 2026,
                "histogram": [
                    {"value": value, "count": 1} for value in (0, 10, 20, 40)
                ],
            },
            {
                "grade": "B",
                "importance": "High",
                "year": 2026,
                "histogram": [{"value": 1000, "count": 100}],
            },
            {
                "grade": "FA",
                "importance": "High",
                "year": 1999,
                "histogram": [{"value": 1000, "count": 100}],
            },
            {
                "grade": "GA",
                "importance": "Low",
                "year": None,
                "histogram": [{"value": 0, "count": 5}],
            },
            {
                "grade": "FL",
                "importance": "Unknown",
                "year": 2026,
                "histogram": [],
            },
        ]
        observed = {
            (row["group"], row[row["group"]]): (
                row["minimum"],
                row["p25"],
                row["p75"],
                row["maximum"],
            )
            for row in quartiles(cells, ["FA", "GA", "FL"], 2026)
        }
        assert observed["grade", "FA"] == (0, 7.5, 25.0, 40)
        assert observed["importance", "High"] == (0, 7.5, 25.0, 40)
        assert observed["grade", "GA"] == (0, 0.0, 0.0, 0)
        assert ("grade", "FL") not in observed
        assert ("grade", "B") not in observed
        data = analysis_fixture()
        prototype = data["articles"][0]
        data["articles"] = [
            {**prototype, "page_id": index, "prose_characters": value}
            for index, value in enumerate((0, 10, 20, 40, None), 1)
        ]
        data["selection"] = {
            "cells": cells,
            "last_year": 2026,
            "articles": data["articles"],
            "defaults": [{"articles": data["articles"]}],
            "authors": [],
        }
        data["lengths"] = [
            {
                "group": "grade",
                "grade": "FA",
                "importance": None,
                "pages": 5,
                "measured": 4,
                "median_characters": 15.0,
                "central_95_high": 35,
                "density": [
                    {"position": 5, "density": 0.2},
                    {"position": 80, "density": 0.1},
                ],
            },
        ]
        for locale in ("en", "zh-hans", "zh-hant"):
            interface = Interface(locale)
            result = quality_analysis_context(data, interface)
            length = result["quality_analysis"]["lengths"][0]
            assert len(length["density"]) == 100
            assert length["density"][0]["position"] == 0
            assert length["density"][-1]["position"] == 40
            assert (
                result["quality_analysis"]["matrix"]["length_scale_maximum"]
                == 25_000
            )
            assert length["quartiles"] == [
                {
                    "percentile": 25,
                    "value": 7.5,
                    "x": round(prose_length_position(7.5, 25_000), 2),
                },
                {
                    "percentile": 75,
                    "value": 25.0,
                    "x": round(prose_length_position(25, 25_000), 2),
                },
            ]
            assert isclose(
                length["median_x"],
                round(prose_length_position(15, 25_000), 2),
            )
            assert length["summary"] == interface.text(
                "quality_analysis.violin_summary",
                pages="5",
                measured="4",
                minimum="0",
                p25="8",
                p50="15",
                p75="25",
                maximum="40",
            )
            data["selection"]["defaults"][0].update(
                {
                    **{
                        key: value
                        for key, value in data.items()
                        if key != "selection"
                    },
                    "coverage": [data["coverage"]],
                    "years": [],
                },
            )
            output = render_quality_analysis(data, None, None, locale, _NOW)
            violin = output.split('data-analysis-violin="FA"', 1)[1].split(
                "</svg>",
                1,
            )[0]
            values = {
                kind: float(value)
                for kind, value in findall(
                    r'data-statistic="(\w+)" data-value="([\d.]+)"',
                    violin,
                )
            }
            assert values == {
                "minimum": 0,
                "p25": 7.5,
                "p50": 15,
                "p75": 25,
                "maximum": 40,
                "mean": 17.5,
            }
            assert "analysis-violin-density" in violin
            assert "<title>" in violin
            assert "<a " not in violin
            assert "data-chart-group" not in violin
            assert "aria-haspopup" not in violin
            assert "data-quality-figures" not in output
            assert length["extrema"] == [
                {"kind": "minimum", "value": 0, "x": 0.0},
                {
                    "kind": "maximum",
                    "value": 40,
                    "x": round(prose_length_position(40, 25_000), 2),
                },
            ]
            for kind in ("minimum", "p25", "p50", "p75", "maximum", "mean"):
                title = interface.text(
                    f"quality_analysis.violin_{kind}",
                    value="0.0",
                    unit=interface.text("quality_analysis.words"),
                )
                assert length["marker_titles"][kind] == title
            assert isclose(
                length["mean_x"],
                round(prose_length_position(17.5, 25_000), 2),
            )

    @staticmethod
    def test_length_labels_round_half_up_without_changing_quantiles() -> None:
        """Round labels and retain exact marker observations."""
        for lower in (0, 75):
            data = analysis_fixture()
            data["selection"] = {
                "cells": [
                    {
                        "grade": "FA",
                        "importance": "High",
                        "year": 2026,
                        "histogram": [
                            {"value": lower, "count": 1},
                            {"value": lower + 1, "count": 1},
                        ],
                    },
                ],
                "last_year": 2026,
                "articles": data["articles"],
                "defaults": [{"articles": data["articles"]}],
                "authors": [],
            }
            data["lengths"] = [
                {
                    "group": "grade",
                    "grade": "FA",
                    "importance": None,
                    "pages": 3,
                    "measured": 2,
                    "median_characters": lower + 0.5,
                    "central_95_high": lower + 1,
                },
            ]
            for locale in ("en", "zh-hans", "zh-hant"):
                interface = Interface(locale)
                result = quality_analysis_context(data, interface)
                length = result["quality_analysis"]["lengths"][0]
                assert [point["value"] for point in length["quartiles"]] == [
                    lower + 0.25,
                    lower + 0.75,
                ]
                assert isclose(length["median_characters"], lower + 0.5)
                assert length["summary"] == interface.text(
                    "quality_analysis.violin_summary",
                    pages="3",
                    measured="2",
                    minimum=str(lower),
                    p25=str(lower),
                    p50=str(lower + 1),
                    p75=str(lower + 1),
                    maximum=str(lower + 1),
                )

    @staticmethod
    def test_five_number_summary_formats_zero_unknown_and_thousands() -> None:
        """Distinguish unknown extrema, exact zero and known lengths."""
        for value, label in (
            (None, "—"),
            (0, "0"),
            (654, "650"),
            (1234, "1\N{THIN SPACE}200"),
            (15412, "15\N{THIN SPACE}000"),
        ):
            measured = 654 if value is not None else 0
            data = analysis_fixture()
            data["selection"] = {
                "cells": [
                    {
                        "grade": "FA",
                        "importance": "High",
                        "year": 2026,
                        "histogram": [{"value": value, "count": measured}]
                        if value is not None
                        else [],
                    },
                ],
                "last_year": 2026,
                "articles": data["articles"],
                "defaults": [{"articles": data["articles"]}],
                "authors": [],
            }
            data["lengths"] = [
                {
                    "group": "grade",
                    "grade": "FA",
                    "importance": None,
                    "pages": 15412,
                    "measured": measured,
                    "median_characters": value,
                },
            ]
            for locale in ("en", "zh-hans", "zh-hant"):
                interface = Interface(locale)
                result = quality_analysis_context(data, interface)
                summary = result["quality_analysis"]["lengths"][0]["summary"]
                assert summary == interface.text(
                    "quality_analysis.violin_summary",
                    pages="15\N{THIN SPACE}412",
                    measured=str(measured),
                    minimum=label,
                    p25=label,
                    p50=label,
                    p75=label,
                    maximum=label,
                )


class QualityResourceHTTPTests(unittest.TestCase):
    """Serve saved generations without source reads or writes."""

    def test_length_plots_exclude_measured_lists(self) -> None:
        """Exclude lists from prepared and applied distributions."""
        data = _catalog_fixture(count=4)
        selection = data["analysis"]["selection"]
        for article, (grade, level, prose) in zip(
            selection["articles"],
            (
                ("FA", "High", 0),
                ("FA", "High", 2000),
                ("FL", "High", 100_000),
                ("FL", "Low", 150_000),
            ),
            strict=True,
        ):
            article.update(
                grade=grade, importance=level, prose_characters=prose
            )
        cells = catalog_cells(selection["articles"])
        selection["cells"] = cells
        defaults = selection["defaults"][0]
        defaults.update(
            grade_totals=[
                {"grade": grade, "pages": 2} for grade in ("FA", "FL")
            ],
            importance_totals=[
                {"importance": "High", "pages": 3},
                {"importance": "Low", "pages": 1},
            ],
            lengths=[
                {
                    "group": "importance",
                    "grade": None,
                    "importance": level,
                    "pages": count,
                    "measured": count,
                    "median_characters": median,
                    "central_68_high": 150_000,
                }
                for level, count, median in (
                    ("High", 3, 2000),
                    ("Low", 1, 150_000),
                )
            ],
            length_groups=violin_groups(
                cells, first_year=2009, last_year=2026
            ),
        )
        browser, resources = prepare_quality_view(
            data, None, None, "en", navigation={}, resource_prefix=_PREFIX
        )
        analysis = json.loads(browser)["context"]["quality_analysis"]
        high, low = analysis["importance_totals"]
        assert (high["pages"], low["pages"]) == (3, 1)
        assert analysis["grades"][0]["pages"] == 4
        assert analysis["length_scale_maximum"] == 25_000
        assert high["length"]["pages"] == high["length"]["measured"] == 2
        assert high["length"]["median_characters"] == 1000
        assert high["length"]["central_68_high"] == 1680
        assert high["length"]["density"][-1]["position"] == 2000
        assert low["length"]["measured"] == 0
        assert low["length"]["median_characters"] is None
        assert low["length"]["extrema"] == low["length"]["density"] == []

        runtime = Path(self.enterContext(TemporaryDirectory()))
        quality_pages.save(
            quality_pages.path_for(runtime, "en"),
            browser,
            (),
            resources=resources,
        )
        client = self.enterContext(TestClient(create_app(runtime)))
        response = client.get(
            directory_url(
                analysis["directory_url"],
                {
                    "view": "summary",
                    "cells": ["FA:High", "FL:High", "FL:Low"],
                },
            )
        )
        assert response.status_code == HTTPStatus.OK
        summary = response.json()
        assert sum(cell["pages"] for cell in summary["cells"]) == 4
        assert summary["coverage"]["length"] == 4
        assert summary["lengths"]["grade"].keys() == {"FA"}
        assert summary["lengths"]["importance"].keys() == {"High"}
        assert (
            summary["lengths"]["importance"]["High"]
            == summary["lengths"]["grade"]["FA"]
        )

    def test_first_sort_uses_grade_and_importance_ranks(self) -> None:
        """Check preset IDs and the first sort of each field."""
        data = _catalog_fixture(count=5)
        analysis = data["analysis"]
        analysis["all_grades"] = True
        articles = analysis["selection"]["articles"]
        cells = ["FL:Low", "A:Top", "FA:Mid", "Unassessed:Unknown", "GA:High"]
        for article, cell in zip(articles, cells, strict=True):
            article["grade"], article["importance"] = cell.split(":")
        browser, resources = prepare_quality_view(
            data, None, None, "en", navigation={}, resource_prefix=_PREFIX
        )
        model = json.loads(browser)["context"]["quality_analysis"]
        assert [row["page_id"] for row in model["articles"]] == [5, 4, 3, 2, 1]
        runtime = Path(self.enterContext(TemporaryDirectory()))
        quality_pages.save(
            quality_pages.path_for(runtime, "en"),
            browser,
            (),
            resources=resources,
        )
        client = self.enterContext(TestClient(create_app(runtime)))
        for controls, ids in (
            ({}, [5, 4, 3, 2, 1]),
            ({"column": 1}, [1, 2, 3, 4, 5]),
            ({"column": 2}, [3, 1, 2, 5, 4]),
            ({"column": 2, "descending": False}, [5, 2, 1, 3, 4]),
            ({"column": 3}, [2, 5, 3, 1, 4]),
            ({"column": 3, "descending": False}, [1, 3, 5, 2, 4]),
        ):
            with self.subTest(controls=controls):
                url = directory_url(
                    model["directory_url"],
                    {"view": "articles", "cells": cells, **controls},
                )
                response = client.get(url)
                assert response.status_code == HTTPStatus.OK
                assert [row[0] for row in response.json()["rows"]] == ids

    def test_directory_edit_column_values_and_sort_keys(self) -> None:
        """Sort UTC instants and public names with gaps last."""
        data = _catalog_fixture(count=3)
        data["analysis"]["article_metadata"] = {
            "1": {
                "created_at": "2024-03-01T00:59:59+01:00",
                "latest_at": "2026-03-01T09:31:59Z",
                "creator": "Zoe",
                "last_editor": "Ada Example",
            },
            "2": {
                "created_at": "2024-03-01T00:00:00Z",
                "latest_at": "2026-03-01T09:31:01Z",
                "creator": "Alice",
                "last_editor": "192.0.2.1",
            },
        }
        browser, resources = prepare_quality_view(
            data, None, None, "en", navigation={}, resource_prefix=_PREFIX
        )
        model = json.loads(browser)["context"]["quality_analysis"]
        unknown, anonymous, named = model["articles"]
        assert "creator" not in unknown
        assert anonymous["last_editor"]["url"] is None
        assert named["last_editor"]["url"].endswith("User%3AAda_Example")
        runtime = Path(self.enterContext(TemporaryDirectory()))
        quality_pages.save(
            quality_pages.path_for(runtime, "en"),
            browser,
            (),
            resources=resources,
        )
        client = self.enterContext(TestClient(create_app(runtime)))
        for column, default in (
            (9, [2, 1]),
            (10, [1, 2]),
            (11, [2, 1]),
            (12, [1, 2]),
        ):
            for options, ids in (
                ({}, default),
                ({"descending": column > 10}, default[::-1]),
            ):
                controls = {
                    "view": "articles",
                    "cells": ["FA:High"],
                    "column": column,
                    **options,
                }
                url = directory_url(model["directory_url"], controls)
                response = client.get(url)
                assert response.status_code == HTTPStatus.OK
                assert "192.0.2.1" not in response.text
                rows = response.json()["rows"]
                assert [row[0] for row in rows] == [*ids, 3]
                html = client.get(url, headers={"Accept": "text/html"}).text
                assert (
                    'href="https://zh.wikipedia.org/wiki/User%3AAda_Example"'
                    in html
                )
                assert "2024-02-29 23:59" in html
                assert 'data-sort="2024-02-29T23:59:59+00:00"' in html
                assert "192.0.2.1" not in html
        invalid = directory_url(
            model["directory_url"], {"view": "articles", "column": 13}
        )
        assert client.get(invalid).status_code == HTTPStatus.BAD_REQUEST

    def test_advanced_filters_use_directory_edit_times_and_attribution(
        self,
    ) -> None:
        """Filter known evidence before selecting a page."""
        data = _contributor_fixture()
        analysis = data["analysis"]
        articles = analysis["selection"]["articles"]
        analysis["article_metadata"] = {
            "1": {
                "created_at": "2024-03-01T00:59:59+01:00",
                "latest_at": "2026-03-01T09:30:59.999999Z",
            },
        }
        articles[1].update(
            authorship_start_timestamp="2024-03-01T00:00:00Z",
            authorship_end_revision=articles[1]["article_revision_id"],
            authorship_end_timestamp="2026-03-01T09:31:00Z",
        )
        articles[2].update(
            authorship_end_revision=articles[2]["article_revision_id"] - 1,
            authorship_end_timestamp="2025-01-01T00:00:00Z",
        )
        articles[2]["authorship_editors"][1]["prose_characters"] = None
        articles[3]["authorship_available"] = False
        articles[4]["authorship_editors"][1]["name"] = None
        browser, resources = prepare_quality_view(
            data, None, None, "en", navigation={}, resource_prefix=_PREFIX
        )
        directory = json.loads(browser)["context"]["quality_analysis"][
            "directory_url"
        ]
        runtime = Path(self.enterContext(TemporaryDirectory()))
        quality_pages.save(
            quality_pages.path_for(runtime, "en"),
            browser,
            (),
            resources=resources,
        )
        client = self.enterContext(TestClient(create_app(runtime)))

        def query(expression: str, **options: object) -> dict:
            """Return a directory page filtered by the expression."""
            response = client.get(
                directory_url(
                    directory,
                    {
                        "view": "articles",
                        "cells": ["FA:High"],
                        "expression": expression,
                        **options,
                    },
                )
            )
            assert response.status_code == HTTPStatus.OK
            return response.json()

        # A missing wiki observation leaves saved dates usable.
        mixed = query('created("2024-02-29") | has_wiki("en")')
        assert [row[0] for row in mixed["rows"]] == [1]
        assert mixed["advanced"]["unknown"] == 12
        index = self.enterContext(patch("data.articles.query_index.load"))
        combined = (
            'created("..2024-02-29") & last_edit("2026-03-01T09:30Z")'
            ' & author({"paged_editor_01", "Other"})'
        )
        preview = client.get(
            "/article-list/query/",
            params={"expression": combined, "preview": "1"},
        )
        assert preview.status_code == HTTPStatus.OK
        assert preview.json()["checks"] == []
        for expression, matches, unknown in (
            (combined, [1], 10),
            ('~last_edit("2026-03-01T09:30:59Z")', [2], 11),
            ('created("2024-03-01..")', [2], 11),
            ('author("Paged Editor 03")', [], 3),
            ('author("Paged Editor 03", role="significant")', [3], 2),
            ('~author("Paged Editor 01")', [13], 1),
        ):
            with self.subTest(expression=expression):
                result = query(expression)
                assert [row[0] for row in result["rows"]] == matches
                assert result["advanced"] == {
                    "source": "directory",
                    "generation": None,
                    "observed_at": None,
                    "unknown": unknown,
                }
        page = query('author("Paged Editor 01", role="significant")', page=2)
        assert page["total"] == 12
        assert [row[0] for row in page["rows"]] == [2, 1]
        summary = query(combined, view="summary")
        assert summary["advanced"] == query(combined)["advanced"]
        assert summary["coverage"]["total"] == 1
        assert sum(cell["pages"] for cell in summary["cells"]) == 1
        index.assert_not_called()

    def test_filters_select_the_overview_and_both_directories(self) -> None:
        """Apply title and contributor filters to the full cohort."""
        data = _contributor_fixture()
        articles = data["analysis"]["selection"]["articles"]
        articles[1].update(
            title="超級馬力歐銀河2",
            creation_year=2025,
            prose_characters=4000,
        )
        articles[2]["title"] = "Known empty history"
        articles[3]["title"] = "Known creator"
        articles[12].update(
            title="Historical contribution",
            creation_year=None,
            prose_characters=None,
        )
        data["analysis"]["article_metadata"] = {
            "2": {
                "public_editors": [
                    "Paged Editor 01",
                    "Paged Editor 02",
                    "Past Editor",
                ],
            },
            "3": {"public_editors": []},
            "4": {"creator": "Creator without attribution"},
            "13": {"public_editors": ["Paged Editor 01", "Past Editor"]},
        }
        browser, resources = prepare_quality_view(
            data, None, None, "en", navigation={}, resource_prefix=_PREFIX
        )
        directory = json.loads(browser)["context"]["quality_analysis"][
            "directory_url"
        ]
        runtime = Path(self.enterContext(TemporaryDirectory()))
        quality_pages.save(
            quality_pages.path_for(runtime, "en"),
            browser,
            (),
            resources=resources,
        )
        client = self.enterContext(TestClient(create_app(runtime)))

        def query(view: str, **options: object) -> str:
            """Apply one view to the requested contributor and title.

            Returns:
                The directory URL with those filters.
            """
            return directory_url(
                directory,
                {
                    "view": view,
                    "cells": ["FA:High"],
                    "author": "past_editor",
                    "role": "all",
                    **options,
                },
            )

        participation = client.get(query("summary")).json()
        assert participation["participation_incomplete"] is True
        assert participation["coverage"] == {
            "total": 2,
            "authorship": 2,
            "dates": 2,
            "length": 1,
        }
        assert participation["undated"] == 1
        assert participation["author_counts"]["Paged Editor 01"] == 1
        coverage = client.get(query("coverage", value="length")).json()
        assert [row["title"] for row in coverage["rows"]] == [
            "Historical contribution",
        ]

        filters = {"search": "马力欧"}
        summary = client.get(query("summary", **filters)).json()
        assert "participation_incomplete" not in summary
        assert summary["cells"] == [
            {
                "grade": "FA",
                "importance": "High",
                "year": 2025,
                "pages": 1,
                "measured": 1,
            }
        ]
        assert summary["lengths"]["grade"]["FA"]["quartiles"] == [4000, 4000]
        assert summary["author_totals"]["Paged Editor 01"]["prose"] == 600
        page = client.get(query("articles", **filters)).json()
        assert [row[0] for row in page["rows"]] == [2]
        assert "cohort" not in page
        chart = client.get(
            query("chart", group="grade", value="FA", year=2025, **filters),
        ).json()
        assert [row[0] for row in chart["rows"]] == [2]

        _check_filtered_contributors(client, query("authors", **filters))

        for role in ("main", "significant"):
            empty = client.get(query("summary", role=role)).json()
            assert empty["coverage"]["total"] == 0
            assert empty["cells"] == []
            assert "participation_incomplete" not in empty

        summary = client.get(
            query("summary", search="Known empty history"),
        ).json()
        assert summary["coverage"]["total"] == 0
        assert "participation_incomplete" not in summary
        summary = client.get(
            query(
                "summary",
                search="Known creator",
                author="Creator_without_attribution",
            ),
        ).json()
        assert summary["coverage"]["total"] == 1
        assert "participation_incomplete" not in summary

        major = client.get(
            query(
                "summary",
                author="Paged Editor 01",
                role="significant",
                search="Historical contribution",
            )
        ).json()
        assert major["coverage"]["total"] == 1

    def test_creator_only_keeps_attribution_across_views(self) -> None:
        """Keep verified creators eligible under the selected role."""
        data = _contributor_fixture()
        data["analysis"]["selection"]["articles"][0].update(
            title="Created by contributor", prose_characters=None
        )
        data["analysis"]["article_metadata"] = {
            "1": {"creator": "Paged Editor 01"},
            "2": {"creator": "Paged_Editor_02"},
            "3": {"creator": "Former Creator"},
            "4": {"creator": None, "public_editors": ["Paged Editor 01"]},
            "13": {"creator": "Paged Editor 01"},
        }
        context = quality_analysis_context(data["analysis"], Interface("en"))
        assert context["quality_analysis"]["matrix"]["creators"] == {
            "1": "Paged Editor 01",
            "2": "Paged_Editor_02",
            "3": "Former Creator",
            "13": "Paged Editor 01",
        }
        browser, resources = prepare_quality_view(
            data, None, None, "en", navigation={}, resource_prefix=_PREFIX
        )
        directory = json.loads(browser)["context"]["quality_analysis"][
            "directory_url"
        ]
        runtime = Path(self.enterContext(TemporaryDirectory()))
        quality_pages.save(
            quality_pages.path_for(runtime, "en"),
            browser,
            (),
            resources=resources,
        )
        client = self.enterContext(TestClient(create_app(runtime)))

        def query(view: str, **options: object) -> str:
            """Encode a creator search for one directory view.

            Returns:
                The URL for those controls in the saved generation.
            """
            return directory_url(
                directory,
                {
                    "view": view,
                    "cells": ["FA:High"],
                    "author": "paged_editor_01 | former_creator",
                    "role": "main",
                    "creator_only": True,
                    **options,
                },
            )

        for role, wanted in (
            ("main", {1}),
            ("significant", {1, 13}),
            ("all", {1, 3, 13}),
        ):
            with self.subTest(role=role):
                page = client.get(query("articles", role=role)).json()
                assert {row[0] for row in page["rows"]} == wanted
                summary = client.get(query("summary", role=role)).json()
                assert summary["coverage"]["total"] == len(wanted)

        partial = client.get(query("articles", author="paged editor")).json()
        assert partial["rows"] == []
        assert partial["suggestions"] == ["Paged Editor 01", "Paged_Editor_02"]
        chart = client.get(query("chart", group="grade", value="FA")).json()
        assert [row[0] for row in chart["rows"]] == [1]
        coverage = client.get(query("coverage", value="length")).json()
        assert [row["title"] for row in coverage["rows"]] == [
            "Created by contributor",
        ]
        assert client.get(query("articles", author="")).json()["total"] == 13
        assert (
            client.get(query("articles", creator_only=False)).json()["total"]
            == 12
        )
        assert (
            client.get(query("articles", creator_only="true")).status_code
            == HTTPStatus.BAD_REQUEST
        )

        leaderboard = client.get(query("authors"))
        [detail_url] = findall(
            r'href="([^"]+)" data-quality-detail="quality-author-user-1"',
            leaderboard.text,
        )
        detail = client.get(unescape(detail_url))
        assert detail.status_code == HTTPStatus.OK
        assert findall(r'<tr data-matrix-page="(\d+)"', detail.text) == ["1"]

    @staticmethod
    def test_prepared_model_uses_current_navigation_and_styles() -> None:
        """Serve saved results with the current menu and filters."""
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            preset = quality_pages.path_for(runtime, "zh-hant")
            model, resources = prepare_quality_view(
                _catalog_fixture(),
                None,
                None,
                "zh-hant",
                navigation={},
                resource_prefix="/article-list/resources/zh-hant/all/current/",
            )
            quality_pages.save(preset, model, (), resources=resources)
            with TestClient(create_app(runtime)) as client:
                response = client.get("/article-list/?lang=zh-hant")
                css_digest = sha256(
                    client.get("/quality_analysis.css").content
                ).hexdigest()
            assert response.status_code == HTTPStatus.OK
            page = response.text
            assert "Catalog-only article 100 " in page
            assert f'href="/quality_analysis.css?v={css_digest}"' in page
            assert "<summary>條目列表</summary>" in page
            assert '<a href="/article-list/" aria-current="page">' in page
            assert (
                '<a href="/article-list-enwiki/">英語維基百科條目</a>' in page
            )

    @staticmethod
    def test_article_popup_links_keep_their_generation_and_kind() -> None:
        """Read one popup from its original localized preset."""
        locale = "zh-hant"
        data = _catalog_fixture(count=3)
        analysis = data["analysis"]
        row = analysis["selection"]["articles"][0]
        row.update(
            article_revision_id=601,
            authorship_end_revision=601,
            authorship_end_timestamp="2026-04-01T01:01:01Z",
            authorship_start_revision=101,
            authorship_start_timestamp="2009-09-10T01:02:03Z",
        )
        prose = [{"count": 10845, "at": _NOW.isoformat()}]
        analysis["article_metadata"] = {
            "1": {
                "created_at": "2009-09-10T01:02:03Z",
                "prose": prose,
            },
        }

        def prepare() -> tuple[str, dict[str, str]]:
            """Return one locally prepared current-revision preset."""
            return prepare_quality_view(
                data,
                None,
                None,
                locale,
                navigation={},
                resource_prefix=f"/article-list/resources/{locale}/all/current/",
            )

        with TemporaryDirectory() as temporary:
            preset = quality_pages.path_for(
                Path(temporary),
                locale,
            )
            browser, resources = prepare()
            model = json.loads(browser)["context"]["quality_analysis"]
            article = model["articles"][-1]
            assert article["page_id"] == 1
            assert article["authorship"] == {
                "available": True,
                "main_available": True,
            }
            assert "details" not in article
            assert "authorship_editors" not in article
            quality_pages.save(
                preset,
                browser,
                (1,),
                resources=resources,
            )
            row["article_revision_id"] = row["authorship_end_revision"] = 602
            updated, resources = prepare()
            quality_pages.save(
                preset,
                updated,
                (2,),
                resources=resources,
            )
            with TestClient(create_app(Path(temporary))) as client:
                initial = client.get(
                    "/article-list/?lang=zh-hant&render=html",
                )
                assert initial.status_code == HTTPStatus.OK
                assert '<dialog id="quality-article-' not in initial.text
                for kind in ("details", "authorship"):
                    assert (
                        f'data-quality-detail="quality-article-1-{kind}"'
                        in initial.text
                    )
                _check_popup_generation(article, initial.text)

                with patch(
                    "webservice.server.chart_data",
                    side_effect=AssertionError("dialog recalculated history"),
                ):
                    details = client.get(article["article_detail_url"])
                proof = client.get(article["authorship_detail_url"])
                assert details.status_code == HTTPStatus.OK
                assert proof.status_code == HTTPStatus.OK
                assert details.headers["Content-Language"] == "zh-Hant"
                assert '<dialog id="quality-article-1-details"' in details.text
                assert 'data-prose-unit="字"' in details.text
                assert (
                    '<a href="https://zh.wikipedia.org/w/index.php?oldid=101">'
                    '<time datetime="2009-09-10T01:02:03Z">'
                ) in details.text
                assert (
                    '<a href="https://zh.wikipedia.org/w/index.php?oldid=601">'
                    '<time datetime="2026-04-01T01:01:01Z">'
                ) in details.text
                assert "查看本次分析的版本" not in details.text
                assert [
                    json.loads(value)
                    for value in findall(
                        r"data-quality-history='([^']+)'",
                        details.text,
                    )
                ] == [
                    {
                        "created_at": "2009-09-10T01:02:03Z",
                        "prose": prose,
                        "spans": [],
                        "colors": {},
                        "labels": {},
                    }
                ]
                assert "data-quality-history" not in proof.text
                assert (
                    '<dialog id="quality-article-1-authorship"' in proof.text
                )
                assert (
                    '<a href="https://zh.wikipedia.org/w/index.php?'
                    'oldid=601">查看本次分析的版本</a>'
                ) in proof.text
                assert "2026年4月1日" not in proof.text
                assert "2009-09-10T01:02:03Z" not in proof.text

                for page_id, status in (
                    (3, HTTPStatus.NOT_FOUND),
                    (0, HTTPStatus.BAD_REQUEST),
                ):
                    url = directory_url(
                        model["directory_url"],
                        {
                            "view": "article",
                            "page_id": page_id,
                            "value": "authorship",
                        },
                    )
                    assert client.get(url).status_code == status

    @staticmethod
    def test_native_charts_are_prepared_once() -> None:
        """Keep results in the initial response and an eager view."""
        data = _catalog_fixture()
        saved, resources = prepare_quality_view(
            data,
            None,
            None,
            "en",
            navigation={},
            resource_prefix=_PREFIX,
        )
        model = json.loads(saved)
        assert model["native_charts"]["grades_svg"].startswith("<svg ")
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            preset = quality_pages.path_for(runtime, "en")
            quality_pages.save(preset, saved, (), resources=resources)
            with (
                TestClient(create_app(runtime)) as client,
                patch(
                    "webservice.pages.render_prepared_charts",
                    side_effect=AssertionError("Unexpected chart generation"),
                ),
            ):
                response = client.get(
                    "/article-list/?lang=en",
                    headers={
                        "Accept": "text/html",
                        "Sec-Fetch-Mode": "navigate",
                    },
                )
                assert response.status_code == HTTPStatus.OK
                shell, staged = response.text.split(
                    "<template data-quality-results-template>",
                    1,
                )
                assert "data-quality-results-loading" in shell
                assert "data-quality-matrix" in shell
                assert "data-analysis-pie=" not in shell
                assert "<tr data-analysis-row " not in shell
                assert "lang=en&amp;render=html" in shell
                assert "data-quality-results" in staged
                assert response.text.count("data-analysis-pie=") == 2
                assert 'data-chart-year="2026"' in response.text
                assert response.text.count("<tr data-analysis-row ") == 10
                assert "data-quality-figures" not in response.text
                assert "/app.js?" not in response.text
                eager = client.get("/article-list/?lang=en&render=html")
                assert eager.status_code == HTTPStatus.OK
                assert "data-quality-results-template" not in eager.text
                assert eager.text.count("data-analysis-pie=") == 2
                assert eager.text.count("<tr data-analysis-row ") == 10
                assert "data-authorship-basis" not in eager.text
                assert "data-matrix-from" not in eager.text
                assert "render=html&amp;lang=zh-hans" in eager.text
                assert (
                    client.get("/article-list/?lang=en").text.split(
                        "<footer>",
                        1,
                    )[0]
                    == response.text.split("<footer>", 1)[0]
                )
                body = client.get(
                    "/article-list/?lang=en",
                    headers={"Accept": PAGE_DATA_TYPE},
                ).json()
                assert "native_charts" not in body
                assert "charts" not in body["context"]["quality_analysis"]

    @staticmethod
    def test_get_head_etag_and_gzip_reuse() -> None:
        """Keep resource locale independent of request cookies."""
        content = json.dumps({"extra": ["saved article"] * 200})
        name = _resource(content)
        with TemporaryDirectory() as directory:
            root = Path(directory)
            preset = quality_pages.path_for(
                root,
                "en",
            )
            quality_pages.save(
                preset,
                '{"generation":1}',
                (1,),
                resources={name: content},
            )
            before = {
                path: path.stat().st_mtime_ns
                for path in root.rglob("*")
                if path.is_file()
            }
            client = TestClient(create_app(root))
            with patch(
                "webservice.asset_cache.encoded_response",
                wraps=encoded_response,
            ) as compress:
                response = client.get(
                    _PREFIX + name,
                    headers={
                        "Accept-Encoding": "gzip",
                        "Accept-Language": "zh-Hant",
                        "Cookie": "aranami-language=zh-hans",
                    },
                )
                assert response.status_code == HTTPStatus.OK
                assert response.text == content
                assert response.headers["Content-Encoding"] == "gzip"
                assert response.headers["Content-Language"] == "en"
                assert response.headers["Content-Type"].startswith(
                    "application/json",
                )
                assert (
                    response.headers["Cache-Control"]
                    == "public, max-age=0, must-revalidate"
                )
                assert response.headers["Vary"] == "Accept-Encoding"
                assert "Set-Cookie" not in response.headers
                head = client.head(
                    _PREFIX + name,
                    headers={"Accept-Encoding": "gzip"},
                )
                assert head.status_code == HTTPStatus.OK
                assert not head.content
                assert (
                    head.headers["Content-Length"]
                    == response.headers["Content-Length"]
                )
                plain = client.get(
                    _PREFIX + name,
                    headers={"Accept-Encoding": "identity"},
                )
                assert plain.text == content
                assert "Content-Encoding" not in plain.headers
                unchanged = client.get(
                    _PREFIX + name,
                    headers={"If-None-Match": response.headers["ETag"]},
                )
                assert unchanged.status_code == HTTPStatus.NOT_MODIFIED
                assert not unchanged.content
                compress.assert_called_once()
            assert before == {
                path: path.stat().st_mtime_ns
                for path in root.rglob("*")
                if path.is_file()
            }
            assert (
                client.get("/article-list/?lang=en").headers["Cache-Control"]
                == "no-store"
            )
            wrong_locale = client.get(
                _PREFIX.replace("/en/", "/zh-hant/") + name,
            )
            assert wrong_locale.status_code == HTTPStatus.NOT_FOUND
            assert wrong_locale.headers["Cache-Control"] == "no-store"
            notify(root)
            withdrawn = client.get(
                _PREFIX + name,
                headers={"If-None-Match": response.headers["ETag"]},
            )
            assert withdrawn.status_code == HTTPStatus.NOT_FOUND
            assert withdrawn.headers["Cache-Control"] == "no-store"

    @staticmethod
    def test_previous_generation_survives_refresh_without_mixing_content() -> (
        None
    ):
        """Retain in-flight URLs and expire older cached entries."""
        with TemporaryDirectory() as directory:
            root = Path(directory)
            path = quality_pages.path_for(
                root,
                "en",
            )
            client = TestClient(create_app(root))
            old = _resource('{"generation":1}')
            for generation in (1, 2, 2, 3):
                content = json.dumps(
                    {"generation": generation},
                    separators=(",", ":"),
                )
                name = _resource(content)
                quality_pages.save(
                    path,
                    content,
                    (generation,),
                    resources={name: content},
                )
                response = client.get(_PREFIX + name)
                assert response.status_code == HTTPStatus.OK
                assert response.json() == {"generation": generation}
                previous = client.get(_PREFIX + old)
                if generation < 3:
                    assert previous.status_code == HTTPStatus.OK
                    assert previous.json() == {"generation": 1}
                else:
                    assert previous.status_code == HTTPStatus.NOT_FOUND
                    assert previous.headers["Cache-Control"] == "no-store"

    @staticmethod
    def test_coverage_pages_recover_after_their_directory_expires() -> None:
        """Keep coverage available after the tab's directory expires."""
        with TemporaryDirectory() as directory:
            root = Path(directory)
            paths = []
            for generation in (1, 2, 3):
                data = _coverage_fixture()
                analysis = data["analysis"]
                articles = analysis["selection"]["articles"]
                title = f"Coverage generation {generation}"
                articles[0]["title"] = articles[2]["title"] = title
                analysis["assessment_comparison"]["rows"][0]["title"] = title
                browser, resources = prepare_quality_view(
                    data,
                    None,
                    None,
                    "en",
                    navigation={},
                    resource_prefix=_PREFIX,
                )
                quality_pages.save(
                    quality_pages.path_for(root, "en"),
                    browser,
                    (generation,),
                    resources=resources,
                )
                paths.append(
                    json.loads(browser)["context"]["quality_analysis"][
                        "directory_url"
                    ]
                )

            filters = {"cells": ["FA:High"], "search": "Coverage"}
            with TestClient(create_app(root)) as client:
                article_url = directory_url(
                    paths[0], {**filters, "view": "articles"}
                )
                assert (
                    client.get(article_url).status_code == HTTPStatus.NOT_FOUND
                )
                for path, generation in zip(paths, (3, 2, 3), strict=True):
                    current = paths[generation - 1].rsplit("/", 1)[1]
                    title = f"Coverage generation {generation}"
                    for kind in ("total", "authorship", "dates", "length"):
                        url = directory_url(
                            path,
                            {**filters, "view": "coverage", "value": kind},
                        )
                        result = client.get(url)
                        assert result.status_code == HTTPStatus.OK
                        document = result.json()
                        assert document["directory_generation"] == current
                        assert [row["title"] for row in document["rows"]] == [
                            title
                        ]
                        html = client.get(url, headers={"Accept": "text/html"})
                        assert html.status_code == HTTPStatus.OK
                        assert 'data-quality-page="coverage"' in html.text
                        assert f"{title}</a>" in html.text
                        assert current in html.text
                notify(root)
                assert client.get(url).status_code == HTTPStatus.NOT_FOUND

    @staticmethod
    def test_invalid_digest_and_missing_resources_fail_closed() -> None:
        """Reject damaged resources without caching them."""
        with TemporaryDirectory() as directory:
            root = Path(directory)
            path = quality_pages.path_for(
                root,
                "en",
            )
            client = TestClient(create_app(root))
            content = '{"saved":true}'
            name = _resource(content)
            quality_pages.save(path, content, (1,), resources={name: content})
            path.write_bytes(path.read_bytes().replace(b"true", b"false"))
            response = client.get(_PREFIX + name)
            assert response.status_code == HTTPStatus.NOT_FOUND
            assert response.headers["Cache-Control"] == "no-store"
            for suffix in ("catalog-no-digest.json", name + "?lang=en"):
                assert (
                    client.get(_PREFIX + suffix).status_code
                    == HTTPStatus.NOT_FOUND
                )

    @staticmethod
    def test_directory_reads_only_requested_rows() -> None:
        """Page a private catalog and search all its articles."""
        data = _coverage_fixture()
        selection = data["analysis"]["selection"]
        selection["articles"][49]["title"] = "超級馬力歐銀河2"
        data["analysis"].setdefault("article_metadata", {}).setdefault(
            "100", {}
        )["public_editors"] = ["Past Editor"]
        selection["cells"] = [
            {
                "grade": "FA",
                "importance": "High",
                "year": 2026,
                "pages": 100,
                "measured": 98,
                "histogram": [{"value": 1000, "count": 98}],
                "density": [{"position": 1000, "density": 1}],
            },
        ]
        browser, resources = prepare_quality_view(
            data,
            None,
            None,
            "en",
            navigation={},
            resource_prefix=_PREFIX,
        )
        directory = next(
            name for name in resources if name.startswith("directory-")
        )
        assert not any(name.startswith("catalog-") for name in resources)
        metadata = json.loads(browser)["context"]["quality_analysis"]["matrix"]
        assert "extra" not in metadata
        assert metadata["total"] == 100
        assert "超級馬力歐" not in browser

        def query(**options: object) -> str:
            """Encode one compact directory query.

            Returns:
                The relative path to the selected directory view.
            """
            request = {
                "view": "articles",
                "cells": ["FA:High"],
                **options,
            }
            encoded = (
                urlsafe_b64encode(
                    json.dumps(request, ensure_ascii=False).encode(),
                )
                .decode()
                .rstrip("=")
            )
            return f"{_PREFIX}{directory}?q={encoded}"

        with TemporaryDirectory() as temporary:
            quality_pages.save(
                quality_pages.path_for(Path(temporary), "en"),
                browser,
                (),
                resources=resources,
            )
            with TestClient(create_app(Path(temporary))) as client:
                native = client.get("/article-list/?lang=en&render=html").text
                assert native.count("<tr data-analysis-row ") == 10
                assert "data-page-ids=" not in native
                assert (
                    client.get(_PREFIX + directory).status_code
                    == HTTPStatus.BAD_REQUEST
                )
                page = client.get(query(page=2)).json()
                assert [row[0] for row in page["rows"]] == list(
                    range(90, 80, -1)
                )
                assert (page["total"], page["page"]) == (100, 2)
                _check_directory_html(client, query)
                for search in (
                    query(search="Unknown | 马力欧"),
                    query(search="^Unknown$|銀河[12]$", regex=True),
                ):
                    assert [
                        row[0] for row in client.get(search).json()["rows"]
                    ] == [50]
                assert all(
                    client.get(query(regex=regular, **options)).json()["total"]
                    == 0
                    for regular in (False, True)
                    for options in (
                        {"search": "马力欧", "script_sensitive": True},
                        {"search": "catalog-only", "case_sensitive": True},
                    )
                )
                assert client.get(query(search="[", regex=True)).json() == {
                    "regex_error": True,
                }
                assert (
                    client.get(query(size=101)).status_code
                    == HTTPStatus.BAD_REQUEST
                )
                for url, expected in (
                    (query(view="chart", group="grade", value="FA"), 100),
                    (query(view="coverage", value="authorship"), 98),
                ):
                    result = client.get(url).json()
                    assert result["total"] == expected
                    assert len(result["rows"]) == 10
                _check_coverage_pages(client, query)
                author = data["authorship"]["authors"][0]["name"]
                _check_contributor_search(client, query, author)
                summary = client.get(query(view="summary")).json()
                assert "rows" not in summary
                assert "histogram" not in summary["cells"][0]
                assert summary["author_totals"][author] == {
                    "prose": 1100,
                    "bytes": 1600,
                    "weighted": 22_000,
                }
                detail = client.get(f"{_PREFIX}author-1-significant.html")
                assert detail.status_code == HTTPStatus.OK
                assert 'id="quality-author-user-1-significant"' in detail.text
                assert 'data-sort="550"' in detail.text
                assert summary["coverage"] == {
                    "total": 100,
                    "authorship": 2,
                    "dates": 98,
                    "length": 98,
                }
                length = summary["lengths"]["grade"]["FA"]
                assert length["quartiles"] == [1000, 1000]
                assert length["density"] == []


class QualityDirectoryStorageTests(unittest.TestCase):
    """Serve contributor evidence from bounded private resources."""

    @staticmethod
    def test_weighted_contribution_uses_current_grade_groups() -> None:
        """Apply the same weights to equivalent list grades."""
        grades = {
            "Unassessed": 1,
            "Stub": 1,
            "SL": 1,
            "Start": 1,
            "List": 1,
            "C": 3,
            "CL": 3,
            "B": 6,
            "BL": 6,
            "Bplus": 9,
            "GA": 11,
            "A": 16,
            "AL": 16,
            "FA": 20,
            "FL": 20,
        }
        articles = [
            {"page_id": index, "grade": grade}
            for index, grade in enumerate(grades, 1)
        ]
        weights = contribution_weights(articles, Interface("en"))
        assert weights == dict(enumerate(grades.values(), 1))
        missing = author_contribution_measurements(
            [(1, None, 1000), (2, 600, 901)], {1}, weights
        )
        assert missing["weighted_contribution"] is None
        assert missing["weighted_contribution_label"] == "—"
        totals = author_contribution_measurements(
            [(1, 3_801_999, None), (2, 468, None)], None, weights
        )
        assert totals["weighted_contribution"] == 3_802_467
        assert totals["weighted_contribution_label"] == "3\N{THIN SPACE}802"

    @staticmethod
    def test_contributor_display_scale_keeps_the_same_totals() -> None:
        """Keep the same totals in both display scales."""
        contributions = [(1, 347_200, 4100), (2, 105_600, 0)]
        weights = {1: 6, 2: 3}
        for chinese, prose in (
            (True, "45.28"),
            (False, "452.8"),
        ):
            totals = author_contribution_measurements(
                contributions, None, weights, ten_thousands=chinese
            )
            assert totals == {
                "contributed_prose": 452_800,
                "contributed_prose_label": prose,
                "contributed_bytes": 4100,
                "contributed_bytes_label": "5",
                "weighted_contribution": 2_400_000,
                "weighted_contribution_label": "2\N{THIN SPACE}400",
            }

    def _contributor_directory(
        self, data: dict
    ) -> tuple[TestClient, Callable[..., str]]:
        """Serve the prepared directory with its private daily evidence.

        Returns:
            A local client and URL builder for one saved directory.
        """
        browser, resources = prepare_quality_view(
            data, None, None, "en", navigation={}, resource_prefix=_PREFIX
        )
        assert "contribution_days" not in browser
        runtime = Path(self.enterContext(TemporaryDirectory()))
        quality_pages.save(
            quality_pages.path_for(runtime, "en"),
            browser,
            (),
            resources=resources,
        )
        model = json.loads(browser)["context"]["quality_analysis"]

        def url(**options: object) -> str:
            """Return a query against the selected high-grade pages."""
            return directory_url(
                model["directory_url"],
                {"view": "authors", "cells": ["FA:High"], **options},
            )

        return self.enterContext(TestClient(create_app(runtime))), url

    def test_contribution_shards_are_private_and_generation_bound(
        self,
    ) -> None:
        """Keep previous URLs accurate until a visibility change."""
        data = _contributor_fixture()
        runtime = Path(self.enterContext(TemporaryDirectory()))
        path = quality_pages.path_for(runtime, "en")
        client = self.enterContext(TestClient(create_app(runtime)))

        def publish() -> tuple[str, set[str]]:
            """Publish a prepared model.

            Returns:
                Its filtered contributor URL and private shard names.
            """
            model, resources = prepare_quality_view(
                data, None, None, "en", navigation={}, resource_prefix=_PREFIX
            )
            quality_pages.save(path, model, (), resources=resources)
            directory = quality_pages.current_directory(path)
            assert directory is not None
            saved = json.loads(resources[directory])
            assert "article_metadata" not in saved
            assert "metadata-" not in model
            names = set(saved["metadata_shards"]) - {None}
            assert names
            assert all(name in resources for name in names)
            url = directory_url(
                _PREFIX + directory,
                {
                    "view": "authors",
                    "cells": ["FA:High"],
                    "contribution_from": "2026-01-02",
                    "contribution_to": "2026-01-02",
                },
            )
            return url, names

        old, prior = publish()
        metadata = data["analysis"]["article_metadata"]
        metadata["1"]["contribution_days"]["Paged Editor 01"][1][0] = (
            "2026-01-03"
        )
        new, current = publish()
        assert old != new
        assert len(prior - current) == len(current - prior) == 1
        assert prior & current
        for name in prior | current:
            assert (
                client.get(_PREFIX + name).status_code == HTTPStatus.NOT_FOUND
            )
        assert 'data-contributed-prose data-sort="900"' in client.get(old).text
        assert 'data-contributed-prose data-sort="700"' in client.get(new).text
        notify(runtime)
        assert client.get(old).status_code == HTTPStatus.NOT_FOUND
        assert client.get(new).status_code == HTTPStatus.NOT_FOUND

    def test_recent_activity_uses_inclusive_utc_dates(self) -> None:
        """Filter contributors by last activity before pagination."""
        data = _contributor_fixture()
        profiles = data["analysis"]["selection"]["authors"]
        profiles[0]["last_active"] = "2026-11-14T00:00:00Z"
        profiles[1]["last_active"] = "2026-11-13T23:59:59Z"
        profiles[-1]["last_active"] = "2026-11-08T00:05:00+08:00"
        client, url = self._contributor_directory(data)
        with patch("webservice.quality_directory.dt") as clock:
            clock.datetime.now.return_value = _NOW
            for limit, expected in (
                (0, [1]),
                (1, [1, 2]),
                (6, [1, 2]),
                (7, [1, 2, 12]),
            ):
                html = client.get(
                    url(active_days=limit, column=1, descending=False)
                )
                assert html.status_code == HTTPStatus.OK
                assert findall(
                    r'<tr data-matrix-author="Paged Editor (\d+)"', html.text
                ) == [f"{number:02}" for number in expected]
            combined = client.get(
                url(active_days=1, contribution_to="2026-01-02")
            )
            assert findall(
                r'<tr data-matrix-author="([^"]+)"', combined.text
            ) == ["Paged Editor 01"]
            assert 'data-total="12"' in client.get(url()).text
        for bad in (-1, True, "1", 1.5, None):
            assert (
                client.get(url(active_days=bad)).status_code
                == HTTPStatus.BAD_REQUEST
            )
        assert (
            client.get(url(view="articles", active_days=0)).status_code
            == HTTPStatus.BAD_REQUEST
        )

    def test_contribution_period_counts_and_main_article_links(self) -> None:
        """Sum surviving text by day but keep whole-revision roles."""
        client, url = self._contributor_directory(_contributor_fixture())
        day = "2026-01-02"
        filtered = client.get(url(contribution_from=day, contribution_to=day))
        assert filtered.status_code == HTTPStatus.OK
        assert "contribution_days" not in filtered.text
        assert findall(r'<tr data-matrix-author="([^"]+)"', filtered.text) == [
            "Paged Editor 01"
        ]
        # Articles 1 and 2 count. Article 13 adds only text and bytes.
        assert 'data-sort="2" class="analysis-number"><a ' in filtered.text
        assert 'data-contributed-prose data-sort="900"' in filtered.text
        assert 'data-contributed-bytes data-sort="2403"' in filtered.text
        assert 'data-weighted-contribution data-sort="18000"' in filtered.text
        [link] = findall(
            r'href="([^"]+)" data-quality-detail="quality-author-user-1"',
            filtered.text,
        )
        detail = client.get(unescape(link))
        assert detail.status_code == HTTPStatus.OK
        assert findall(r'<tr data-matrix-page="(\d+)"', detail.text) == [
            "1",
            "2",
        ]
        [profile] = findall(
            r'href="([^"]+)"[^>]*'
            r'data-quality-detail="quality-author-user-1-significant"',
            filtered.text,
        )
        _check_contributor_detail(
            client, unescape(profile), Interface("en"), 13
        )
        # The open start includes both days on article 1 only once.
        through = client.get(url(contribution_to=day))
        assert 'data-sort="2" class="analysis-number"><a ' in through.text
        assert 'data-contributed-prose data-sort="1300"' in through.text
        assert 'data-contributed-bytes data-sort="3003"' in through.text
        cleared = client.get(url())
        assert 'data-page="1" data-total="12"' in cleared.text
        assert 'data-contributed-prose data-sort="7300"' in cleared.text
        assert 'data-contributed-bytes data-sort="13013"' in cleared.text

    def test_significant_count_links_to_the_filtered_articles(self) -> None:
        """Count significant pages and carry the reader's selection."""
        client, url = self._contributor_directory(_contributor_fixture())
        ranked = client.get(url(column=8))
        assert ranked.status_code == HTTPStatus.OK
        assert findall(
            r'<td data-sort="(\d+)" class="analysis-number" '
            r"data-significant-count",
            ranked.text,
        ) == ["13", *["1"] * 9]

        day = "2026-01-02"
        narrowed = client.get(
            url(
                search="article 13|article 2",
                contribution_from=day,
                contribution_to=day,
            )
        )
        assert narrowed.status_code == HTTPStatus.OK
        assert 'data-sort="1" class="analysis-number"><a ' in narrowed.text
        dialog_id = "quality-author-user-1-significant-articles"
        [detail] = findall(
            r'<td data-sort="2" class="analysis-number" '
            rf'data-significant-count><a href="([^"]+)" '
            rf'data-quality-detail="{dialog_id}"',
            narrowed.text,
        )
        filtered = client.get(unescape(detail))
        assert filtered.status_code == HTTPStatus.OK
        assert f'id="{dialog_id}"' in filtered.text
        assert "quality-author-info" not in filtered.text
        assert "2026-01-02" in filtered.text
        assert sorted(
            findall(r'<tr data-matrix-page="(\d+)"', filtered.text)
        ) == ["13", "2"]

        detail_options = {
            "view": "author",
            "value": "quality-author-user-1",
            "significant_only": True,
        }
        first = client.get(url(**detail_options))
        final = client.get(_next_quality_page(first.text, Interface("en")))
        assert final.status_code == HTTPStatus.OK
        assert 'data-page="2" data-total="13"' in final.text
        bookmark = client.get(f"{_PREFIX}author-1-significant-articles.html")
        assert bookmark.status_code == HTTPStatus.OK
        assert f'id="{dialog_id}"' in bookmark.text
        assert (
            client.get(url(**detail_options, significant=True)).status_code
            == HTTPStatus.BAD_REQUEST
        )

    def test_period_totals_exclude_earlier_work_on_the_same_article(
        self,
    ) -> None:
        """Count only the work done in range on the selected article."""
        data = _contributor_fixture()
        days = data["analysis"]["article_metadata"]["1"]["contribution_days"]
        days["Paged Editor 01"] = [
            ["2025-12-31", 400, 600],
            ["2026-01-01", 100, 200],
            ["2026-06-01", 100, 201],
        ]
        client, url = self._contributor_directory(data)
        selection = {"search": "article 1 long title"}
        period = {
            "contribution_from": "2026-01-01",
            "contribution_to": "2026-12-26",
        }
        result = client.get(url(**selection, **period))
        assert result.status_code == HTTPStatus.OK
        assert findall(r'<tr data-matrix-author="([^"]+)"', result.text) == [
            "Paged Editor 01"
        ]
        assert 'data-contributed-prose data-sort="200"' in result.text
        assert 'class="analysis-number">0.2<small' in result.text
        assert (
            'data-contributed-bytes data-sort="401" '
            'class="analysis-number" hidden>1<small' in result.text
        )
        [link] = findall(
            r'href="([^"]+)" data-quality-detail="quality-author-user-1"',
            result.text,
        )
        detail = client.get(unescape(link))
        assert detail.status_code == HTTPStatus.OK
        assert findall(r'<tr data-matrix-page="(\d+)"', detail.text) == ["1"]
        assert "2026-01-01 to 2026-12-26 (UTC)" in detail.text
        measurement = (
            r'<td data-sort="(\d+)" class="analysis-number">([^<]+)<small'
        )
        assert findall(measurement, detail.text) == [
            ("200", "0.2"),
            ("401", "1"),
        ]
        # The article's own dialog keeps the full revision measurements.
        assert "<dt>Prose length</dt><dd>1.0<small" in detail.text
        assert "<dt>Size</dt><dd>13<small" in detail.text
        [controls] = findall(r"data-controls='([^']+)'", detail.text)
        applied = json.loads(unescape(controls))
        for key, value in (selection | period).items():
            assert applied[key] == value
        cleared = client.get(url(**selection))
        assert 'data-contributed-prose data-sort="600"' in cleared.text
        assert 'class="analysis-number">0.6<small' in cleared.text
        assert (
            'data-contributed-bytes data-sort="1001" '
            'class="analysis-number" hidden>2<small' in cleared.text
        )
        [link] = findall(
            r'href="([^"]+)" data-quality-detail="quality-author-user-1"',
            cleared.text,
        )
        restored = client.get(unescape(link))
        assert "Contribution period" not in restored.text
        assert findall(measurement, restored.text) == [
            ("600", "0.6"),
            ("1001", "2"),
        ]

    def test_filtered_weighted_contribution_and_sort_order(self) -> None:
        """Weight each page's selected prose before sorting editors."""
        data = _contributor_fixture()
        articles = data["analysis"]["selection"]["articles"]
        articles[1]["grade"] = "B"
        articles[12]["grade"] = "CL"
        client, url = self._contributor_directory(data)
        cells = ["FA:High", "B:High", "CL:High"]
        day = "2026-01-02"
        result = client.get(
            url(cells=cells, contribution_from=day, contribution_to=day)
        )
        # 200 on FA, 600 on B and 100 on a significant-only CL.
        assert "Weighted contribution" in result.text
        assert (
            'data-weighted-contribution data-sort="7900" '
            'class="analysis-number" hidden>7</td>' in result.text
        )
        scores = ["18200", "12000", "5640"]
        for descending in (True, False):
            page = client.get(
                url(
                    cells=cells,
                    contribution_from="2026-01-03",
                    search="article 2|article 3",
                    column=6,
                    descending=descending,
                )
            )
            assert findall(
                r'data-weighted-contribution data-sort="(\d+)"', page.text
            ) == (scores if descending else scores[::-1])
        assert client.get(url(column=10)).status_code == HTTPStatus.BAD_REQUEST

    def test_profile_opens_with_highest_weighted_articles(self) -> None:
        """Rank the full profile before paging or formatting scores."""
        data = _contributor_fixture()
        articles = data["analysis"]["selection"]["articles"]
        articles[0]["grade"] = "B"
        for index, prose in ((1, 604), (11, 606)):
            articles[index]["authorship_editors"][0]["prose_characters"] = (
                prose
            )
        client, url = self._contributor_directory(data)
        profile = {
            "view": "author",
            "significant": True,
            "value": "quality-author-user-1",
        }
        with (
            patch(
                "webservice.quality_directory._sort_articles",
                side_effect=AssertionError,
            ),
            patch(
                "webservice.quality_directory.author_contribution_measurements",
                side_effect=AssertionError,
            ),
        ):
            first = client.get(url(**profile))
        assert first.status_code == HTTPStatus.OK
        assert 'data-default-sort="column7"' in first.text
        assert findall(r'<tr data-matrix-page="(\d+)"', first.text)[:2] == [
            "12",
            "2",
        ]
        scores = (
            r'data-weighted-contribution data-sort="(\d+)" '
            r'class="analysis-number">(\d+)</td>'
        )
        assert findall(scores, first.text)[:2] == [
            ("12120", "12"),
            ("12080", "12"),
        ]
        last = client.get(url(**profile, page=2))
        assert findall(scores, last.text)[-2:] == [
            ("3600", "3"),
            ("2000", "2"),
        ]
        reverse = client.get(url(**profile, column=8, descending=False))
        assert findall(scores, reverse.text)[:2] == [
            ("2000", "2"),
            ("3600", "3"),
        ]
        main = client.get(url(view="author", value=profile["value"], column=8))
        assert main.status_code == HTTPStatus.BAD_REQUEST

    def test_edit_counts_cover_selected_articles_including_minor_work(
        self,
    ) -> None:
        """Retain counts beyond the pages with surviving credit."""
        data = _contributor_fixture()
        metadata = data["analysis"]["article_metadata"]
        metadata["2"]["edit_counts"] = {
            "Paged Editor 01": 7,
            "Paged Editor 02": 8,
        }
        metadata["3"]["edit_counts"] = {"Paged Editor 01": 2}
        client, url = self._contributor_directory(data)
        for column in (7, 9):
            result = client.get(
                url(search="article 2|article 3", column=column)
            )
            assert result.status_code == HTTPStatus.OK
            assert findall(
                r'<tr data-matrix-author="([^"]+)"', result.text
            ) == [
                "Paged Editor 01",
                "Paged Editor 02",
                "Paged Editor 03",
            ]
            assert findall(
                r'data-author-edit-count data-sort="(\d+)"', result.text
            ) == [
                "9",
                "8",
                "0",
            ]
            assert findall(
                r'data-author-edited-articles data-sort="(\d+)"', result.text
            ) == [
                "2",
                "1",
                "0",
            ]
        partial = client.get(url(search="article 2|article 3|article 4")).text
        assert (
            'data-author-edit-count data-sort="9" '
            'class="analysis-number">9</td>' in partial
        )
        assert (
            'data-author-edited-articles data-sort="2" '
            'class="analysis-number">≥2</td>' in partial
        )
        unknown = client.get(url(search="article 4")).text
        assert (
            'data-author-edit-count data-sort="" '
            'class="analysis-number">—</td>' in unknown
        )

    def test_order_period_articles_by_exact_contribution(self) -> None:
        """Order by unrounded period credit, even with equal labels."""
        data = _contributor_fixture()
        days = data["analysis"]["article_metadata"]["2"]["contribution_days"]
        days["Paged Editor 01"] = [
            ["2026-01-01", 399, 599],
            ["2026-01-02", 201, 402],
        ]
        client, url = self._contributor_directory(data)
        for column in (6, 7):
            detail = client.get(
                url(
                    view="author",
                    value="quality-author-user-1",
                    contribution_from="2026-01-02",
                    contribution_to="2026-01-02",
                    column=column,
                )
            )
            assert detail.status_code == HTTPStatus.OK
            assert findall(r'<tr data-matrix-page="(\d+)"', detail.text) == [
                "2",
                "1",
            ]

    def test_contribution_period_follows_article_search_and_order(
        self,
    ) -> None:
        """Apply title and date before sorting and paging authors."""
        client, url = self._contributor_directory(_contributor_fixture())
        day = "2026-01-03"
        result = client.get(
            url(contribution_from=day, search="article 2|article 3")
        )
        assert result.status_code == HTTPStatus.OK
        assert findall(r'<tr data-matrix-author="([^"]+)"', result.text) == [
            "Paged Editor 02",
            "Paged Editor 03",
            "Paged Editor 01",
        ]
        # Sort by the exact totals even when the first two labels match.
        prose = (
            r'data-contributed-prose data-sort="(\d+)" '
            r'class="analysis-number">([^<]+)<small'
        )
        assert findall(prose, result.text) == [
            ("940", "0.9"),
            ("910", "0.9"),
            ("600", "0.6"),
        ]
        [detail] = findall(
            r'href="([^"]+)" data-quality-detail="quality-author-user-1"',
            result.text,
        )
        assert findall(
            r'<tr data-matrix-page="(\d+)"', client.get(unescape(detail)).text
        ) == ["3"]
        first = client.get(url(contribution_from=day, descending=False))
        second = client.get(_next_quality_page(first.text, Interface("en")))
        assert findall(r'<tr data-matrix-author="([^"]+)"', second.text) == [
            "Paged Editor 02",
            "Paged Editor 01",
        ]
        assert 'data-contributed-prose data-sort="6000"' in second.text
        empty = client.get(url(contribution_from="2026-01-04"))
        assert 'data-page="1" data-total="0"' in empty.text
        assert "period_incomplete" not in empty.text

    def test_missing_contribution_dates_do_not_hide_unfiltered_credit(
        self,
    ) -> None:
        """Report missing dates only for the applied selection."""
        data = _contributor_fixture()
        del data["analysis"]["article_metadata"]["2"]["contribution_days"]
        client, url = self._contributor_directory(data)
        day = "2026-01-02"
        partial = client.get(url(contribution_to=day))
        assert partial.status_code == HTTPStatus.OK
        [details] = findall(r"data-details='([^']+)'", partial.text)
        assert json.loads(unescape(details))["period_incomplete"] is True
        assert 'data-contributed-prose data-sort="700"' in partial.text
        assert "Paged Editor 02" not in partial.text
        complete = client.get(
            url(contribution_to=day, expression='~author("Paged Editor 02")')
        )
        assert 'data-contributed-prose data-sort="700"' in complete.text
        assert "period_incomplete" not in complete.text
        _check_filtered_contributors(client, url(search="article 2"))

    def test_contribution_period_counts_surviving_reference_bytes(
        self,
    ) -> None:
        """Keep a measured zero when only a reference survived."""
        data = _contributor_fixture()
        days = data["analysis"]["article_metadata"]["1"]["contribution_days"]
        days["Paged Editor 01"] = [
            ["2026-01-01", 0, 1],
            ["2026-01-02", 600, 1000],
        ]
        client, url = self._contributor_directory(data)
        result = client.get(url(contribution_to="2026-01-01"))
        assert 'data-page="1" data-total="1"' in result.text
        assert 'data-contributed-prose data-sort="0"' in result.text
        assert 'data-weighted-contribution data-sort="0"' in result.text
        assert 'class="analysis-number">0.0<small' in result.text
        assert (
            'data-contributed-bytes data-sort="1" '
            'class="analysis-number" hidden>1<small' in result.text
        )

    def test_invalid_contribution_periods_are_rejected(self) -> None:
        """Reject malformed bounds and selectors outside the list."""
        client, url = self._contributor_directory(_contributor_fixture())
        for invalid in (
            {"contribution_to": "2026-01-01"},
            {"contribution_from": "2026-02-29"},
            {"contribution_from": "20260101"},
            {"contribution_from": "2026-01-01T12:00:00Z"},
            {"contribution_to": ""},
            {"contribution_to": 20260102},
            {"view": "articles"},
            {"view": "summary"},
            {"view": "coverage", "value": "length"},
            {"view": "chart", "group": "grade", "value": "FA"},
            {
                "view": "author",
                "significant": True,
                "value": "quality-author-user-1",
            },
        ):
            with self.subTest(invalid=invalid):
                query = {"contribution_from": "2026-01-02", **invalid}
                result = client.get(url(**query))
                assert result.status_code == HTTPStatus.BAD_REQUEST

    @staticmethod
    def test_contributor_pages_keep_off_page_rows_and_dialogs_private() -> (
        None
    ):
        """Load one page of contributors or articles at a time."""
        locale = "zh-hant"
        interface = Interface(locale)
        browser, resources = prepare_quality_view(
            _contributor_fixture(),
            None,
            None,
            locale,
            navigation={},
            resource_prefix=f"/article-list/resources/{locale}/all/current/",
        )
        with TemporaryDirectory() as temporary:
            runtime = Path(temporary)
            quality_pages.save(
                quality_pages.path_for(runtime, locale),
                browser,
                (),
                resources=resources,
            )
            with (
                patch(
                    "webservice.server.read_status",
                    side_effect=AssertionError(
                        "Contributor pages need only Web status.",
                    ),
                ),
                TestClient(create_app(runtime)) as client,
            ):
                response = client.get(
                    f"/article-list/?lang={locale}",
                    headers={"Accept": PAGE_DATA_TYPE},
                )
                assert response.status_code == HTTPStatus.OK
                authorship = response.json()["context"]["quality_authorship"]
                authors = authorship["authors"]
                assert authorship["total"] == 12
                assert [author["name"] for author in authors] == [
                    f"Paged Editor {number:02}" for number in range(1, 11)
                ]
                # Article credits can name editors outside the first
                # contributor page. Their profiles remain paged.
                assert "Paged Editor 11" not in json.dumps(authorship)
                assert "Paged Editor 12" not in json.dumps(authorship)
                assert "Catalog-only article 3 " not in response.text
                assert all(
                    not {
                        "articles",
                        "significant_articles",
                        "contributions",
                        "page_ids",
                    }.intersection(author)
                    for author in authors
                )
                leader = authors[0]
                assert leader["credit"] == 12
                assert leader["contributed_prose"] == 7300
                assert leader["contributed_prose_label"] == "0.73"
                assert leader["weighted_contribution"] == 146_000
                assert leader["weighted_contribution_label"] == "146"
                assert leader["contributed_bytes"] == 13_013
                assert leader["contributed_bytes_label"] == "14"
                native = client.get(
                    f"/article-list/?lang={locale}&render=html",
                )
                assert native.status_code == HTTPStatus.OK
                assert "data-started-at=" in native.text
                assert native.text.count("<tr data-matrix-author=") == 10
                assert "加權貢獻" in native.text
                assert (
                    '>0.73<small class="analysis-unit" data-unit="萬字">'
                    in native.text
                )
                assert "尤其是新編者" in native.text
                assert (
                    'data-weighted-contribution data-sort="146000" '
                    'class="analysis-number" hidden>146</td>' in native.text
                )
                assert f'href="{authorship["url"]}"' in unescape(native.text)
                _check_contributor_directory(
                    client,
                    authorship["url"],
                    interface,
                )
                _check_contributor_detail(
                    client,
                    leader["detail_url"],
                    interface,
                    12,
                )
                _check_contributor_detail(
                    client,
                    leader["significant_detail_url"],
                    interface,
                    13,
                )

    @staticmethod
    def test_article_documents_fit_the_saved_report_budget() -> None:
        """Save one JSON model with its related resources."""
        browser = json.dumps({"title": "条目列表" * 600}, ensure_ascii=False)
        author = "<tr><td>正文</td><td>1.0千字</td></tr>" * 300
        names = ["author-1.html", "author-1-significant.html"]
        directory = json.dumps(
            {"articles": ["超級馬力歐"] * 750},
            ensure_ascii=False,
        )
        directory_name = (
            f"directory-{sha256(directory.encode()).hexdigest()}.json"
        )
        with (
            TemporaryDirectory() as temporary,
            patch.object(quality_pages, "MAX_BYTES", 24_000),
        ):
            path = Path(temporary) / "report.json"
            quality_pages.save(
                path,
                browser,
                (),
                resources={
                    **dict.fromkeys(names, author),
                    directory_name: directory,
                },
            )
            assert path.read_bytes().count(b'"zlib:') == len(names) + 2
            assert quality_pages.read(path) == browser
            assert all(
                quality_pages.read_resource(path, name) == author
                for name in names
            )
            assert (
                quality_pages.read_resource(path, directory_name) == directory
            )

    def test_preset_budget_keeps_the_individual_resource_bound(self) -> None:
        """Admit many small resources and reject an oversized one."""
        resources = {
            f"author-{index}.html": sha256(str(index).encode()).hexdigest()
            for index in range(1, 8)
        }
        with (
            TemporaryDirectory() as temporary,
            patch.object(quality_pages, "MAX_BYTES", 1500),
            patch.object(quality_pages, "_MAX_RESOURCE_BYTES", 128),
        ):
            path = Path(temporary) / "report.json"
            quality_pages.save(
                path,
                '{"title":"Article List"}',
                (),
                resources=resources,
            )
            assert path.stat().st_size > 128
            assert all(
                quality_pages.read_resource(path, name) == content
                for name, content in resources.items()
            )
            with self.assertRaisesRegex(ValueError, "resource exceeds"):  # ruff: ignore[pytest-unittest-raises-assertion] - Run with the standard-library suite.
                quality_pages.save(path, "a" * 129, ())
            assert quality_pages.read(path) == '{"title":"Article List"}'
