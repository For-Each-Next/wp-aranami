"""Test Wikimedia pageview observations and site-wide ranks."""

# These focused unit tests exercise private transport seams.
# ruff: file-ignore[private-member-access, pytest-unittest-raises-assertion]

import gzip
import json
import urllib.error
from datetime import date
from email.message import Message
from io import BytesIO
from unittest import TestCase
from unittest.mock import MagicMock, patch
from urllib.response import addinfourl

import polars as pl

from shared import sources
from shared.deployment import project_version
from shared.identity import USER_AGENT
from shared.sources import pageviews
from shared.sources.pageviews import (
    DailyPageviews,
    fetch_data,
    fetch_data_dataframe,
    fetch_top_dataframe,
)

_FRAME_SCHEMA = {
    "page": pl.String,
    "date": pl.Date,
    "pageview": pl.Int64,
}


def _daily_response(payload: dict, *, compressed: bool = False) -> addinfourl:
    """Wrap a fixture body with the headers exposed by urlopen.

    Returns:
        A readable HTTP response with the selected encoding.
    """
    body = json.dumps(payload).encode()
    headers = Message()
    if compressed:
        headers["Content-Encoding"] = "gzip"
        body = gzip.compress(body)
    return addinfourl(BytesIO(body), headers, "https://wikimedia.org/")


class TestPageviewValues(TestCase):
    """Test public values, normalization, and exports."""

    @staticmethod
    def test_fetch_data_normalizes_inputs_before_transport() -> None:
        """Normalize site and page text before making a request."""
        site = MagicMock()
        site.hostname.return_value = " EN.WIKIPEDIA.ORG "
        start = date(2026, 1, 1)
        stop = date(2026, 1, 2)
        expected = [DailyPageviews(start, 7)]

        with patch.object(
            pageviews,
            "_request_daily_pageviews",
            return_value=expected,
        ) as request_daily_pageviews:
            actual = fetch_data(site, " Video game ", start, stop)

        assert actual == expected
        site.hostname.assert_called_once_with()
        request_daily_pageviews.assert_called_once_with(
            "en.wikipedia.org",
            "Video game",
            start,
            stop,
        )

    @staticmethod
    def test_user_agent_identifies_package_and_maintainer() -> None:
        """Include the installed version and maintainer contact."""
        assert (
            f"Aranami/{project_version()} "
            "(https://meta.wikimedia.org/wiki/User:For_Each_..._Next/)"
        ) == USER_AGENT

    @staticmethod
    def test_sources_exports_the_pageviews_module() -> None:
        """Expose the simple Pageviews functions through the module."""
        assert sources.pageviews is pageviews
        assert "pageviews" in sources.__all__
        assert pageviews.__all__ == (
            "DailyPageviews",
            "IncompletePageviewsDayError",
            "TopPageviews",
            "article_rank_filter",
            "fetch_data",
            "fetch_data_dataframe",
            "fetch_project_total",
            "fetch_top_dataframe",
            "parse_top_observation",
        )


