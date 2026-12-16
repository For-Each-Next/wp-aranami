"""Verify publication and conditional reads of dashboard generations."""

# The repository uses unittest exception assertions.
# ruff: file-ignore[pytest-unittest-raises-assertion]

from __future__ import annotations

import datetime as dt
import json
import re
from http import HTTPStatus
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from starlette.testclient import TestClient

from data.articles.quality_history import save_counts
from data.website import (
    APPEARANCE_SECTIONS,
    REPORT_KEYS,
    SNAPSHOT_SCHEMA,
    read_report_cache,
    read_snapshot,
    save_report_cache,
    save_snapshot,
    validate_dashboard_snapshot,
)
from shared.review_sources import DISCUSSION_VARIANTS
from webservice import browser, pages, reader_observations
from webservice.server import create_app


def _document(stamp: str = "2026-11-14T12:00:00Z") -> dict:
    """Build a valid frontend document without acquired report data.

    Returns:
        A complete document with independent reports unavailable.
    """
    result = {
        "schema": SNAPSHOT_SCHEMA,
        "period": {
            "label": "fixture",
            "start": "2026-11-02",
            "end": "2026-11-03",
        },
        "updated_at": stamp,
        "reports": {
            name: {
                "config_id": "a" * 64,
                "refresh_interval_seconds": 3600,
                "failed": False,
                "last_success_at": None,
                "last_attempt_at": None,
            }
            for name in REPORT_KEYS
        },
        "homepage": {
            key: None
            for values in APPEARANCE_SECTIONS.values()
            for key in values
        },
        **dict.fromkeys(REPORT_KEYS),
        "sources": [],
        "errors": [],
    }
    assert validate_dashboard_snapshot(result)
    return result


def localized_discussions() -> dict:
    """Build one recent topic with seven distinguishable plain texts.

    Returns:
        A saved review report for both live and prepared reader tests.
    """
    observed = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    talk = "https://zh.wikipedia.org/wiki/Talk:Fixture"
    openings = {
        key: f"@Nostalgiacn <原文> ({key})" for key in DISCUSSION_VARIANTS
    }
    topic = {
        "title": "-{大宇资讯}-",
        "title_variants": {
            key: f"大宇资讯 ({key})" for key in DISCUSSION_VARIANTS
        },
        "extract": openings["zh"],
        "extract_variants": openings,
        "url": f"{talk}#Discussion",
        "review_type": "discussion",
        "review_url": f"{talk}#Discussion",
        "replied_url": f"{talk}#c-Test-123",
        "subject_title": "Fixture",
        "subject_url": "https://zh.wikipedia.org/wiki/Fixture",
        "started_at": observed,
        "replied_at": observed,
        "participant_count": 1,
        "comment_count": 1,
    }
    return {"items": [], "discussions": [topic]}


