"""Browse English WikiProject Video games from retained snapshots."""

from __future__ import annotations

import datetime as dt
import json
import re
from concurrent.futures import ThreadPoolExecutor
from html import unescape
from http import HTTPStatus
from itertools import starmap
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore, Event
from typing import TYPE_CHECKING
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import parse_qs, unquote, urlsplit

import polars as pl
from starlette.testclient import TestClient

from data import project_base, project_data
from data.articles import (
    enwiki_assessment_dates,
    enwiki_directory as facts,
    revision_timeline,
)
from shared.project_base import CATEGORY_SCHEMA, MEMBER_SCHEMA, ProjectBase
from webservice import browser, enwiki_articles, quality_history_directory
from webservice.presentation import Interface
from webservice.quality_directory import directory_url, encode_directory_query
from webservice.server import create_app

if TYPE_CHECKING:
    from data.reports import ReportBundle

_ROUTE = "/article-list-enwiki/"
_OBSERVED = dt.datetime(2026, 11, 20, 0, 7, tzinfo=dt.UTC)
_EDITED = _OBSERVED - dt.timedelta(days=3)
_SERIES = tuple(f"Arcade_series_{number:02}" for number in range(1, 12))


def _member(
    page_id: int,
    title: str,
    grade: str | None = "B",
    importance: str | None = "Low",
    **facts: object,
) -> dict[str, object]:
    return {
        "page_id": page_id,
        "page_namespace": 0,
        "page_title": title,
        "pa_class": grade,
        "pa_importance": importance,
        "page_is_redirect": 0,
        "page_length": page_id * 100,
        "rev_id": 1000 + page_id,
        "talk_page_id": 2000 + page_id,
        "page_rev_timestamp": _EDITED,
        "taskforces": [],
        **facts,
    }


def _save(
    runtime: Path,
    rows: list[dict[str, object]],
    *,
    observed: dt.datetime = _OBSERVED,
    wiki: str = "enwiki",
    project: str = "Video games",
) -> ReportBundle:
    return project_data.ensure_snapshot(
        wiki,
        project,
        observed.date(),
        load_members=lambda _: pl.DataFrame(rows, schema=project_data.SCHEMA),
        observed_at=observed,
        runtime=runtime,
    )


def save_enwiki_fixture(runtime: Path) -> ReportBundle:
    """Save English project members for directory and browser tests.

    Returns:
        A daily snapshot with assessed, unassessed and excluded pages.
    """
    _save_facts(runtime)
    _save_prose_history(runtime)
    return _save(
        runtime,
        [
            *starmap(_member, enumerate(_SERIES, 1)),
            _member(12, "Arcade_series_compilation", "FL", "High"),
            _member(
                21,
                "Rank_A",
                "C",
                "Top",
                page_rev_timestamp=_EDITED - dt.timedelta(hours=1),
            ),
            _member(22, "Rank_B", "FA", "Low", page_length=0),
            _member(
                23,
                "Rank_C",
                "Stub",
                "Mid",
                page_length=None,
                page_rev_timestamp=None,
                rev_id=None,
            ),
            _member(24, "Space_(A+B)_&_DLC", "List"),
            _member(25, "Space_AAB"),
            _member(26, "Blank_assessments", "", ""),
            _member(27, "Missing_assessments", None, None),
            _member(28, "Custom_assessments", "Prototype", "Local priority"),
            _member(29, "Unknown_importance", "Start", "Unknown"),
            _member(30, "Outside_mainspace", page_namespace=2),
            _member(31, "Redirect_title", page_is_redirect=1),
            _member(32, "Unverified_redirect", page_is_redirect=None),
            _member(33, "Disambiguation", "Disambig"),
            _member(34, "Set_index", "SIA"),
            _member(35, "Legacy_assessment", "Unassessed", "Top importance"),
        ],
    )


def _save_prose_history(runtime: Path) -> None:
    """Retain the English article's edit history and two word counts."""
    created = _EDITED.replace(year=_EDITED.year - 2)
    samples = [(created, 500, 116), (_EDITED, 1001, 521)]
    revision_timeline.commit(
        runtime,
        pl.DataFrame(
            [
                {
                    "page_id": 1,
                    "year": at.year,
                    "edits": 12,
                    "days": [{"day": at.date(), "edits": 12}],
                    "first_edit": at,
                    "last_edit": at,
                    "head": 1001,
                    "maximum_id": 1001,
                    "after": 0,
                    "first_size_at": at,
                    "first_size_revision": revision,
                    "first_size_bytes": 2048,
                    "size_at": at,
                    "size_revision": revision,
                    "size_bytes": 2048,
                }
                for at, revision, _ in samples
            ],
            schema=revision_timeline.UPDATE_SCHEMA,
        ),
        wiki="enwiki",
    )
    revision_timeline.commit_prose(
        runtime,
        pl.DataFrame(
            [
                (1, revision, at, False, _OBSERVED, count)
                for at, revision, count in samples
            ],
            schema=revision_timeline.PROSE_SCHEMA,
            orient="row",
        ),
        wiki="enwiki",
    )


