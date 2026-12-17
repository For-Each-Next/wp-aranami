"""Verify the standalone badge report and its filters."""

from __future__ import annotations

import datetime as dt
import re
from html.parser import HTMLParser
from http import HTTPStatus
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import polars as pl
from starlette.testclient import TestClient

from data.articles import badges
from shared.wiki_badges import VIDEO_GAME_SUBJECT_CLASSES
from webservice import browser
from webservice.presentation import Interface
from webservice.quality_analysis import assessment_color
from webservice.server import create_app

_ROUTE = "/badges/"
_OBSERVED = dt.datetime(2026, 12, 2, 0, 15, tzinfo=dt.UTC)
_FEATURED = "Q17437796"
_GOOD = "Q17437798"
_RECOMMENDED = "Q17559452"
_ALL_BADGES = (_FEATURED, "Q17506997", _GOOD, "Q51759403", _RECOMMENDED)


def badge_observation() -> badges.BadgeObservation:
    """Include graded, unbadged and foreign-only topics.

    Returns:
        A complete saved Wikidata observation.
    """
    rows = [
        (
            f"Q{100 + number}",
            "ja",
            f"ゲーム {number:02d}",
            f"https://ja.wikipedia.org/wiki/Japanese_game_{number:02d}",
            [_GOOD, _RECOMMENDED] if number == 1 else [_GOOD],
            None,
        )
        for number in range(1, 12)
    ]
    rows.extend([
        (
            "Q105",
            "ko",
            "게임",
            "https://ko.wikipedia.org/wiki/게임",
            [_FEATURED],
            None,
        ),
        (
            "Q108",
            "ar",
            "لعبة",
            "https://ar.wikipedia.org/wiki/لعبة",
            [_FEATURED],
            None,
        ),
        (
            "Q101",
            "zh",
            "第一款遊戲",
            "https://zh.wikipedia.org/wiki/第一款遊戲",
            [_GOOD],
            "乙",
        ),
        (
            "Q102",
            "zh",
            "第二款遊戲",
            "https://zh.wikipedia.org/wiki/第二款遊戲",
            [],
            "丙",
        ),
        (
            "Q103",
            "zh",
            "第三款遊戲",
            "https://zh.wikipedia.org/wiki/第三款遊戲",
            [],
            "典范",
        ),
        (
            "Q106",
            "zh",
            "第六款遊戲",
            "https://zh.wikipedia.org/wiki/第六款遊戲",
            [],
            "小作品",
        ),
        (
            "Q107",
            "zh",
            "第七款遊戲",
            "https://zh.wikipedia.org/wiki/第七款遊戲",
            [],
            "初",
        ),
        (
            "Q101",
            "en",
            "English game 01",
            "https://en.wikipedia.org/wiki/English_game_01",
            [_FEATURED],
            None,
        ),
        (
            "Q101",
            "fa",
            "بازی",
            "https://fa.wikipedia.org/wiki/بازی",
            [],
            None,
        ),
        (
            "Q101",
            "de",
            "Spiel",
            "https://de.wikipedia.org/wiki/Spiel",
            [],
            None,
        ),
        (
            "Q104",
            "en",
            "English fallback title",
            "https://en.wikipedia.org/wiki/English_fallback_title",
            [],
            None,
        ),
        (
            "Q112",
            "de",
            "Anderes Spiel",
            "https://de.wikipedia.org/wiki/Anderes_Spiel",
            [_FEATURED],
            None,
        ),
        (
            "Q112",
            "fa",
            "بازی دوم",
            "https://fa.wikipedia.org/wiki/بازی_دوم",
            [_RECOMMENDED],
            None,
        ),
        (
            "Q200",
            "zh",
            "零徽章遊戲",
            "https://zh.wikipedia.org/wiki/零徽章遊戲",
            [_FEATURED],
            None,
        ),
    ])
    return badges.BadgeObservation(
        _OBSERVED.date(),
        _OBSERVED,
        pl.DataFrame(rows, schema=badges.SITELINK_SCHEMA, orient="row"),
        pl.DataFrame(
            [("en", 1_132_366_680), ("ja", 120_000_000), ("fa", 70_000_000)],
            schema=badges.LANGUAGE_SCHEMA,
            orient="row",
        ),
    )


