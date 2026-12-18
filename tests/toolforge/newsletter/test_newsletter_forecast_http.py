"""Verify current newsletter requests reuse saved homepage forecasts."""

# Private fixture helpers and exact HTTP values are protocol assertions.
# ruff: file-ignore[private-member-access,magic-value-comparison,ambiguous-unicode-character-string]

from __future__ import annotations

import datetime as dt
from html import unescape
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from starlette.testclient import TestClient

from data.newsletter.archive import DEFAULT_PATH, NewsletterDraftArchive
from data.newsletter.observations import OBSERVATIONS_PATH, save_observation
from data.newsletter.schema import valid_newsletter
from data.website import save_snapshot, validate_dashboard_snapshot
from newsletter.test_newsletter_forecasts import _NOW, _dashboard, _facts
from newsletter.test_newsletter_historical_http import _files
from tasks.website.collect import collect_dashboard
from webservice import server


class _Clock(dt.datetime):
    """Use the fixture's preview clock independently of the real day."""

    @classmethod
    def now(cls, tz: dt.tzinfo | None = None) -> dt.datetime:
        """Return the stable fixture instant in the requested zone.

        Returns:
            A timezone-aware fixture clock, or its naive local form.
        """
        return (
            _NOW.astimezone(tz)
            if tz is not None
            else _NOW.replace(tzinfo=None)
        )


