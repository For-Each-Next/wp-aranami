"""Verify the saved Main Page schedule for Project activity."""

from __future__ import annotations

import datetime as dt
from unittest import TestCase
from unittest.mock import Mock

import polars as pl
from pywikibot.exceptions import NoPageError
from test_section_cache import DashboardFixture
from wiki_fixtures import article_url

from data.website import dashboard_forecasts, valid_homepage_forecast
from shared.review_sources import source_titles

_START = dt.date(2026, 10, 13)
_TODAY = "Wikipedia:典范条目/2026年10月13日"
_TODAY_SOURCE = ("{{Wikipedia:典范条目/任天堂DSi}}", 94012537)
_SUBJECT = "任天堂DSi"
_ONLY_RECOGNIZED = frozenset({"recognized"})


def _daily_title(day: dt.date, category: str = "典范条目") -> str:
    """Return the dated Wiki project page title."""
    return f"Wikipedia:{category}/{day.year}年{day.month}月{day.day}日"


class FeaturedScheduleRefreshTests(DashboardFixture):
    """Connect verified wiki slots to the saved forecast reader."""

    def setUp(self) -> None:
        """Supply a canonically resolved project article and list."""
        super().setUp()
        self.clock = dt.datetime.combine(_START, dt.time(19), dt.UTC)
        self.membership.return_value = pl.DataFrame({
            "page_id": [1, 2],
            "page_revision": [101, 102],
            "page_touched": [self.clock, self.clock],
            "page_deleted": [0, 0],
            "page_is_redirect": [0, 0],
            "page_namespace": [0, 0],
            "full_title": [_SUBJECT, "Game list"],
        })
        aliases = {"Nintendo DSi": _SUBJECT}
        self.reader.resolve.side_effect = lambda name: aliases.get(name, name)
        self.sources = {_TODAY: _TODAY_SOURCE}
        self.preload = self.reader.prime
        self.reader.side_effect = self._read_source
        self.reader.revision_id.side_effect = lambda title: self.sources[
            title
        ][1]

    def _read_source(self, title: str) -> str:
        """Read a primed daily source.

        Returns:
            Original markup for an assigned date.

        Raises:
            NoPageError: The selected date has no source.
        """
        if title not in self.sources:
            raise NoPageError(Mock())
        return self.sources[title][0]

    def test_saved_schedule_covers_today_and_sparse_future_dates(self) -> None:
        """Keep both daily slots for eligible project pages."""
        tomorrow = _START + dt.timedelta(days=1)
        last = _START + dt.timedelta(days=28)
        self.sources.update({
            _daily_title(tomorrow): ("{{Wikipedia:特色列表/Game list}}", 10),
            _daily_title(_START + dt.timedelta(days=4)): (
                "{{Wikipedia:典范条目/Other article}}",
                11,
            ),
            _daily_title(_START + dt.timedelta(days=6)): (
                " <!-- {{Wikipedia:典范条目/任天堂DSi}} --> ",
                12,
            ),
            _daily_title(last): ("{{Wikipedia:典范条目/Nintendo DSi}}", 13),
            _daily_title(last, "优良条目"): (
                "{{Wikipedia:优良条目/Game list}}",
                14,
            ),
            _daily_title(_START, "优良条目"): (
                "{{Wikipedia:优良条目/Other game}}",
                15,
            ),
        })
        self.collectors["upcoming"].return_value = [
            {
                "title": "Game list",
                "url": article_url("Game list"),
                "date": tomorrow.isoformat(),
                "kind": "fl",
                "date_kind": "scheduled",
            }
        ]
        snapshot = self._collect(only_reports=_ONLY_RECOGNIZED)

        self.preload.assert_called_once()
        requested = tuple(self.preload.call_args.args[0])
        assert requested == tuple(
            _daily_title(_START + dt.timedelta(days=offset), category)
            for category in ("典范条目", "优良条目")
            for offset in range(29)
        )
        monitored = set(source_titles("zhwiki", _START))
        assert all(
            (4, title.partition(":")[2]) in monitored for title in requested
        )
        forecasts = dashboard_forecasts(snapshot)["homepage"]
        assert forecasts["featured_schedule"] == [
            {
                "title": title,
                "url": article_url(title),
                "date": day.isoformat(),
                "kind": kind,
                "date_kind": "scheduled",
                "source_url": f"{article_url(source)}?oldid={revision}",
            }
            for day, title, kind, source, revision in (
                (last, "Game list", "ga", _daily_title(last, "优良条目"), 14),
                (last, _SUBJECT, "fa", _daily_title(last), 13),
                (tomorrow, "Game list", "fl", _daily_title(tomorrow), 10),
                (_START, _SUBJECT, "fa", _TODAY, _TODAY_SOURCE[1]),
            )
        ]
        [upcoming] = forecasts["upcoming"]
        assert (upcoming["kind"], upcoming["date"]) == (
            "fl",
            tomorrow.isoformat(),
        )
        summaries = {
            call.args[0] for call in self.reader.summary.call_args_list
        }
        assert summaries == {"Game list"}

    def test_read_failure_retains_saved_schedule_and_recovers(self) -> None:
        """Distinguish unknown, retained and empty schedules."""
        self.sources[_TODAY] = (_TODAY_SOURCE[0], 0)
        with self.assertLogs("tasks.website.collect", level="WARNING"):
            snapshot = self._collect(only_reports=_ONLY_RECOGNIZED)
        assert (
            "featured_schedule"
            not in dashboard_forecasts(snapshot)["homepage"]
        )

        self.sources[_TODAY] = _TODAY_SOURCE
        snapshot = self._collect(
            dt.timedelta(hours=1), only_reports=_ONLY_RECOGNIZED
        )
        observed = dashboard_forecasts(snapshot)["homepage"][
            "featured_schedule"
        ]
        assert len(observed) == 1

        self.preload.side_effect = OSError("offline")
        with self.assertLogs("tasks.website.collect", level="WARNING"):
            snapshot = self._collect(
                dt.timedelta(hours=2), only_reports=_ONLY_RECOGNIZED
            )
        assert (
            dashboard_forecasts(snapshot)["homepage"]["featured_schedule"]
            == observed
        )

        self.sources.clear()
        self.preload.side_effect = None
        snapshot = self._collect(
            dt.timedelta(hours=3), only_reports=_ONLY_RECOGNIZED
        )
        assert (
            dashboard_forecasts(snapshot)["homepage"]["featured_schedule"]
            == []
        )


