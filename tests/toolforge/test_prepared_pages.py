"""Verify delivery of precomputed public HTTP documents."""

# Block rendering to prove requests consume saved bytes.
# ruff: file-ignore[private-member-access]

from __future__ import annotations

import datetime as dt
from http import HTTPStatus
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import test_consistency_repair_sidecar as repairs
from starlette.testclient import TestClient
from test_article_badges import badge_observation
from test_dashboard_storage import localized_discussions
from test_enwiki_articles import save_enwiki_fixture
from test_quality_analysis import analysis_fixture

from data import revision_invalidations
from data.articles import badges, quality_history
from data.caching.http_views import prepared_for
from runtime.fetch.consistency_repairs import save_dashboard_snapshot
from webservice import enwiki_articles, prepared_pages, server
from webservice.quality_pages import prepare_quality_pages

_CYCLE = dt.datetime(2026, 12, 12, 12, 15, tzinfo=dt.UTC)
_STEP = dt.timedelta(minutes=15)


class TestPreparedPages(TestCase):
    """Exercise the scheduled writer and independent website process."""

    def setUp(self) -> None:
        """Prepare all locales from one set of project inputs."""
        self.runtime = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.runtime / "data/parsed/dashboard.json"
        self.dashboard = repairs._dashboard(repairs._snapshot()["consistency"])
        self.dashboard["reviews"] = localized_discussions()
        save_dashboard_snapshot(self.path, self.dashboard)
        save_enwiki_fixture(self.runtime)
        cohorts = [
            (
                all_grades,
                {
                    "analysis": {
                        **analysis_fixture(),
                        "all_grades": all_grades,
                    },
                    "authorship": {"available": True, "authors": []},
                },
            )
            for all_grades in (False, True)
        ]
        with (
            patch(
                "webservice.quality_pages.read_quality_presets",
                return_value=cohorts,
            ),
            patch(
                "webservice.quality_pages.current_quality_identity",
                return_value=(1,),
            ),
        ):
            prepare_quality_pages(self.runtime)
        with patch.object(
            enwiki_articles, "read_saved", wraps=enwiki_articles.read_saved
        ) as saved:
            server.prepare_pages(self.runtime, _CYCLE)
            saved.assert_called_once()
        self.client = self.enterContext(
            TestClient(server.create_app(self.runtime))
        )

    def test_http_reader_uses_only_prepared_bytes(self) -> None:
        """Exercise every prepared representation."""
        with (
            patch.object(
                server._PublicViews, "_render_page", side_effect=AssertionError
            ),
            patch.object(
                server._PublicViews,
                "_dashboard_api",
                side_effect=AssertionError,
            ),
            patch("pywikibot.Site", side_effect=AssertionError),
        ):
            server.prepare_pages(self.runtime, _CYCLE + _STEP)
            assert prepared_for(self.runtime, _CYCLE + _STEP)
            for item in prepared_pages.variants():
                request = item.request()
                response = self.client.get(
                    item.path,
                    params=dict(request.query_params),
                    headers=dict(request.headers),
                )
                assert response.status_code == HTTPStatus.OK, item
                assert response.headers["server-timing"].startswith(
                    "prepared;"
                )
                assert response.headers["content-encoding"] == "gzip"
                if item.locale in {"zh-mo", "zh-sg", "zh-my"}:
                    assert item.path in {"/", "/discussions/"}
                    assert f"大宇资讯 ({item.locale})" in response.text
                    assert "@Nostalgiacn" in response.text
                if item.mode == "model":
                    assert response.json()["schema"] == 1
                elif item.mode == "api":
                    assert (
                        response.json()["updated_at"]
                        == self.dashboard["updated_at"]
                    )
                elif item.mode == "fragment":
                    with patch(
                        "data.caching.http_views._read",
                        side_effect=AssertionError,
                    ):
                        conditional = self.client.get(
                            item.path,
                            params=dict(request.query_params),
                            headers={
                                **request.headers,
                                "If-None-Match": response.headers["etag"],
                            },
                        )
                    assert conditional.status_code == HTTPStatus.NOT_MODIFIED
            canonical = self.client.get("/article-list/?render=html")
            explicit = self.client.get(
                "/article-list/?all_grades=1&render=html"
            )
            assert canonical.content == explicit.content
            plain = self.client.get(
                "/?lang=zh-hans", headers={"Accept-Encoding": "identity"}
            )
            assert "content-encoding" not in plain.headers
            assert plain.headers["content-language"] == "zh-Hans"
            assert "set-cookie" in plain.headers

    def test_corrupt_badges_leave_other_default_views_available(self) -> None:
        """Prepare an unavailable panel and recover on replacement."""
        observation = badge_observation()
        badges.save(self.runtime, observation)
        (table,) = self.path.parent.glob("article-badges*--sitelinks.parquet")
        table.write_bytes(b"damaged")
        with self.assertLogs("webservice.server", level="WARNING"):
            server.prepare_pages(self.runtime, _CYCLE + _STEP)
        assert prepared_for(self.runtime, _CYCLE + _STEP)
        response = self.client.get("/badges/")
        assert "Badge data is currently unavailable." in response.text
        assert response.headers["server-timing"].startswith("prepared;")
        assert self.client.get("/").status_code == HTTPStatus.OK
        assert (
            self.client.get("/api/dashboard").json()["updated_at"]
            == self.dashboard["updated_at"]
        )
        with self.assertLogs("data.reports", level="WARNING") as logs:
            badges.save(self.runtime, observation)
        assert any("cleanup deferred" in message for message in logs.output)
        assert table.read_bytes() == b"damaged"
        server.prepare_pages(self.runtime, _CYCLE + 2 * _STEP)
        assert "ja.wikipedia.org" in self.client.get("/badges/").text

    def test_selection_changes_only_after_success(self) -> None:
        """Keep serving through replacement and retire hidden data."""
        current = self.client.get("/").content
        quality_history.save_counts(
            self.runtime, total=54321, high_quality=123
        )
        assert self.client.get("/").content == current
        with patch.object(
            enwiki_articles, "read_saved", side_effect=AssertionError
        ):
            server.prepare_pages(self.runtime, _CYCLE + _STEP)
        updated = self.client.get("/").content
        assert updated != current
        self.path.write_text("{}")
        with self.assertRaises(ValueError):  # ruff: ignore[pytest-unittest-raises-assertion]
            server.prepare_pages(self.runtime, _CYCLE + 2 * _STEP)
        assert self.client.get("/").content == updated
        assert (
            self.client.get("/article-list/?all_grades=invalid").status_code
            == HTTPStatus.BAD_REQUEST
        )
        revision_invalidations.notify(self.runtime)
        for path in ("/", "/article-list/", "/checks/", "/api/dashboard"):
            assert (
                self.client.get(path).status_code
                == HTTPStatus.SERVICE_UNAVAILABLE
            )