def _query_values(url: str) -> dict[str, set[str]]:
    """Compare report URLs independently of query field order.

    Returns:
        The choices represented by the URL.
    """
    fields = {
        name: set(values)
        for name, values in parse_qs(urlsplit(url).query).items()
    }
    if (selected := fields.get("badge")) and selected != {"none"}:
        selected.discard("none")
    if "edition" in fields:
        fields["edition"] = {
            code.strip()
            for value in fields["edition"]
            for code in value.split(",")
        }
    return fields


class _BadgeControls(HTMLParser):
    """Read the checked native inputs and local report destinations."""

    def __init__(self, document: str) -> None:
        """Collect controls from the rendered document."""
        super().__init__()
        self.checked: set[str] = set()
        self.links: list[dict[str, set[str]]] = []
        self.feed(document)

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        """Retain checked badges and links to filtered reports."""
        attributes = dict(attrs)
        if (
            tag == "input"
            and attributes.get("name") == "badge"
            and attributes.get("type") == "checkbox"
            and "checked" in attributes
        ):
            self.checked.add(attributes["value"] or "")
        if (
            tag == "a"
            and (href := attributes.get("href"))
            and href.startswith(_ROUTE + "?")
        ):
            self.links.append(_query_values(href))


def _topic_row(document: str, qid: str) -> str:
    """Find a topic by its Wikidata link.

    Returns:
        The rendered table row for the item.
    """
    return next(
        row
        for row in document.split("<tbody>", 1)[1].split("</tr>")
        if f'href="https://www.wikidata.org/wiki/{qid}"' in row
    )


def _assert_editions(document: str, qid: str, expected: list[str]) -> None:
    """Check the row's displayed count and ordered foreign links."""
    row = _topic_row(document, qid)
    count, editions = re.findall(r"<td\b[^>]*>(.*?)</td>", row)[-2:]
    assert count == str(len(expected))
    assert re.findall(r"<bdi>([^<]+)</bdi>", editions) == expected