class TestPageviewTransport(TestCase):
    """Test request construction and Wikimedia response handling."""

    def test_request_encodes_page_bounds_headers_and_response(self) -> None:
        """Decode both encodings with the same request."""
        request = pageviews._build_request(
            "en.wikipedia.org",
            "C++ / %20",
            date(2026, 1, 1),
            date(2026, 1, 3),
        )
        payload = {
            "items": [
                {"timestamp": "2026010100", "views": 5},
                {"timestamp": "2026010200", "views": 8},
            ],
        }
        assert request.full_url == (
            "https://wikimedia.org/api/rest_v1/metrics/pageviews/"
            "per-article/en.wikipedia.org/all-access/user/"
            "C%2B%2B%20%2F%20%2520/daily/2026010100/2026010200"
        )
        assert request.get_header("Accept") == "application/json"
        assert request.get_header("Accept-encoding") == "gzip"
        assert request.get_header("User-agent") == USER_AGENT
        for compressed in (False, True):
            response = _daily_response(payload, compressed=compressed)
            with (
                self.subTest(compressed=compressed),
                patch(
                    "shared.sources.pageviews.urllib.request.urlopen",
                    return_value=response,
                ) as urlopen,
            ):
                assert pageviews._open_request(request) == [
                    DailyPageviews(date(2026, 1, 1), 5),
                    DailyPageviews(date(2026, 1, 2), 8),
                ]
                assert response.closed
                urlopen.assert_called_once_with(request)

    @staticmethod
    def test_not_found_means_no_observations() -> None:
        """Map Wikimedia's no-data response to an empty result."""
        response_body = BytesIO(b"not found")
        error = urllib.error.HTTPError(
            "https://wikimedia.org/example",
            404,
            "not found",
            Message(),
            response_body,
        )
        request = pageviews._build_request(
            "en.wikipedia.org",
            "Unknown",
            date(2026, 1, 1),
            date(2026, 1, 2),
        )

        with patch(
            "shared.sources.pageviews.urllib.request.urlopen",
            side_effect=error,
        ):
            observations = pageviews._open_request(request)

        assert observations == []
        assert response_body.closed

    def test_daily_measurements_reject_invalid_counts_but_keep_zero(
        self,
    ) -> None:
        """Accept zeroes but reject invalid or duplicate records."""
        request = pageviews._build_request(
            "zh.wikipedia.org",
            "A",
            date(2026, 1, 1),
            date(2026, 1, 2),
        )
        for count in (None, False, -1, "0", 0.0):
            response = _daily_response({
                "items": [{"timestamp": "2026010100", "views": count}],
            })
            with (
                self.subTest(count=count),
                patch.object(
                    pageviews.urllib.request,
                    "urlopen",
                    return_value=response,
                ),
                self.assertRaises((TypeError, ValueError)),
            ):
                pageviews._open_request(request)
            assert response.closed
        measurement = {"timestamp": "2026010100", "views": 0}
        with patch.object(
            pageviews.urllib.request,
            "urlopen",
            return_value=_daily_response({"items": [measurement]}),
        ):
            assert pageviews._open_request(request) == [
                DailyPageviews(date(2026, 1, 1), 0),
            ]
        with (
            patch.object(
                pageviews.urllib.request,
                "urlopen",
                return_value=_daily_response({
                    "items": [measurement, measurement],
                }),
            ),
            self.assertRaises(ValueError),
        ):
            pageviews._open_request(request)

    def test_other_http_errors_propagate(self) -> None:
        """Leave non-404 HTTP errors for the caller to handle."""
        error = urllib.error.HTTPError(
            "https://wikimedia.org/example",
            503,
            "unavailable",
            Message(),
            BytesIO(b"unavailable"),
        )
        request = pageviews._build_request(
            "en.wikipedia.org",
            "Video game",
            date(2026, 1, 1),
            date(2026, 1, 2),
        )

        with (
            patch(
                "shared.sources.pageviews.urllib.request.urlopen",
                side_effect=error,
            ) as urlopen,
            self.assertRaises(urllib.error.HTTPError) as caught,
        ):
            pageviews._open_request(request)

        assert caught.exception is error
        urlopen.assert_called_once_with(request)