def _save_facts(runtime: Path) -> None:
    """Save independent page, word and contributor observations."""
    author = {"editor": "177", "name": "Arcade Lead", "words": 348}
    _checkpoint_facts(
        runtime,
        {
            "details": [
                (1, 1001, "街机系列", "优良", _EDITED, True),
                (2, 1002, ".gg", None, _EDITED, True),
                (3, 1003, None, None, _EDITED, True),
                (4, 1004, None, None, _EDITED, False),
            ],
            "prose": [
                (1, 1001, False, 521),
                (2, 1002, False, 0),
                (3, 998, False, 72),
                (4, 1004, False, 730),
            ],
            "credits": [
                (1, 1001, False, [author]),
                (2, 1002, False, []),
                (3, 998, False, [author]),
                (4, 1004, False, [author]),
            ],
        },
    )


def _checkpoint_facts(
    runtime: Path, observations: dict[facts.Kind, list[tuple]]
) -> None:
    """Save typed article observations at the fixture's source time."""
    for kind, rows in observations.items():
        facts.checkpoint(
            runtime,
            kind,
            pl.DataFrame(
                [(*row, _OBSERVED, _OBSERVED) for row in rows],
                schema=facts.empty(kind).schema,
                orient="row",
            ),
        )


def _save_threshold_fixture(runtime: Path) -> ReportBundle:
    """Save English contribution and assessment boundary facts.

    Returns:
        The captured membership generation.
    """
    bundle = _save(
        runtime,
        [
            _member(
                page,
                f"Threshold_{page}",
                talk_page_rev=3000 + page,
                page_length=10_000,
            )
            for page in range(1, 4)
        ],
    )
    attributions = []
    created = _EDITED - dt.timedelta(days=1)
    for page, words, contributed_bytes, days in (
        (1, 250, 3400, [(created, 190, 2700), (_EDITED, 60, 700)]),
        (2, 249, 3400, [(_EDITED, 249, 3400)]),
        (3, 250, 3300, [(created, 250, 3300)]),
    ):
        assigned_bytes = 10_000
        remainder = assigned_bytes - contributed_bytes
        editor = {
            "editor": "42",
            "name": "Threshold Editor",
            "words": words,
            "raw_bytes": contributed_bytes,
            "bytes": contributed_bytes,
            "share": contributed_bytes / assigned_bytes,
        }
        attributions.append((
            page,
            1000 + page,
            False,
            [editor],
            assigned_bytes,
            {
                "editors": 11,
                "words": words + 100,
                "raw_bytes": assigned_bytes,
                "bytes": assigned_bytes,
            },
            {
                "editors": 10,
                "words": 100,
                "raw_bytes": remainder,
                "bytes": remainder,
            },
            [
                {
                    "editor": editor["editor"],
                    "day": when.date(),
                    "words": count,
                    "raw_bytes": size,
                }
                for when, count, size in days
            ],
        ))
    _checkpoint_facts(
        runtime,
        {
            "details": [
                (page, 1000 + page, None, None, created, True)
                for page in range(1, 4)
            ],
            "attribution": attributions,
            "creators": [
                (1, 1001, "Other Creator"),
                (2, 1002, "Threshold Editor"),
            ],
            "editors": [(2, 1002, ["Threshold Editor", "Public Editor"])],
        },
    )
    enwiki_assessment_dates.checkpoint(
        runtime,
        pl.DataFrame(
            [
                {
                    "page_id": page,
                    "pa_class": "B",
                    "talk_page_id": 2000 + page,
                    "talk_page_rev": talk_revision,
                    "parser": "a" * 64,
                    "scope_at": _OBSERVED,
                    "observed_at": _OBSERVED,
                    "cursor_revision": 1999 + page,
                    "cursor_at": _EDITED,
                    "expected_revision": 0,
                    "reason": "earliest_visible",
                }
                for page, talk_revision in ((1, 3001), (2, 2999))
            ],
            schema=enwiki_assessment_dates.SCHEMA,
        ),
    )
    return bundle


def _rows(document: str) -> dict[str, str]:
    """Read article rows in the displayed order.

    Returns:
        HTML for each row keyed by its linked English title.
    """
    return {
        unquote(unescape(article[1])): row
        for row in re.findall(
            r"<tr data-analysis-row\b[^>]*>(.*?)</tr>", document, re.DOTALL
        )
        if (
            article := re.search(
                r'href="https://en\.wikipedia\.org/wiki/([^"]+)"', row
            )
        )
    }


def _cells(row: str) -> list[str]:
    return [
        unescape(re.sub(r"<[^>]+>", "", cell)).strip()
        for cell in re.findall(r"<t[hd]\b[^>]*>(.*?)</t[hd]>", row, re.DOTALL)
    ]