class ReaderObservationTests(TestCase):
    """Exercise the native reader's conditional saved-data contract."""

    def setUp(self) -> None:
        """Start an isolated website with a validated dashboard."""
        self.runtime = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.runtime / "data/parsed/dashboard.json"
        self.save_topic("Initial subject")
        self.client = self.enterContext(TestClient(create_app(self.runtime)))

    def save_topic(self, title: str) -> None:
        """Commit a recent signed topic using the production writer."""
        observed = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
        subject = "https://zh.wikipedia.org/wiki/Fixture"
        topic = "https://zh.wikipedia.org/wiki/Talk:Fixture#Discussion"
        dashboard = _document(observed)
        dashboard["reviews"] = {
            "items": [],
            "discussions": [
                {
                    "title": "Fixture discussion",
                    "url": topic,
                    "review_type": "discussion",
                    "review_url": topic,
                    "subject_title": title,
                    "subject_url": subject,
                    "started_at": observed,
                    "replied_at": observed,
                    "participant_count": 1,
                    "comment_count": 1,
                },
            ],
        }
        assert validate_dashboard_snapshot(dashboard)
        save_snapshot(self.path, dashboard)

    def initial_headers(
        self, route: str, locale: str = "en"
    ) -> dict[str, str]:
        """Read the validator embedded in an ordinary navigation.

        Returns:
            Headers for the next conditional request.
        """
        initial = self.client.get(route, headers={"Accept-Language": locale})
        assert initial.status_code == HTTPStatus.OK
        assert "Initial subject" in initial.text
        assert 'src="/observations.js?v=' in initial.text
        seed = re.search(
            r'data-observation-generation="([a-f0-9]{64})"', initial.text
        )
        assert seed is not None
        return {
            "Accept": reader_observations.MEDIA_TYPE,
            "If-None-Match": reader_observations.etag(seed[1]),
        }

    def test_unchanged_uses_metadata_only(self) -> None:
        """Keep operational changes and title decoding out of a 304."""
        headers = self.initial_headers("/discussions/", "zh-tw")
        (self.path.parent / "unrelated.json").write_text("{}")
        with (
            patch("webservice.server._PublicViews._dashboard") as load,
            patch("webservice.server.read_game_title_labels") as load_labels,
            patch("webservice.pages.render_reader_observations") as render,
        ):
            result = self.client.get(
                "/discussions/?locale=zh-tw", headers=headers
            )
        assert result.status_code == HTTPStatus.NOT_MODIFIED
        assert result.content == b""
        assert result.headers["ETag"] == headers["If-None-Match"]
        assert result.headers["Content-Language"] == "zh-Hant-TW"
        assert result.headers["Cache-Control"] == "no-store"
        assert "Set-Cookie" not in result.headers
        load.assert_not_called()
        load_labels.assert_not_called()
        render.assert_not_called()

    def test_partial_article_introductions_share_the_saved_original(
        self,
    ) -> None:
        """Fill missing display scripts without inventing API data."""
        dashboard = _document()
        article = {
            "title": "Fixture",
            "url": "https://zh.wikipedia.org/wiki/Fixture",
            "review_type": "fac",
            "review_url": "https://zh.wikipedia.org/wiki/Wikipedia:FAC#Fixture",
            "started_at": dashboard["updated_at"],
            "extract": None,
            "extract_hant": None,
            "extract_zh": "電子遊戲与音乐。",
            "extract_tw": "臺灣遊戲。",
            "extract_hk": "香港遊戲。",
        }
        dashboard["reviews"] = {"items": [article]}
        assert validate_dashboard_snapshot(dashboard)
        save_snapshot(self.path, dashboard)
        for locale, language, text in (
            ("en", "zh-Hans", "电子游戏与音乐。"),
            ("zh", "zh", "電子遊戲与音乐。"),
            ("zh-hans", "zh-Hans", "电子游戏与音乐。"),
            ("zh-sg", "zh-Hans", "电子游戏与音乐。"),
            ("zh-my", "zh-Hans", "电子游戏与音乐。"),
            ("zh-hant", "zh-Hant", "電子遊戲與音樂。"),
            ("zh-tw", "zh-Hant-TW", "臺灣遊戲。"),
            ("zh-hk", "zh-Hant-HK", "香港遊戲。"),
            ("zh-mo", "zh-Hant-HK", "香港遊戲。"),
        ):
            with self.subTest(locale=locale):
                markup = f'<bdi lang="{language}">{text}</bdi>'
                headers = {"Accept-Language": locale}
                assert markup in self.client.get("/", headers=headers).text
                model = self.client.get(
                    "/", headers={**headers, "Accept": browser.PAGE_DATA_TYPE}
                ).json()
                card = model["context"]["reviews"]["cards"][0]
                assert card["extract_language"] == language
                assert card["extract"] == text
                update = self.client.get(
                    f"/?locale={locale}",
                    headers={"Accept": reader_observations.MEDIA_TYPE},
                ).json()
                assert markup in update["html"]
        raw = self.client.get("/api/dashboard").json()
        assert raw["reviews"]["items"][0] == article

    def test_discussion_variants_keep_wiki_destinations(self) -> None:
        """Serve the chosen saved text in native and Vue views."""
        dashboard = _document()
        dashboard["reviews"] = localized_discussions()
        topic = dashboard["reviews"]["discussions"][0]
        save_snapshot(self.path, dashboard)
        for route in reader_observations.ROUTES:
            for header, variant, language in (
                ("en", "zh", "zh"),
                ("zh", "zh", "zh"),
                ("zh-CN", "zh-cn", "zh-CN"),
                ("zh-Hans-TW", "zh-cn", "zh-CN"),
                ("zh-Hant", "zh-tw", "zh-TW"),
                ("zh-TW", "zh-tw", "zh-TW"),
                ("zh-HK", "zh-hk", "zh-HK"),
                ("zh-Hant-MO", "zh-mo", "zh-MO"),
                ("zh-CN;q=0.4,zh-SG", "zh-sg", "zh-SG"),
                ("zh-Hans-MY", "zh-my", "zh-MY"),
            ):
                with self.subTest(route=route, header=header):
                    headers = {"Accept-Language": header}
                    html = self.client.get(route, headers=headers).text
                    assert f'href="{topic["review_url"]}"' in html
                    assert f'href="{topic["replied_url"]}"' in html
                    assert f">大宇资讯 ({variant})</a>" in html
                    assert (
                        f'<bdi lang="{language}">@Nostalgiacn '
                        f"&lt;原文&gt; ({variant})</bdi>"
                    ) in html
                    assert topic["title"] not in html
                    headers["Accept"] = browser.PAGE_DATA_TYPE
                    response = self.client.get(route, headers=headers)
                    context = response.json()["context"]
                    section = (
                        context["discussions"]
                        if route == "/"
                        else context["groups"][0]["sections"][0]
                    )
                    card = section["cards"][0]
                    assert card["discussion_language"] == language
                    assert card["extract_language"] == language
                    assert (
                        topic["title_variants"][variant]
                        in card["discussion_link"]
                    )
                    assert (
                        card["extract"] == topic["extract_variants"][variant]
                    )
                    assert "extract_variants" not in response.text

    def test_pinned_region_survives_script_switch(self) -> None:
        """Keep compatible regions and isolate their validators."""
        route = "/discussions/"
        regional = {"Accept-Language": "zh-SG"}
        initial = self.client.get(route + "?lang=zh-hans", headers=regional)
        assert 'data-observation-locale="zh-sg"' in initial.text
        headers = self.initial_headers(route, "zh-SG")
        dashboard = _document()
        dashboard["reviews"] = localized_discussions()
        save_snapshot(self.path, dashboard)
        changed = self.client.get(route + "?lang=zh-hant", headers=regional)
        assert "大宇资讯 (zh-tw)" in changed.text
        macau = self.client.get(
            route,
            headers={"Accept-Language": "en,zh-SG,zh-MO;q=0.8,zh-TW;q=0.7"},
        )
        assert "大宇资讯 (zh-mo)" in macau.text
        result = self.client.get(route + "?locale=zh-sg", headers=headers)
        assert result.headers["Content-Language"] == "zh-Hans-SG"
        assert "大宇资讯 (zh-sg)" in result.json()["html"]
        headers["If-None-Match"] = result.headers["ETag"]
        other = self.client.get(route + "?locale=zh-my", headers=headers)
        assert other.headers["ETag"] != result.headers["ETag"]
        assert "大宇资讯 (zh-my)" in other.json()["html"]
        self.client.cookies.clear()
        ordinary = self.client.get("/about/", headers=regional)
        assert ordinary.headers["Content-Language"] == "zh-Hans"

    def test_partial_and_legacy_discussions_retain_saved_text(self) -> None:
        """Fall back to Chinese and identify its language accurately."""
        dashboard = _document()
        dashboard["reviews"] = localized_discussions()
        topic = dashboard["reviews"]["discussions"][0]
        for key in ("title_variants", "extract_variants"):
            del topic[key]["zh-hk"]
        save_snapshot(self.path, dashboard)
        html = self.client.get("/", headers={"Accept-Language": "zh-HK"}).text
        assert ">大宇资讯 (zh)</a>" in html
        assert '<bdi lang="zh">@Nostalgiacn &lt;原文&gt; (zh)</bdi>' in html
        del topic["title_variants"], topic["extract_variants"]
        topic.update(title="Legacy", extract="Original text")
        save_snapshot(self.path, dashboard)
        html = self.client.get("/", headers={"Accept-Language": "zh"}).text
        assert ">Legacy</a>" in html
        assert '<bdi lang="zh">Original text</bdi>' in html

    def test_changed_views_reuse_localized_content(self) -> None:
        """Deliver native regions after an atomic replacement."""
        routes = ("/", "/discussions/")
        validators = {route: self.initial_headers(route) for route in routes}
        self.save_topic("Updated subject")
        for route, headers in validators.items():
            with self.subTest(route=route):
                url = route + "?locale=en"
                changed = self.client.get(url, headers=headers)
                assert changed.status_code == HTTPStatus.OK
                assert (
                    changed.headers["Content-Type"]
                    == reader_observations.MEDIA_TYPE
                )
                assert changed.headers["Content-Language"] == "en"
                result = changed.json()
                assert result["path"] == route
                assert result["locale"] == "en"
                assert changed.headers["ETag"] == reader_observations.etag(
                    result["generation"]
                )
                assert changed.headers["ETag"] != headers["If-None-Match"]
                fragment = result["html"]
                assert "Updated subject" in fragment
                assert (
                    'href="https://zh.wikipedia.org/wiki/Talk:Fixture#Discussion"'
                    in fragment
                )
                assert "data-observation-content" in fragment
                assert "data-observation-contents" in fragment
                assert "<footer" not in fragment
                assert "<script" not in fragment
                headers["If-None-Match"] = changed.headers["ETag"]
                assert (
                    self.client.get(url, headers=headers).status_code
                    == HTTPStatus.NOT_MODIFIED
                )

    def test_catalog_count_refresh_updates_only_the_dashboard(self) -> None:
        """Publish the linked counts in the next native fragment."""
        dashboard = self.initial_headers("/", "zh-hans")
        archive = self.initial_headers("/discussions/", "zh-hans")
        save_counts(self.runtime, total=13_106, high_quality=259)
        result = self.client.get("/?locale=zh-hans", headers=dashboard)
        assert result.status_code == HTTPStatus.OK
        assert result.headers["ETag"] != dashboard["If-None-Match"]
        assert (
            '专题维护条目<a href="/article-list/?lang=zh-hans" '
            'title="专题条目">13\N{THIN SPACE}106</a>篇'
            "\N{FULLWIDTH COMMA}其中高品质条目"
            '<a href="/quality-history/?lang=zh-hans" '
            'title="高品质条目">259</a>篇。'
        ) in result.json()["html"]
        unchanged = self.client.get(
            "/discussions/?locale=zh-hans", headers=archive
        )
        assert unchanged.status_code == HTTPStatus.NOT_MODIFIED

    def test_invalid_or_superseded_data_preserves_the_last_generation(
        self,
    ) -> None:
        """Reject JSON errors and replacements during rendering."""
        headers = self.initial_headers("/discussions/")
        url = "/discussions/?locale=en"
        self.path.write_text("{")
        assert (
            self.client.get(url, headers=headers).status_code
            == HTTPStatus.SERVICE_UNAVAILABLE
        )

        self.save_topic("Superseded subject")
        original = pages.render_reader_observations

        def replace_during_render(*args: object, **kwargs: object) -> str:
            """Save a new generation while the older projection renders.

            Returns:
                The superseded response that must be discarded.
            """
            self.save_topic("Latest subject")
            return original(*args, **kwargs)

        with patch.object(
            pages, "render_reader_observations", replace_during_render
        ):
            assert (
                self.client.get(url, headers=headers).status_code
                == HTTPStatus.SERVICE_UNAVAILABLE
            )
        result = self.client.get(url, headers=headers)
        assert result.status_code == HTTPStatus.OK
        assert "Latest subject" in result.json()["html"]
        assert "Superseded subject" not in result.json()["html"]

    def test_staged_forecasts_leave_both_readers_unchanged(self) -> None:
        """Keep serving the selected generation during a refresh."""
        home = self.initial_headers("/")
        archive = self.initial_headers("/discussions/")
        (self.path.parent / "recognized.json").write_text("{}")
        assert (
            self.client.get("/?locale=en", headers=home).status_code
            == HTTPStatus.NOT_MODIFIED
        )
        result = self.client.get("/discussions/?locale=en", headers=archive)
        assert result.status_code == HTTPStatus.NOT_MODIFIED


