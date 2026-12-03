"""Browse English WikiProject Video games from retained snapshots."""

from __future__ import annotations

import datetime as dt
import re
from html import unescape
from http import HTTPStatus
from itertools import starmap
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import parse_qsl, unquote, urlsplit

import polars as pl
from starlette.testclient import TestClient

from data import project_data
from data.articles import enwiki_directory as facts
from webservice import browser
from webservice.presentation import Interface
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


def _save_facts(runtime: Path) -> None:
    """Save independent page, word and contributor observations."""
    author = {"editor": "177", "name": "Arcade Lead", "words": 348}
    for kind, rows in {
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
    }.items():
        facts.checkpoint(
            runtime,
            kind,
            pl.DataFrame(
                [(*row, _OBSERVED, _OBSERVED) for row in rows],
                schema=facts.empty(kind).schema,
                orient="row",
            ),
        )


def _rows(document: str) -> dict[str, str]:
    """Read article rows in the displayed order.

    Returns:
        HTML for each row keyed by its linked English title.
    """
    rows = {}
    table = re.search(
        r'<table class="[^"]*\benwiki-articles\b[^"]*".*?</table>',
        document,
        re.DOTALL,
    )
    for row in re.findall(
        r"<tr\b[^>]*>(.*?)</tr>", table[0] if table else "", re.DOTALL
    ):
        article = re.search(
            r'href="https://en\.wikipedia\.org/wiki/([^"]+)"',
            row,
        )
        if article:
            rows[unquote(unescape(article[1]))] = row
    return rows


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

    def test_source_scope_and_revision_facts(self) -> None:
        """Keep mainspace articles and show the recorded facts."""
        save_enwiki_fixture(self.runtime)
        response = self.client.get(
            _ROUTE,
            params={"lang": "en", "size": "50", "render": "vue"},
            headers={"Accept": browser.PAGE_DATA_TYPE},
        )
        assert response.status_code == HTTPStatus.OK
        assert response.headers["content-type"].startswith("text/html")
        assert "enwiki-assessments" not in response.text
        assert 'class="analysis-matrix"' not in response.text
        rows = _rows(response.text)
        assert list(rows) == sorted(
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
        row = rows["Rank_B"]
        assert 'href="https://en.wikipedia.org/wiki/Rank_B"' in row
        assert 'href="#enwiki-article-22"' in row
        assert "Talk:Rank_B" not in row
        detail = response.text.split('<dialog id="enwiki-article-22"', 1)[1]
        detail = detail.split("</dialog>", 1)[0]
        assert 'href="https://en.wikipedia.org/wiki/Talk%3ARank_B"' in detail
        assert (
            'href="https://en.wikipedia.org/w/index.php?oldid=1022"' in detail
        )
        assert _EDITED.isoformat() in detail
        assert _cells(row)[-1] == "0"
        assert _cells(rows["Rank_C"])[-1] == "Not recorded"
        for title, labels in {
            "Blank_assessments": ["Unassessed", "Blank"],
            "Missing_assessments": ["Not recorded", "Not recorded"],
            "Custom_assessments": ["Prototype", "Local priority"],
            "Legacy_assessment": ["Unassessed", "Top importance"],
        }.items():
            assert _cells(rows[title])[2:4] == labels
        chinese = self.client.get("/article-list/?lang=en&render=html")
        assert chinese.status_code == HTTPStatus.OK
        assert "<h1>Project articles</h1>" in chinese.text
        assert "Arcade series 01" not in chinese.text

    def test_one_bilingual_table_and_exact_revision_authorship(self) -> None:
        """Show Chinese status, English words and authors in one row."""
        save_enwiki_fixture(self.runtime)
        result = self.client.get(
            _ROUTE, params={"lang": "zh-hant", "q": "arcade"}
        )
        directory = result.text.split('id="enwiki-directory"', 1)[1]
        header = directory.split("<thead>", 1)[1].split("</thead>", 1)[0]
        assert _cells(header) == [
            "#",
            "條目名",
            "品質",
            "重要度",
            "中文版條目",
            "主要貢獻者",
            "詞數",
            "大小",
        ]
        rows = _rows(result.text)
        assert _cells(rows[_SERIES[0]])[4] == "街機系列"
        assert 'fill="#66FF66"' in rows[_SERIES[0]]
        assert 'title="優良"' in rows[_SERIES[0]]
        assert "https://zh.wikipedia.org/wiki/" in rows[_SERIES[0]]
        assert (
            "https://en.wikipedia.org/wiki/User%3AArcade_Lead"
            in rows[_SERIES[0]]
        )
        assert _cells(rows[_SERIES[0]])[6] == "521"
        assert (
            'href="https://zh.wikipedia.org/wiki/.gg">.gg</a>'
            in rows[_SERIES[1]]
        )
        assert "analysis-swatch" not in rows[_SERIES[1]]
        assert _cells(rows[_SERIES[1]])[4:7] == [".gg", "無", "0"]
        assert _cells(rows[_SERIES[2]])[4:6] == ["沒有條目", "未取得資料"]
        assert _cells(rows[_SERIES[3]])[5] == "未取得資料"
        assert "尚未核對中文版" in rows[_SERIES[4]]
        assert "348" in result.text.split('id="enwiki-authors"', 1)[1]
        byline = re.search(
            r'href="#(enwiki-author-[a-f0-9]+)"', rows[_SERIES[0]]
        )
        assert byline
        profile_id = byline[1]
        author_section = result.text.split('id="enwiki-authors"', 1)[1]
        assert (
            f'href="#{profile_id}"' in author_section.split("</section>", 1)[0]
        )
        assert result.text.count(f'<dialog id="{profile_id}"') == 1
        profile = result.text.split(f'<dialog id="{profile_id}"', 1)[1].split(
            "</dialog>", 1
        )[0]
        assert (
            'href="https://en.wikipedia.org/wiki/Special%3AContributions%2FArcade_Lead"'
            in profile
        )
        assert (
            'href="https://en.wikipedia.org/wiki/Arcade_series_01"' in profile
        )
        assert ">348</td>" in profile
        for query, expected in (
            (
                {
                    "q": "街機",
                    "grade": "B",
                    "counterpart": "yes",
                    "zh_grade": "GA",
                    "author": "arcade_lead",
                },
                _SERIES[:1],
            ),
            ({"zh_grade": "Missing"}, _SERIES[1:2]),
            ({"counterpart": "no", "year": "2026"}, _SERIES[2:4]),
            ({"sort": "prose", "counterpart": "yes"}, _SERIES[:2]),
        ):
            response = self.client.get(_ROUTE, params=query)
            assert list(_rows(response.text)) == list(expected)
        for path in ("/article-list/enwiki", "/article-list/enwiki/"):
            response = self.client.get(path, follow_redirects=False)
            assert response.status_code == HTTPStatus.NOT_FOUND
            assert "location" not in response.headers

    def test_assessment_filters_and_literal_search(self) -> None:
        """Separate absent, blank, custom and declared observations."""
        save_enwiki_fixture(self.runtime)
        for filters, titles in (
            ({"grade": "Unassessed"}, ["Blank_assessments"]),
            ({"importance": "Blank"}, ["Blank_assessments"]),
            ({"grade": "Missing"}, ["Missing_assessments"]),
            ({"importance": "Missing"}, ["Missing_assessments"]),
            (
                {"grade": "Other", "importance": "Other"},
                ["Custom_assessments", "Legacy_assessment"],
            ),
            ({"importance": "Unknown"}, ["Unknown_importance"]),
            ({"grade": "FA", "importance": "Top"}, []),
        ):
            with self.subTest(filters=filters):
                response = self.client.get(_ROUTE, params=filters)
                assert response.status_code == HTTPStatus.OK
                assert list(_rows(response.text)) == titles
        for title_query in ("sPaCe (a+b)", "SpAcE_(a+B)"):
            response = self.client.get(_ROUTE, params={"q": title_query})
            assert list(_rows(response.text)) == ["Space_(A+B)_&_DLC"]
            assert "Space (A+B) &amp; DLC" in response.text

    def test_profiles_follow_visible_bylines_across_author_pages(self) -> None:
        """Open off-page author profiles with bounded article lists."""
        members = list(enumerate(_SERIES, 1))
        _save(self.runtime, list(starmap(_member, members)))
        for kind in ("details", "credits"):
            records = []
            for number, _ in members:
                authors = [
                    {"editor": "177", "name": "Shared", "words": 300 + number},
                    {
                        "editor": str(number),
                        "name": f"Editor {number}",
                        "words": 600 - number,
                    },
                ]
                values = (
                    (None, None, _EDITED, True)
                    if kind == "details"
                    else (False, authors)
                )
                records.append((
                    number,
                    1000 + number,
                    *values,
                    _OBSERVED,
                    _OBSERVED,
                ))
            facts.checkpoint(
                self.runtime,
                kind,
                pl.DataFrame(
                    records, schema=facts.empty(kind).schema, orient="row"
                ),
            )
        page = self.client.get(_ROUTE, params={"lang": "en", "page": "2"}).text
        byline = _rows(page)[_SERIES[-1]]
        shared, last_editor = re.findall(
            r'href="#(enwiki-author-[a-f0-9]+)"', byline
        )
        directory = page.split('id="enwiki-authors"', 1)[1].split(
            "</section>", 1
        )[0]
        assert f'href="#{last_editor}"' not in directory
        assert f'<dialog id="{last_editor}"' in page
        profile = page.split(f'<dialog id="{shared}"', 1)[1].split(
            "</dialog>", 1
        )[0]
        assert re.findall(
            r'href="https://en.wikipedia.org/wiki/(Arcade_series_\d+)"',
            profile,
        ) == list(reversed(_SERIES[1:]))

    def test_order_by_article_assessments_bytes_or_edit_time(self) -> None:
        """Sort using English ranks and place missing measures last."""
        save_enwiki_fixture(self.runtime)
        for sort, order, expected in (
            ("title", "desc", "CBA"),
            ("grade", "desc", "BAC"),
            ("grade", "asc", "CAB"),
            ("importance", "desc", "ACB"),
            ("importance", "asc", "BCA"),
            ("bytes", "desc", "ABC"),
            ("bytes", "asc", "BAC"),
            ("edited", "desc", "BAC"),
            ("edited", "asc", "ABC"),
        ):
            with self.subTest(sort=sort, order=order):
                response = self.client.get(
                    _ROUTE, params={"q": "rank", "sort": sort, "order": order}
                )
                assert list(_rows(response.text)) == [
                    f"Rank_{suffix}" for suffix in expected
                ]

    def test_follow_pager_language_and_chart_links(self) -> None:
        """Switch locale on page two and follow a chart legend link."""
        save_enwiki_fixture(self.runtime)
        filters = {
            "q": "Arcade series",
            "grade": "B",
            "importance": "Low",
            "sort": "bytes",
            "order": "desc",
            "size": "10",
            "lang": "en",
        }
        first = self.client.get(_ROUTE, params=filters)
        assert list(_rows(first.text)) == list(reversed(_SERIES[1:]))
        next_page = re.search(r'\brel="next"[^>]*href="([^"]+)"', first.text)
        assert next_page
        second = self.client.get(unescape(next_page[1]))
        assert list(_rows(second.text)) == [_SERIES[0]]
        for lang, tag, heading in (
            ("zh-hant", "zh-Hant", "英語維基百科條目"),
            ("zh-hans", "zh-Hans", "英语维基百科条目"),
        ):
            language_link = re.search(
                rf'<a href="([^"]+)"[^>]+hreflang="{tag}"', second.text
            )
            assert language_link
            url = unescape(language_link[1])
            selected = {**filters, "lang": lang}
            assert dict(parse_qsl(urlsplit(url).query)) == {
                **selected,
                "page": "2",
            }
            localized = self.client.get(url)
            assert localized.headers["content-language"] == tag
            assert f"<h1>{heading}</h1>" in localized.text
            assert "Arcade series 01" in _rows(localized.text)[_SERIES[0]]
            assert '<option value="B" selected>' in localized.text
            assert '<option value="Low" selected>' in localized.text
            legend = re.search(
                r'<ul class="enwiki-chart-key">.*?<a href="([^"]+)">',
                localized.text,
                re.DOTALL,
            )
            assert legend
            chart_url = unescape(legend[1])
            assert urlsplit(chart_url).fragment == "enwiki-directory"
            assert dict(parse_qsl(urlsplit(chart_url).query)) == selected
            assert list(_rows(self.client.get(chart_url).text)) == list(
                reversed(_SERIES[1:])
            )
        for size in ("20", "50", "100"):
            response = self.client.get(
                _ROUTE, params={**filters, "size": size}
            )
            assert list(_rows(response.text)) == list(reversed(_SERIES))

    def test_invalid_query_does_not_open_saved_data(self) -> None:
        """Reject invalid selections before opening saved data."""
        with patch.object(project_data, "latest_snapshot") as read:
            for query in (
                "site=zhwiki",
                "q=one&q=two",
                "grade=FA&grade=B",
                "grade=Disambig",
                "importance=arbitrary",
                "counterpart=arbitrary",
                "zh_grade=arbitrary",
                "author=one&author=two",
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