class EnglishProjectArticlesTests(TestCase):
    """Follow the directory, assessment filters and wiki links."""

    def setUp(self) -> None:
        """Use an isolated runtime for each sequence of requests."""
        self.runtime = Path(self.enterContext(TemporaryDirectory()))
        self.client = TestClient(create_app(self.runtime))
        self.addCleanup(self.client.close)
        clock = self.enterContext(patch("webservice.server.dt", wraps=dt))
        clock.datetime.now.return_value = _OBSERVED

    def test_source_scope_and_shared_page(self) -> None:
        """Render the shared page for English mainspace articles."""
        save_enwiki_fixture(self.runtime)
        response = self.client.get(
            _ROUTE,
            params={
                "lang": "en",
                "size": "50",
                "sort": "title",
                "render": "vue",
            },
            headers={"Accept": browser.PAGE_DATA_TYPE},
        )
        assert response.status_code == HTTPStatus.OK
        assert response.headers["content-type"].startswith("text/html")
        assert "<h1>English Wikipedia articles</h1>" in response.text
        for marker in (
            "data-quality-matrix",
            "data-quality-coverage",
            'data-quality-chart="grades"',
            'data-quality-chart="importance"',
            'data-quality-chart="years"',
            "data-quality-length",
            'id="enwiki-directory"',
            'id="quality-authors"',
        ):
            assert marker in response.text
        assert list(_rows(response.text)) == sorted(
            (
                *_SERIES,
                "Arcade_series_compilation",
                "Rank_A",
                "Rank_B",
                "Rank_C",
                "Space_(A+B)_&_DLC",
                "Space_AAB",
                "Blank_assessments",
                "Missing_assessments",
                "Custom_assessments",
                "Legacy_assessment",
                "Unknown_importance",
            ),
            key=str.casefold,
        )
        chinese = self.client.get("/article-list/?lang=en&render=html")
        assert chinese.status_code == HTTPStatus.OK
        assert "<h1>Project articles</h1>" in chinese.text
        assert "Arcade series 01" not in chinese.text

    def test_importance_labels_follow_interface_language(self) -> None:
        """Localize the Unknown label in the English directory."""
        save_enwiki_fixture(self.runtime)
        for lang, label in (
            ("en", "Unknown"),
            ("zh-hans", "未知"),
            ("zh-hant", "未知"),
        ):
            with self.subTest(lang=lang):
                response = self.client.get(
                    _ROUTE, params={"lang": lang, "size": "50"}
                )
                assert response.status_code == HTTPStatus.OK
                rows = _rows(response.text)
                assert _cells(rows["Unknown_importance"])[3] == label
                custom = _cells(rows["Custom_assessments"])
                assert custom[3] == "Local priority"

    def test_directory_links_only_saved_counterparts(self) -> None:
        """Keep counterpart links and independent editor fields."""
        save_enwiki_fixture(self.runtime)
        result = self.client.get(
            _ROUTE, params={"lang": "zh-hant", "q": "arcade", "size": "50"}
        )
        directory = result.text.split('id="enwiki-directory"', 1)[1]
        header = directory.split("<thead>", 1)[1].split("</thead>", 1)[0]
        assert _cells(header) == [
            "#",
            "條目名",
            "品質",
            "重要度",
            "評級時間",
            "主要貢獻者",
            "篇幅",
            "大小",
            "中文版條目",
            "創建時間",
            "修訂時間",
            "創建者",
            "最後修訂者",
        ]
        rows = _rows(result.text)
        lead = rows[_SERIES[0]]
        assert _cells(lead)[8:] == [
            "街機系列",
            "2026-11-17 00:07",
            "2026-11-17 00:07",
            "—",
            "—",
        ]
        counterpart = lead.split('class="enwiki-counterpart"', 1)[1]
        assert 'fill="#66FF66"' in counterpart
        assert 'title="優良"' in counterpart
        assert "https://zh.wikipedia.org/wiki/" in counterpart
        assert (
            'href="https://en.wikipedia.org/wiki/User%3AArcade_Lead"' in lead
        )
        assert 'data-sort="521"' in lead
        assert 'data-unit="千詞"' in lead
        ungraded = rows[_SERIES[1]].split('class="enwiki-counterpart"', 1)[1]
        assert 'href="https://zh.wikipedia.org/wiki/.gg"' in ungraded
        assert "analysis-swatch" not in ungraded
        assert _cells(rows[_SERIES[1]])[8] == ".gg"
        assert _cells(rows[_SERIES[1]])[5] == "無"
        assert re.search(r'<td data-sort="0"[^>]*>[^<]*0', rows[_SERIES[1]])
        for title in (_SERIES[2], _SERIES[3], _SERIES[4]):
            assert not _cells(rows[title])[8]
            assert _cells(rows[title])[5] == "未取得資料"
        assert 'data-sort="72"' not in rows[_SERIES[2]]
        assert 'data-sort="730"' not in rows[_SERIES[3]]

    def test_filters_select_the_same_english_cohort(self) -> None:
        """Apply shared title, contributor, and assessment filters."""
        save_enwiki_fixture(self.runtime)
        for filters, expected in (
            ({"q": "sPaCe (a+b)"}, ["Space_(A+B)_&_DLC"]),
            ({"q": "space", "case_sensitive": "1"}, []),
            ({"q": r"^Space \(A\+B\)", "regex": "1"}, ["Space_(A+B)_&_DLC"]),
            (
                {"q": "rank b|space aab", "sort": "title"},
                ["Rank_B", "Space_AAB"],
            ),
            (
                {"q": "rank", "filter": "1", "cell": ["C:Top", "FA:Low"]},
                ["Rank_A", "Rank_B"],
            ),
            ({"q": "rank", "filter": "1"}, []),
            (
                {"author": "arcade_lead", "contribution-role": "main"},
                [_SERIES[0]],
            ),
        ):
            with self.subTest(filters=filters):
                response = self.client.get(_ROUTE, params=filters)
                assert response.status_code == HTTPStatus.OK
                assert set(_rows(response.text)) == set(expected)
        for path in ("/article-list/enwiki", "/article-list/enwiki/"):
            response = self.client.get(path, follow_redirects=False)
            assert response.status_code == HTTPStatus.NOT_FOUND
            assert "location" not in response.headers

    def test_chinese_grade_and_english_creation_years(self) -> None:
        """Keep a Chinese BL distinct from the English List class."""
        _save(
            self.runtime,
            [
                _member(2, "Short", "Stub"),
                _member(5, "Collection", "List"),
                _member(3, "Pending", None),
            ],
        )
        _checkpoint_facts(
            self.runtime,
            {
                "details": [
                    (2, 1002, None, None, _EDITED, True),
                    (5, 1005, "合集", "乙级列表", _EDITED, True),
                    (3, 1003, None, None, _EDITED, True),
                ]
            },
        )
        for locale in ("en", "zh-hans", "zh-hant"):
            response = self.client.get(_ROUTE, params={"lang": locale})
            rows = _rows(response.text)
            assert list(rows) == ["Collection", "Pending", "Short"]
            assert _cells(rows["Collection"])[2] == (
                "List" if locale == "en" else "列表"
            )
            swatch = rows["Collection"].split('class="enwiki-counterpart"')[1]
            label = "BL" if locale == "en" else "乙表"
            assert f'aria-label="{label}"' in swatch
            assert 'fill="#B2FF66"' in swatch
            years = response.text.split('data-quality-chart="years"')[1]
            expected = ["Stub", "List", "Unassessed"]
            assert (
                re.findall(
                    r'data-chart-value="(\w+)"', years.split("</svg>")[0]
                )
                == expected
            )
            assert (
                re.findall(r'analysis-grade-(\w+)"', years.split("</ul>")[0])
                == expected
            )

    def test_default_order_pages_by_descending_subject_id(self) -> None:
        """Match the HTML selection and the filtered next page."""
        save_enwiki_fixture(self.runtime)
        response = self.client.get(_ROUTE, params={"q": "Arcade series"})
        assert list(_rows(response.text)) == [
            "Arcade_series_compilation",
            *_SERIES[:1:-1],
        ]
        second = self.client.get(
            _ROUTE + "directory/en",
            params={
                "q": encode_directory_query({
                    "view": "articles",
                    "cells": ["B:Low", "FL:High"],
                    "search": "Arcade series",
                    "column": 0,
                    "page": 2,
                })
            },
            headers={"Accept": "text/html"},
        )
        assert list(_rows(second.text)) == [_SERIES[1], _SERIES[0]]

    def test_follow_saved_article_details(self) -> None:
        """Serve English article details on the directory route."""
        save_enwiki_fixture(self.runtime)
        page = self.client.get(
            _ROUTE, params={"lang": "en", "q": "Arcade series 01"}
        )
        row = _rows(page.text)[_SERIES[0]]
        detail_link = re.search(
            r'href="(/article-list-enwiki/directory/en\?[^"]+)"', row
        )
        assert detail_link
        detail = self.client.get(
            unescape(detail_link[1]), headers={"Accept": "text/html"}
        )
        assert detail.status_code == HTTPStatus.OK
        assert (
            'href="https://en.wikipedia.org/wiki/Arcade_series_01"'
            in detail.text
        )
        assert _EDITED.isoformat() in detail.text
        assert 'data-prose-label="Word count"' in detail.text
        assert 'data-prose-unit="words"' in detail.text
        history = re.search(r"data-quality-history='([^']+)'", detail.text)
        assert history
        chart = json.loads(unescape(history[1]))
        assert chart["prose"][-1] == {"at": _EDITED.isoformat(), "count": 521}
        assert "sizes" not in chart
        popup = re.search(r"data-article-popup='([^']+)'", page.text)
        assert popup
        saved = json.loads(popup[1])
        assert saved["latest"]["value"] == _EDITED.isoformat()
        assert self.client.get(saved["history_url"]).json() == chart
        for revision, status in (
            (1002, HTTPStatus.NOT_FOUND),
            (0, HTTPStatus.BAD_REQUEST),
            (True, HTTPStatus.BAD_REQUEST),
            (1 << 63, HTTPStatus.BAD_REQUEST),
        ):
            response = self.client.get(
                _ROUTE + "directory/en",
                params={
                    "q": encode_directory_query({
                        "view": "article",
                        "page_id": 1,
                        "revision_id": revision,
                        "value": "history",
                    })
                },
            )
            assert response.status_code == status

    def test_detail_controls_require_observations(self) -> None:
        """Keep measured zeros and omit links for missing evidence."""
        save_enwiki_fixture(self.runtime)
        rows = _rows(self.client.get(_ROUTE, params={"q": "rank"}).text)
        assert (
            'data-quality-detail="quality-article-22-details"'
            in rows["Rank_B"]
        )
        assert "analysis-authorship-info" not in rows["Rank_C"]
        assert "quality-article-22-authorship" not in rows["Rank_B"]

    def test_word_threshold_and_contribution_scopes(self) -> None:
        """Use English words and exact public-revision evidence."""
        bundle = _save_threshold_fixture(self.runtime)
        result = self.client.get(_ROUTE, params={"lang": "en"})
        rows = _rows(result.text)
        assert "Threshold Editor" in _cells(rows["Threshold_1"])[5]
        assert _cells(rows["Threshold_2"])[5] == "None"
        assert _cells(rows["Threshold_3"])[5] == "None"
        date = _EDITED.date().isoformat()
        assert f'datetime="{date}"' in rows["Threshold_1"]
        assert f'datetime="{date}"' not in rows["Threshold_2"]
        history_response = self.client.get(
            _ROUTE + "directory/en",
            params={
                "q": encode_directory_query({
                    "view": "article",
                    "page_id": 1,
                    "value": "details",
                })
            },
            headers={"Accept": "text/html"},
        )
        assert history_response.status_code == HTTPStatus.OK
        history = re.search(
            r"data-quality-history='([^']+)'", history_response.text
        )
        assert history
        assert json.loads(unescape(history[1]))["spans"] == [
            {
                "grade": "B",
                "start": _EDITED.isoformat(),
                "end": bundle.manifest["calculated_at"],
            }
        ]
        contributor = re.search(
            r'<tr data-matrix-author="Threshold Editor"[^>]*>(.*?)</tr>',
            result.text,
            re.DOTALL,
        )
        assert contributor
        profile_link = re.search(
            r'href="(/article-list-enwiki/directory/en\?[^"]+)"',
            contributor[1],
        )
        assert profile_link
        profile = self.client.get(
            unescape(profile_link[1]), headers={"Accept": "text/html"}
        )
        assert profile.status_code == HTTPStatus.OK
        assert (
            'href="https://en.wikipedia.org/wiki/User%3AThreshold_Editor"'
            in profile.text
        )
        assert (
            'href="https://en.wikipedia.org/wiki/Threshold_2"' in profile.text
        )
        for author, role, creator_only, expected in (
            ("Threshold Editor", "main", False, {"Threshold_1"}),
            ("Threshold Editor", "significant", True, {"Threshold_2"}),
            ("Public Editor", "all", False, {"Threshold_2"}),
            ("Public Editor", "significant", False, set()),
        ):
            with self.subTest(
                author=author, role=role, creator_only=creator_only
            ):
                response = self.client.get(
                    _ROUTE,
                    params={
                        "author": author,
                        "contribution-role": role,
                        **({"creator_only": "1"} if creator_only else {}),
                    },
                )
                assert response.status_code == HTTPStatus.OK
                assert set(_rows(response.text)) == expected

    def test_contribution_period_uses_saved_english_words(self) -> None:
        """Apply dates after the English main and significant tests."""
        _save_threshold_fixture(self.runtime)
        _checkpoint_facts(self.runtime, {"prose": [(1, 1001, False, 350)]})
        path = _ROUTE + "directory/en"
        selected = {"view": "authors", "cells": ["B:Low"]}
        day = _EDITED.date().isoformat()
        dated = {
            **selected,
            "contribution_from": day,
            "contribution_to": day,
        }
        result = self.client.get(directory_url(path, dated))
        assert result.status_code == HTTPStatus.OK
        assert "contribution_days" not in result.text
        assert 'data-matrix-author="Threshold Editor"' in result.text
        assert 'data-contributed-prose data-sort="309"' in result.text
        assert (
            '>0.3<small class="analysis-unit" data-unit="k words">'
            in result.text
        )
        assert "data-weighted-contribution" not in result.text
        invalid = self.client.get(directory_url(path, {**dated, "column": 6}))
        assert invalid.status_code == HTTPStatus.BAD_REQUEST
        assert 'data-contributed-bytes data-sort="4100"' in result.text
        [main_link] = re.findall(
            r'<td data-sort="1" class="analysis-number"><a href="([^"]+)"',
            result.text,
        )
        detail = self.client.get(unescape(main_link))
        assert detail.status_code == HTTPStatus.OK
        assert re.findall(r'<tr data-matrix-page="(\d+)"', detail.text) == [
            "1"
        ]
        [controls] = re.findall(r"data-controls='([^']+)'", detail.text)
        applied = json.loads(unescape(controls))
        assert applied["contribution_from"] == day
        assert applied["contribution_to"] == day
        assert f"{day} to {day} (UTC)" in detail.text
        # The previous day accounts for another 190 words on this page.
        article = {"search": "Threshold 1"}
        narrowed = self.client.get(directory_url(path, {**dated, **article}))
        assert 'data-contributed-prose data-sort="60"' in narrowed.text
        assert 'data-contributed-bytes data-sort="700"' in narrowed.text
        assert 'class="analysis-number">0.1<small' in narrowed.text
        assert 'class="analysis-number">1<small' in narrowed.text
        full = self.client.get(directory_url(path, {**selected, **article}))
        assert 'data-contributed-prose data-sort="250"' in full.text
        assert 'data-contributed-bytes data-sort="3400"' in full.text
        assert 'class="analysis-number">0.3<small' in full.text
        assert 'class="analysis-number">4<small' in full.text
        significant_only = self.client.get(
            directory_url(path, {**dated, "search": "Threshold 2"})
        )
        assert 'data-total="0"' in significant_only.text
        cleared = self.client.get(directory_url(path, selected))
        assert 'data-contributed-prose data-sort="749"' in cleared.text
        assert 'data-contributed-bytes data-sort="10100"' in cleared.text
        assert 'class="analysis-number">0.7<small' in cleared.text
        assert 'class="analysis-number">11<small' in cleared.text
        self._check_main_article_measurements(detail.text, cleared.text)
        invalid = self.client.get(
            directory_url(path, {**dated, "contribution_to": "2026-11-31"})
        )
        assert invalid.status_code == HTTPStatus.BAD_REQUEST

    def _check_main_article_measurements(
        self, dated: str, cleared: str
    ) -> None:
        """Keep article totals in details and editor values in rows."""
        [link] = re.findall(
            r'<td data-sort="1" class="analysis-number"><a href="([^"]+)"',
            cleared,
        )
        restored = self.client.get(unescape(link))
        assert restored.status_code == HTTPStatus.OK
        assert "Contribution period" not in restored.text
        measurement = (
            r'<td data-sort="(\d+)" class="analysis-number">([^<]+)<small'
        )
        for detail, expected in (
            (dated, [("60", "0.1"), ("700", "1")]),
            (restored.text, [("250", "0.3"), ("3400", "4")]),
        ):
            assert re.findall(measurement, detail) == expected
            assert "<dt>Prose length</dt><dd>0.4<small" in detail
            assert "<dt>Size</dt><dd>10<small" in detail

    def test_sort_native_bookmarks(self) -> None:
        """Sort by English grades and keep missing values last."""
        save_enwiki_fixture(self.runtime)
        for sort, order, expected in (
            ("page_id", "desc", "CBA"),
            ("page_id", "asc", "ABC"),
            ("title", "desc", "CBA"),
            ("grade", "desc", "BAC"),
            ("grade", "asc", "CAB"),
            ("importance", "desc", "ACB"),
            ("importance", "asc", "BCA"),
            ("bytes", "desc", "ABC"),
            ("bytes", "asc", "BAC"),
            ("last_edit", "desc", "BAC"),
            ("last_edit", "asc", "ABC"),
        ):
            with self.subTest(sort=sort, order=order):
                response = self.client.get(
                    _ROUTE, params={"q": "rank", "sort": sort, "order": order}
                )
                assert list(_rows(response.text)) == [
                    f"Rank_{suffix}" for suffix in expected
                ]

    def test_language_links_keep_shared_filters(self) -> None:
        """Keep selection and order when switching locale."""
        save_enwiki_fixture(self.runtime)
        filters = {
            "q": "Arcade series",
            "filter": "1",
            "cell": ["B:Low", "FA:High"],
            "sort": "bytes",
            "order": "desc",
            "size": "10",
            "page": "2",
        }
        first = self.client.get(_ROUTE, params={**filters, "lang": "en"})
        assert list(_rows(first.text)) == [_SERIES[0]]
        for lang, tag, heading in (
            ("zh-hant", "zh-Hant", "英語維基百科條目"),
            ("zh-hans", "zh-Hans", "英语维基百科条目"),
        ):
            link = re.search(
                rf'<a href="([^"]+)"[^>]+hreflang="{tag}"', first.text
            )
            assert link
            url = unescape(link[1])
            assert parse_qs(urlsplit(url).query) == {
                **{
                    key: [value]
                    for key, value in filters.items()
                    if key != "cell"
                },
                "cell": filters["cell"],
                "lang": [lang],
            }
            localized = self.client.get(url)
            assert localized.headers["content-language"] == tag
            assert f"<h1>{heading}</h1>" in localized.text
            assert list(_rows(localized.text)) == [_SERIES[0]]

    def test_directory_resources_follow_cohort_and_page(self) -> None:
        """Share one selection for figures and bounded pages."""
        save_enwiki_fixture(self.runtime)
        route = _ROUTE + "directory/en"
        selection = {"cells": ["B:Low"], "search": "Arcade series"}
        summary = self.client.get(
            route,
            params={
                "q": encode_directory_query({**selection, "view": "summary"})
            },
        )
        assert summary.status_code == HTTPStatus.OK
        assert sum(cell["pages"] for cell in summary.json()["cells"]) == len(
            _SERIES
        )
        known_measures = 2
        assert (
            sum(cell["measured"] for cell in summary.json()["cells"])
            == known_measures
        )
        for page, titles in ((1, _SERIES[:-1]), (2, _SERIES[-1:])):
            result = self.client.get(
                route,
                params={
                    "q": encode_directory_query({
                        **selection,
                        "view": "articles",
                        "column": 1,
                        "descending": False,
                        "page": page,
                        "size": 10,
                    })
                },
                headers={"Accept": "text/html"},
            )
            assert result.status_code == HTTPStatus.OK
            assert (
                f'data-page="{page}" data-total="{len(_SERIES)}"'
                in result.text
            )
            assert list(_rows(result.text)) == list(titles)
            article_column_count = 13
            assert all(
                len(_cells(row)) == article_column_count
                for row in _rows(result.text).values()
            )
        dated = self.client.get(
            route,
            params={
                "q": encode_directory_query({
                    **selection,
                    "view": "articles",
                    "expression": f'created("{_EDITED.date().isoformat()}")',
                })
            },
            headers={"Accept": "text/html"},
        )
        assert dated.status_code == HTTPStatus.OK
        assert set(_rows(dated.text)) == set(_SERIES[:4])

    def test_invalid_query_does_not_open_saved_data(self) -> None:
        """Reject invalid selections before reading snapshots."""
        with patch.object(enwiki_articles, "read_saved") as read:
            for query in (
                "site=zhwiki",
                "q=one&q=two",
                "grade=FA&grade=B",
                "filter=1&cell=Disambig:Low",
                "contribution-role=random",
                "author=one&author=two",
                "case_sensitive=random",
                "sort=authors",
                "order=random",
                "size=11",
                "page=0",
                "page=-1",
                "page=one",
                "q=" + "x" * 201,
            ):
                with self.subTest(query=query):
                    response = self.client.get(_ROUTE + "?" + query)
                    assert response.status_code == HTTPStatus.BAD_REQUEST
            read.assert_not_called()

    def test_page_waits_for_active_directory_reader(self) -> None:
        """Serve the page after the active directory reader finishes."""
        save_enwiki_fixture(self.runtime)
        slot = BoundedSemaphore()
        waiting = Event()
        acquire = slot.acquire

        def entering(
            *, blocking: bool = True, timeout: float | None = None
        ) -> bool:
            if blocking and timeout is not None:
                waiting.set()
            return acquire(blocking=blocking, timeout=timeout)

        with patch("webservice.server.BoundedSemaphore", return_value=slot):
            client = TestClient(create_app(self.runtime))
        self.addCleanup(client.close)
        with ThreadPoolExecutor(max_workers=1) as workers:
            with slot, patch.object(slot, "acquire", side_effect=entering):
                request = workers.submit(client.get, _ROUTE)
                assert waiting.wait(timeout=4)
            response = request.result(timeout=4)
        assert response.status_code == HTTPStatus.OK
        assert next(iter(_rows(response.text))) == "Legacy_assessment"

    def test_page_reports_persistent_directory_contention(self) -> None:
        """Tell readers when to retry after the page's wait expires."""
        slot = BoundedSemaphore()
        with patch("webservice.server.BoundedSemaphore", return_value=slot):
            client = TestClient(create_app(self.runtime))
        self.addCleanup(client.close)
        with slot, patch("webservice.server._DIRECTORY_PAGE_WAIT_SECONDS", 0):
            response = client.get(_ROUTE, params={"lang": "zh-hans"})
        assert response.status_code == HTTPStatus.SERVICE_UNAVAILABLE
        assert response.headers["Retry-After"] == "2"
        assert (
            Interface("zh-hans").text("enwiki_articles.busy") in response.text
        )

    def test_latest_complete_english_snapshot_through_today(self) -> None:
        """Keep prior results visible until a new capture arrives."""
        _save(
            self.runtime,
            [_member(1, "Chinese_member")],
            wiki="zhwiki",
            project="电子游戏",
        )
        _save(self.runtime, [_member(2, "Other_project")], project="Other")
        missing = self.client.get(_ROUTE + "?lang=en")
        unavailable = Interface("en").text("enwiki_articles.unavailable")
        assert unavailable in missing.text
        _save(
            self.runtime,
            [_member(3, "Earlier_member")],
            observed=_OBSERVED - dt.timedelta(days=2),
        )
        _save(
            self.runtime,
            [_member(4, "Future_member")],
            observed=_OBSERVED + dt.timedelta(days=1),
        )
        assert list(_rows(self.client.get(_ROUTE).text)) == ["Earlier_member"]
        _save(self.runtime, [_member(5, "Current_member")])
        assert list(_rows(self.client.get(_ROUTE).text)) == ["Current_member"]
        empty = self.client.get(_ROUTE + "?lang=en&q=Earlier")
        assert (
            Interface("en").text("quality_analysis.no_matches") in empty.text
        )
        assert unavailable not in empty.text

    def _live_cohort(
        self,
        minute: int,
        *,
        page_deleted: int | None = 0,
        talk_deleted: int | None = 0,
    ) -> dt.datetime:
        """Publish a live cohort retaining the saved evidence keys.

        Returns:
            The synthetic SQL completion timestamp.
        """
        cycle = _OBSERVED.replace(minute=minute)
        observed = cycle + dt.timedelta(seconds=3, microseconds=15640)
        rows = [
            {
                **_member(page, title, grade=grade),
                "membership_project": "Video games",
                "page_revision": 1000 + page,
                "talk_revision": 3000 + page,
                "page_deleted": page_deleted,
                "page_user": "Current Editor" if page_deleted == 0 else None,
                "talk_deleted": talk_deleted,
            }
            for page, title, grade in (
                (1, "Current_member", "B"),
                (9, "Current_feature", "FA"),
            )
        ]
        project_base.capture(
            "enwiki",
            cycle,
            lambda: ProjectBase(
                observed,
                pl.DataFrame(rows, schema=MEMBER_SCHEMA),
                pl.DataFrame(schema=CATEGORY_SCHEMA),
            ),
            runtime=self.runtime,
        )
        return observed

    def test_live_cohort_owns_directory_and_coverage_times(self) -> None:
        """Pin both English directories to the same live cohort."""
        _save_threshold_fixture(self.runtime)
        assert "Threshold_1" in _rows(self.client.get(_ROUTE).text)
        stamp = self._live_cohort(15)
        response = self.client.get(_ROUTE, params={"lang": "en"})
        assert response.status_code == HTTPStatus.OK
        assert set(_rows(response.text)) == {
            "Current_member",
            "Current_feature",
        }
        cards = re.findall(
            r'class="analysis-coverage-updated".*?<time datetime="([^"]+)"',
            response.text,
        )
        assert cards == [stamp.isoformat()] * 4
        directory = quality_history_directory.read_articles(
            self.runtime, wiki="enwiki", today=stamp.date()
        )
        assert [item["title"] for item in directory] == ["Current_feature"]
        identity = enwiki_articles.catalog_identity(self.runtime, stamp.date())
        (self.runtime / "data/parsed/unrelated.json").touch()
        assert (
            enwiki_articles.catalog_identity(self.runtime, stamp.date())
            == identity
        )
        newer = self._live_cohort(30)
        assert (
            enwiki_articles.catalog_identity(self.runtime, stamp.date())
            != identity
        )
        assert newer.isoformat() in self.client.get(_ROUTE).text

    def test_live_flags_restrict_previously_public_evidence(self) -> None:
        """Hide stale authors and talk dates even on the same heads."""
        _save_threshold_fixture(self.runtime)
        _checkpoint_facts(self.runtime, {"prose": [(1, 1001, False, 521)]})
        self._live_cohort(15)
        public = _rows(self.client.get(_ROUTE).text)["Current_member"]
        date = f'datetime="{_EDITED.date().isoformat()}"'
        measured = 'data-sort="521"'
        assert "Threshold Editor" in _cells(public)[5]
        assert _cells(public)[11:] == ["Other Creator", "Current Editor"]
        assert (
            'href="https://en.wikipedia.org/wiki/User%3ACurrent_Editor"'
            in public
        )
        assert date in public
        assert measured in public
        dated = directory_url(
            _ROUTE + "directory/en",
            {
                "view": "authors",
                "cells": ["B:Low"],
                "contribution_from": _EDITED.date().isoformat(),
            },
        )
        assert "Threshold Editor" in self.client.get(dated).text
        self._live_cohort(30, page_deleted=4, talk_deleted=1)
        restricted = self.client.get(_ROUTE).text
        assert "Threshold Editor" not in restricted
        withdrawn = self.client.get(dated)
        assert withdrawn.status_code == HTTPStatus.OK
        assert 'data-total="0"' in withdrawn.text
        assert "Threshold Editor" not in withdrawn.text
        current = _rows(restricted)["Current_member"]
        assert _cells(current)[11:] == ["—", "—"]
        assert "Current Editor" not in restricted
        assert date not in current
        assert measured in current
        self._live_cohort(45, page_deleted=None, talk_deleted=None)
        unknown = _rows(self.client.get(_ROUTE).text)["Current_member"]
        assert _cells(unknown)[10:] == ["—", "—", "—"]
        assert date not in unknown
        assert measured not in unknown
        assert "Threshold Editor" not in unknown