class FeaturedScheduleContractTests(TestCase):
    """Validate assigned dates, blurb URLs and content kind."""

    @staticmethod
    def test_schedule_bounds_are_independent_of_the_two_day_forecast() -> None:
        """Reject wrong dates, other classes and duplicate slots."""
        end = _START + dt.timedelta(days=1)
        today = {
            "title": _SUBJECT,
            "url": article_url(_SUBJECT),
            "date": _START.isoformat(),
            "kind": "fa",
            "date_kind": "scheduled",
            "source_url": f"{article_url(_TODAY)}?oldid={_TODAY_SOURCE[1]}",
        }
        section = "featured_schedule"
        good = {
            **today,
            "kind": "ga",
            "source_url": (
                f"{article_url(_daily_title(_START, '优良条目'))}?oldid=11"
            ),
        }
        featured_list = {**today, "kind": "fl"}
        assert valid_homepage_forecast(section, [today], end)
        assert valid_homepage_forecast(section, [today, good], end)
        assert valid_homepage_forecast(section, [featured_list, good], end)
        assert not valid_homepage_forecast(
            section, [today, featured_list], end
        )
        assert not valid_homepage_forecast(section, [good, good], end)
        assert not valid_homepage_forecast("upcoming", [today], end)
        for row in (
            {**today, "date": (_START - dt.timedelta(days=1)).isoformat()},
            {**today, "date": (_START + dt.timedelta(days=29)).isoformat()},
            {**today, "source_url": "https://example.org/blurb"},
            {**today, "kind": "dyk"},
            {**today, "source_url": article_url(_TODAY)},
            {**today, "source_url": f"{article_url(_TODAY)}?oldid=0"},
            {**today, "date_kind": "estimated"},
        ):
            assert not valid_homepage_forecast("featured_schedule", [row], end)
        assert not valid_homepage_forecast(
            "featured_schedule", [today, today], end
        )
