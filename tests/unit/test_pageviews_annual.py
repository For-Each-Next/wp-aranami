"""Verify calendar-year popularity shares normal fresh downloads."""

# Focused tests replace source boundaries and inspect result tables.
# ruff: file-ignore[private-member-access, magic-value-comparison]

import datetime as dt
from contextlib import chdir
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

import polars as pl
from dateutil.relativedelta import relativedelta

from data.caching.pageviews import PageviewsCache
from tasks.zhwiki import pageviews

_STOP = dt.date(2026, 10, 31)
_NOW = dt.datetime(2026, 11, 1, tzinfo=dt.UTC)


def _site() -> MagicMock:
    """Return a stable offline Chinese Wikipedia identity."""
    site = MagicMock()
    site.dbName.return_value = "zhwiki"
    site.hostname.return_value = "zh.wikipedia.org"
    return site


class TestAnnualPageviewsPreparation(TestCase):
    """Compute both calendar years from one history per article."""

    @staticmethod
    def test_calendar_totals_share_downloads_and_keep_unknowns() -> None:
        """Exclude prior-year traffic and preserve observed zeroes."""
        site = _site()
        articles = pl.DataFrame({
            "title": ["A", "B"],
            "class": ["B", "C"],
            "importance": ["低", "低"],
        })
        period = pageviews.ReportPeriod("daily", relativedelta(days=1))
        settings = pageviews.ReportSettings(
            "电子游戏",
            (period,),
            (),
            period,
            "vg",
        )

        def history(
            _site: MagicMock,
            title: str,
            _start: dt.date,
            _stop: dt.date,
        ) -> pl.DataFrame:
            """Return daily source measurements for two pages."""
            rows = (
                [
                    (dt.date(2025, 12, 31), 7),
                    (dt.date(2026, 1, 1), 10),
                    (dt.date(2026, 10, 29), 1),
                    (dt.date(2026, 10, 30), 20),
                ]
                if title == "A"
                else [(dt.date(2026, 10, 29), 0), (dt.date(2026, 10, 30), 0)]
            )
            return pl.DataFrame(
                rows,
                schema={"date": pl.Date, "pageview": pl.Int64},
                orient="row",
            )

        top = pl.DataFrame(
            schema={
                "title": pl.String,
                "start": pl.Date,
                "stop": pl.Date,
                "top": pl.Int64,
            },
        )
        with (
            TemporaryDirectory() as directory,
            chdir(directory),
            patch.object(
                pageviews,
                "_project_articles",
                return_value=articles,
            ),
            patch.object(pageviews, "_require_day_ready"),
            patch.object(pageviews, "_site_top_ranks", return_value=top),
            patch.object(
                pageviews.pageviews,
                "fetch_data_dataframe",
                side_effect=history,
            ) as fetch,
            pageviews.download_batch(),
        ):
            pageviews.prepare_downloads(
                site,
                _STOP - dt.timedelta(days=1),
                _STOP - dt.timedelta(days=1),
                settings=settings,
            )
            result = pageviews.prepare_report(site, _STOP, settings=settings)
        assert fetch.call_count == 2
        annual = result.result.tables["annual_popularity"]
        assert annual.filter(pl.col("year") == 2026).select(
            "title",
            "views",
        ).to_dicts() == [
            {"title": "A", "views": 31},
            {"title": "B", "views": 0},
        ]
        assert annual.filter(pl.col("year") == 2025).select(
            "title",
            "views",
        ).to_dicts() == [
            {"title": "A", "views": 7},
            {"title": "B", "views": None},
        ]
        assert result.result.tables["rankings"].select(
            "period",
        ).unique().to_dicts() == [{"period": "daily"}]

    @staticmethod
    def test_failed_download_keeps_annual_population_without_wiki_row() -> (
        None
    ):
        """Retain failed articles when calculating completeness."""
        site = _site()
        articles = pl.DataFrame({
            "title": ["A", "B"],
            "class": ["B", "C"],
            "importance": ["低", "低"],
        })
        period = pageviews.ReportPeriod("daily", relativedelta(days=1))
        settings = pageviews.ReportSettings(
            "电子游戏",
            (period,),
            (),
            period,
            "vg",
        )

        def history(
            _site: MagicMock,
            title: str,
            _start: dt.date,
            _stop: dt.date,
        ) -> pl.DataFrame:
            """Fail one page while returning another's measured history.

            Returns:
                Known daily measurements for the successful article.

            Raises:
                HTTPError: The second article times out upstream.
            """
            if title == "B":
                url = "https://example.test"
                raise HTTPError(
                    url,
                    504,
                    "timeout",
                    {},
                    None,
                )
            return pl.DataFrame(
                [(dt.date(2026, 10, 29), 3), (dt.date(2026, 10, 30), 7)],
                schema={"date": pl.Date, "pageview": pl.Int64},
                orient="row",
            )

        top = pl.DataFrame(
            schema={
                "title": pl.String,
                "start": pl.Date,
                "stop": pl.Date,
                "top": pl.Int64,
            },
        )
        with (
            TemporaryDirectory() as directory,
            chdir(directory),
            patch.object(
                pageviews,
                "_project_articles",
                return_value=articles,
            ),
            patch.object(pageviews, "_require_day_ready"),
            patch.object(pageviews, "_site_top_ranks", return_value=top),
            patch.object(
                pageviews.pageviews,
                "fetch_data_dataframe",
                side_effect=history,
            ),
            pageviews.download_batch(),
        ):
            pageviews.prepare_downloads(
                site,
                _STOP - dt.timedelta(days=1),
                _STOP - dt.timedelta(days=1),
                settings=settings,
            )
            prepared = pageviews.prepare_report(site, _STOP, settings=settings)
            annual = prepared.result.tables["annual_popularity"]
        assert prepared.result.tables["rankings"]["title"].to_list() == ["A"]
        assert annual.filter(pl.col("year") == 2026).select(
            "title",
            "views",
        ).to_dicts() == [
            {"title": "A", "views": 10},
            {"title": "B", "views": None},
        ]