class TestTopPageviewFrames(TestCase):
    """Test top-list periods, article ranks, and unavailable data."""

    @staticmethod
    def _site_pages(
        mainpage: str = "Wikipedia:首页",
    ) -> tuple[MagicMock, dict[str, MagicMock]]:
        """Build offline site metadata and resolved page identities.

        Args:
            mainpage: Canonical title identified by site information.

        Returns:
            Site and page objects resolving each fixture's namespace.
        """
        site = MagicMock()
        site.hostname.return_value = " ZH.WIKIPEDIA.ORG "
        site.siteinfo = {
            "mainpage": mainpage,
            "namespaces": {
                "0": {"*": ""},
                "2": {"*": "User"},
                "4": {"*": "Wikipedia"},
                "-1": {"*": "Special"},
            },
        }
        pages = {}
        for title, namespace in {
            "Wikipedia:首页": 4,
            "Special:Search": -1,
            "User:Example": 2,
            "Main Page": 0,
            "Video game": 0,
            "Star Trek: Discovery": 0,
            "Other article": 0,
        }.items():
            page = MagicMock()
            page.namespace.return_value = namespace
            page.title.return_value = title
            pages[title] = page
        return site, pages

    @staticmethod
    def _payload(day: str = "30") -> dict[str, list[dict[str, object]]]:
        """Build the actual top endpoint's response structure.

        Args:
            day: Requested day or the all-days monthly selector.

        Returns:
            A response with metadata and two official ranks.
        """
        return {
            "items": [
                {
                    "project": "zh.wikipedia",
                    "access": "all-access",
                    "year": "2026",
                    "month": "09",
                    "day": day,
                    "articles": [
                        {"article": "Wikipedia:首页", "views": 100, "rank": 1},
                        {"article": "Video_game", "views": 12, "rank": 37},
                    ],
                },
            ],
        }

    def test_exact_daily_and_calendar_month_requests(self) -> None:
        """Request the exact endpoint and count only article ranks."""
        site, pages = self._site_pages()
        for start, day in (
            (date(2026, 9, 30), "30"),
            (date(2026, 9, 1), "all-days"),
        ):
            with self.subTest(day=day):
                response = BytesIO(json.dumps(self._payload(day)).encode())
                with (
                    patch(
                        "shared.sources.pageviews.urllib.request.urlopen",
                        return_value=response,
                    ) as urlopen,
                    patch.object(
                        pageviews.pywikibot,
                        "Page",
                        side_effect=lambda _site, title: pages[title],
                    ),
                ):
                    frame = fetch_top_dataframe(site, start, date(2026, 10, 1))
                request = urlopen.call_args.args[0]
                assert request.full_url == (
                    "https://wikimedia.org/api/rest_v1/metrics/pageviews/top/"
                    f"zh.wikipedia.org/all-access/2026/09/{day}"
                )
                assert request.get_header("Accept") == "application/json"
                assert request.get_header("User-agent") == USER_AGENT
                assert frame.schema == {"title": pl.String, "top": pl.Int64}
                assert frame.to_dict(as_series=False) == {
                    "title": ["Video game"],
                    "top": [1],
                }
                assert response.closed

    def test_article_ranks_use_namespace_and_original_rank_order(self) -> None:
        """Exclude non-articles before ranking colon titles."""
        site, pages = self._site_pages()
        payload = self._payload()
        payload["items"][0]["articles"] = [
            {"article": "Other_article", "views": 1, "rank": 8},
            {"article": "Wikipedia:首页", "views": 1, "rank": 1},
            {"article": "User:Example", "views": 1, "rank": 5},
            {"article": "Star_Trek:_Discovery", "views": 1, "rank": 6},
            {"article": "Special:Search", "views": 1, "rank": 2},
            {"article": "Video_game", "views": 1, "rank": 3},
            {"article": "首页", "views": 1, "rank": 4},
            {"article": "XHamster", "views": 1, "rank": 7},
        ]
        response = BytesIO(json.dumps(payload).encode())
        with (
            patch(
                "shared.sources.pageviews.urllib.request.urlopen",
                return_value=response,
            ),
            patch.object(
                pageviews.pywikibot,
                "Page",
                side_effect=lambda _site, title: pages[title],
            ) as page,
        ):
            frame = fetch_top_dataframe(
                site,
                date(2026, 9, 30),
                date(2026, 10, 1),
            )
        assert frame.to_dict(as_series=False) == {
            "title": ["Video game", "Star Trek: Discovery", "Other article"],
            "top": [1, 2, 3],
        }
        assert frame.schema == {"title": pl.String, "top": pl.Int64}
        page.assert_called_once_with(site, "Wikipedia:首页")

    def test_main_namespace_homepage_is_excluded(self) -> None:
        """Exclude the main page even from namespace zero."""
        site, pages = self._site_pages(mainpage="Main Page")
        ranks = pl.DataFrame({
            "title": ["Main Page", "Video game"],
            "top": [1, 2],
        })
        with patch.object(
            pageviews.pywikibot,
            "Page",
            side_effect=lambda _site, title: pages[title],
        ):
            frame = pageviews._article_top_ranks(site, ranks)
        assert frame.to_dict(as_series=False) == {
            "title": ["Video game"],
            "top": [1],
        }

    def test_duplicate_rank_ties_and_gaps_keep_stable_article_order(
        self,
    ) -> None:
        """Keep tied ranks stable while removing excluded titles."""
        site, pages = self._site_pages()
        ranks = pl.DataFrame({
            "title": [
                "Star Trek: Discovery",
                "首页",
                "Other article",
                "Video game",
                "XHamster",
            ],
            "top": [5, 2, 10, 5, 3],
        })
        with patch.object(
            pageviews.pywikibot,
            "Page",
            side_effect=lambda _site, title: pages[title],
        ):
            frame = pageviews._article_top_ranks(site, ranks)
        assert frame.to_dict(as_series=False) == {
            "title": ["Star Trek: Discovery", "Video game", "Other article"],
            "top": [1, 2, 3],
        }

    def test_valid_nonarticle_list_returns_typed_empty(self) -> None:
        """Return typed empty when only non-articles are observed."""
        site, pages = self._site_pages()
        payload = self._payload()
        payload["items"][0]["articles"] = [
            {"article": "Wikipedia:首页", "views": 1, "rank": 1},
            {"article": "Special:Search", "views": 1, "rank": 2},
            {"article": "User:Example", "views": 1, "rank": 3},
        ]
        response = BytesIO(json.dumps(payload).encode())
        with (
            patch(
                "shared.sources.pageviews.urllib.request.urlopen",
                return_value=response,
            ) as urlopen,
            patch.object(
                pageviews.pywikibot,
                "Page",
                side_effect=lambda _site, title: pages[title],
            ),
        ):
            frame = fetch_top_dataframe(
                site,
                date(2026, 9, 30),
                date(2026, 10, 1),
            )
        assert frame.is_empty()
        assert frame.schema == {"title": pl.String, "top": pl.Int64}
        assert response.closed
        urlopen.assert_called_once()

    def test_validate_raw_metadata_before_article_classification(self) -> None:
        """Validate the response before resolving namespaces."""
        site, _ = self._site_pages()
        payload = self._payload()
        payload["items"][0]["day"] = "29"
        response = BytesIO(json.dumps(payload).encode())
        with (
            patch(
                "shared.sources.pageviews.urllib.request.urlopen",
                return_value=response,
            ),
            patch.object(pageviews.pywikibot, "Page") as page,
            self.assertRaisesRegex(ValueError, "does not match request"),
        ):
            fetch_top_dataframe(site, date(2026, 9, 30), date(2026, 10, 1))
        page.assert_not_called()

    def test_calendar_month_leap_day_and_december(self) -> None:
        """Recognize leap-year February and December boundaries."""
        for start, stop, expected in (
            (date(2024, 2, 1), date(2024, 3, 1), ("2024", "02", "all-days")),
            (date(2025, 2, 1), date(2025, 3, 1), ("2025", "02", "all-days")),
            (date(2025, 12, 1), date(2026, 1, 1), ("2025", "12", "all-days")),
        ):
            with self.subTest(start=start):
                assert pageviews._top_period(start, stop) == expected

    def test_calendar_years_skip_requests_and_return_typed_empty(self) -> None:
        """Skip calendar years without resolving the site."""
        site = MagicMock()
        for year in (2024, 2025):
            start, stop = date(year, 1, 1), date(year + 1, 1, 1)
            with (
                self.subTest(year=year),
                patch(
                    "shared.sources.pageviews.urllib.request.urlopen",
                ) as urlopen,
            ):
                frame = fetch_top_dataframe(site, start, stop)
                assert frame.is_empty()
                assert frame.schema == {"title": pl.String, "top": pl.Int64}
                assert pageviews._top_period(start, stop) is None
                urlopen.assert_not_called()
        site.hostname.assert_not_called()

    def test_unsupported_intervals_skip_requests(self) -> None:
        """Skip unsupported periods and invalid bounds."""
        site = MagicMock()
        for start, stop in (
            (date(2026, 9, 2), date(2026, 10, 2)),
            (date(2026, 9, 1), date(2026, 9, 8)),
            (date(2026, 7, 1), date(2026, 10, 1)),
            (date(2025, 1, 2), date(2026, 1, 2)),
            (date(2026, 9, 1), date(2026, 9, 1)),
            (date(2026, 9, 2), date(2026, 9, 1)),
        ):
            with (
                self.subTest(start=start, stop=stop),
                patch(
                    "shared.sources.pageviews.urllib.request.urlopen",
                ) as urlopen,
            ):
                frame = fetch_top_dataframe(site, start, stop)
                assert frame.is_empty()
                assert frame.schema == {"title": pl.String, "top": pl.Int64}
                urlopen.assert_not_called()
        site.hostname.assert_not_called()

    def test_not_found_closes_body_and_propagates(self) -> None:
        """Keep unavailable daily and calendar-month lists pending."""
        site = MagicMock()
        site.hostname.return_value = "zh.wikipedia.org"
        for start, stop in (
            (date(2026, 9, 30), date(2026, 10, 1)),
            (date(2026, 9, 1), date(2026, 10, 1)),
        ):
            response = BytesIO(b"not found")
            error = urllib.error.HTTPError(
                "https://wikimedia.org/example",
                404,
                "not found",
                Message(),
                response,
            )
            with (
                self.subTest(start=start),
                patch(
                    "shared.sources.pageviews.urllib.request.urlopen",
                    side_effect=error,
                ) as urlopen,
                self.assertRaises(urllib.error.HTTPError) as caught,
            ):
                fetch_top_dataframe(site, start, stop)
            assert caught.exception is error
            assert response.closed
            urlopen.assert_called_once()

    def test_transport_failure_propagates_after_one_attempt(self) -> None:
        """Propagate transport failures without retrying."""
        site = MagicMock()
        site.hostname.return_value = "zh.wikipedia.org"
        error = urllib.error.URLError("unavailable")
        with (
            patch(
                "shared.sources.pageviews.urllib.request.urlopen",
                side_effect=error,
            ) as urlopen,
            self.assertRaises(urllib.error.URLError) as caught,
        ):
            fetch_top_dataframe(site, date(2026, 9, 30), date(2026, 10, 1))
        assert caught.exception is error
        urlopen.assert_called_once()

    def test_unexpected_period_is_rejected(self) -> None:
        """Reject ranks for another site, access mode, or date."""
        for key, value in (
            ("project", "en.wikipedia"),
            ("access", "desktop"),
            ("year", "2025"),
            ("month", "08"),
            ("day", "all-days"),
        ):
            with self.subTest(key=key):
                payload = self._payload()
                payload["items"][0][key] = value
                with self.assertRaises(ValueError):
                    pageviews.parse_top_observation(
                        payload,
                        "zh.wikipedia.org",
                        ("2026", "09", "30"),
                    )

    def test_invalid_records_and_duplicate_titles_are_rejected(self) -> None:
        """Reject invalid ranks and normalized title collisions."""
        for articles in (
            [{"article": "A", "views": 1, "rank": 0}],
            [{"article": "A", "views": 1, "rank": -2}],
            [{"article": "A", "views": 1, "rank": True}],
            [{"article": "A", "views": 1, "rank": "1"}],
            [{"article": "_", "views": 1, "rank": 1}],
            [{"article": None, "views": 1, "rank": 1}],
            [
                {"article": "A_B", "views": 1, "rank": 1},
                {"article": "A B", "views": 1, "rank": 2},
            ],
        ):
            with self.subTest(articles=articles):
                payload = self._payload()
                payload["items"][0]["articles"] = articles
                with self.assertRaises(ValueError):
                    pageviews.parse_top_observation(
                        payload,
                        "zh.wikipedia.org",
                        ("2026", "09", "30"),
                    )

    def test_empty_article_list_remains_empty_and_report_waits(self) -> None:
        """Keep source emptiness while reports await published ranks."""
        payload = self._payload()
        payload["items"][0]["articles"] = []
        observation = pageviews.parse_top_observation(
            payload,
            "zh.wikipedia.org",
            ("2026", "09", "30"),
        )
        assert observation.articles.is_empty()
        site = MagicMock()
        site.hostname.return_value = "zh.wikipedia.org"
        with (
            patch.object(
                pageviews,
                "_request_top_payload",
                return_value=payload,
            ),
            self.assertRaisesRegex(ValueError, "not available yet"),
        ):
            pageviews.fetch_top_dataframe(
                site,
                date(2026, 9, 30),
                date(2026, 10, 1),
            )