class TestNewsletterForecastRequests(TestCase):
    """Reuse current forecasts without changing saved facts."""

    @staticmethod
    def test_undated_preview_shows_only_confirmed_recent_deaths() -> None:
        """Keep today's exact source separate from past data dates."""
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            data = {"issues": {"2027-01": _facts()}}
            save_observation(
                runtime / OBSERVATIONS_PATH, data, valid_newsletter
            )
            NewsletterDraftArchive(runtime / DEFAULT_PATH).save(
                data, generated_at=_NOW
            )
            dashboard = collect_dashboard(
                _NOW.date(), days=1, now=_NOW, only_reports=frozenset()
            )
            report = dashboard["reports"]["news_history"]
            report.update(
                last_success_at=_NOW.isoformat(),
                last_attempt_at=_NOW.isoformat(),
                source_config_id=report["config_id"],
                period=dashboard["period"],
            )
            row = {
                "title": "Person",
                "url": "https://zh.wikipedia.org/wiki/Person",
                "date": "2026-11-14",
                "date_kind": "appearance",
                "appeared_at": "2026-11-14T09:30:00Z",
                "source_title": "Template:Itn/Recentdeaths",
                "source_revision": 12345,
            }
            dashboard["homepage"].update(news=[row], history=[])
            assert validate_dashboard_snapshot(dashboard)
            path = runtime / "data/parsed/dashboard.json"
            save_snapshot(path, dashboard)
            with (
                TestClient(server.create_app(runtime)) as client,
                patch.object(server.dt, "datetime", _Clock),
                patch("pywikibot.Site", side_effect=AssertionError("source")),
            ):
                before = _files(runtime)
                url = "/newsletter/?issue=2027-01&lang=zh-hant"
                preview = client.get(url)
                assert preview.status_code == 200
                text = unescape(preview.text)
                assert (
                    "* [[:Person]]<small>（[[:Special:PermanentLink/12345|"
                    "11月14日，「最近逝世」欄目]]）</small>" in text
                )
                assert (
                    "{{Badge|截至2026年11月13日，另含11月14日最近逝世}}"
                    in text
                )
                assert "{{Badge|截至2026年11月13日}}" in text
                archived = client.get(url + "&date=2026-11-13")
                assert archived.status_code == 200
                assert "最近逝世" not in archived.text
                assert _files(runtime) == before
                dashboard["homepage"]["news"] = []
                save_snapshot(path, dashboard)
                assert "最近逝世" not in client.get(url).text

    @staticmethod
    def test_preview_and_dashboard_use_one_published_forecast() -> None:
        """Render the same saved slot in the preview and dashboard."""
        day = _NOW.date()
        stamp = _NOW.isoformat(timespec="seconds")
        upcoming = _dashboard()["homepage"]["upcoming"][0]
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            save_observation(
                runtime / OBSERVATIONS_PATH,
                {"issues": {"2027-01": _facts()}},
                valid_newsletter,
            )
            dashboard = collect_dashboard(
                day, days=1, now=_NOW, only_reports=frozenset()
            )
            report = dashboard["reports"]["recognized"]
            report.update(
                last_success_at=stamp,
                last_attempt_at=stamp,
                source_config_id=report["config_id"],
                period=dashboard["period"],
            )
            dashboard["homepage"].update(featured=[], good=[])
            later = {
                **upcoming,
                "title": "LaterFA",
                "url": "https://zh.wikipedia.org/wiki/LaterFA",
                "date": "2026-11-20",
                "source_url": "https://zh.wikipedia.org/w/index.php?oldid=88",
            }
            dashboard["homepage_forecasts"] = {
                "upcoming": [upcoming],
                "featured_schedule": [
                    {**upcoming, "source_url": later["source_url"]},
                    later,
                ],
            }
            assert validate_dashboard_snapshot(dashboard)
            save_snapshot(runtime / "data/parsed/dashboard.json", dashboard)
            with (
                TestClient(server.create_app(runtime)) as client,
                patch.object(server.dt, "datetime", _Clock),
                patch("pywikibot.Site", side_effect=AssertionError("source")),
            ):
                before = _files(runtime)
                preview = client.get("/newsletter/?issue=2027-01&lang=en")
                assert preview.status_code == 200
                assert "FutureFA" in preview.text
                assert "LaterFA" in preview.text
                assert (
                    "Wikipedia:典范条目/2026年11月20日|预定11月20日"
                    "\uff0c「典範條目」栏目" in preview.text
                )
                dashboard = client.get("/?lang=en")
                assert dashboard.status_code == 200
                assert ">FutureFA</a>" in dashboard.text
                assert "Scheduled for Nov 15, 2026" in dashboard.text
                assert _files(runtime) == before

    @staticmethod
    def test_current_preview_reuses_saved_forecasts_read_only() -> None:
        """Render forecasts from the existing saved dashboard."""
        data = {"issues": {"2027-01": _facts()}}
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            save_observation(
                runtime / OBSERVATIONS_PATH,
                data,
                valid_newsletter,
            )
            app = server.create_app(runtime)
            with (
                TestClient(app) as client,
                patch.object(server.dt, "datetime", _Clock),
                patch.object(
                    server._PublicViews,
                    "_dashboard",
                    return_value={
                        "homepage_forecasts": _dashboard()["homepage"]
                    },
                ) as saved,
                patch("pywikibot.Site", side_effect=AssertionError("source")),
                patch(
                    "pywikibot.Page.__init__",
                    side_effect=AssertionError("page"),
                ),
                patch.object(
                    Path,
                    "mkdir",
                    side_effect=AssertionError("write"),
                ),
            ):
                original = _files(runtime)
                response = client.get("/newsletter/?issue=2027-01&lang=en")
                assert response.status_code == 200
                text = unescape(response.text)
                assert "FutureFA" in text
                assert "FutureDYK" in text
                assert (
                    "Wikipedia:典范条目/2026年11月15日|预定11月15日"
                    "\uff0c「典範條目」栏目" in text
                )
                assert "11月15日預定" in text
                assert "TooLate" not in text
                assert saved.call_count == 1
                assert _files(runtime) == original

    @staticmethod
    def test_dated_archive_does_not_receive_current_forecasts() -> None:
        """Preserve an archived issue when today's homepage changes."""
        data = {"issues": {"2027-01": _facts()}}
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            NewsletterDraftArchive(runtime / DEFAULT_PATH).save(
                data,
                generated_at=_NOW,
            )
            with (
                TestClient(server.create_app(runtime)) as client,
                patch.object(server.dt, "datetime", _Clock),
                patch.object(
                    server._PublicViews,
                    "_dashboard",
                    return_value={
                        "homepage_forecasts": _dashboard()["homepage"]
                    },
                ) as saved,
                patch("pywikibot.Site", side_effect=AssertionError("source")),
                patch(
                    "pywikibot.Page.__init__",
                    side_effect=AssertionError("page"),
                ),
            ):
                response = client.get(
                    "/newsletter/?issue=2027-01&date=2026-11-14&lang=en",
                )
                assert response.status_code == 200
                assert "FutureFA" not in response.text
                saved.assert_not_called()