class TestRecalculatedAnnualPageviews(TestCase):
    """Rebuild annual newsletter facts from validated daily Parquet."""

    @staticmethod
    def test_existing_daily_parquet_supplies_annual_totals() -> None:
        """Use calendar bounds, project members, and observed zeroes."""
        start, stop = dt.date(2026, 1, 1), dt.date(2026, 1, 3)
        with TemporaryDirectory() as directory, chdir(directory):
            cache = PageviewsCache.load("zh.wikipedia.org")
            for title, rows in (
                (
                    "A",
                    [
                        (dt.date(2025, 12, 31), 999),
                        (start, 10),
                        (dt.date(2026, 1, 2), 20),
                        (stop, 888),
                    ],
                ),
                ("B", [(start, 0), (dt.date(2026, 1, 2), 0)]),
                ("Outside", [(dt.date(2026, 1, 2), 999)]),
            ):
                cache.replace(
                    title,
                    dt.date(2025, 12, 1),
                    stop + dt.timedelta(days=1),
                    pl.DataFrame(
                        rows,
                        schema={"date": pl.Date, "pageview": pl.Int64},
                        orient="row",
                    ),
                )
            cache.save(["A", "B", "Outside"])
            with patch.object(
                pageviews.pageviews,
                "fetch_data_dataframe",
            ) as fetch:
                actual = pageviews._cached_annual_popularity(
                    _site(),
                    2026,
                    stop,
                    titles=["A", "B", "A"],
                )
            fetch.assert_not_called()
        assert actual == {
            "start": "2026-01-01",
            "end": "2026-01-02",
            "article_count": 2,
            "total_views": 30,
            "items": [{"title": "A", "views": 30}, {"title": "B", "views": 0}],
            "provisional": True,
        }

    @staticmethod
    def test_every_update_rereads_changed_daily_observations() -> None:
        """Recompute totals when retained daily observations change."""
        start, stop = dt.date(2026, 1, 1), dt.date(2026, 1, 2)
        with TemporaryDirectory() as directory, chdir(directory):
            cache = PageviewsCache.load("zh.wikipedia.org")
            totals = []
            for value in (12, 42):
                cache.replace(
                    "A",
                    start,
                    stop,
                    pl.DataFrame({"date": [start], "pageview": [value]}),
                )
                cache.save(["A"])
                actual = pageviews._cached_annual_popularity(
                    _site(),
                    2026,
                    stop,
                    titles=["A"],
                )
                totals.append(actual["total_views"])
        assert totals == [12, 42]

    @staticmethod
    def test_truncated_and_unobserved_members_keep_project_total_unknown() -> (
        None
    ):
        """Keep partial-year traffic out of full-year totals."""
        start, stop = dt.date(2026, 1, 1), dt.date(2027, 1, 1)
        with TemporaryDirectory() as directory, chdir(directory):
            cache = PageviewsCache.load("zh.wikipedia.org")
            for title, coverage in (
                ("A", start),
                ("Truncated", dt.date(2026, 6, 1)),
            ):
                cache.replace(
                    title,
                    coverage,
                    stop,
                    pl.DataFrame({
                        "date": [stop - dt.timedelta(days=1)],
                        "pageview": [10],
                    }),
                )
            cache.save(["A", "Truncated"])
            actual = pageviews._cached_annual_popularity(
                _site(),
                2026,
                stop,
                titles=["A", "Truncated", "Missing"],
            )
        assert actual["article_count"] == 3
        assert actual["total_views"] is None
        assert actual["items"] == [{"title": "A", "views": 10}]
        assert actual["end"] == "2026-12-31"
        assert actual["provisional"] is False