class DashboardDocumentTests(TestCase):
    """Separate frontend JSON from background Parquet observations."""

    def test_news_sources_require_a_matching_slot_and_revision(self) -> None:
        """Read legacy displays and reject misplaced source records."""
        value = _document()
        value["reports"]["news_history"]["period"] = value["period"]
        row = {
            "title": "Person",
            "url": "https://zh.wikipedia.org/wiki/Person",
            "date": "2026-11-02",
            "date_kind": "appearance",
        }
        value["homepage"].update(news=[row], history=[])
        assert validate_dashboard_snapshot(value)
        row.update(
            source_title="Template:Itn/Recentdeaths", source_revision=42
        )
        assert validate_dashboard_snapshot(value)
        for invalid in (
            {"source_title": "Template:Unrelated"},
            {"source_revision": True},
            {"source_revision": "42"},
            {"source_revision": 0},
            {"source_revision": 2**63},
            {"date_kind": "window_start"},
            {"date": None},
            {"date": "2026-11-03"},
        ):
            with self.subTest(invalid=invalid):
                value["homepage"]["news"] = [{**row, **invalid}]
                assert not validate_dashboard_snapshot(value)
        value["homepage"].update(news=[], history=[row])
        assert not validate_dashboard_snapshot(value)

    @staticmethod
    def test_legacy_api_omits_forecast_rows() -> None:
        """Keep older schedules saved and show observed displays."""
        legacy = _document()
        legacy["reports"]["recognized"]["period"] = legacy["period"]
        legacy["homepage"].update(
            featured=[],
            good=[],
            upcoming=[
                {
                    "title": "Scheduled game",
                    "url": "https://zh.wikipedia.org/wiki/Scheduled_game",
                    "date": "2026-11-03",
                    "date_kind": "scheduled",
                    "kind": "fa",
                },
            ],
        )
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            path = runtime / "data/parsed/dashboard.json"
            save_snapshot(path, legacy)
            with TestClient(create_app(runtime)) as client:
                response = client.get("/api/dashboard")
                assert response.status_code == HTTPStatus.OK
                assert "upcoming" not in response.json()["homepage"]
            assert read_snapshot(path) == legacy

    def test_invalid_or_absent_json_remains_unpublished(self) -> None:
        """Reject missing or malformed data without source reads."""
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            root = runtime / "data/parsed"
            current = _document("2026-11-14T13:00:00Z")
            save_snapshot(root / "dashboard.json", current)
            before = sorted(runtime.rglob("*"))
            client = TestClient(create_app(runtime))
            self.addCleanup(client.close)
            with patch(
                "pywikibot.Site",
                side_effect=AssertionError("sources"),
            ):
                response = client.get("/api/dashboard")
                assert response.status_code == HTTPStatus.OK
                assert response.json() == current
                (root / "dashboard.json").write_text("invalid")
                assert client.get("/api/dashboard").status_code == (
                    HTTPStatus.SERVICE_UNAVAILABLE
                )
                (root / "dashboard.json").unlink()
                response = client.get("/api/dashboard")
                assert response.status_code == HTTPStatus.SERVICE_UNAVAILABLE
                current_path = root / "dashboard.json"
                current_path.symlink_to(root / "missing-document.json")
                assert client.get("/api/dashboard").status_code == (
                    HTTPStatus.SERVICE_UNAVAILABLE
                )
                current_path.unlink()
            assert sorted(runtime.rglob("*")) == [
                path for path in before if path.name != "dashboard.json"
            ]

    @staticmethod
    def test_validate_forecast_against_its_source_period() -> None:
        """Validate forecasts in the published document."""
        value = _document()
        value["reports"]["recognized"]["period"] = value["period"]
        value["homepage_forecasts"] = {"upcoming": []}
        assert validate_dashboard_snapshot(value)
        value["homepage_forecasts"]["upcoming"] = [{}]
        assert not validate_dashboard_snapshot(value)
        value["homepage_forecasts"] = {"unknown": []}
        assert not validate_dashboard_snapshot(value)

    @staticmethod
    def test_report_cache_rejects_missing_or_corrupt_input() -> None:
        """Preserve the bounded JSON contract during source failures."""
        stamp = "2026-11-14T12:00:00Z"
        record = {
            "schema": SNAPSHOT_SCHEMA,
            "config_id": "a" * 64,
            "attempt_config_id": "a" * 64,
            "observed_at": None,
            "attempted_at": stamp,
            "failed": True,
            "data": None,
        }
        with TemporaryDirectory() as directory:
            root = Path(directory)
            current = root / "recognized.json"
            clock = dt.datetime.fromisoformat(stamp)
            assert read_report_cache(current, "recognized", 1, clock) is None
            assert not current.exists()
            save_report_cache(current, record)
            assert json.loads(current.read_bytes()) == record
            assert read_report_cache(current, "recognized", 1, clock) == record
            current.write_text("invalid")
            assert read_report_cache(current, "recognized", 1, clock) is None
            current.unlink()
            current.symlink_to(root / "missing-document.json")
            assert read_report_cache(current, "recognized", 1, clock) is None

    def test_failed_json_replacement_keeps_the_previous_document(self) -> None:
        """Retain the previous document after invalid replacements."""
        with TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "dashboard.json"
            original = _document()
            save_snapshot(path, original)
            for replacement in (
                {"oversized": "x" * (8 * 1024 * 1024)},
                {"nonfinite": float("nan")},
            ):
                with self.assertRaises(ValueError):
                    save_snapshot(path, replacement)
                assert read_snapshot(path) == original
            linked = root / "linked.json"
            linked.symlink_to(path)
            with self.assertRaises(OSError):
                save_snapshot(linked, {"replaced": True})
            parent = root / "linked-directory"
            parent.symlink_to(root, target_is_directory=True)
            with self.assertRaises(OSError):
                save_snapshot(parent / path.name, {"replaced": True})
            assert read_snapshot(path) == original
