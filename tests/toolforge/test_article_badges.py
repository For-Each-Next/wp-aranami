"""Verify the native Article List badge directory and edition pages."""

from __future__ import annotations

import datetime as dt
from http import HTTPStatus
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

import polars as pl
from starlette.testclient import TestClient

from data.articles import badges
from webservice import browser
from webservice.server import create_app

_ROUTE = "/article-list/badges/"
_OBSERVED = dt.datetime(2026, 12, 2, 0, 15, tzinfo=dt.UTC)
_FEATURED = "Q17437796"
_GOOD = "Q17437798"
_RECOMMENDED = "Q17559452"


def _observation() -> badges.BadgeObservation:
    """Provide enough Japanese matches to exercise filtering and paging.

    Returns:
        A saved observation shared by directory and comparison fixtures.
    """
    rows = [
        (
            f"Q{number}",
            "ja",
            f"ゲーム {number:02d}",
            f"https://ja.wikipedia.org/wiki/Japanese_game_{number:02d}",
            f"English game {number:02d}",
            _GOOD,
        )
        for number in range(1, 12)
    ]
    rows.extend([
        (*rows[0][:-1], _RECOMMENDED),
        (
            "Q1",
            "en",
            "English game 01",
            "https://en.wikipedia.org/wiki/English_game_01",
            "English game 01",
            _FEATURED,
        ),
    ])
    return badges.BadgeObservation(
        _OBSERVED.date(),
        _OBSERVED,
        pl.DataFrame(rows, schema=badges.SCHEMA, orient="row"),
    )


class ArticleBadgesPageTests(TestCase):
    """Visit each directory and compare saved recognition badges."""

    @staticmethod
    def test_pages_link_editions_and_paginate_by_badge() -> None:
        """Link editions and show both titles with their own badges."""
        with TemporaryDirectory() as temporary:
            runtime = Path(temporary)
            badges.save(runtime, _observation())
            client = TestClient(create_app(runtime))

            index = client.get(_ROUTE + "?lang=zh-hans")
            assert index.status_code == HTTPStatus.OK
            assert "/article-list/badges/ja/?lang=zh-hans" in index.text
            assert "/article-list/badges/en/?lang=zh-hans" in index.text
            assert ">11</td>" in index.text

            ja = _ROUTE + "ja/"
            first = client.get(ja + f"?lang=en&badge={_GOOD}")
            assert first.status_code == HTTPStatus.OK
            assert "ゲーム 01" in first.text
            assert "Good article · Recommended article" in first.text
            assert "Featured article</small>" in first.text
            assert "No quality badge" in first.text
            assert "English_game_01" in first.text
            assert "https://www.wikidata.org/wiki/Q1" in first.text
            assert "ゲーム 11" not in first.text

            second = client.get(ja + f"?lang=en&badge={_GOOD}&page=2")
            assert second.status_code == HTTPStatus.OK
            assert "ゲーム 11" in second.text
            assert "ゲーム 01" not in second.text
            assert f"badge={_GOOD}&amp;page=2&amp;lang=zh-hant" in second.text

            filtered = client.get(ja + f"?lang=en&badge={_RECOMMENDED}")
            assert "ゲーム 01" in filtered.text
            assert "ゲーム 02" not in filtered.text
            empty = client.get(ja + f"?lang=en&badge={_FEATURED}")
            assert "No articles or lists match this selection." in empty.text

            en = client.get(
                _ROUTE + "en/?lang=en&render=vue",
                headers={
                    "Accept": browser.PAGE_DATA_TYPE,
                },
            )
            assert en.status_code == HTTPStatus.OK
            assert en.headers["Content-Type"].startswith("text/html")
            assert "English game 01" in en.text
            assert ">English Wikipedia</th>" not in en.text

            assert (
                client.get(_ROUTE + "missing/").status_code
                == HTTPStatus.NOT_FOUND
            )
            assert (
                client.get(ja + "?badge=any").status_code
                == HTTPStatus.BAD_REQUEST
            )
            assert (
                client.get(ja + "?page=2&page=3").status_code
                == HTTPStatus.BAD_REQUEST
            )

    @staticmethod
    def test_new_generation_replaces_missing_then_populated_directory() -> (
        None
    ):
        """Refresh cached pages and show an observed empty result."""
        with TemporaryDirectory() as temporary:
            runtime = Path(temporary)
            client = TestClient(create_app(runtime))
            listing = client.get("/article-list/?lang=en&render=html")
            assert 'href="/article-list/badges/"' in listing.text
            assert (
                "Badge data is currently unavailable."
                in client.get(_ROUTE).text
            )

            badges.save(runtime, _observation())
            assert "ja.wikipedia.org" in client.get(_ROUTE).text

            later = _OBSERVED + dt.timedelta(days=1)
            badges.save(
                runtime,
                badges.BadgeObservation(
                    later.date(), later, pl.DataFrame(schema=badges.SCHEMA)
                ),
            )
            empty = client.get(_ROUTE)
            assert "No articles or lists match this selection." in empty.text
