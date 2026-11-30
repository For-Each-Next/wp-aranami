"""Store frontend JSON and read compatible legacy dashboard files."""

# The repository uses unittest exception assertions.
# ruff: file-ignore[pytest-unittest-raises-assertion]

from __future__ import annotations

import copy
import datetime as dt
import json
import re
from http import HTTPStatus
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import polars as pl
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
from shared.support.cache import ParquetCache
from shared.support.files import encode_json
from webservice import pages, reader_observations
from webservice.server import create_app


def _write_legacy(path: Path, value: dict) -> None:
    """Create a prepared file using the pre-JSON storage contract."""
    ParquetCache(
        schema={"payload": pl.String},
        contract="prepared-values:1",
        max_rows=1,
        max_bytes=8 * 1024 * 1024,
    ).write(path, pl.DataFrame({"payload": [encode_json(value).decode()]}))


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
            'title="条目列表">13\N{THIN SPACE}106</a>篇'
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

    def test_private_forecast_changes_only_affect_home(self) -> None:
        """Retain displayed rows when a saved forecast is invalid."""
        home = self.initial_headers("/")
        archive = self.initial_headers("/discussions/")
        (self.path.parent / "recognized.json").write_text("{}")
        assert (
            self.client.get("/?locale=en", headers=home).status_code
            == HTTPStatus.SERVICE_UNAVAILABLE
        )
        result = self.client.get("/discussions/?locale=en", headers=archive)
        assert result.status_code == HTTPStatus.NOT_MODIFIED


class DashboardDocumentTests(TestCase):
    """Separate frontend JSON from background Parquet observations."""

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

    def test_json_is_preferred_and_legacy_data_remains_readable(self) -> None:
        """Prefer current JSON and reject an invalid replacement."""
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            root = runtime / "data/parsed"
            legacy = _document()
            current = _document("2026-11-14T13:00:00Z")
            _write_legacy(root / "dashboard.parquet", legacy)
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
                assert response.status_code == HTTPStatus.OK
                assert response.json() == legacy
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
    def test_migration_removes_retired_payload_and_metadata() -> None:
        """Clean legacy data while retaining its original file."""
        value = _document()
        value.update(
            backlog={"retired": True},
            collection={
                "attempted": len(REPORT_KEYS) + 1,
                "failed": 1,
            },
        )
        value["reports"]["backlog"] = {"retired": True}
        value["errors"] = [
            {"section": "backlog", "message": "Retired failure"},
        ]
        original = copy.deepcopy(value)
        with TemporaryDirectory() as directory:
            root = Path(directory)
            legacy = root / "dashboard.parquet"
            current = root / "dashboard.json"
            _write_legacy(legacy, value)
            before = legacy.read_bytes()
            migrated = read_snapshot(legacy)
            save_snapshot(current, migrated)
            assert json.loads(current.read_bytes()) == _document()
            assert validate_dashboard_snapshot(migrated)
            assert legacy.read_bytes() == before
            assert value == original
            save_snapshot(current, value)
            assert read_snapshot(current) == _document()

    @staticmethod
    def test_frontend_report_cache_reuses_legacy_data_without_collection() -> (
        None
    ):
        """Retain old source observations during the JSON transition."""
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
            legacy = root / "recognized.parquet"
            current = root / "recognized.json"
            _write_legacy(legacy, record)
            before = legacy.read_bytes()
            clock = dt.datetime.fromisoformat(stamp)
            assert read_report_cache(current, "recognized", 1, clock) == record
            assert not current.exists()
            save_report_cache(current, record)
            assert json.loads(current.read_bytes()) == record
            assert read_report_cache(current, "recognized", 1, clock) == record
            current.write_text("invalid")
            assert read_report_cache(current, "recognized", 1, clock) is None
            current.unlink()
            current.symlink_to(root / "missing-document.json")
            assert read_report_cache(current, "recognized", 1, clock) is None
            assert legacy.read_bytes() == before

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
