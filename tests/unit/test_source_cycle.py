"""Verify shared source observations stay within one update pass."""

# Failure assertions intentionally use the repository's unittest style.
# Counts and caught failures describe the source-cycle contract.
# ruff: file-ignore[magic-value-comparison, private-member-access, pytest-unittest-raises-assertion]

import json
from contextvars import copy_context
from datetime import date
from io import BytesIO
from unittest import TestCase
from unittest.mock import Mock, patch

import polars as pl
from wiki_fixtures import OfflineSite

from shared.sources import pageviews
from shared.sources.cycle import (
    read_membership,
    read_top_pageviews,
    source_cycle,
)
from shared.sources.quarry import projects
from tasks.website import pageviews as website_pageviews

_DAY = ("2026", "10", "19")
_PROJECT = "zh.wikipedia.org"


def _membership() -> pl.DataFrame:
    """Build typed project rows without connecting to replicas.

    Returns:
        One assessed article and its nullable current talk-page ID.
    """
    return pl.DataFrame(
        {
            "page_id": [1],
            "page_namespace": [0],
            "page_title": ["Video_game"],
            "page_revision": [101],
            "talk_page_id": [None],
            "talk_revision": [None],
            "pa_class": ["B"],
            "pa_importance": ["High"],
        },
        schema={
            "page_id": pl.Int64,
            "page_namespace": pl.Int64,
            "page_title": pl.String,
            "page_revision": pl.Int64,
            "talk_page_id": pl.Int64,
            "talk_revision": pl.Int64,
            "pa_class": pl.String,
            "pa_importance": pl.String,
        },
    )


def _top_payload() -> dict[str, object]:
    """Build a complete daily payload consumed by different parsers.

    Returns:
        Official metadata and one measured article observation.
    """
    return {
        "items": [
            {
                "project": "zh.wikipedia",
                "access": "all-access",
                "year": _DAY[0],
                "month": _DAY[1],
                "day": _DAY[2],
                "articles": [
                    {"article": "Video_game", "views": 12, "rank": 37},
                ],
            },
        ],
    }


class TestMembershipCycle(TestCase):
    """Keep eager membership reads reusable and isolated by source."""

    @staticmethod
    def test_adapter_uses_selected_durable_membership() -> None:
        """Enrich selected rows without a new replica query."""
        site = OfflineSite("zh", "wikipedia")
        selected = Mock(return_value=_membership())
        with (
            patch("shared.sources.quarry.projects._replica") as replica,
            source_cycle(membership_reader=selected),
        ):
            observed = projects.query_pages_by_wikiproject(site, "Games")
        selected.assert_called_once_with(site, "Games")
        replica.assert_not_called()
        assert observed["full_title"].to_list() == ["Video game"]

    @staticmethod
    def test_adapter_reuses_exact_database_and_project_rows() -> None:
        """Reuse Site instances while isolating caller changes."""
        raw = _membership()
        with patch("shared.sources.quarry.projects._replica") as replica:
            query = replica.return_value.query

            def collected() -> pl.DataFrame:
                """Supply offline rows for the requested project.

                Returns:
                    Complete grouped source fixture rows.
                """
                names = (
                    query.call_args
                    .args[0]
                    .compile()
                    .params["pap_project_title_1"]
                )
                return raw.with_columns(
                    pl.lit(names[0]).alias("membership_project"),
                    pl.lit("20261114000000").alias("page_rev_timestamp"),
                )

            query.return_value.collect.side_effect = collected
            with source_cycle():
                first = projects.query_pages_by_wikiproject(
                    OfflineSite("zh", "wikipedia"),
                    "Video games",
                )
                first.drop_in_place("pa_class")
                same = projects.query_pages_by_wikiproject(
                    OfflineSite("zh", "wikipedia"),
                    "Video games",
                )
                projects.query_pages_by_wikiproject(
                    OfflineSite("en", "wikipedia"),
                    "Video games",
                )
                projects.query_pages_by_wikiproject(
                    OfflineSite("zh", "wikipedia"),
                    "Films",
                )
                assert query.call_count == 3
            projects.query_pages_by_wikiproject(
                OfflineSite("zh", "wikipedia"),
                "Video games",
            )
            with source_cycle():
                projects.query_pages_by_wikiproject(
                    OfflineSite("zh", "wikipedia"),
                    "Video games",
                )
            assert query.call_count == 5
        assert same["full_title"].to_list() == ["Video game"]
        assert same["pa_class"].to_list() == ["B"]
        assert same["talk_page_id"].to_list() == [None]
        assert same["page_revision"].to_list() == [101]
        assert same["talk_revision"].to_list() == [None]
        assert same["talk_title"].to_list() == [None]

    @staticmethod
    def test_revision_inventory_reuses_membership_without_titles() -> None:
        """Read fresh heads and resolve titles only for metadata."""
        site = OfflineSite("zh", "wikipedia")
        members = _membership().with_columns(
            pl.lit(11, dtype=pl.Int64).alias("talk_page_id"),
            pl.lit(201, dtype=pl.Int64).alias("talk_revision"),
        )
        updated = members.with_columns(pl.col("talk_revision") + 1)
        with (
            patch.object(
                projects,
                "_project_membership",
                side_effect=[members, updated],
            ) as lookup,
            patch.object(
                projects,
                "_with_titles",
                wraps=projects._with_titles,
            ) as titles,
        ):
            query = projects.query_pages_by_wikiproject
            with source_cycle():
                metadata = query(site, "Video games")
                current = query(site, "Video games", include_titles=False)
                history = query(site, "Video games", include_titles=False)
                lookup.assert_called_once_with("zhwiki", "Video games")
            with source_cycle():
                fresh = query(site, "Video games", include_titles=False)
        assert lookup.call_count == 2
        assert titles.call_count == 1
        assert metadata["talk_title"].to_list() == ["Talk:Video game"]
        assert current.equals(members)
        assert history.equals(members)
        assert fresh.equals(updated)

    def test_failed_replica_read_is_retried_within_the_pass(self) -> None:
        """Retain successful retries after failed requests."""
        read = Mock(side_effect=[ConnectionError("replica"), _membership()])
        with source_cycle():
            with self.assertRaises(ConnectionError):
                read_membership("zhwiki", "Video games", read)
            first = read_membership("zhwiki", "Video games", read)
            second = read_membership("zhwiki", "Video games", read)
        assert first.equals(second)
        assert read.call_count == 2

    def test_nested_and_failed_passes_do_not_leak_observations(self) -> None:
        """Restore outer passes and invalidate closed contexts.

        Raises:
            RuntimeError: Deliberately interrupt a nested source cycle.
        """
        read = Mock(side_effect=_membership)
        with source_cycle():
            read_membership("zhwiki", "Video games", read)
            with self.assertRaises(RuntimeError), source_cycle():
                read_membership("zhwiki", "Video games", read)
                message = "update interrupted"
                raise RuntimeError(message)
            read_membership("zhwiki", "Video games", read)
            expired = copy_context()
            assert read.call_count == 2
        expired.run(read_membership, "zhwiki", "Video games", read)
        read_membership("zhwiki", "Video games", read)
        assert read.call_count == 4