class ArticleBadgesPageTests(TestCase):
    """Browse the standalone table of global video game topics."""

    def setUp(self) -> None:
        """Serve the report from an isolated runtime."""
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.runtime = Path(temporary.name)
        self.client = TestClient(create_app(self.runtime))
        self.addCleanup(self.client.close)

    def test_topic_rows_link_ordered_editions_and_keep_source_titles(
        self,
    ) -> None:
        """Count distinct foreign editions and keep source titles."""
        badges.save(self.runtime, badge_observation())
        index = self.client.get(_ROUTE + "?lang=zh-hant")
        assert index.status_code == HTTPStatus.OK
        assert "各語言版本徽章" in index.text
        assert f'href="{_ROUTE}" aria-current="page"' in index.text
        assert '<th scope="col" class="row-number">#</th>' in index.text
        assert '<th scope="row" class="row-number">1</th>' in index.text
        assert index.text.index("</table>") < index.text.index(
            'class="ui-table__footer"'
        )
        assert '<th scope="col">主題</th>' in index.text
        assert f'action="{_ROUTE}"' in index.text
        assert _BadgeControls(index.text).checked == set(_ALL_BADGES)
        interface = Interface("zh-hant")
        for qid, code, grade in (
            ("Q101", "B", "乙級"),
            ("Q102", "C", "丙級"),
            ("Q103", "FA", "典範"),
            ("Q106", "Stub", "小作品"),
            ("Q107", "Start", "初級"),
        ):
            row = _topic_row(index.text, qid)
            assessment = interface.text(
                "article_badges.assessment", grade=grade
            )
            assert f'aria-label="{assessment}" title="{assessment}"' in row
            assert 'class="analysis-swatch"' in row
            assert f'fill="{assessment_color(code, "class")}"' in row
            assert "<img " not in row

        full = self.client.get(_ROUTE + "?lang=en&size=20")
        row = full.text.split("<tbody>", 1)[1].split("</tr>", 1)[0]
        assert "https://zh.wikipedia.org/wiki/第一款遊戲" in row
        assert "https://www.wikidata.org/wiki/Q101" in row
        assert "Good article · Recommended article" in row
        _assert_editions(full.text, "Q101", ["en", "ja"])
        _assert_editions(full.text, "Q105", ["ja", "ko"])
        _assert_editions(full.text, "Q108", ["ja", "ar"])
        _assert_editions(full.text, "Q112", ["de", "fa"])
        _assert_editions(full.text, "Q200", [])

        subject = _topic_row(full.text, "Q200").split("</th>", 2)[1]
        assert 'href="https://zh.wikipedia.org/wiki/零徽章遊戲"' in subject
        assert "badge-assessment" not in subject
        subject = _topic_row(full.text, "Q104").split("</th>", 2)[1]
        assert '<bdi lang="en">English fallback title</bdi>' in subject
        assert "<a " not in subject
        assert "badge-assessment" not in subject

        chinese = self.client.get(_ROUTE + f"?edition=zh&badge={_FEATURED}")
        assert 'type="checkbox" name="edition" value="zh"' not in chinese.text
        _assert_editions(chinese.text, "Q200", [])
        german = self.client.get(_ROUTE + f"?edition=de&badge={_FEATURED}")
        assert '<bdi lang="fa">بازی دوم</bdi>' in german.text
        _assert_editions(german.text, "Q112", ["de"])
        native = self.client.get(
            _ROUTE + "?lang=en&edition=en&render=vue",
            headers={"Accept": browser.PAGE_DATA_TYPE},
        )
        assert native.status_code == HTTPStatus.OK
        assert native.headers["Content-Type"].startswith("text/html")
        assert "English game 01" in native.text

    def test_selection_rules_link_to_the_wikidata_scope_and_badges(
        self,
    ) -> None:
        """Explain the collector's classes, properties and badge IDs."""
        badges.save(self.runtime, badge_observation())
        for locale in ("en", "zh-hans", "zh-hant"):
            document = self.client.get(_ROUTE, params={"lang": locale}).text
            rules = document.split('<dialog id="badge-rules"', 1)[1].split(
                "</dialog>", 1
            )[0]
            assert 'href="#badge-rules" aria-haspopup="dialog"' in document
            assert Interface(locale).text("article_badges.rules") in rules
            assert '<ul class="badge-scope-classes">' in rules
            assert "<details" not in rules
            assert Interface(locale).text("article_badges.ordering") in rules
            assert (
                'href="https://gamingrespawn.com/featured/2466/'
                'top-100-countries-by-games-revenue-revealed/"' in rules
            )
            for prop in ("P31", "P279", "P921", "P360"):
                assert (
                    f'href="https://www.wikidata.org/wiki/Property:{prop}"'
                    in rules
                )
            for qid in (*VIDEO_GAME_SUBJECT_CLASSES, *_ALL_BADGES):
                assert f'href="https://www.wikidata.org/wiki/{qid}"' in rules

    def test_matching_editions_and_badges_survive_paging_and_locale(
        self,
    ) -> None:
        """Match any selected badge in any selected edition."""
        badges.save(self.runtime, badge_observation())
        filters = {
            "badge": [_GOOD, _RECOMMENDED],
            "edition": ["ja", "fa"],
            "size": "10",
            "lang": "en",
        }
        first = self.client.get(_ROUTE, params=filters)
        assert first.status_code == HTTPStatus.OK
        controls = _BadgeControls(first.text)
        assert controls.checked == {_GOOD, _RECOMMENDED}
        _assert_editions(first.text, "Q101", ["ja"])
        assert '<bdi lang="en">English fallback title</bdi>' in first.text
        assert '<bdi lang="ja">ゲーム 05</bdi>' in first.text
        assert "ゲーム 11" not in first.text
        next_page = {
            "badge": {_GOOD, _RECOMMENDED},
            "edition": {"ja", "fa"},
            "size": {"10"},
            "lang": {"en"},
            "page": {"2"},
        }
        assert next_page in controls.links

        second = self.client.get(_ROUTE, params={**filters, "page": "2"})
        assert second.status_code == HTTPStatus.OK
        assert '<th scope="row" class="row-number">11</th>' in _topic_row(
            second.text, "Q111"
        )
        _assert_editions(second.text, "Q111", ["ja"])
        _assert_editions(second.text, "Q112", ["fa"])
        assert "ゲーム 01" not in second.text
        assert "零徽章遊戲" not in second.text
        assert {**next_page, "lang": {"zh-hant"}} in _BadgeControls(
            second.text
        ).links

        japanese = self.client.get(
            _ROUTE,
            params={"edition": "ja", "badge": ["none", _FEATURED, _GOOD]},
        )
        _assert_editions(japanese.text, "Q101", ["en", "ja"])
        assert "بازی دوم" not in japanese.text
        recommended = self.client.get(_ROUTE, params={"badge": _RECOMMENDED})
        _assert_editions(recommended.text, "Q101", ["ja"])
        assert "ゲーム 02" not in recommended.text
        empty = self.client.get(
            _ROUTE + f"?lang=en&edition=ja&badge={_FEATURED}"
        )
        assert "No articles or lists match this selection." in empty.text

    def test_full_legacy_and_cleared_checkbox_selections(self) -> None:
        """Keep zero-count topics when every badge is selected."""
        badges.save(self.runtime, badge_observation())
        for selection in ("", ["none", *_ALL_BADGES]):
            full = self.client.get(
                _ROUTE, params={"badge": selection, "size": "20"}
            )
            assert full.status_code == HTTPStatus.OK
            assert _BadgeControls(full.text).checked == set(_ALL_BADGES)
            _assert_editions(full.text, "Q200", [])
        cleared = self.client.get(_ROUTE + "?badge=none&lang=en")
        assert cleared.status_code == HTTPStatus.OK
        assert not _BadgeControls(cleared.text).checked
        assert "No articles or lists match this selection." in cleared.text
        assert "零徽章遊戲" not in cleared.text

        all_choices = self.client.get(
            _ROUTE,
            params={
                "badge": ["none", *_ALL_BADGES],
                "edition": ["de, en", "fa", "ja", "it"],
                "page": "1",
                "size": "20",
                "lang": "en",
                "render": "vue",
            },
        )
        assert all_choices.status_code == HTTPStatus.OK
        _assert_editions(all_choices.text, "Q101", ["en", "ja"])
        _assert_editions(all_choices.text, "Q112", ["de", "fa"])
        assert "零徽章遊戲" not in all_choices.text

    def test_invalid_paths_and_filters_are_rejected(self) -> None:
        """Reject invalid path or query values before reading badges."""
        with patch.object(badges, "read") as read:
            for query in (
                "badge=any",
                f"badge={_GOOD}&badge=any",
                f"badge={_GOOD}&badge={_GOOD}",
                "edition=-invalid",
                "edition=en&edition=-invalid",
                "edition=en,-invalid",
                "edition=en,,ja",
                "edition=" + "x" * 64,
                "size=3",
                "size=10&size=20",
                "page=2&page=3",
                "zh_status=invalid",
                "zh_status=B&zh_status=B",
                "zh_status=D",
                "zh_status=Substub",
            ):
                response = self.client.get(_ROUTE + "?" + query)
                assert response.status_code == HTTPStatus.BAD_REQUEST, query
            for path in ("/article-list/badges/", "/article-list/badges/en/"):
                response = self.client.get(path, follow_redirects=False)
                assert response.status_code == HTTPStatus.NOT_FOUND
                assert "Location" not in response.headers
            read.assert_not_called()

    def test_native_groups_start_checked_and_clear_independently(self) -> None:
        """Keep empty, partial and full groups distinct on submit."""
        badges.save(self.runtime, badge_observation())
        page = self.client.get(_ROUTE + "?lang=zh-hans&size=20").text
        assert "<legend>中文条目专题评级</legend>" in page
        assert "<legend>语言版本</legend>" in page
        assert '<bdi class="cdx-checkbox__label">其他</bdi>' in page
        groups = {}
        for name in ("badge", "zh_status", "edition"):
            checkboxes = re.findall(
                rf'type="checkbox" name="{name}" value="([^"]+)"( checked)?',
                page,
            )
            assert checkboxes
            assert all(checked for _, checked in checkboxes)
            assert f'type="hidden" name="{name}" value="none"' in page
            groups[name] = ["none", *(value for value, _ in checkboxes)]
        full = self.client.get(_ROUTE, params={**groups, "size": "20"})
        _assert_editions(full.text, "Q200", [])
        for name in groups:
            cleared = self.client.get(
                _ROUTE, params={**groups, name: "none", "lang": "en"}
            )
            assert cleared.status_code == HTTPStatus.OK
            assert "No articles or lists match" in cleared.text
            assert not re.search(
                rf'type="checkbox" name="{name}" value="[^"]+" checked',
                cleared.text,
            )
        subset = self.client.get(
            _ROUTE,
            params={
                "edition": ["none", "en"],
                "zh_status": ["none", "B"],
            },
        )
        _assert_editions(subset.text, "Q101", ["en", "ja"])
        assert "wikidata.org/wiki/Q200" not in subset.text

    def test_project_assessments_and_edition_order(self) -> None:
        """Match article grades, list grades and banner states."""
        observation = badge_observation()
        links = observation.sitelinks.with_columns(
            pl.col("pa_class").replace({
                "典范": "特色列表",
                "乙": "乙级列表",
                "丙": "丁",
                "初": "未评",
                "小作品": "小小作品",
            })
        )
        badges.save(
            self.runtime,
            badges.BadgeObservation(
                _OBSERVED.date(), _OBSERVED, links, observation.languages
            ),
        )
        params = {
            "lang": "zh-hant",
            "zh_status": ["FL", "BL"],
            "edition": "ja",
        }
        response = self.client.get(_ROUTE, params=params)
        assert response.status_code == HTTPStatus.OK
        for compact, title in (
            ("特表", "特色列表"),
            ("甲表", "甲級列表"),
            ("乙表", "乙級列表"),
            ("丙表", "丙級列表"),
            ("初表", "列表"),
            ("小級", "小作品"),
            ("小表", "小列表"),
        ):
            assert f'<bdi class="cdx-checkbox__label">{compact}</bdi>' in (
                response.text
            )
            assert f'title="{title}"' in response.text
        assert re.findall(r">(Q\d+)</a></td>", response.text) == [
            "Q101",
            "Q103",
        ]
        assert re.findall(
            r'type="checkbox" name="edition" value="([^"]+)"', response.text
        ) == ["en", "ja", "ko", "de", "ar", "fa"]
        assert {
            "lang": {"en"},
            "edition": {"ja"},
            "zh_status": {"FL", "BL"},
        } in _BadgeControls(response.text).links
        articles = self.client.get(_ROUTE, params={"zh_status": ["FA", "B"]})
        assert not re.findall(r">(Q\d+)</a></td>", articles.text)
        other = self.client.get(_ROUTE, params={"zh_status": "Other"})
        assert re.findall(r">(Q\d+)</a></td>", other.text) == [
            "Q102",
            "Q106",
            "Q107",
        ]
        assert (
            f'fill="{assessment_color("Unassessed", "class")}"'
            in _topic_row(other.text, "Q107")
        )
        no_banner = self.client.get(_ROUTE, params={"zh_status": "NoBanner"})
        assert re.findall(r">(Q\d+)</a></td>", no_banner.text) == ["Q200"]
        absent = self.client.get(_ROUTE, params={"zh_status": "Missing"})
        assert "wikidata.org/wiki/Q104" in absent.text
        assert "wikidata.org/wiki/Q200" not in absent.text

    def test_new_generation_replaces_missing_then_populated_report(
        self,
    ) -> None:
        """Refresh cached pages and show an observed empty result."""
        listing = self.client.get("/article-list/?lang=en&render=html")
        assert listing.status_code == HTTPStatus.OK
        assert f'href="{_ROUTE}"' in listing.text.split("</header>", 1)[0]
        main = listing.text.split("<main ", 1)[1].split("</main>", 1)[0]
        assert _ROUTE not in main
        unavailable = self.client.get(_ROUTE)
        assert "Badge data is currently unavailable." in unavailable.text
        assert "data-column-settings" not in unavailable.text

        badges.save(self.runtime, badge_observation())
        assert "ja.wikipedia.org" in self.client.get(_ROUTE).text
        second = self.client.get(_ROUTE + "?page=2")
        assert "零徽章遊戲" in second.text
        _assert_editions(second.text, "Q200", [])

        later = _OBSERVED + dt.timedelta(days=1)
        badges.save(
            self.runtime,
            badges.BadgeObservation(
                later.date(),
                later,
                pl.DataFrame(schema=badges.SITELINK_SCHEMA),
                pl.DataFrame(schema=badges.LANGUAGE_SCHEMA),
            ),
        )
        empty = self.client.get(_ROUTE)
        assert "No articles or lists match this selection." in empty.text
        assert 'data-column-settings="badges"' in empty.text
