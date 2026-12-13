"""Verify localized Web uptime and Toolforge status links."""

from __future__ import annotations

import datetime as dt
import re
from unittest import TestCase

from status_fixtures import status_snapshot

from webservice.pages import render_live_update, render_monitor
from webservice.presentation import Interface

_NOW = dt.datetime(2026, 11, 14, 12, 0, 30, tzinfo=dt.UTC)
_STARTED = "2026-11-14T12:00:20+00:00"
_SOURCE = "https://github.com/For-Each-Next/wp-aranami"


def _with_web_heartbeat() -> dict:
    """Build an available web observation without saved schedules.

    Returns:
        A fixture with an independent Web heartbeat.
    """
    status = status_snapshot()
    status["as_of"] = _NOW.isoformat()
    status["services"]["web"] = {
        **status["services"]["scheduler"],
        "service_id": "web",
        "started_at": _STARTED,
        "heartbeat_at": _NOW.isoformat(),
        "updated_at": _NOW.isoformat(),
        "schedules": {"routines": {}, "collections": {}},
    }
    return status


class ServerSummaryTests(TestCase):
    """Render Web uptime in full and live fragments."""

    @staticmethod
    def test_summary_and_toolforge_links_in_each_locale() -> None:
        """Present the linked version and current Web heartbeat."""
        status = _with_web_heartbeat()
        revision = "b" * 40
        config = {"version": "2026.1130.0", "revision": revision}
        for locale in ("en", "zh-hans", "zh-hant"):
            interface = Interface(locale)
            for output in (
                render_monitor(status, locale, config=config, now=_NOW),
                render_live_update(status, config, locale)["html"],
            ):
                panel = output.partition('id="live-server-status"')[
                    2
                ].partition("</div>")[0]
                assert "<table" not in panel
                assert (
                    f'href="{_SOURCE}/commit/{revision}">2026.1130.0</a>'
                    in panel
                )
                assert f'data-started-at="{_STARTED}"' in panel
                elapsed = interface.text("duration.seconds", seconds=10)
                assert (
                    interface.text(
                        "server.uptime",
                        since="2026-11-14 12:00",
                        duration=elapsed,
                    )
                    in panel
                )
                links = re.findall(
                    r'<li><a href="([^"]+)">([^<]+)</a></li>', panel
                )
                assert links == [
                    (
                        "https://toolsadmin.wikimedia.org/tools/id/aranami",
                        interface.text("server.links.account"),
                    ),
                    (
                        "https://ldap.toolforge.org/group/tools.aranami",
                        interface.text("server.links.maintainers"),
                    ),
                    (
                        "https://k8s-status.toolforge.org/namespaces/tool-aranami",
                        interface.text("server.links.kubernetes"),
                    ),
                    (
                        (
                            "https://grafana.wmcloud.org/d/TJuKfnt4z/kubernetes-namespace"
                            "?orgId=1&amp;var-namespace=tool-aranami"
                        ),
                        interface.text("server.links.grafana"),
                    ),
                    (
                        "https://sal.toolforge.org/tools.aranami",
                        interface.text("server.links.sal"),
                    ),
                    (
                        "https://lp-tools.toolforge.org/toolviews/#tools=aranami",
                        interface.text("server.links.toolviews"),
                    ),
                ]

    @staticmethod
    def test_unavailable_uptime_preserves_version_link() -> None:
        """Render expired and missing uptime as plain text."""
        config = {"version": "2026.1130.0"}
        for status, now in (
            ({}, _NOW),
            (_with_web_heartbeat(), _NOW + dt.timedelta(seconds=90)),
        ):
            status["as_of"] = now.isoformat()
            output = render_live_update(status, config, "en")["html"]
            summary = output.partition('id="server-runtime"')[2].partition(
                "</p>"
            )[0]
            assert f'href="{_SOURCE}/releases/tag/v2026.1130.0"' in summary
            assert "uptime is unavailable." in summary
            assert "data-started-at" not in summary

    @staticmethod
    def test_frame_identity_tracks_presented_evidence() -> None:
        """Avoid publishing HTML whose visible facts are unchanged."""
        status = _with_web_heartbeat()
        config = {"version": "2026.1130.0"}
        first = render_live_update(status, config, "en")
        status["as_of"] = (_NOW + dt.timedelta(seconds=1)).isoformat()
        unchanged = render_live_update(status, config, "en")
        assert first["html"] != unchanged["html"]
        assert first["view_key"] == unchanged["view_key"]
        assert unchanged["updates"] == {}
        status["services"]["web"]["heartbeat_at"] = status["as_of"]
        changed_deadline = render_live_update(status, config, "en")
        assert changed_deadline["view_key"] != first["view_key"]