class TestAnnualTopviews(TestCase):
    """Keep yearly Topviews datasets separate from daily API data."""

    _URL = (
        "https://gitlab.wikimedia.org/api/v4/projects/"
        "repos%2Fdata-engineering%2Fpageviews/repository/files/"
        "data%2Ftopviews%2Fzh.wikipedia%2F2025.json/raw?ref=HEAD"
    )
    _PERIOD = ("2025", "all-months", "all-days")

    def test_annual_dataset_identity_and_rank(self) -> None:
        """Read the 2025 title with synthetic preceding ranks."""
        title = "英雄联盟2025赛季全球总决赛"
        entries = [
            {"article": f"Game {i}", "rank": i, "views": 900_000 - i}
            for i in range(1, 99)
        ]
        entries.append({"article": title, "rank": 99, "views": 683_228})
        response = addinfourl(
            BytesIO(json.dumps(entries).encode()), Message(), self._URL
        )
        with patch(
            "shared.sources.pageviews.urllib.request.urlopen",
            return_value=response,
        ) as opened:
            result = pageviews.fetch_top_observation(
                "zh.wikipedia.org", self._PERIOD
            )
        assert result is not None
        assert result.articles.tail(1).to_dicts() == [
            {"title": title, "source_rank": 99, "views": 683_228}
        ]
        request = opened.call_args.args[0]
        assert request.full_url == self._URL
        assert request.get_header("User-agent") == USER_AGENT
        opened.assert_called_once_with(request, timeout=10)
        assert response.closed

    def test_reject_wrong_or_oversized_dataset(self) -> None:
        """Reject responses for another year or beyond the byte cap."""
        for url, body in (
            (self._URL.replace("2025", "2024"), b"[]"),
            (self._URL, b"[]" + b" " * (1024 * 1024)),
        ):
            response = addinfourl(BytesIO(body), Message(), url)
            with (
                self.subTest(url=url),
                patch(
                    "shared.sources.pageviews.urllib.request.urlopen",
                    return_value=response,
                ),
                self.assertRaisesRegex(ValueError, "URL|byte limit"),
            ):
                pageviews.fetch_top_observation(
                    "zh.wikipedia.org", self._PERIOD
                )
            assert response.closed
        for host, year in (
            ("en.wikipedia.org", "2025"),
            ("zh.wikipedia.org", "25"),
        ):
            with (
                self.subTest(host=host, year=year),
                patch(
                    "shared.sources.pageviews.urllib.request.urlopen"
                ) as opened,
                self.assertRaisesRegex(ValueError, "annual dataset"),
            ):
                pageviews.fetch_top_observation(
                    host, (year, *self._PERIOD[1:])
                )
            opened.assert_not_called()


