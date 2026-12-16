"""Verify bounded daily pageview observations and project filtering."""

# The repository's offline suite uses unittest exception assertions.
# ruff: file-ignore[pytest-unittest-raises-assertion, ambiguous-unicode-character-string]

from __future__ import annotations

import datetime as dt
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError

from wiki_fixtures import offline_site as _site

from data.website import ranking_sources, valid_report_data
from shared.sources.cycle import source_cycle
from tasks.website.pageviews import collect_pageviews


def _response(
    day: str = "17",
    articles: list[dict[str, object]] | None = None,
) -> dict:
    """Build the observed official daily JSON contract without requests.

    Args:
        day: October 2026 date expected by the requested endpoint.
        articles: Observed records, or an empty measured list.

    Returns:
        Successful read-only response with the verified metadata shape.
    """
    return {
        "items": [
            {
                "project": "zh.wikipedia",
                "access": "all-access",
                "year": "2026",
                "month": "10",
                "day": day,
                "articles": articles or [],
            },
        ],
    }


def _http_error(status: int) -> HTTPError:
    """Return an HTTP failure from the shared source transport."""
    return HTTPError("https://wikimedia.org", status, "fixture", {}, None)


class TestComparisonLists(TestCase):
    """Retain observed monthly and annual matches independently."""

    def setUp(self) -> None:
        """Provide the previous December and previous calendar year."""
        self.today = dt.date(2027, 1, 2)
        self.members = {"Game A", "Game B", "Game C", "Game D"}
        self.daily = _response("31")
        self.daily["items"][0].update(
            month="12",
            articles=[
                {"article": title, "views": 10 - rank, "rank": rank}
                for rank, title in enumerate(sorted(self.members), start=1)
            ],
        )
        self.monthly = _response("all-days")
        self.monthly["items"][0].update(
            month="12",
            articles=[
                {"article": "Game_B", "views": 200, "rank": 4},
                {"article": "首页", "views": 600, "rank": 1},
                {"article": "Other", "views": 400, "rank": 2},
                {"article": "Game A", "views": 300, "rank": 3},
            ],
        )
        self.yearly = [
            {"article": "XHamster", "views": 1000, "rank": 1},
            {"article": "Game C", "views": 900, "rank": 2},
            {"article": "Other", "views": 800, "rank": 3},
            {"article": "Game_A", "views": 700, "rank": 4},
        ]

    def test_match_full_source_ranks_once_despite_daily_fallback(self) -> None:
        """Anchor calendar periods to collection across New Year."""
        site = _site()
        with (
            source_cycle(),
            patch(
                "shared.sources.pageviews._request_top_payload",
                side_effect=[self.daily, self.monthly, self.yearly],
            ) as fetch,
        ):

            def collect() -> dict:
                """Return the ranking on a morning catch-up pass."""
                return collect_pageviews(
                    self.today,
                    self.members,
                    site=site,
                    latest=dt.date(2026, 12, 31),
                )

            ranking = collect()
            assert collect() == ranking
        assert [call.args[1] for call in fetch.call_args_list] == [
            ("2026", "12", "31"),
            ("2026", "12", "all-days"),
            ("2026", "all-months", "all-days"),
        ]
        assert ranking["previous_month"] == "2026-12"
        first, second, third, fourth = ranking["items"]
        assert first["monthly"] == {
            "date": "2026-12",
            "views": 300,
            "site_rank": 2,
        }
        assert first["yearly"] == {
            "date": "2026",
            "views": 700,
            "site_rank": 3,
        }
        assert second["monthly"] == {
            "date": "2026-12",
            "views": 200,
            "site_rank": 3,
        }
        assert "yearly" not in second
        assert "monthly" not in third
        assert third["yearly"] == {
            "date": "2026",
            "views": 900,
            "site_rank": 1,
        }
        assert not {"yearly", "monthly"}.intersection(fourth)
        assert valid_report_data("pageviews", ranking, 1)
        assert set(ranking_sources(ranking)) == {
            ranking["source_url"],
            (
                "https://wikimedia.org/api/rest_v1/metrics/pageviews/top/"
                "zh.wikipedia.org/all-access/2026/12/all-days"
            ),
            (
                "https://gitlab.wikimedia.org/api/v4/projects/"
                "repos%2Fdata-engineering%2Fpageviews/repository/files/"
                "data%2Ftopviews%2Fzh.wikipedia%2F2026.json/raw?ref=HEAD"
            ),
        }

    def test_partial_comparisons_never_replace_daily_views(self) -> None:
        """Preserve a valid period when another fails validation."""
        for month, year, missing, present in (
            (_http_error(404), self.yearly, "monthly", "yearly"),
            (self.monthly, OSError("offline"), "yearly", "monthly"),
            (self.daily, self.yearly, "monthly", "yearly"),
            (self.monthly, self.yearly[1:], "yearly", "monthly"),
        ):
            with (
                self.subTest(missing=missing),
                patch(
                    "shared.sources.pageviews._request_top_payload",
                    side_effect=[None, self.daily, month, year],
                ),
                self.assertLogs("tasks.website.pageviews", level="WARNING"),
            ):
                ranking = collect_pageviews(
                    self.today, self.members, site=_site()
                )
            row = ranking["items"][0]
            assert (
                row["views"] == self.daily["items"][0]["articles"][0]["views"]
            )
            assert missing not in row
            assert present in row
            assert valid_report_data("pageviews", ranking, 1)

    def test_reject_inconsistent_saved_periods(self) -> None:
        """Require a matching annual entry for any chart start."""
        with patch(
            "shared.sources.pageviews._request_top_payload",
            side_effect=[None, self.daily, self.monthly, self.yearly],
        ):
            ranking = collect_pageviews(self.today, self.members, site=_site())
        ranking["items"][0]["creation_month"] = "2015-03"
        assert valid_report_data("pageviews", ranking, 1)
        for key, value in (
            ("creation_month", "2015-13"),
            ("creation_month", "2027-01"),
            ("monthly", {"date": "2026-11", "views": 1, "site_rank": 3}),
            ("monthly", {"date": "2026-12", "views": 1, "site_rank": 0}),
            ("yearly", {"date": "2026", "views": False, "site_rank": 1}),
            ("yearly", {"date": "2025", "views": 1, "site_rank": 1}),
            ("yearly", None),
        ):
            with self.subTest(key=key, value=value):
                invalid = deepcopy(ranking)
                invalid["items"][0][key] = value
                assert not valid_report_data("pageviews", invalid, 1)
        del ranking["items"][0]["yearly"]
        assert not valid_report_data("pageviews", ranking, 1)