class TestTopPageviewsCycle(TestCase):
    """Share successful exact top-list observations across consumers."""

    def test_wiki_ranks_and_website_views_share_one_parse(self) -> None:
        """Share the complete parser and make only one HTTP request."""
        day = date(2026, 10, 19)
        for website_first in (False, True):
            with self.subTest(website_first=website_first):
                site = Mock()
                site.hostname.return_value = _PROJECT
                site.siteinfo = {
                    "mainpage": "Wikipedia:首页",
                    "namespaces": {
                        "0": {"*": ""},
                        "4": {"*": "Wikipedia"},
                    },
                }
                parse = pageviews.parse_top_observation
                payload = _top_payload()
                with (
                    patch(
                        "shared.sources.pageviews.urllib.request.urlopen",
                        return_value=BytesIO(json.dumps(payload).encode()),
                    ) as urlopen,
                    patch(
                        "shared.sources.pageviews.pywikibot.Page",
                    ) as page,
                    patch.object(
                        pageviews,
                        "parse_top_observation",
                        wraps=parse,
                    ) as report_parse,
                    source_cycle(),
                ):
                    page.return_value.title.return_value = "Wikipedia:首页"
                    if website_first:
                        observed = website_pageviews._request(day)
                    ranks = pageviews.fetch_top_dataframe(
                        site,
                        day,
                        date(2026, 10, 20),
                    )
                    if not website_first:
                        observed = website_pageviews._request(day)
                report_parse.assert_called_once()
                urlopen.assert_called_once()
                assert observed is not None
                assert observed.to_dicts() == [
                    {
                        "title": "Video game",
                        "views": 12,
                        "_source_rank": 37,
                    },
                ]
                assert observed.schema["views"] == pl.UInt64
                assert ranks.to_dicts() == [
                    {"title": "Video game", "top": 1},
                ]

    @staticmethod
    def test_top_observations_are_detached_and_keys_are_exact() -> None:
        """Isolate frames and distinguish source sites and periods."""
        observation = pageviews.parse_top_observation(
            _top_payload(),
            _PROJECT,
            _DAY,
        )
        fetch = Mock(return_value=observation)
        with source_cycle():
            first = read_top_pageviews(_PROJECT, _DAY, fetch)
            first.articles.drop_in_place("views")
            second = read_top_pageviews(_PROJECT, _DAY, fetch)
            read_top_pageviews("en.wikipedia.org", _DAY, fetch)
            read_top_pageviews(_PROJECT, ("2026", "10", "18"), fetch)
            read_top_pageviews(_PROJECT, ("2026", "10", "all-days"), fetch)
        assert second.articles["views"].to_list() == [12]
        assert fetch.call_count == 4
        read_top_pageviews(_PROJECT, _DAY, fetch)
        with source_cycle():
            read_top_pageviews(_PROJECT, _DAY, fetch)
        assert fetch.call_count == 6

    def test_transport_missing_and_validation_failures_are_not_retained(
        self,
    ) -> None:
        """Retain only complete observations after failed reads."""
        observation = pageviews.parse_top_observation(
            _top_payload(),
            _PROJECT,
            _DAY,
        )
        fetch = Mock(
            side_effect=[
                ConnectionError("top"),
                None,
                ValueError("metadata"),
                observation,
            ],
        )
        with source_cycle():
            with self.assertRaises(ConnectionError):
                read_top_pageviews(_PROJECT, _DAY, fetch)
            assert read_top_pageviews(_PROJECT, _DAY, fetch) is None
            with self.assertRaises(ValueError):
                read_top_pageviews(_PROJECT, _DAY, fetch)
            first = read_top_pageviews(_PROJECT, _DAY, fetch)
            second = read_top_pageviews(_PROJECT, _DAY, fetch)
        assert first.articles.equals(second.articles)
        assert fetch.call_count == 4