class TestPageviewFrames(TestCase):
    """Test one-page and multi-page Polars results."""

    @staticmethod
    def test_fetch_data_dataframe_preserves_raw_order_and_zero() -> None:
        """Map raw observations without sorting or dropping zeroes."""
        site = MagicMock()
        start = date(2026, 1, 1)
        stop = date(2026, 1, 3)
        raw_data = [
            DailyPageviews(date(2026, 1, 2), 0),
            DailyPageviews(date(2026, 1, 1), 6),
        ]

        with patch.object(
            pageviews,
            "fetch_data",
            return_value=raw_data,
        ) as fetch:
            frame = fetch_data_dataframe(site, " A ", start, stop)

        assert frame.to_dict(as_series=False) == {
            "page": ["A", "A"],
            "date": [date(2026, 1, 2), date(2026, 1, 1)],
            "pageview": [0, 6],
        }
        assert frame.schema == _FRAME_SCHEMA
        fetch.assert_called_once_with(site, "A", start, stop)

    @staticmethod
    def test_fetch_data_dataframe_returns_typed_empty() -> None:
        """Keep the daily schema when Wikimedia returns no data."""
        site = MagicMock()
        start = date(2026, 1, 1)
        stop = date(2026, 1, 2)

        with patch.object(
            pageviews,
            "fetch_data",
            return_value=[],
        ) as fetch:
            frame = fetch_data_dataframe(site, "A", start, stop)

        assert frame.is_empty()
        assert frame.schema == _FRAME_SCHEMA
        assert frame.to_dict(as_series=False) == {
            "page": [],
            "date": [],
            "pageview": [],
        }
        fetch.assert_called_once_with(site, "A", start, stop)
