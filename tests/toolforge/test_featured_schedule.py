"""Verify the saved featured article schedule for Project activity."""

from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING
from unittest import TestCase

import polars as pl
from test_section_cache import DashboardFixture
from wiki_fixtures import article_url

from data.website import read_homepage_forecasts, valid_homepage_forecast
from shared.sources.revisions import RevisionContent
from shared.sources.wiki import SourcePage

if TYPE_CHECKING:
    from collections.abc import Iterable

_START = dt.date(2026, 10, 13)
_TODAY = "Wikipedia:典范条目/2026年10月13日"
_TODAY_SOURCE = ("{{Wikipedia:典范条目/任天堂DSi}}", 94012537)
_SUBJECT = "任天堂DSi"
_ONLY_RECOGNIZED = frozenset({"recognized"})


def _daily_title(day: dt.date) -> str:
    """Return the dated Wiki project page title."""
    return f"Wikipedia:典范条目/{day.year}年{day.month}月{day.day}日"


def _source(
    title: str,
    text: str | None = None,
    revision: int = 0,
) -> SourcePage:
    """Build a source page fixture.

    Returns:
        The dated slot with its source revision, when available.
    """
    content = (
        RevisionContent(
            page_id=revision,
            title=title,
            revision_id=revision,
            timestamp=dt.datetime(2026, 8, 23, 12, 50, 58, tzinfo=dt.UTC),
            sha1="0" * 40,
            text=text,
        )
        if text is not None
        else None
    )
    return SourcePage(
        title=title, namespace=4, redirect=False, revision=content
    )


class FeaturedScheduleRefreshTests(DashboardFixture):
    """Connect verified wiki slots to the saved forecast reader."""

    def setUp(self) -> None:
        """Supply a canonically resolved project article and list."""
        super().setUp()
        self.clock = dt.datetime.combine(_START, dt.time(19), dt.UTC)
        self.membership.return_value = pl.DataFrame({
            "page_id": [1, 2],
            "page_namespace": [0, 0],
            "full_title": [_SUBJECT, "Game list"],
        })
        aliases = {"Nintendo DSi": _SUBJECT}
        self.reader.resolve.side_effect = lambda name: aliases.get(name, name)
        self.sources = {_TODAY: _TODAY_SOURCE}
        self.preload = self._patch(
            "tasks.zhwiki.homepage.read_current_pages",
            side_effect=self._read_sources,
        )

    def _read_sources(
        self, _site: object, titles: Iterable[str]
    ) -> list[SourcePage]:
        """Load selected fixture slots in order.

        Returns:
            One source observation per requested date.
        """
        return [
            _source(title, *self.sources.get(title, ())) for title in titles
        ]

    def test_saved_schedule_covers_today_and_sparse_future_dates(self) -> None:
        """Save only explicit project FAs across the full window."""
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
        self._collect(only_reports=_ONLY_RECOGNIZED)

        self.preload.assert_called_once()
        requested = tuple(self.preload.call_args.args[1])
        assert requested == tuple(
            _daily_title(_START + dt.timedelta(days=offset))
            for offset in range(29)
        )
        forecasts = read_homepage_forecasts(self.cache, self.clock)["homepage"]
        assert forecasts["featured_schedule"] == [
            {
                "title": _SUBJECT,
                "url": article_url(_SUBJECT),
                "date": day.isoformat(),
                "kind": "fa",
                "date_kind": "scheduled",
                "source_url": (
                    f"{article_url(_daily_title(day))}?oldid={revision}"
                ),
            }
            for day, revision in ((last, 13), (_START, _TODAY_SOURCE[1]))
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
        self.preload.side_effect = None
        self.preload.return_value = [_source(_TODAY, *_TODAY_SOURCE)]
        with self.assertLogs("tasks.website.collect", level="WARNING"):
            self._collect(only_reports=_ONLY_RECOGNIZED)
        assert (
            "featured_schedule"
            not in read_homepage_forecasts(self.cache, self.clock)["homepage"]
        )

        self.preload.side_effect = self._read_sources
        self._collect(dt.timedelta(hours=1), only_reports=_ONLY_RECOGNIZED)
        observed = read_homepage_forecasts(
            self.cache, self.clock + dt.timedelta(hours=1)
        )["homepage"]["featured_schedule"]
        assert len(observed) == 1

        self.preload.side_effect = OSError("offline")
        with self.assertLogs("tasks.website.collect", level="WARNING"):
            self._collect(dt.timedelta(hours=2), only_reports=_ONLY_RECOGNIZED)
        assert (
            read_homepage_forecasts(
                self.cache, self.clock + dt.timedelta(hours=2)
            )["homepage"]["featured_schedule"]
            == observed
        )

        self.sources.clear()
        self.preload.side_effect = self._read_sources
        self._collect(dt.timedelta(hours=3), only_reports=_ONLY_RECOGNIZED)
        assert (
            read_homepage_forecasts(
                self.cache, self.clock + dt.timedelta(hours=3)
            )["homepage"]["featured_schedule"]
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
        assert valid_homepage_forecast("featured_schedule", [today], end)
        assert not valid_homepage_forecast("upcoming", [today], end)
        for row in (
            {**today, "date": (_START - dt.timedelta(days=1)).isoformat()},
            {**today, "date": (_START + dt.timedelta(days=29)).isoformat()},
            {**today, "source_url": "https://example.org/blurb"},
            {**today, "kind": "fl"},
            {**today, "date_kind": "estimated"},
        ):
            assert not valid_homepage_forecast("featured_schedule", [row], end)
        assert not valid_homepage_forecast(
            "featured_schedule", [today, today], end
        )