class TestDailyPageviews(TestCase):
    """Keep missing measurements distinct from observed zero counts."""

    @staticmethod
    def test_catchup_starts_at_the_eligible_day() -> None:
        """Collect a prior top list before tomorrow's window opens."""
        with patch(
            "shared.sources.pageviews._request_top_payload",
            return_value=_response("16"),
        ) as request:
            result = collect_pageviews(
                dt.date(2026, 10, 18),
                {"Game"},
                site=_site(),
                latest=dt.date(2026, 10, 16),
            )
        assert result["date"] == "2026-10-16"
        request.assert_called_once()

    @staticmethod
    def test_article_rank_matches_topviews_for_tomb_raider() -> None:
        """Exclude the sixteen non-article rows behind the rank gap."""
        excluded = [
            "Wikipedia:首页",
            "Special:Search",
            "Special:RecentChanges",
            "Category:包含DBLP标识符的维基百科条目",
            "Wikipedia:分類索引",
            "Portal:新聞動態",
            "首页",
            "Category:包含MPC标识符的维基百科条目",
            "Wikipedia:动态热门",
            "Category:日本AV女優",
            "Portal:名偵探柯南/劇場版",
            "Category:包含Grammy标识符的维基百科条目",
            "Portal:讣闻",
            "Category:含有亞拉岡語的條目",
            "Wikipedia:新条目推荐/候选",
            "Category:包含MATHSN标识符的维基百科条目",
        ]
        source_rank = 942
        articles = (
            [
                {"article": title, "views": 100_000 - index, "rank": index}
                for index, title in enumerate(excluded, start=1)
            ]
            + [
                {
                    "article": f"Other {index}",
                    "views": 100_000 - index,
                    "rank": index,
                }
                for index in range(len(excluded) + 1, source_rank)
            ]
            + [
                {
                    "article": "古墓丽影：源起之战",
                    "views": 529,
                    "rank": source_rank,
                },
            ]
        )
        with patch(
            "shared.sources.pageviews._request_top_payload",
            side_effect=[_response("15", articles), None, None],
        ):
            result = collect_pageviews(
                dt.date(2026, 10, 16),
                {"古墓丽影：源起之战"},
                site=_site(),
            )
        assert result["date"] == "2026-10-15"
        assert result["items"] == [
            {
                "title": "古墓丽影：源起之战",
                "url": "https://zh.wikipedia.org/wiki/"
                "%E5%8F%A4%E5%A2%93%E4%B8%BD%E5%BD%B1%EF%BC%9A"
                "%E6%BA%90%E8%B5%B7%E4%B9%8B%E6%88%98",
                "views": 529,
                "rank": 1,
                "site_rank": 926,
            },
        ]

    @staticmethod
    def test_topviews_exclusions_keep_colon_articles_and_redirect_counts() -> (
        None
    ):
        """Keep colon-bearing articles and separate redirect counts."""
        titles = [
            "XHamster",
            "Special:Search",
            "Wikipedia:首页",
            "首页",
            "Portal:新聞動態",
            "Category:日本AV女優",
            "Re:從零開始的異世界生活",
            "Game_redirect",
            "Game_canonical",
        ]
        articles = [
            {"article": title, "views": 100 - index, "rank": index}
            for index, title in enumerate(titles, start=1)
        ]
        with patch(
            "shared.sources.pageviews._request_top_payload",
            side_effect=[_response(articles=articles), None, None],
        ):
            result = collect_pageviews(
                dt.date(2026, 10, 18),
                set(titles),
                site=_site(),
            )
        assert [item["title"] for item in result["items"]] == [
            "Re:從零開始的異世界生活",
            "Game redirect",
            "Game canonical",
        ]
        assert [item["site_rank"] for item in result["items"]] == [1, 2, 3]
        assert [item["views"] for item in result["items"]] == [93, 92, 91]

    @staticmethod
    def test_filter_normalizes_titles_without_combining_redirects() -> None:
        """Rank exact project members and retain explicit zero views."""
        response = _response(
            articles=[
                {"article": "Other", "views": 9000, "rank": 1},
                {"article": "Game_redirect", "views": 8000, "rank": 2},
                {"article": "Game_2", "views": 100, "rank": 40},
                {"article": "Game_1", "views": 200, "rank": 20},
                {"article": "Game_3", "views": 0, "rank": 1000},
            ],
        )
        with patch(
            "shared.sources.pageviews._request_top_payload",
            side_effect=[response, None, None],
        ) as fetch:
            result = collect_pageviews(
                dt.date(2026, 10, 18),
                {"Game 1", "Game_2", "Game 3", "Game canonical"},
                site=_site(),
            )
        assert result["date"] == "2026-10-17"
        expected_limit = 12
        assert result["limit"] == expected_limit
        assert result["scope"] == "site_top_1000"
        assert result["items"] == [
            {
                "title": "Game 1",
                "url": "https://zh.wikipedia.org/wiki/Game_1",
                "views": 200,
                "rank": 1,
                "site_rank": 3,
            },
            {
                "title": "Game 2",
                "url": "https://zh.wikipedia.org/wiki/Game_2",
                "views": 100,
                "rank": 2,
                "site_rank": 4,
            },
            {
                "title": "Game 3",
                "url": "https://zh.wikipedia.org/wiki/Game_3",
                "views": 0,
                "rank": 3,
                "site_rank": 5,
            },
        ]
        assert result["source_url"] == (
            "https://wikimedia.org/api/rest_v1/metrics/pageviews/top/"
            "zh.wikipedia.org/all-access/2026/10/17"
        )
        assert [call.args for call in fetch.call_args_list] == [
            ("zh.wikipedia.org", ("2026", "10", "17")),
            ("zh.wikipedia.org", ("2026", "09", "all-days")),
            ("zh.wikipedia.org", ("2025", "all-months", "all-days")),
        ]

    @staticmethod
    def test_top_twelve_uses_views_and_stable_source_rank_ties() -> None:
        """Limit filtered observations without trusting input order."""
        articles = [
            {
                "article": f"Game_{index}",
                "views": index // 2,
                "rank": 20 - index,
            }
            for index in range(14)
        ]
        with patch(
            "shared.sources.pageviews._request_top_payload",
            side_effect=[_response(articles=articles), None, None],
        ):
            result = collect_pageviews(
                dt.date(2026, 10, 18),
                {f"Game {index}" for index in range(14)},
                site=_site(),
            )
        assert [item["title"] for item in result["items"]] == [
            f"Game {index}" for index in range(13, 1, -1)
        ]
        assert [item["rank"] for item in result["items"]] == list(range(1, 13))
        assert [item["site_rank"] for item in result["items"]] == list(
            range(1, 13),
        )

    @staticmethod
    def test_only_absent_daily_results_fall_back_to_older_dates() -> None:
        """Skip HTTP 404 and explicit no-result responses only."""
        with patch(
            "shared.sources.pageviews._request_top_payload",
            side_effect=[
                _http_error(404),
                {"items": []},
                _response("15", [{"article": "Game", "views": 9, "rank": 5}]),
                None,
                None,
            ],
        ) as fetch:
            result = collect_pageviews(
                dt.date(2026, 10, 18),
                {"Game"},
                site=_site(),
            )
        assert result["date"] == "2026-10-15"
        assert [call.args[1][-1] for call in fetch.call_args_list] == [
            "17",
            "16",
            "15",
            "all-days",
            "all-days",
        ]

    def test_empty_measurements_and_nonmatching_members_do_not_fall_back(
        self,
    ) -> None:
        """Keep empty measurements on their observed date."""
        for articles in (
            [],
            [{"article": "Other", "views": 1, "rank": 1}],
        ):
            with (
                self.subTest(articles=articles),
                patch(
                    "shared.sources.pageviews._request_top_payload",
                    return_value=_response(articles=articles),
                ) as fetch,
            ):
                result = collect_pageviews(
                    dt.date(2026, 10, 18),
                    {"Game"},
                    site=_site(),
                )
            assert result["date"] == "2026-10-17"
            assert result["items"] == []
            fetch.assert_called_once()

    def test_missing_dates_are_bounded_to_seven_completed_days(self) -> None:
        """Leave exhausted missing observations unavailable."""
        with (
            patch(
                "shared.sources.pageviews._request_top_payload",
                side_effect=_http_error(404),
            ) as fetch,
            self.assertRaisesRegex(RuntimeError, "past seven dates"),
        ):
            collect_pageviews(dt.date(2026, 10, 18), {"Game"}, site=_site())
        assert [call.args[1][-1] for call in fetch.call_args_list] == [
            "17",
            "16",
            "15",
            "14",
            "13",
            "12",
            "11",
        ]

    def test_network_and_server_failures_do_not_select_an_older_day(
        self,
    ) -> None:
        """Propagate transient failures without selecting stale data."""
        for response in (
            OSError("Network unavailable."),
            _http_error(503),
        ):
            with (
                self.subTest(response=response),
                patch(
                    "shared.sources.pageviews._request_top_payload",
                    side_effect=response,
                ) as fetch,
                self.assertRaises(OSError),
            ):
                collect_pageviews(
                    dt.date(2026, 10, 18),
                    {"Game"},
                    site=_site(),
                )
            fetch.assert_called_once()

    def test_metadata_mismatch_is_unavailable(self) -> None:
        """Reject different projects, access modes, and dates."""
        for key, value in (
            ("project", "en.wikipedia"),
            ("access", "desktop"),
            ("year", "2025"),
            ("month", "09"),
            ("day", "16"),
        ):
            response = _response()
            response["items"][0][key] = value
            with (
                self.subTest(key=key),
                patch(
                    "shared.sources.pageviews._request_top_payload",
                    return_value=response,
                ) as fetch,
                self.assertRaisesRegex(ValueError, "period"),
            ):
                collect_pageviews(
                    dt.date(2026, 10, 18),
                    {"Game"},
                    site=_site(),
                )
            fetch.assert_called_once()

    def test_invalid_article_observations_are_not_coerced(self) -> None:
        """Reject missing, negative, boolean, and string counts."""
        for changes in (
            {"article": ""},
            {"article": None},
            {"views": None},
            {"views": -1},
            {"views": True},
            {"views": "10"},
            {"rank": None},
            {"rank": 0},
            {"rank": True},
            {"rank": "1"},
        ):
            article = {"article": "Game", "views": 1, "rank": 1, **changes}
            with (
                self.subTest(changes=changes),
                patch(
                    "shared.sources.pageviews._request_top_payload",
                    return_value=_response(articles=[article]),
                ),
                self.assertRaisesRegex(ValueError, "title, rank, or views"),
            ):
                collect_pageviews(
                    dt.date(2026, 10, 18),
                    {"Game"},
                    site=_site(),
                )

    def test_ambiguous_and_malformed_results_do_not_fall_back(self) -> None:
        """Require a complete and unique daily measurement contract."""
        duplicate = {"article": "Game", "views": 1, "rank": 1}
        for value in (
            {},
            {"items": None},
            {"items": [None]},
            {"items": [{}, {}]},
            _response(articles=[duplicate, duplicate]),
        ):
            with (
                self.subTest(value=value),
                patch(
                    "shared.sources.pageviews._request_top_payload",
                    return_value=value,
                ) as fetch,
                self.assertRaises((TypeError, ValueError)),
            ):
                collect_pageviews(
                    dt.date(2026, 10, 18),
                    {"Game"},
                    site=_site(),
                )
            fetch.assert_called_once()
