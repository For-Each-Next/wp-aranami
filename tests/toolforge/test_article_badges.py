"""Verify the native badge report and former Article List URLs."""

from __future__ import annotations

import datetime as dt
from http import HTTPStatus
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import polars as pl
from starlette.testclient import TestClient

from data.articles import badges
from webservice import browser
from webservice.server import create_app

_ROUTE = "/badges/"
_LEGACY_ROUTE = "/article-list/badges/"
_OBSERVED = dt.datetime(2026, 12, 2, 0, 15, tzinfo=dt.UTC)
_FEATURED = "Q17437796"
_GOOD = "Q17437798"
_RECOMMENDED = "Q17559452"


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
            "Q200",
            "zh",
            "零徽章遊戲",
            "https://zh.wikipedia.org/wiki/零徽章遊戲",
            [],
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


class ArticleBadgesPageTests(TestCase):
    """Browse the standalone table of global video game topics."""

    @staticmethod
    def test_topic_rows_link_ordered_editions_and_paginate_by_badge() -> None:
        """Show Chinese classes and ordered sitelinks."""
        with TemporaryDirectory() as temporary:
            runtime = Path(temporary)
            badges.save(runtime, badge_observation())
            client = TestClient(create_app(runtime))

            index = client.get(_ROUTE + "?lang=zh-hant")
            assert index.status_code == HTTPStatus.OK
            assert "各語言版本徽章" in index.text
            assert f'href="{_ROUTE}" aria-current="page"' in index.text
            assert '<th scope="col">主題</th>' in index.text
            assert f'action="{_ROUTE}"' in index.text
            assert f'href="{_ROUTE}?page=2&amp;size=10' in index.text

            query = f"?lang=en&edition=ja&badge={_GOOD}"
            first = client.get(_ROUTE + query)
            assert first.status_code == HTTPStatus.OK
            row = first.text.split("<tbody>", 1)[1].split("</tr>", 1)[0]
            assert "https://zh.wikipedia.org/wiki/第一款遊戲" in row
            assert "assets/icons/b-class.svg" in row
            assert "assets/icons/c-class.svg" in first.text
            assert "assets/icons/featured.svg" in first.text
            assert "https://www.wikidata.org/wiki/Q101" in row
            assert ">4</td>" in row
            assert "Good article · Recommended article" in row
            links = [
                row.index(f"<bdi>{code}</bdi>")
                for code in ("en", "ja", "fa", "de")
            ]
            assert links == sorted(links)
            assert "<bdi>zh</bdi>" not in row
            assert "ゲーム 04" in first.text
            assert "No Chinese assessment" in first.text
            assert "ゲーム 11" not in first.text

            second = client.get(_ROUTE + query + "&page=2")
            assert second.status_code == HTTPStatus.OK
            assert "ゲーム 11" in second.text
            assert "ゲーム 01" not in second.text
            assert (
                f'href="{_ROUTE}?badge={_GOOD}&amp;page=2'
                '&amp;edition=ja&amp;lang=zh-hant"' in second.text
            )

            filtered = client.get(_ROUTE + f"?lang=en&badge={_RECOMMENDED}")
            assert "ゲーム 01" in filtered.text
            assert "ゲーム 02" not in filtered.text
            empty = client.get(
                _ROUTE + f"?lang=en&edition=ja&badge={_FEATURED}"
            )
            assert "No articles or lists match this selection." in empty.text

            result = client.get(
                _ROUTE + "?lang=en&edition=en&render=vue",
                headers={"Accept": browser.PAGE_DATA_TYPE},
            )
            assert result.status_code == HTTPStatus.OK
            assert result.headers["Content-Type"].startswith("text/html")
            assert "English game 01" in result.text

    @staticmethod
    def test_bookmarks_redirect_with_filters_paging_and_language() -> None:
        """Keep filters and paging with the bookmarked edition."""
        with (
            TemporaryDirectory() as temporary,
            patch.object(badges, "read") as read,
        ):
            client = TestClient(create_app(Path(temporary)))
            plain = client.head(
                _LEGACY_ROUTE,
                headers={"Accept-Language": "zh-Hant"},
                follow_redirects=False,
            )
            assert plain.status_code == HTTPStatus.MOVED_PERMANENTLY
            assert plain.headers["Location"] == _ROUTE + "?lang=zh-hant"
            assert not plain.content

            for suffix, edition in (("", "ja"), ("en/", "en")):
                response = client.get(
                    _LEGACY_ROUTE + suffix,
                    params={
                        "lang": "zh-hans",
                        "edition": "ja",
                        "badge": _GOOD,
                        "page": "2",
                        "size": "10",
                        "render": "vue",
                    },
                    headers={"Accept": browser.PAGE_DATA_TYPE},
                    follow_redirects=False,
                )
                assert response.status_code == HTTPStatus.MOVED_PERMANENTLY
                target = urlsplit(response.headers["Location"])
                assert target.path == _ROUTE
                assert parse_qs(target.query) == {
                    "edition": [edition],
                    "badge": [_GOOD],
                    "page": ["2"],
                    "size": ["10"],
                    "lang": ["zh-hans"],
                }
            read.assert_not_called()

    @staticmethod
    def test_invalid_paths_and_filters_are_rejected() -> None:
        """Reject invalid path or query values before reading badges."""
        with (
            TemporaryDirectory() as temporary,
            patch.object(badges, "read") as read,
        ):
            client = TestClient(create_app(Path(temporary)))
            for route in (_ROUTE, _LEGACY_ROUTE, _LEGACY_ROUTE + "en/"):
                for query in (
                    "badge=any",
                    "edition=-invalid",
                    "size=3",
                    "page=2&page=3",
                ):
                    response = client.get(
                        route + "?" + query, follow_redirects=False
                    )
                    assert response.status_code == HTTPStatus.BAD_REQUEST
            missing = client.get(
                _LEGACY_ROUTE + "-invalid/", follow_redirects=False
            )
            assert missing.status_code == HTTPStatus.NOT_FOUND
            read.assert_not_called()

    @staticmethod
    def test_new_generation_replaces_missing_then_populated_report() -> None:
        """Refresh cached pages and show an observed empty result."""
        with TemporaryDirectory() as temporary:
            runtime = Path(temporary)
            client = TestClient(create_app(runtime))
            listing = client.get("/article-list/?lang=en&render=html")
            assert listing.status_code == HTTPStatus.OK
            assert f'href="{_ROUTE}"' in listing.text.split("</header>", 1)[0]
            main = listing.text.split("<main ", 1)[1].split("</main>", 1)[0]
            assert _ROUTE not in main
            assert (
                "Badge data is currently unavailable."
                in client.get(_ROUTE).text
            )

            badges.save(runtime, badge_observation())
            assert "ja.wikipedia.org" in client.get(_ROUTE).text
            second = client.get(_ROUTE + "?page=2")
            assert "零徽章遊戲" in second.text
            assert ">0</td>" in second.text

            later = _OBSERVED + dt.timedelta(days=1)
            badges.save(
                runtime,
                badges.BadgeObservation(
                    later.date(),
                    later,
                    pl.DataFrame(schema=badges.SITELINK_SCHEMA),
                    pl.DataFrame(schema=badges.LANGUAGE_SCHEMA),
                ),
            )
            empty = client.get(_ROUTE)
            assert "No articles or lists match this selection." in empty.text
