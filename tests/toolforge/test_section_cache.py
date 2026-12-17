"""Verify independent persisted dashboard refreshes."""

# Fixture counts are literal assertions; this suite uses unittest.
# ruff: file-ignore[magic-value-comparison, pytest-unittest-raises-assertion]

from __future__ import annotations

import datetime as dt
import hashlib
import json
import tempfile
from copy import deepcopy
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, call, patch

import polars as pl
from pywikibot.exceptions import NoPageError
from wiki_fixtures import offline_site

from data.articles.milestone_store import SCHEMA as MILESTONE_SCHEMA
from data.caching.dashboard_visibility import ranking_cards
from data.newsletter.schema import read_newsletter_data
from data.website import (
    REPORT_KEYS,
    SNAPSHOT_SCHEMA,
    dashboard_forecasts,
    read_dashboard,
    read_report_cache,
    read_snapshot,
    read_timestamp,
    save_report_cache,
    save_snapshot,
    valid_report_data,
    validate_dashboard_snapshot,
)
from runtime.reporting import website
from shared.config import HOMEPAGE_FORECAST_DAYS
from shared.newsletter import Issue
from tasks.website.collect import (
    LIVE_REPORTS,
    collect_dashboard,
    report_intervals,
)
from tasks.zhwiki.homepage import collect_upcoming


class SectionTimestampTests(TestCase):
    """Check the canonical UTC dashboard timestamp format."""

    @staticmethod
    def test_cache_timestamps_preserve_canonical_utc_precision() -> None:
        """Keep the wire format narrower than general ISO parsing."""
        instant = dt.datetime(2026, 11, 22, 1, 14, 30, tzinfo=dt.UTC)
        exact = instant.replace(microsecond=974355)
        assert read_timestamp(exact.isoformat()) == exact
        assert read_timestamp("2026-11-22T01:14:30Z") == instant
        assert read_timestamp("2026-11-22T01:14:30+00:00") == instant
        for value in (
            "2026-11-22T01:14:30.000Z",
            "2026-11-22 01:14:30Z",
            "2026-11-22T01:14:30-00:00",
            "2026-11-22T09:14:30+08:00",
        ):
            assert read_timestamp(value) is None


class DashboardFixture(TestCase):
    """Supply offline sources and a temporary report cache."""

    def setUp(self) -> None:
        """Provide offline Chinese sources and a private cache."""
        self.clock = dt.datetime(2026, 10, 18, 19, tzinfo=dt.UTC)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.cache = Path(directory.name)
        self.reader = Mock()
        self.reader.site = offline_site()
        self.reader.sources = {}
        self.reader.summary.return_value = ""
        self.reader.history.return_value = []
        self.game_titles = self._patch(
            "tasks.website.collect.refresh_game_titles",
        )
        self.reviews = self._patch(
            "tasks.website.collect.reviews.collect_reviews",
            return_value={"items": []},
        )
        self.alerts = self._patch(
            "tasks.website.collect.project_alerts.collect_alerts",
            return_value={"items": []},
        )
        self.discussions = self._patch(
            "tasks.website.collect.discussions.collect_discussions",
            return_value=[],
        )
        self.consistency = self._patch(
            "tasks.website.collect.consistency.collect_consistency",
            return_value={
                "schema": 1,
                "wiki": "zhwiki",
                "project": "电子游戏",
                "checked_at": self.clock.isoformat(),
                "items": [],
                "checks": [],
                "sources": [],
            },
        )
        self.newsletter = self._patch(
            "tasks.zhwiki.newsletter.refresh.collection.collect_source_facts",
            return_value={"issues": {}},
        )
        self.article_history = self._patch(
            "tasks.website.collect.article_milestones.read_events",
            return_value=pl.DataFrame(schema=MILESTONE_SCHEMA),
        )
        self.site = self._patch("tasks.website.collect.pywikibot.Site")
        self._patch(
            "tasks.website.collect.WikiReader",
            return_value=self.reader,
        )
        self.membership = self._patch(
            "tasks.website.collect.query_pages_by_wikiproject",
            return_value=pl.DataFrame({
                "page_id": [11, 22],
                "page_revision": [101, 102],
                "page_touched": [self.clock, self.clock],
                "page_deleted": [0, 0],
                "page_is_redirect": [0, 0],
                "page_namespace": [0, 14],
                "full_title": ["Game", "Category:Games"],
                "pa_class": ["GA", "NA"],
                "pa_importance": ["低", "不适用"],
            }),
        )
        self._patch(
            "tasks.zhwiki.newsletter.refresh.creation_cohort",
            return_value=pl.DataFrame(
                schema={
                    "page_id": pl.Int64,
                    "grade": pl.String,
                    "created_at": pl.Datetime("us", "UTC"),
                },
            ),
        )
        self.page_projects = self._patch(
            "tasks.zhwiki.newsletter.refresh.query_project_intersections",
            return_value=pl.DataFrame(
                schema={"page_id": pl.Int64, "project": pl.String},
            ),
        )
        self.collectors = {
            key: self._patch(
                f"tasks.website.collect.homepage.collect_{key}",
                return_value=[],
            )
            for key in (
                "featured",
                "good",
                "upcoming",
                "dyk",
                "news",
                "history",
            )
        }
        self.reader.side_effect = NoPageError(Mock())
        self.forecasts = {
            key: self._patch(
                f"tasks.website.collect.homepage.collect_{key}_forecast",
                return_value=[],
            )
            for key in ("dyk", "history")
        }
        self.popularity = self._patch(
            "tasks.website.collect.pageviews.collect_pageviews",
            return_value=self._pageviews(),
        )

    def _patch(self, name: str, **kwargs: object) -> Mock:
        """Replace a source for one test.

        Returns:
            The mock restored automatically after the test.
        """
        replacement = patch(name, **kwargs)
        result = replacement.start()
        self.addCleanup(replacement.stop)
        return result

    def _pageviews(self, age: int = 1) -> dict[str, object]:
        """Return a measured empty day within the source fallback.

        Returns:
            Original daily observation metadata and an empty ranking.
        """
        day = self.clock.date() - dt.timedelta(days=age)
        return {
            "date": day.isoformat(),
            "limit": 10,
            "scope": "site_top_1000",
            "source_url": (
                "https://wikimedia.org/api/rest_v1/metrics/pageviews/top/"
                f"zh.wikipedia.org/all-access/{day:%Y/%m/%d}"
            ),
            "items": [],
        }

    def _collect(
        self,
        elapsed: dt.timedelta = dt.timedelta(),
        **kwargs: object,
    ) -> dict[str, object]:
        """Collect reports at a controlled clock.

        Returns:
            The assembled presentation snapshot.
        """
        now = self.clock + elapsed
        kwargs.setdefault("draft_archive_path", self.cache / "drafts")
        kwargs.setdefault(
            "observations_path",
            self.cache / "data/observations",
        )
        kwargs.setdefault(
            "milestones_path",
            self.cache / "data/recognition.parquet",
        )
        return collect_dashboard(
            now.date(),
            cache_directory=self.cache,
            now=now,
            **kwargs,
        )

    def _newsletter_facts(self) -> dict | None:
        """Read canonical saved facts independently of dashboard data.

        Returns:
            The current complete newsletter observation, when acquired.
        """
        return read_newsletter_data(self.cache / "data/observations")


class TestDashboardReportCache(DashboardFixture):
    """Select due reports and isolate refresh failures."""

    def test_review_readers_discard_legacy_byte_counts(self) -> None:
        """Retain saved activity after dropping old section sizes."""
        report = {
            "title": "Game",
            "url": "https://zh.wikipedia.org/wiki/Game",
            "review_type": "fac",
            "review_url": "https://zh.wikipedia.org/wiki/Talk:Game#Review",
            "started_at": self.clock.isoformat(),
            "participant_count": 2,
            "comment_count": 3,
        }
        self.reviews.return_value = {"items": [report]}
        name = "reviews"
        snapshot = self._collect(only_reports=frozenset({name}))
        private = self.cache / f"{name}.json"
        public = self.cache / "dashboard.json"
        record = read_snapshot(private)
        original = record["data"]
        legacy = {
            **original,
            "items": [dict(original["items"][0], section_bytes=540)],
        }
        save_snapshot(private, {**record, "data": legacy})
        save_snapshot(public, {**snapshot, name: legacy})
        retained = read_report_cache(private, name, 1, self.clock)
        assert retained["data"] == original
        assert read_dashboard(public)[name] == original

    def test_saved_project_alerts_refresh_and_retain_previous_results(
        self,
    ) -> None:
        """Retain maintenance tags independently of nominations."""
        self.alerts.return_value = {
            "items": [
                {
                    "kind": "rfc",
                    "page_id": 11,
                    "title": "Game",
                    "url": "https://zh.wikipedia.org/wiki/Game",
                    "discussion_url": "https://zh.wikipedia.org/wiki/Talk:Game",
                }
            ],
        }
        only = {"only_reports": frozenset({"project_alerts"})}
        first = self._collect(**only)
        assert validate_dashboard_snapshot(first)
        assert first["project_alerts"] == self.alerts.return_value
        self.reviews.assert_not_called()

        self.alerts.side_effect = RuntimeError("replica unavailable")
        with self.assertLogs("tasks.website.collect", level="ERROR"):
            retry = self._collect(dt.timedelta(hours=1), **only)
        assert retry["reports"]["project_alerts"]["failed"]
        assert retry["project_alerts"] == first["project_alerts"]
        self.alerts.side_effect = None
        self.alerts.return_value = {"items": []}
        fresh = self._collect(dt.timedelta(hours=2), **only)
        assert fresh["project_alerts"] == {"items": []}
        assert not fresh["reports"]["project_alerts"]["failed"]
        del first["reports"]["project_alerts"], first["project_alerts"]
        assert validate_dashboard_snapshot(first)

    def test_upgraded_project_alerts_refresh_before_legacy_expiry(
        self,
    ) -> None:
        """Retain the prior observation while new sources retry."""
        name = "project_alerts"
        path = self.cache / f"{name}.json"
        legacy = {
            "items": [
                {
                    "kind": "afd",
                    "page_id": 11,
                    "title": "Game",
                    "url": "https://zh.wikipedia.org/wiki/Game",
                    "discussion_url": None,
                }
            ]
        }
        legacy_identity = hashlib.sha256(
            b"dashboard:project_alerts:zhwiki-project-alert-categories:1:3600",
        ).hexdigest()
        observed = self.clock.isoformat()
        save_snapshot(
            path,
            {
                "schema": SNAPSHOT_SCHEMA,
                "config_id": legacy_identity,
                "attempt_config_id": legacy_identity,
                "observed_at": observed,
                "attempted_at": observed,
                "failed": False,
                "data": legacy,
            },
        )
        only = frozenset({name})
        elapsed = dt.timedelta(minutes=1)
        self.alerts.side_effect = OSError("new source unavailable")
        with self.assertLogs("tasks.website.collect", level="ERROR"):
            failed = self._collect(elapsed, only_reports=only)
        metadata = failed["reports"][name]
        assert failed[name] == legacy
        assert metadata["failed"]
        assert metadata["last_success_at"] == observed
        assert metadata["source_config_id"] == legacy_identity
        assert metadata["config_id"] != legacy_identity
        assert validate_dashboard_snapshot(failed)
        assert self.alerts.call_args.kwargs["now"] == self.clock + elapsed

        cached = self._collect(dt.timedelta(minutes=14), only_reports=only)
        assert cached[name] == legacy
        self.alerts.assert_called_once()
        self.alerts.side_effect = None
        recovered = self._collect(
            elapsed + dt.timedelta(minutes=15), only_reports=only
        )
        assert recovered[name] == {"items": []}
        assert not recovered["reports"][name]["failed"]
        self.reviews.assert_not_called()

    def test_readers_retire_topic_reviews_without_losing_alerts(self) -> None:
        """Read old open and closed alerts without rewriting files."""
        name = "project_alerts"
        snapshot = self._collect(only_reports=frozenset({name}))
        private = self.cache / f"{name}.json"
        public = self.cache / "dashboard.json"
        record = read_snapshot(private)
        current = {
            "kind": "rfc",
            "page_id": 11,
            "title": "Game",
            "url": "https://zh.wikipedia.org/wiki/Game",
            "discussion_url": None,
        }
        closed = {
            **current,
            "kind": "merge",
            "result": "completed",
            "closed_at": self.clock.isoformat(),
            "source_url": "https://zh.wikipedia.org/w/index.php?oldid=11",
            "source_revision_id": 11,
        }
        old = {
            "items": [dict(current, kind=k) for k in ("ftc", "gtc")],
            "closed_items": [dict(closed, kind="ftrc")],
        }
        old["items"].append(current)
        old["closed_items"].append(closed)
        assert not valid_report_data(name, old, 1)
        save_snapshot(private, {**record, "data": old})
        save_snapshot(public, {**snapshot, name: old})
        original = private.read_bytes(), public.read_bytes()
        kept = {"items": [current], "closed_items": [closed]}
        assert read_report_cache(private, name, 1, self.clock)["data"] == kept
        assert read_dashboard(public)[name] == kept
        assert (private.read_bytes(), public.read_bytes()) == original
        for bad in (
            [{**current, "kind": "unknown"}],
            [{**current, "kind": []}],
            [old["items"][0]] * 10_001,
        ):
            with self.subTest(count=len(bad)):
                save_snapshot(private, {**record, "data": {"items": bad}})
                assert read_report_cache(private, name, 1, self.clock) is None

    def test_project_alert_evidence_uses_both_saved_readers(self) -> None:
        """Retain differing discussions, precision and known zeroes."""
        name = "project_alerts"
        title_url = "https://zh.wikipedia.org/wiki/"
        afd = {
            "kind": "afd",
            "page_id": 11,
            "title": "Game",
            "url": title_url + "Game",
            "discussion_url": f"{title_url}Wikipedia:AFD/2026/10/17#Game",
            "discussion_kind": "discussion",
            "started_at": "2026-10-17T14:35:00Z",
            "nominator": "Editor",
            "source_url": "https://zh.wikipedia.org/w/index.php?oldid=10",
            "source_revision_id": 10,
            "participant_count": 0,
            "delete_count": 0,
            "keep_count": 0,
        }
        another = {
            **afd,
            "discussion_url": f"{title_url}Wikipedia:AFD/2026/10/18#Game",
            "source_url": "https://zh.wikipedia.org/w/index.php?oldid=11",
            "source_revision_id": 11,
            "opening_kind": None,
            "started_at": None,
            "started_on": "2026-10-18",
            "participant_count": None,
            "delete_count": None,
            "keep_count": None,
        }
        split = {
            "kind": "split",
            "page_id": 11,
            "title": "Game",
            "url": title_url + "Game",
            "discussion_url": title_url + "Talk:Game",
            "discussion_kind": "talk",
            "started_on": "2026-10",
            "reason": "Separate the series from the first game",
            "targets": [
                {
                    "title": "Game series",
                    "url": title_url + "Game_series",
                    "direction": "to",
                }
            ],
        }
        tagged = {
            "kind": "speedy",
            "page_id": 11,
            "title": "Game",
            "url": title_url + "Game",
            "discussion_url": None,
            "opening_kind": "tag",
            "started_at": "2026-10-18T15:00:00Z",
            "nominator": "Tagging editor",
            "source_url": "https://zh.wikipedia.org/w/index.php?oldid=12",
            "source_revision_id": 12,
        }
        data = {"items": [afd, another, split, tagged]}
        self.alerts.return_value = data
        snapshot = self._collect(only_reports=frozenset({name}))
        private = self.cache / f"{name}.json"
        public = self.cache / "dashboard.json"
        save_snapshot(public, snapshot)
        assert read_report_cache(private, name, 1, self.clock)["data"] == data
        assert read_dashboard(public)[name] == data

        legacy = {
            key: afd[key]
            for key in ("kind", "page_id", "title", "url", "discussion_url")
        }
        invalid_rows = (
            [{**afd, "started_on": "2026-10-17"}],
            [{**afd, "started_at": "2026-10-17T14:35:00+08:00"}],
            [{**split, "started_on": "2026-10-32"}],
            [{**split, "started_on": "2026-00"}],
            [{**tagged, "opening_kind": "proposal"}],
            [{**tagged, "started_at": None}],
            [{**tagged, "source_url": None, "source_revision_id": None}],
            [{**afd, "discussion_url": None}],
            [{**afd, "source_revision_id": None}],
            [{**afd, "source_url": "https://example.org/wiki/Game"}],
            [{**afd, "participant_count": False}],
            [{**afd, "delete_count": 1}],
            [{**afd, "keep_count": -1}],
            [{**afd, "nominator": "Invalid\naccount"}],
            [
                {
                    **split,
                    "targets": [{**split["targets"][0], "direction": "up"}],
                }
            ],
            [afd, legacy],
            [legacy, afd],
            [afd, afd],
        )
        for rows in invalid_rows:
            with self.subTest(rows=rows):
                invalid = {"items": rows}
                record = read_snapshot(private)
                record["data"] = invalid
                save_snapshot(private, record)
                assert read_report_cache(private, name, 1, self.clock) is None
                save_snapshot(public, {**snapshot, name: invalid})
                with self.assertRaisesRegex(
                    ValueError, "Invalid saved dashboard"
                ):
                    read_dashboard(public)

    def test_signed_merge_cases_can_share_a_discussion_link(self) -> None:
        """Distinguish two signed proposals on the same monthly page."""
        name = "project_alerts"
        wiki = "https://zh.wikipedia.org/wiki/"
        first = {
            "kind": "merge",
            "page_id": 11,
            "title": "Game",
            "url": wiki + "Game",
            "discussion_url": wiki + "Wikipedia:合併條目#2026年10月",
            "discussion_kind": "discussion",
            "case_id": "a" * 64,
            "started_at": "2026-10-17T14:35:00Z",
            "nominator": "First editor",
            "source_url": "https://zh.wikipedia.org/w/index.php?oldid=10",
            "source_revision_id": 10,
            "targets": [
                {"title": "Series", "url": wiki + "Series", "direction": "to"},
            ],
        }
        second = {
            **first,
            "case_id": "b" * 64,
            "started_at": "2026-10-18T15:15:00Z",
            "nominator": "Second editor",
            "targets": [
                {
                    "title": "Sequel",
                    "url": wiki + "Sequel",
                    "direction": "from",
                },
            ],
        }
        legacy = {
            key: value for key, value in first.items() if key != "case_id"
        }
        assert valid_report_data(name, {"items": [first, second]}, 1)
        assert valid_report_data(name, {"items": [legacy]}, 1)
        for rows in (
            [first, {**second, "case_id": first["case_id"]}],
            [legacy, legacy],
            [first, legacy],
            [legacy, first],
            [first, {**legacy, "discussion_kind": None}],
            [{**first, "case_id": "A" * 64}],
            [{**first, "kind": "move"}],
            [{**first, "discussion_kind": "talk"}],
            [{**first, "opening_kind": "tag"}],
            [{**first, "started_at": None}],
            [{**first, "nominator": None}],
            [{**first, "targets": []}],
            [{**first, "source_url": None, "source_revision_id": None}],
        ):
            with self.subTest(rows=rows):
                assert not valid_report_data(name, {"items": rows}, 1)

    def test_game_labels_cover_report_titles_and_skip_cached_pass(
        self,
    ) -> None:
        """Reuse saved reports without conversion requests."""
        talk = "https://zh.wikipedia.org/wiki/Talk:Game#Question"
        self.discussions.return_value = [
            {
                "title": "-{Question}-",
                "title_variants": {"zh": "Question"},
                "extract_variants": {"zh": None},
                "url": talk,
                "review_url": talk,
                "review_type": "discussion",
                "started_at": self.clock.isoformat(),
                "participant_count": 1,
            }
        ]
        self.collectors["featured"].return_value = [
            {
                "title": "火焰之纹章",
                "url": "https://zh.wikipedia.org/wiki/Fire_Emblem",
                "date": "2026-10-17",
            },
        ]
        snapshot = self._collect()
        assert validate_dashboard_snapshot(snapshot)
        self.game_titles.assert_called_once()
        assert set(self.game_titles.call_args.args[1]) == {
            "Game",
            "火焰之纹章",
        }
        assert self.game_titles.call_args.kwargs["path"] == (
            self.cache / "game-title-conversions.parquet"
        )
        self.game_titles.reset_mock()
        self._collect(dt.timedelta(minutes=10))
        self.game_titles.assert_not_called()

    def test_optional_label_failure_preserves_completed_reports(self) -> None:
        """Retain reports when the optional label source fails."""
        self.game_titles.side_effect = RuntimeError("optional source offline")
        with self.assertLogs("tasks.website.collect", level="ERROR"):
            snapshot = self._collect()
        assert validate_dashboard_snapshot(snapshot)
        assert all(
            not report["failed"] for report in snapshot["reports"].values()
        )

    def test_dyk_projection_requires_its_explicit_estimate_basis(self) -> None:
        """Retain today's and later queue estimates with their basis."""
        self.forecasts["dyk"].return_value = [
            {
                "title": "Game",
                "url": "https://zh.wikipedia.org/wiki/Game",
                "date": day,
                "date_kind": "estimated",
                "scheduled_at": f"{day}T20:00:00+00:00",
                "schedule_basis": "source-order-cadence-estimate",
            }
            for day in ("2026-10-18", "2026-10-19", "2026-10-22")
        ]
        snapshot = self._collect()
        assert validate_dashboard_snapshot(snapshot)
        assert snapshot["homepage"]["dyk"] == []
        saved = read_snapshot(self.cache / "dyk.json")["data"]
        for actual, expected in zip(
            saved["homepage_forecasts"]["dyk"],
            self.forecasts["dyk"].return_value,
            strict=True,
        ):
            assert {key: actual[key] for key in expected} == expected
        invalid = deepcopy(saved)
        invalid["homepage_forecasts"]["dyk"][0]["date"] = "2026-10-17"
        assert not valid_report_data("dyk", invalid, 100)
        invalid = deepcopy(saved)
        del invalid["homepage_forecasts"]["dyk"][0]["schedule_basis"]
        assert not valid_report_data("dyk", invalid, 100)

    def test_public_validation_reuses_complete_report_contracts(self) -> None:
        """Accept empty successful reports and reject damaged data."""
        snapshot = self._collect()
        assert validate_dashboard_snapshot(snapshot)
        previous = deepcopy(snapshot)
        del previous["collection"]
        assert validate_dashboard_snapshot(previous)
        for path, invalid in (
            (("schema",), True),
            (("period", "start"), "2026-02-30"),
            (("reports", "recognized", "refresh_interval_seconds"), True),
            (("reports", "recognized", "refresh_interval_seconds"), 10**1000),
            (("reports", "recognized", "last_success_at"), "not a date"),
            (("homepage", "upcoming"), [{}]),
            (("pageviews", "date"), "2026-10-18"),
            (("sources",), [{"label": "bad", "url": "javascript:bad"}]),
            (("errors",), [{}]),
            (("collection", "attempted"), True),
            (("collection", "failed"), -1),
            (("collection", "failed"), len(REPORT_KEYS) + 1),
            (("collection",), None),
        ):
            with self.subTest(path=path):
                damaged = deepcopy(snapshot)
                target = damaged
                for field in path[:-1]:
                    target = target[field]
                target[path[-1]] = invalid
                assert not validate_dashboard_snapshot(damaged)

    def test_cached_failure_does_not_become_a_new_failed_attempt(self) -> None:
        """Retain old source errors while reporting a no-work pass."""
        self.collectors["good"].side_effect = RuntimeError("source offline")
        with self.assertLogs("tasks.website.collect", level="ERROR"):
            failed = self._collect()
        assert failed["collection"] == {
            "attempted": len(REPORT_KEYS),
            "failed": 1,
        }
        self.membership.reset_mock()
        cached = self._collect(dt.timedelta(minutes=12))
        self.membership.assert_not_called()
        assert cached["collection"] == {"attempted": 0, "failed": 0}
        assert cached["errors"] == failed["errors"]
        assert cached["reports"]["recognized"]["failed"]
        assert validate_dashboard_snapshot(cached)

    def test_public_validation_preserves_fallbacks(self) -> None:
        """Keep null failures and older successful data valid."""
        self.membership.side_effect = RuntimeError("offline")
        with self.assertLogs("tasks.website.collect", level="ERROR"):
            unavailable = self._collect()
        assert validate_dashboard_snapshot(unavailable)
        self.membership.side_effect = None
        current = self._collect(dt.timedelta(hours=1))
        assert validate_dashboard_snapshot(current)
        self.popularity.side_effect = RuntimeError("offline")
        with self.assertLogs("tasks.website.collect", level="ERROR"):
            fallback = self._collect(dt.timedelta(days=30))
        assert validate_dashboard_snapshot(fallback)
        assert fallback["pageviews"] == current["pageviews"]

    def test_introductions_are_shared_across_all_homepage_reports(
        self,
    ) -> None:
        """Reuse one title request across sections and restarts."""
        self.reader.summary.return_value = "第一句。第二句。"
        self.membership.return_value = pl.DataFrame({
            "page_id": [11],
            "page_revision": [101],
            "page_touched": [self.clock],
            "page_deleted": [0],
            "page_is_redirect": [0],
            "full_title": ["Game"],
            "page_namespace": [0],
            "pa_class": ["C"],
            "pa_importance": ["Low"],
        })
        article = {
            "title": "Game",
            "url": "https://zh.wikipedia.org/wiki/Game",
            "date": self.clock.date().isoformat(),
        }
        self.forecasts["dyk"].return_value = [
            {
                **article,
                "date": "2026-10-20",
                "date_kind": "estimated",
                "scheduled_at": "2026-10-20T03:00:00Z",
                "schedule_basis": "source-order-cadence-estimate",
            },
        ]
        for key, collector in self.collectors.items():
            collector.return_value = [
                {
                    **article,
                    **(
                        {
                            "date": "2026-10-20",
                            "date_kind": "scheduled",
                            "kind": "fa",
                        }
                        if key == "upcoming"
                        else {"date_kind": "appearance"}
                        if key == "news"
                        else {}
                    ),
                },
            ]
        self.article_history.return_value = pl.DataFrame({
            "page_id": [11],
            "title": ["Game"],
            "kind": ["news"],
            "date": [self.clock.date()],
        })
        self.popularity.return_value["items"] = [
            {
                "title": "Game",
                "url": article["url"],
                "views": 0,
                "rank": 1,
                "site_rank": 6,
            },
        ]
        first = self._collect()
        for rows in first["homepage"].values():
            assert rows[0]["extract"] == "第一句。第二句。"
            assert rows[0]["assessment_class"] == "C"
            assert rows[0]["assessment_importance"] == "Low"
        forecasts = dashboard_forecasts(first)["homepage"]
        assert forecasts["upcoming"][0]["date_kind"] == "scheduled"
        assert forecasts["dyk"][0]["date_kind"] == "estimated"
        for section in ("upcoming", "dyk"):
            assert forecasts[section][0]["extract"] == "第一句。第二句。"
            assert forecasts[section][0]["extract_hant"] == "第一句。第二句。"
        assert first["pageviews"]["items"][0]["views"] == 0
        assert first["pageviews"]["items"][0]["extract"] == "第一句。第二句。"
        assert self.reader.summary.call_args_list == [
            call("Game", variant, 11, 101)
            for variant in ("zh", "zh-hans", "zh-hant", "zh-tw", "zh-hk")
        ]
        self.reader.summary.reset_mock()
        repeated = self._collect(dt.timedelta(hours=23))
        assert repeated["homepage"] == first["homepage"]
        self.reader.summary.assert_not_called()
        self.reader.summary.side_effect = OSError("summary offline")
        refreshed = self._collect(dt.timedelta(hours=24))
        assert (
            refreshed["pageviews"]["items"][0]["extract"] == "第一句。第二句。"
        )
        assert not refreshed["reports"]["pageviews"]["failed"]
        self.reader.summary.assert_not_called()

    def test_ended_displays_survive_the_history_window_and_restart(
        self,
    ) -> None:
        """Keep ITN and OTD appearances through empty refreshes."""
        day = self.clock.date()
        article = {
            "title": "Game",
            "url": "https://zh.wikipedia.org/wiki/Game",
            "date": day.isoformat(),
        }
        self.collectors["news"].return_value = [
            {
                **article,
                "date_kind": "appearance",
                "appeared_at": "2026-10-18T03:00:00Z",
                "source_title": "Template:Itn/Recentdeaths",
                "source_revision": 123,
            },
        ]
        self.collectors["history"].return_value = [article]
        reports = frozenset({"news_history"})
        first = self._collect(days=1, only_reports=reports)
        (display,) = first["homepage"]["news"]
        assert display["source_title"] == "Template:Itn/Recentdeaths"
        assert display["source_revision"] == 123
        self.collectors["news"].return_value = [
            {
                **display,
                "appeared_at": "2026-10-18T05:00:00Z",
                "source_revision": 125,
            }
        ]
        repeated = self._collect(
            dt.timedelta(minutes=15), days=1, only_reports=reports
        )
        assert repeated["homepage"]["news"] == [display]
        self.collectors["news"].return_value = []
        self.collectors["history"].return_value = []
        later = dt.timedelta(days=2)
        refreshed = self._collect(later, days=1, only_reports=reports)
        assert self.collectors["news"].call_args.args[0] == day + dt.timedelta(
            days=1,
        )
        assert refreshed["homepage"] == first["homepage"]
        assert validate_dashboard_snapshot(refreshed)
        self.reader.reset_mock()
        restarted = self._collect(later, days=1, only_reports=frozenset())
        self.reader.history.assert_not_called()
        assert restarted["homepage"] == first["homepage"]

    def test_news_rebuild_preserves_retained_anniversaries(self) -> None:
        """Reread ITN while keeping verified anniversary history."""
        day = self.clock.date()
        article = {
            "title": "Game",
            "url": "https://zh.wikipedia.org/wiki/Game",
            "date": day.isoformat(),
        }
        self.collectors["history"].return_value = [article]
        self.collectors["news"].return_value = [
            {
                **article,
                "title": "Rockstar Games",
                "url": "https://zh.wikipedia.org/wiki/Rockstar_Games",
            },
        ]
        reports = frozenset({"news_history"})
        first = self._collect(days=1, only_reports=reports)
        path = self.cache / "news_history.json"
        record = read_snapshot(path)
        old_id = hashlib.sha256(b"prior news and history contract").hexdigest()
        record.update(config_id=old_id, attempt_config_id=old_id)
        self.collectors["history"].return_value = []
        self.collectors["news"].return_value = []
        history_start = day + dt.timedelta(days=1)
        news_start = day + dt.timedelta(days=2)
        for contract in ("displayed-bold-subjects:1", "displayed-bold-news:2"):
            with self.subTest(contract=contract):
                record["data"]["subject_contract"] = contract
                save_snapshot(path, record)
                refreshed = self._collect(
                    dt.timedelta(days=2),
                    days=1,
                    only_reports=reports,
                )
                assert (
                    refreshed["homepage"]["history"]
                    == first["homepage"]["history"]
                )
                assert refreshed["homepage"]["news"] == []
                assert (
                    self.collectors["history"].call_args.args[0]
                    == history_start
                )
                assert self.collectors["news"].call_args.args[0] == news_start

    def test_restart_reuses_every_report_without_constructing_clients(
        self,
    ) -> None:
        """Reuse current reports without source reads."""
        first = self._collect()
        assert first["schema"] == 2
        assert "quality" not in first
        assert first["homepage"]["dyk"] == []
        self.site.reset_mock()
        self.membership.reset_mock()
        repeated = self._collect(dt.timedelta(minutes=12))
        self.site.assert_not_called()
        self.membership.assert_not_called()
        assert repeated["reports"] == first["reports"]
        assert repeated["pageviews"] == first["pageviews"]
        assert all(
            (
                self.cache
                / (
                    f"{name}.parquet"
                    if name == "consistency"
                    else f"{name}.json"
                )
            ).is_file()
            for name in REPORT_KEYS
            if name != "consistency"
        )
        generation = self.cache / "consistency.parquet"
        assert generation is not None
        assert generation.is_file()

    def test_newsletter_observes_exact_article_project_memberships(
        self,
    ) -> None:
        """Read article projects only while the newsletter is due."""
        projects = ("虚构角色", "传记", "公司", "音乐")
        self.page_projects.return_value = pl.DataFrame({
            "page_id": [11, 11, 11, 11, 22, 999],
            "project": [*projects, "公司", "音樂"],
        })
        self._collect()
        self.membership.assert_called_once_with(self.reader.site, "电子游戏")
        self.page_projects.assert_called_once()
        site, scope_project, names = self.page_projects.call_args.args
        assert site is self.reader.site
        assert scope_project == "电子游戏"
        assert set(projects).issubset(names)
        assert "音樂" in names
        observed = self.newsletter.call_args.kwargs["dyk_projects"]
        assert observed.sort("project").to_dicts() == [
            {"full_title": "Game", "project": project}
            for project in sorted(projects)
        ]
        self.membership.reset_mock()
        self.page_projects.reset_mock()
        self.newsletter.reset_mock()
        repeated = self._collect(dt.timedelta(minutes=12))
        assert repeated["newsletter"] is None
        assert self._newsletter_facts() == self.newsletter.return_value
        self.membership.assert_not_called()
        self.page_projects.assert_not_called()
        self.newsletter.assert_not_called()
        self._collect(dt.timedelta(hours=1))
        self.membership.assert_called_once_with(self.reader.site, "电子游戏")
        self.page_projects.assert_not_called()
        self.newsletter.assert_not_called()

    def test_newsletter_project_failure_preserves_complete_observation(
        self,
    ) -> None:
        """Keep saved facts when a topic project read fails."""
        first = self._collect()
        observation = self.cache / "data/observations/current.json"
        original = observation.read_bytes()
        self.page_projects.side_effect = RuntimeError(
            "topic project unavailable",
        )
        with self.assertLogs("tasks.website.collect", level="ERROR"):
            failed = self._collect(dt.timedelta(days=1))
        assert failed["newsletter"] is None
        assert self._newsletter_facts() == self.newsletter.return_value
        assert failed["reports"]["newsletter"]["failed"] is True
        assert (
            failed["reports"]["newsletter"]["last_success_at"]
            == first["reports"]["newsletter"]["last_success_at"]
        )
        assert observation.read_bytes() == original
        assert self.newsletter.call_count == 1


class TestDashboardCapture(DashboardFixture):
    """Reconcile live reports from one selected observation."""

    def _game_ranking(self) -> dict[str, object]:
        """Return a saved ranking with one verified introduction."""
        self.popularity.return_value["items"] = [
            {
                "title": "Game",
                "url": "https://zh.wikipedia.org/wiki/Game",
                "views": 1234,
                "rank": 1,
                "site_rank": 6,
            },
        ]
        self.reader.summary.return_value = "旧介绍。"
        first = self._collect(only_reports=frozenset({"pageviews"}))
        assert first["pageviews"]["items"][0]["extract"] == "旧介绍。"
        self.reader.summary.reset_mock()
        return first

    def test_upgrade_daily_ranking_on_next_hourly_run(self) -> None:
        """Honor daily eligibility across a comparison upgrade."""
        first = self._game_ranking()
        path = self.cache / "pageviews.json"
        record = read_snapshot(path)
        record.update(config_id="0" * 64, attempt_config_id="0" * 64)
        save_snapshot(path, record)
        self.popularity.return_value["previous_month"] = "2026-09"
        self.popularity.return_value["items"][0].update(
            monthly={"date": "2026-09", "views": 3333, "site_rank": 333},
            yearly={"date": "2025", "views": 9999, "site_rank": 222},
        )
        reports = frozenset({"pageviews"})
        updated = self._collect(dt.timedelta(hours=7), only_reports=reports)
        assert updated["pageviews"]["date"] == first["pageviews"]["date"]
        assert self.popularity.call_args.kwargs["latest"] == dt.date(
            2026, 10, 17
        )
        assert validate_dashboard_snapshot(updated)
        assert len(updated["sources"]) == 3
        saved = self._collect(dt.timedelta(hours=8), only_reports=reports)
        assert saved["pageviews"] == updated["pageviews"]
        assert saved["reports"]["pageviews"] == updated["reports"]["pageviews"]
        assert self.popularity.call_count == 2
        saved["pageviews"]["previous_month"] = "2026-08"
        saved["pageviews"]["items"][0]["monthly"]["date"] = "2026-08"
        assert not validate_dashboard_snapshot(saved)

    def test_midnight_keeps_current_empty_or_migrated_rankings(self) -> None:
        """Keep the traffic clock when the project boundary advances."""
        self.clock = dt.datetime(2026, 11, 29, 19, 5, tzinfo=dt.UTC)
        reports = frozenset({"pageviews"})
        cache = self.cache
        for migrated in (False, True):
            with self.subTest(migrated=migrated):
                self.cache = cache / str(migrated)
                self.popularity.return_value = self._pageviews()
                if migrated:
                    self.popularity.return_value["previous_month"] = "2026-10"
                    first = self._game_ranking()
                else:
                    first = self._collect(only_reports=reports)
                self.popularity.reset_mock()
                current = self._collect(
                    dt.timedelta(hours=5), only_reports=reports
                )
                self.popularity.assert_not_called()
                assert current["pageviews"] == first["pageviews"]
                before = first["reports"]["pageviews"]
                after = current["reports"]["pageviews"]
                assert after["config_id"] != before["config_id"]
                assert after["last_success_at"] == before["last_success_at"]

    def test_current_ranking_refreshes_introductions_after_edits(self) -> None:
        """Keep daily counts and retry only unverified variants."""
        reports = frozenset({"pageviews"})
        first = self._game_ranking()
        self.membership.return_value = (
            self.membership.return_value.with_columns(
                page_revision=pl.lit(103, dtype=pl.Int64),
            )
        )
        self.reader.summary.side_effect = [
            "新介紹。",
            "新介绍。",
            OSError("offline"),
            "新介紹。",
            "新介紹。",
        ]
        with self.assertLogs("data.caching.extracts", level="WARNING"):
            current = self._collect(
                dt.timedelta(hours=1), only_reports=reports
            )
        [card] = current["pageviews"]["items"]
        assert card["extract"] == "新介绍。"
        assert card["extract_hant"] is None
        assert card["views"] == 1234
        assert current["pageviews"]["date"] == first["pageviews"]["date"]
        assert current["reports"]["pageviews"] == first["reports"]["pageviews"]
        assert current["collection"] == {"attempted": 0, "failed": 0}
        assert self.reader.summary.call_args_list == [
            call("Game", variant, 11, 103)
            for variant in ("zh", "zh-hans", "zh-hant", "zh-tw", "zh-hk")
        ]
        self.reader.summary.reset_mock()
        self.reader.summary.side_effect = None
        self.reader.summary.return_value = "新介紹。"
        self._collect(dt.timedelta(hours=1), only_reports=reports)
        saved = self._collect(dt.timedelta(hours=2), only_reports=frozenset())
        assert saved["pageviews"] == current["pageviews"]
        self.reader.summary.assert_not_called()
        complete = self._collect(dt.timedelta(hours=2), only_reports=reports)
        assert complete["pageviews"]["items"][0]["extract_hant"] == "新介紹。"
        self.reader.summary.assert_called_once_with("Game", "zh-hant", 11, 103)
        self.membership.return_value = (
            self.membership.return_value.with_columns(
                page_deleted=pl.lit(1, dtype=pl.Int64),
            )
        )
        hidden = self._collect(dt.timedelta(hours=3), only_reports=reports)
        assert hidden["pageviews"]["items"][0]["extract"] is None
        assert hidden["pageviews"]["items"][0]["extract_hant"] is None
        self.reader.summary.assert_called_once()
        self.popularity.assert_called_once()

    def test_dashboard_publishes_current_ranking_text_between_hours(
        self,
    ) -> None:
        """Bind a saved ranking to each quarter's visible head."""
        self.cache /= "data/parsed"
        output = self.cache / "dashboard.json"
        first = self._game_ranking()
        ranking = self.cache / "pageviews.json"
        original = ranking.read_bytes()
        self._collect(dt.timedelta(minutes=15), only_reports=LIVE_REPORTS)
        self.reader.summary.assert_not_called()
        self.membership.return_value = (
            self.membership.return_value.with_columns(
                page_title=pl.col("full_title"),
                page_revision=pl.lit(103, dtype=pl.Int64),
            )
        )
        self.reader.summary.return_value = "新导语。"
        elapsed = dt.timedelta(minutes=30)
        cycle = self.clock + elapsed
        with patch("data.caching.extracts._MAX_REQUESTS", 1):
            self._collect(elapsed, only_reports=LIVE_REPORTS)
        self.reader.summary.assert_called_once_with("Game", "zh", 11, 103)
        assert ranking.read_bytes() == original
        saved = self._collect(elapsed, only_reports=frozenset())
        assert saved["pageviews"] == first["pageviews"]
        with (
            patch.object(website, "DEFAULT_OUTPUT", output),
            patch.object(website, "collection_run"),
            patch.object(website, "collect_dashboard", return_value=saved),
            patch.object(
                website.project_base, "observed_at", return_value=cycle
            ),
            patch.object(
                website.project_base,
                "project_members",
                return_value=(cycle, self.membership.return_value),
            ),
        ):
            website.publish(cycle)
        published = read_dashboard(output)
        assert published["updated_at"] == cycle.isoformat()
        assert (
            published["reports"]["pageviews"] == first["reports"]["pageviews"]
        )
        [card] = published["pageviews"]["items"]
        assert card["extract_zh"] == "新导语。"
        assert card["extract"] is None
        assert card["views"] == 1234
        assert "旧介绍" not in output.read_text()
        self.popularity.assert_called_once()

    def test_live_pass_prioritizes_empty_ranked_original(self) -> None:
        """Complete a saved candidate before fetching optional text."""
        runtime = self.cache
        self.cache /= "data/parsed"
        title = "酒鬼女神的酒诡"
        members = self.membership.return_value.with_columns(
            page_namespace=pl.lit(0),
            full_title=pl.Series(["Game", title]),
            page_title=pl.Series(["Game", title]),
        )
        self.membership.return_value = members
        self.popularity.return_value["items"] = [
            {
                "title": title,
                "url": f"https://zh.wikipedia.org/wiki/{title}",
                "views": 1234,
                "rank": 1,
                "site_rank": 6,
            }
        ]
        self.collectors["good"].return_value = [
            {
                "title": "Game",
                "url": "https://zh.wikipedia.org/wiki/Game",
                "date": self.clock.date().isoformat(),
            }
        ]
        first = self._collect(only_reports=frozenset({"pageviews"}))
        assert first["pageviews"]["items"][0]["extract_zh"] is None
        ranking = self.cache / "pageviews.json"
        original = ranking.read_bytes()
        self.reader.summary.reset_mock()
        self.reader.summary.return_value = "恢复的导语。"
        elapsed = dt.timedelta(minutes=15)
        cycle = self.clock + elapsed
        with (
            patch.object(
                website.project_base,
                "project_members",
                return_value=(cycle, members),
            ),
            patch("data.caching.extracts._MAX_REQUESTS", 1),
        ):
            assert (
                ranking_cards(runtime, first, cycle=cycle, observed=cycle)
                is None
            )
            self._collect(elapsed, only_reports=LIVE_REPORTS)
            ready = ranking_cards(runtime, first, cycle=cycle, observed=cycle)
        assert ready
        assert ready[0]["extract_zh"] == "恢复的导语。"
        assert ready[0]["extract"] is None
        self.reader.summary.assert_called_once_with(title, "zh", 22, 102)
        assert ranking.read_bytes() == original
        self.popularity.assert_called_once()

    def test_pending_ranking_retains_only_reverified_observations(
        self,
    ) -> None:
        """Wait for all leads while keeping traffic and news dates."""
        self.cache /= "data/parsed"
        output = self.cache / "dashboard.json"
        self.popularity.return_value = self._pageviews(age=2)
        previous = self._game_ranking()
        save_snapshot(output, previous)
        elapsed = dt.timedelta(minutes=15)
        cycle = self.clock + elapsed
        candidate = self._collect(elapsed, only_reports=LIVE_REPORTS)
        incoming = self._pageviews()
        incoming["items"] = [
            *previous["pageviews"]["items"],
            {
                "title": "Next",
                "url": "https://zh.wikipedia.org/wiki/Next",
                "rank": 2,
                "views": 900,
            },
        ]
        candidate["pageviews"] = incoming
        candidate["reports"]["pageviews"].update(
            last_success_at=cycle.isoformat(),
            last_attempt_at=cycle.isoformat(),
            source_config_id="a" * 64,
        )
        for source in candidate["sources"]:
            if source["url"] == previous["pageviews"]["source_url"]:
                source["url"] = incoming["source_url"]
        members = self.membership.return_value.with_columns(
            page_title=pl.col("full_title"),
        )
        with (
            patch.object(website, "DEFAULT_OUTPUT", output),
            patch.object(website, "collection_run"),
            patch.object(
                website,
                "collect_dashboard",
                side_effect=lambda *_a, **_kw: deepcopy(candidate),
            ),
            patch.object(
                website.project_base, "observed_at", return_value=cycle
            ),
            patch.object(
                website.project_base,
                "project_members",
                return_value=(cycle, members),
            ) as selected,
            self.assertLogs("runtime.reporting.website", level="WARNING"),
        ):
            website.publish(cycle)
            retained = read_dashboard(output)
            assert retained["updated_at"] == cycle.isoformat()
            assert retained["pageviews"] == previous["pageviews"]
            report = retained["reports"]["pageviews"]
            assert report["last_attempt_at"] == cycle.isoformat()
            for field in ("last_success_at", "source_config_id"):
                assert report[field] == previous["reports"]["pageviews"][field]
            assert previous["sources"][0] in retained["sources"]
            assert incoming["source_url"] not in output.read_text()

            # A new revision makes even the previous ranking incomplete.
            selected.return_value = (
                cycle,
                members.with_columns(
                    page_revision=pl.lit(103, dtype=pl.Int64)
                ),
            )
            website.publish(cycle)
            unavailable = read_dashboard(output)
            assert unavailable["pageviews"] is None
            assert (
                unavailable["reports"]["pageviews"]["last_success_at"] is None
            )
            assert (
                unavailable["reports"]["pageviews"]["source_config_id"] is None
            )
            assert previous["sources"][0] not in unavailable["sources"]
            assert incoming["source_url"] not in output.read_text()
            assert "旧介绍" not in output.read_text()

    def test_saved_ranking_switches_only_after_introductions(
        self,
    ) -> None:
        """No concurrent reader sees an empty intermediate ranking."""
        reports = frozenset({"pageviews"})
        first = self._game_ranking()
        with patch("tasks.website.collect.save_report_cache") as save:
            self._collect(dt.timedelta(hours=1), only_reports=reports)
            save.assert_not_called()
        self.reader.summary.assert_not_called()
        self.membership.return_value = (
            self.membership.return_value.with_columns(
                page_revision=pl.lit(103, dtype=pl.Int64),
            )
        )
        observed = []

        def read(*_: object) -> str:
            """Return new text while inspecting the saved ranking."""
            observed.append(read_snapshot(self.cache / "pageviews.json"))
            return "新介绍。"

        self.reader.summary.side_effect = read
        with patch(
            "tasks.website.collect.save_report_cache", wraps=save_report_cache
        ) as save:
            self._collect(dt.timedelta(hours=2), only_reports=reports)
        save.assert_called_once()
        assert [row["data"] for row in observed] == [first["pageviews"]] * 5
        saved = self._collect(dt.timedelta(hours=2), only_reports=frozenset())
        assert saved["pageviews"]["items"][0]["extract"] == "新介绍。"
        assert saved["reports"]["pageviews"] == first["reports"]["pageviews"]
        current = self._collect(dt.timedelta(hours=3), only_reports=reports)
        assert current["pageviews"]["items"][0]["extract"] == "新介绍。"
        self.membership.return_value = (
            self.membership.return_value.with_columns(
                page_deleted=pl.lit(1, dtype=pl.Int64),
            )
        )
        with (
            patch(
                "tasks.website.collect.ExtractCache.enrich",
                side_effect=ValueError("failed refresh"),
            ),
            self.assertLogs("tasks.website.collect", level="ERROR"),
        ):
            self._collect(dt.timedelta(hours=4), only_reports=reports)
        hidden = self._collect(dt.timedelta(hours=4), only_reports=frozenset())
        assert hidden["pageviews"]["items"][0]["extract"] is None
        assert hidden["reports"]["pageviews"] == first["reports"]["pageviews"]
        assert self.reader.summary.call_count == 5
        self.popularity.assert_called_once()

    def test_new_review_waits_for_its_original_across_restarts(self) -> None:
        """Retain completed cards through a deadline and failed read."""
        self.membership.return_value = (
            self.membership.return_value.with_columns(
                full_title=pl.Series(["Game", "New"]),
                page_namespace=pl.lit(0, dtype=pl.Int64),
            )
        )
        rows = [
            {
                "title": title,
                "url": f"https://zh.wikipedia.org/wiki/{title}",
                "review_type": "dykc",
                "review_url": f"https://zh.wikipedia.org/wiki/Wikipedia:DYK#{title}",
                "started_at": None,
            }
            for title in ("Game", "New")
        ]
        reports = frozenset({"reviews"})
        self.reviews.return_value = {"items": rows[:1]}
        self.reader.summary.return_value = "旧介绍。"
        first = self._collect(only_reports=reports)
        [original] = first["reviews"]["items"]
        self.reviews.return_value = {"items": rows}
        self.reader.summary.reset_mock()
        with patch("data.caching.extracts._MAX_REQUESTS", 0):
            deferred = self._collect(
                dt.timedelta(minutes=15), only_reports=reports
            )
        self.reader.summary.assert_not_called()
        saved = self._collect(
            dt.timedelta(minutes=16), only_reports=frozenset()
        )
        assert saved["reviews"] == deferred["reviews"]
        assert not saved["reports"]["reviews"]["failed"]
        ready, waiting = saved["reviews"]["items"]
        assert ready == original
        assert waiting["extract_pending"] is True
        assert waiting["extract_zh"] is None
        self.reader.summary.side_effect = TimeoutError
        with self.assertLogs("data.caching.extracts", level="WARNING"):
            failed = self._collect(
                dt.timedelta(minutes=30), only_reports=reports
            )
        assert failed["reviews"] == saved["reviews"]
        self.reader.summary.side_effect = None
        self.reader.summary.return_value = "新介绍。"
        with patch("data.caching.extracts._MAX_REQUESTS", 1):
            done = self._collect(
                dt.timedelta(minutes=45), only_reports=reports
            )
        ready, new = done["reviews"]["items"]
        assert ready == original
        assert "extract_pending" not in new
        assert new["extract_zh"] == "新介绍。"
        assert new["extract"] is None

    def test_introduction_budget_reaches_later_sections(self) -> None:
        """Share original text before collecting additional variants."""
        titles = ["A", "B", "C"]
        self.membership.return_value = pl.DataFrame({
            "page_id": [1, 2, 3],
            "page_revision": [11, 22, 33],
            "page_touched": [self.clock] * 3,
            "page_deleted": [0] * 3,
            "page_is_redirect": [0] * 3,
            "page_namespace": [0] * 3,
            "full_title": titles,
        })
        rows = [
            {
                "title": title,
                "url": f"https://zh.wikipedia.org/wiki/{title}",
                "date": self.clock.date().isoformat(),
            }
            for title in titles
        ]
        self.collectors["good"].return_value = rows[:2]
        self.collectors["dyk"].return_value = rows[2:]
        reports = frozenset({"recognized", "dyk"})
        self.reader.summary.side_effect = [
            OSError("offline"),
            "C.",
            "B.",
        ]
        with (
            patch("data.caching.extracts._MAX_REQUESTS", 3),
            self.assertLogs("data.caching.extracts", level="WARNING"),
        ):
            first = self._collect(only_reports=reports)
        assert self.reader.summary.call_args_list == [
            call("A", "zh", 1, 11),
            call("C", "zh", 3, 33),
            call("B", "zh", 2, 22),
        ]
        assert first["homepage"]["dyk"][0]["extract_zh"] == "C."
        assert first["homepage"]["good"][1]["extract_zh"] == "B."
        assert all(row["extract"] is None for row in first["homepage"]["good"])
        self.reader.summary.reset_mock()
        self.reader.summary.side_effect = None
        self.reader.summary.return_value = "A."
        with patch("data.caching.extracts._MAX_REQUESTS", 5):
            second = self._collect(
                dt.timedelta(minutes=15), only_reports=reports
            )
        assert self.reader.summary.call_count == 5
        assert second["homepage"]["dyk"][0]["extract_zh"] == "C."
        assert [row["extract"] for row in second["homepage"]["good"]] == [
            "A.",
            None,
        ]
        saved = self._collect(
            dt.timedelta(minutes=16), only_reports=frozenset()
        )
        assert saved["homepage"] == second["homepage"]

    def test_interrupted_introduction_does_not_advance_section_time(
        self,
    ) -> None:
        """Resume the same quarter's introductions on restart."""
        self.collectors["good"].return_value = [
            {
                "title": "Game",
                "url": "https://zh.wikipedia.org/wiki/Game",
                "date": self.clock.date().isoformat(),
            }
        ]
        self.reader.summary.return_value = "旧介绍。"
        reports = frozenset({"recognized"})
        old = self._collect(only_reports=reports)
        self.membership.return_value = (
            self.membership.return_value.with_columns(
                page_revision=pl.lit(103, dtype=pl.Int64)
            )
        )
        elapsed = dt.timedelta(minutes=15)
        self.reader.summary.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self._collect(elapsed, only_reports=reports)
        saved = self._collect(elapsed, only_reports=frozenset())
        assert saved["reports"]["recognized"] == old["reports"]["recognized"]
        assert saved["homepage"]["good"][0]["extract"] == "旧介绍。"
        self.reader.summary.side_effect = None
        self.reader.summary.return_value = "新介绍。"
        self._collect(elapsed, only_reports=reports)
        saved = self._collect(elapsed, only_reports=frozenset())
        assert saved["homepage"]["good"][0]["extract"] == "新介绍。"
        assert (
            saved["reports"]["recognized"]["last_success_at"]
            == (self.clock + elapsed).isoformat()
        )

    def test_introduction_yield_and_failed_write_preserve_sections(
        self,
    ) -> None:
        """Resume missing variants after one optional write fails."""
        row = {
            "title": "Game",
            "url": "https://zh.wikipedia.org/wiki/Game",
            "date": self.clock.date().isoformat(),
        }
        self.collectors["good"].return_value = [row]
        self.collectors["dyk"].return_value = [row]
        self.reader.summary.return_value = "新介绍。"
        reports = frozenset({"recognized", "dyk"})

        def save(path: Path, record: dict) -> None:
            """Fail only the completed DYK write.

            Raises:
                OSError: The section write failed.
            """
            if path.name == "dyk.json" and not record["failed"]:
                message = "Full"
                raise OSError(message)
            save_report_cache(path, record)

        with (
            patch("tasks.website.collect.save_report_cache", side_effect=save),
            self.assertLogs("tasks.website.collect", level="ERROR"),
        ):
            first = self._collect(
                only_reports=reports,
                should_yield=lambda: self.reader.summary.call_count >= 2,
            )
        assert first["collection"] == {"attempted": 2, "failed": 1}
        assert first["reports"]["dyk"]["last_success_at"] is None
        assert read_snapshot(self.cache / "dyk.json")["failed"]
        assert self.reader.summary.call_count == 2
        saved = self._collect(only_reports=frozenset())["homepage"]
        assert saved["dyk"] is None
        assert saved["good"][0]["extract"] == "新介绍。"
        assert saved["good"][0]["extract_zh"] == "新介绍。"
        assert saved["good"][0]["extract_hant"] is None
        current = self._collect(dt.timedelta(minutes=15), only_reports=reports)
        assert self.reader.summary.call_count == 5
        for name in ("dyk", "good"):
            assert current["homepage"][name][0]["extract"] == "新介绍。"
            assert current["homepage"][name][0]["extract_zh"] == "新介绍。"

    def test_live_reports_share_exact_capture_and_skip_repeated_pass(
        self,
    ) -> None:
        """Pin retries and timestamps to the Replica clock."""
        capture = self.clock + dt.timedelta(seconds=3, microseconds=91)
        selected = self._patch(
            "tasks.website.collect.membership_observed_at",
            return_value=capture,
        )
        sources = self._patch("tasks.website.collect.observe_review_sources")
        sources.return_value.reviews = {"Talk:Game": 101}
        sources.return_value.discussions = {"Talk:Game": 101}
        args = {
            "only_reports": frozenset({"reviews", "project_alerts"}),
            "source_observed_at": capture,
        }
        first = self._collect(dt.timedelta(minutes=4), **args)
        assert first["updated_at"] == capture.isoformat()
        for report in args["only_reports"]:
            assert (
                first["reports"][report]["last_success_at"]
                == capture.isoformat()
            )
        assert self.reviews.call_args.kwargs["observed"] == {"Talk:Game": 101}
        assert self.reviews.call_args.kwargs["now"] == capture
        assert self.discussions.call_args.kwargs["now"] == capture
        assert self.alerts.call_args.kwargs["now"] == capture
        repeated = self._collect(dt.timedelta(minutes=9), **args)
        assert repeated["collection"] == {"attempted": 0, "failed": 0}
        self.membership.assert_called_once()
        self.reviews.assert_called_once()
        self.alerts.assert_called_once()
        sources.assert_called_once()
        # A new cycle may finish less than 15 minutes after a late one.
        earlier = self.clock + dt.timedelta(minutes=15, seconds=1)
        selected.return_value = earlier
        args["source_observed_at"] = earlier
        current = self._collect(dt.timedelta(minutes=16), **args)
        assert current["updated_at"] == earlier.isoformat()
        assert (
            current["reports"]["reviews"]["last_success_at"]
            == earlier.isoformat()
        )


class TestDashboardRefreshIntervals(DashboardFixture):
    """Refresh due reports while retaining independent observations."""

    def test_consistency_refresh_retains_prior_evidence_on_failure(
        self,
    ) -> None:
        """Refresh every 15 minutes and retain complete results."""
        first = self._collect()
        assert (
            first["reports"]["consistency"]["refresh_interval_seconds"] == 900
        )
        self._collect(dt.timedelta(minutes=14))
        assert self.consistency.call_count == 1
        self.consistency.side_effect = OSError("source unavailable")
        with self.assertLogs("tasks.website.collect", level="ERROR"):
            failed = self._collect(dt.timedelta(hours=1))
        assert failed["consistency"] == first["consistency"]
        assert failed["reports"]["consistency"]["failed"]
        assert (
            failed["reports"]["consistency"]["last_success_at"]
            == first["reports"]["consistency"]["last_success_at"]
        )
        assert validate_dashboard_snapshot(failed)
        self.consistency.side_effect = None
        recovered = self._collect(dt.timedelta(hours=2))
        assert not recovered["reports"]["consistency"]["failed"]
        legacy = deepcopy(first)
        del legacy["consistency"]
        del legacy["reports"]["consistency"]
        assert validate_dashboard_snapshot(legacy)

    def test_interval_changes_refresh_only_the_selected_report(self) -> None:
        """Change popularity without refreshing other reports."""
        first = self._collect()
        self.site.reset_mock()
        second = self._collect(
            dt.timedelta(hours=1),
            refresh_intervals={"pageviews": 7200},
        )
        assert self.site.call_count == 1
        assert self.membership.call_count == 2
        assert self.popularity.call_count == 2
        for key in ("featured", "good", "upcoming", "dyk", "news", "history"):
            assert self.collectors[key].call_count == 2
        for key in REPORT_KEYS:
            if key not in {
                "pageviews",
                "reviews",
                "project_alerts",
                "recognized",
                "dyk",
                "consistency",
                "news_history",
            }:
                assert second["reports"][key] == first["reports"][key]
        assert (
            second["reports"]["pageviews"]["config_id"]
            != first["reports"]["pageviews"]["config_id"]
        )

    def test_reviews_refresh_every_quarter_and_retain_success_on_failure(
        self,
    ) -> None:
        """Retry reviews while preserving the last confirmed data."""
        self.reviews.return_value = {
            "items": [
                {
                    "title": "Game",
                    "url": "https://zh.wikipedia.org/wiki/Game",
                    "review_type": "fac",
                    "review_url": "https://zh.wikipedia.org/wiki/Wikipedia:FAC#Game",
                    "started_at": "2026-10-07T03:04:00Z",
                },
            ],
        }
        self.reader.summary.return_value = "A saved introduction."
        first = self._collect()
        assert first["reports"]["reviews"]["refresh_interval_seconds"] == 900
        assert (
            first["reviews"]["items"][0]["extract"] == "A saved introduction."
        )
        self.reader.summary.reset_mock()
        assert (
            self._collect(dt.timedelta(minutes=14))["reviews"]
            == first["reviews"]
        )
        assert self.reviews.call_count == 1
        second = self._collect(dt.timedelta(hours=1))
        assert self.reviews.call_count == 2
        self.reader.summary.assert_not_called()
        for name in REPORT_KEYS:
            if name not in {
                "reviews",
                "project_alerts",
                "consistency",
                "news_history",
                "recognized",
                "dyk",
            }:
                assert second["reports"][name] == first["reports"][name]
        self.reviews.side_effect = OSError("nomination source unavailable")
        with self.assertLogs("tasks.website.collect", level="ERROR"):
            failed = self._collect(dt.timedelta(hours=2))
        assert failed["reviews"] == second["reviews"]
        assert (
            failed["reports"]["reviews"]["last_success_at"]
            == second["reports"]["reviews"]["last_success_at"]
        )
        assert validate_dashboard_snapshot(failed)
        self._collect(dt.timedelta(hours=2, minutes=14))
        assert self.reviews.call_count == 3

        self.reviews.side_effect = None
        self.reviews.return_value = {"items": []}
        empty = self._collect(dt.timedelta(hours=3))
        assert empty["reviews"] == {"items": [], "discussions": []}
        assert not empty["reports"]["reviews"]["failed"]

    def test_reviews_validate_saved_dates_links_and_older_snapshots(
        self,
    ) -> None:
        """Accept old dashboards and reject invalid review data."""
        first = self._collect()
        old = deepcopy(first)
        del old["reports"]["reviews"]
        del old["reviews"]
        assert validate_dashboard_snapshot(old)
        row = {
            "title": "Game",
            "url": "https://zh.wikipedia.org/wiki/Game",
            "review_type": "ppr",
            "review_url": "https://zh.wikipedia.org/wiki/Talk:Game",
            "started_at": None,
        }
        first["reviews"] = {"items": [row]}
        assert validate_dashboard_snapshot(first)
        first["reviews"]["items"] = [
            {**row, "review_type": "fac", "activity_kind": "far"},
        ]
        assert validate_dashboard_snapshot(first)
        for key, bad in (
            ("started_at", "2026-10-25"),
            ("started_at", "2026-10-25T12:00:00"),
            ("review_type", "unexpected"),
            ("extract_pending", "true"),
            ("activity_kind", "far"),
            ("activity_kind", "unexpected"),
            ("review_url", "javascript:alert(1)"),
            ("ends_at", "2026-10-25"),
            ("ends_at", "2026-10-25T12:00:00"),
            ("result", "expired-therefore-failed"),
        ):
            with self.subTest(key=key, bad=bad):
                first["reviews"]["items"] = [{**row, key: bad}]
                assert not validate_dashboard_snapshot(first)

    def test_review_reply_dates_and_counts_survive_restart(self) -> None:
        """Retain review facts and accept older saved rows."""
        row = {
            "title": "Game",
            "url": "https://zh.wikipedia.org/wiki/Game",
            "review_type": "fac",
            "review_url": "https://zh.wikipedia.org/wiki/Wikipedia:FAC#Game",
            "started_at": "2026-10-07T03:04:00Z",
            "replied_at": "2026-10-18T10:00:00Z",
            "participant_count": 2,
        }
        self.reviews.return_value = {"items": [row]}
        first = self._collect()
        assert validate_dashboard_snapshot(first)
        self.reviews.reset_mock()
        repeated = self._collect(dt.timedelta(minutes=1))
        self.reviews.assert_not_called()
        assert repeated["reviews"] == first["reviews"]
        for replied in (None, "2026-10-07T03:04:00+00:00"):
            first["reviews"]["items"] = [{**row, "replied_at": replied}]
            assert validate_dashboard_snapshot(first)
        for replied in (
            "2026-10-18",
            "2026-10-18T10:00:00",
            "2026-10-18T18:00:00+08:00",
            "2026-10-06T10:00:00Z",
            42,
        ):
            with self.subTest(replied=replied):
                first["reviews"]["items"] = [{**row, "replied_at": replied}]
                assert not validate_dashboard_snapshot(first)
        for count in (None, 2, 10_000):
            first["reviews"]["items"] = [{**row, "participant_count": count}]
            assert validate_dashboard_snapshot(first)
        for count in (0, -1, 10_001, True, False, 1, 2.0, "2"):
            with self.subTest(count=count):
                first["reviews"]["items"] = [
                    {**row, "participant_count": count},
                ]
                assert not validate_dashboard_snapshot(first)
        first["reviews"]["items"] = [
            {**row, "replied_at": None, "participant_count": 1},
        ]
        assert validate_dashboard_snapshot(first)
        del row["participant_count"]
        first["reviews"]["items"] = [row]
        assert validate_dashboard_snapshot(first)
        del row["replied_at"]
        first["reviews"]["items"] = [row]
        assert validate_dashboard_snapshot(first)

    def test_review_deadlines_and_results_survive_restart(self) -> None:
        """Retain deadlines independently of observed outcomes."""
        row = {
            "title": "Game",
            "url": "https://zh.wikipedia.org/wiki/Game",
            "review_type": "dykc",
            "review_url": "https://zh.wikipedia.org/wiki/Wikipedia:DYK#Game",
            "started_at": "2026-10-07T03:04:00Z",
            "ends_at": "2026-10-14T03:04:00Z",
            "result": "ended",
        }
        self.reviews.return_value = {"items": [row]}
        first = self._collect()
        assert validate_dashboard_snapshot(first)
        self.reviews.reset_mock()
        assert (
            self._collect(dt.timedelta(minutes=1))["reviews"]
            == first["reviews"]
        )
        self.reviews.assert_not_called()
        for result in (None, "passed", "failed", "ended"):
            first["reviews"]["items"] = [{**row, "result": result}]
            assert validate_dashboard_snapshot(first)
        first["reviews"]["items"] = [{**row, "ends_at": row["started_at"]}]
        assert not validate_dashboard_snapshot(first)

    def test_review_intro_contract_refreshes_only_reviews(self) -> None:
        """Recheck reviews without an introduction status."""
        first = self._collect()
        path = self.cache / "reviews.json"
        record = read_snapshot(path)
        interval = first["reports"]["reviews"]["refresh_interval_seconds"]
        previous_id = hashlib.sha256(
            (
                "dashboard:reviews:nomination-sources:discussions:"
                f"recent-outcomes:18:autonumber:{interval}"
            ).encode(),
        ).hexdigest()
        record.update(config_id=previous_id, attempt_config_id=previous_id)
        save_snapshot(path, record)
        second = self._collect(dt.timedelta(minutes=1))
        assert self.reviews.call_count == 2
        for name in REPORT_KEYS:
            if name != "reviews":
                assert second["reports"][name] == first["reports"][name]

    def test_two_day_schedule_contract_retries_only_recognized(self) -> None:
        """Expire broad future windows without invalidating peers."""
        first = self._collect()
        path = self.cache / "recognized.json"
        record = read_snapshot(path)
        previous_source = (
            "days:100:complete-extracts:showcase-window:draft:"
            + Issue.upcoming(self.clock.date()).value
        )
        interval = first["reports"]["recognized"]["refresh_interval_seconds"]
        previous_id = hashlib.sha256(
            f"dashboard:recognized:{previous_source}:{interval}".encode(),
        ).hexdigest()
        record.update(
            config_id=previous_id,
            attempt_config_id=previous_id,
            failed=True,
        )
        save_snapshot(path, record)
        second = self._collect(dt.timedelta(minutes=1))
        assert second["collection"] == {"attempted": 1, "failed": 0}
        assert self.collectors["upcoming"].call_count == 2
        for name in REPORT_KEYS:
            if name != "recognized":
                assert second["reports"][name] == first["reports"][name]

    def test_subject_contract_rebuilds_only_affected_display_history(
        self,
    ) -> None:
        """Rebuild affected reports across the full display window."""
        day = (self.clock.date() - dt.timedelta(days=1)).isoformat()
        subject = {
            "title": "Game",
            "url": "https://zh.wikipedia.org/wiki/Game",
            "date": day,
        }
        mention = {
            **subject,
            "title": "Rockstar Games",
            "url": "https://zh.wikipedia.org/wiki/Rockstar_Games",
        }
        sections = ("dyk", "news", "history")
        self.collectors["featured"].return_value = [subject]
        for section in sections:
            self.collectors[section].return_value = [subject, mention]
        first = self._collect()

        for name in ("dyk", "news_history"):
            path = self.cache / f"{name}.json"
            record = read_snapshot(path)
            previous_source = (
                "days:100:retained-appearances:"
                f"homepage-forecasts:{HOMEPAGE_FORECAST_DAYS}:script-extracts"
            )
            if name == "news_history":
                previous_source += (
                    f":draft:{Issue.upcoming(self.clock.date()).value}"
                )
            interval = first["reports"][name]["refresh_interval_seconds"]
            previous_id = hashlib.sha256(
                f"dashboard:{name}:{previous_source}:{interval}".encode(),
            ).hexdigest()
            record.update(config_id=previous_id, attempt_config_id=previous_id)
            del record["data"]["subject_contract"]
            save_snapshot(path, record)

        for section in sections:
            self.collectors[section].return_value = [subject]
        second = self._collect(dt.timedelta(minutes=1))

        assert second["collection"] == {"attempted": 2, "failed": 0}
        start = dt.date.fromisoformat(second["period"]["start"])
        for section in sections:
            assert self.collectors[section].call_args.args[0] == start
            assert [row["title"] for row in second["homepage"][section]] == [
                "Game",
            ]
        assert second["homepage"]["featured"] == first["homepage"]["featured"]
        for name in REPORT_KEYS:
            if name not in {"dyk", "news_history"}:
                assert second["reports"][name] == first["reports"][name]

        restarted = self._collect(dt.timedelta(minutes=2))
        assert restarted["collection"] == {"attempted": 0, "failed": 0}
        assert restarted["homepage"] == second["homepage"]

    def test_independent_intervals_and_original_fallback_source_day(
        self,
    ) -> None:
        """Share membership and retain the actual measurement date."""
        options = {"pageviews": 3600, "dyk": 7200}
        self.popularity.return_value = self._pageviews(age=6)
        first = self._collect(refresh_intervals=options)
        second = self._collect(
            dt.timedelta(hours=1),
            refresh_intervals=options,
        )
        assert self.popularity.call_count == 2
        assert self.collectors["dyk"].call_count == 1
        assert second["pageviews"]["date"] == "2026-10-12"
        assert (
            second["reports"]["recognized"]["last_success_at"]
            != first["reports"]["recognized"]["last_success_at"]
        )
        assert self.collectors["featured"].call_count == 2
        self._collect(dt.timedelta(hours=2), refresh_intervals=options)
        assert self.membership.call_count == 3
        assert self.popularity.call_count == 3
        assert self.collectors["dyk"].call_count == 2

    def test_failed_new_configuration_preserves_last_success(self) -> None:
        """Keep old data while retrying a changed configuration."""
        first = self._collect()
        self.popularity.side_effect = RuntimeError("offline")
        options = {"pageviews": 7200}
        changed = self._collect(
            dt.timedelta(minutes=1),
            refresh_intervals=options,
        )
        assert changed["pageviews"] == first["pageviews"]
        metadata = changed["reports"]["pageviews"]
        assert (
            metadata["last_success_at"]
            == first["reports"]["pageviews"]["last_success_at"]
        )
        assert (
            metadata["source_config_id"]
            == first["reports"]["pageviews"]["config_id"]
        )
        assert metadata["config_id"] != metadata["source_config_id"]
        self._collect(dt.timedelta(minutes=12), refresh_intervals=options)
        assert self.popularity.call_count == 2
        self._collect(dt.timedelta(minutes=16), refresh_intervals=options)
        assert self.popularity.call_count == 3

    def test_failure_preserves_one_group_without_rolling_back_other_success(
        self,
    ) -> None:
        """Preserve failed content while DYK commits its new data."""
        first = self._collect()
        self.collectors["featured"].side_effect = RuntimeError("offline")
        self.collectors["dyk"].return_value = [
            {
                "title": "Game",
                "url": "https://zh.wikipedia.org/wiki/Game",
                "date": "2026-10-18",
                "date_kind": "appearance",
            },
        ]
        second = self._collect(dt.timedelta(hours=24))
        assert (
            second["reports"]["recognized"]["last_success_at"]
            == first["reports"]["recognized"]["last_success_at"]
        )
        assert second["reports"]["recognized"]["failed"] is True
        assert second["homepage"]["featured"] == first["homepage"]["featured"]
        assert (
            second["reports"]["dyk"]["last_success_at"]
            != first["reports"]["dyk"]["last_success_at"]
        )
        assert second["homepage"]["dyk"][0]["title"] == "Game"
        persisted = read_snapshot(self.cache / "recognized.json")
        assert (
            persisted["observed_at"]
            == first["reports"]["recognized"]["last_success_at"]
        )
        assert persisted["failed"] is True

    def test_failed_sources_wait_a_quarter_before_retry(
        self,
    ) -> None:
        """Delay failed reports for fifteen minutes before retrying."""
        options = {"recognized": 60}
        self._collect(refresh_intervals=options)
        self.collectors["featured"].side_effect = RuntimeError("offline")
        self._collect(dt.timedelta(minutes=2), refresh_intervals=options)
        self._collect(dt.timedelta(minutes=12), refresh_intervals=options)
        assert self.collectors["featured"].call_count == 2
        self._collect(dt.timedelta(minutes=17), refresh_intervals=options)
        assert self.collectors["featured"].call_count == 3

    def test_missing_membership_retries_independently_and_survives_restart(
        self,
    ) -> None:
        """Persist retry times before the first successful result."""
        self.membership.side_effect = RuntimeError("offline")
        with self.assertLogs("tasks.website.collect", level="ERROR") as logs:
            failed = self._collect()
        assert len(logs.records) == 1
        assert logs.records[0].exc_info is not None
        self.reviews.assert_not_called()
        self.popularity.assert_not_called()
        self.newsletter.assert_not_called()
        assert len(failed["errors"]) == len(REPORT_KEYS)
        assert all(
            value["last_success_at"] is None
            for value in failed["reports"].values()
        )
        assert failed["newsletter"] is None
        self.site.reset_mock()
        self._collect(dt.timedelta(minutes=14))
        self.site.assert_not_called()
        self.membership.side_effect = None
        recovered = self._collect(dt.timedelta(hours=1))
        assert recovered["errors"] == []
        assert recovered["homepage"]["dyk"] == []

    def test_malformed_report_recollects_only_that_report(self) -> None:
        """Keep healthy reports when one envelope is corrupt."""
        self._collect()
        (self.cache / "dyk.json").write_text('{"schema":2,"data":[]}')
        self._collect(dt.timedelta(minutes=1))
        assert self.collectors["dyk"].call_count == 2
        assert self.collectors["featured"].call_count == 1
        assert self.popularity.call_count == 1

    def test_incomplete_failed_envelope_requires_revalidation(self) -> None:
        """Revalidate retry envelopes with missing data."""
        self._collect()
        path = self.cache / "dyk.json"
        record = read_snapshot(path)
        record.update(failed=True, observed_at=None)
        del record["data"]
        save_snapshot(path, record)
        self._collect(dt.timedelta(minutes=1))
        assert self.collectors["dyk"].call_count == 2

    def test_stale_fallback_keeps_actual_source_dates_and_periods(
        self,
    ) -> None:
        """Preserve source dates during a later outage."""
        first = self._collect()
        self.membership.side_effect = RuntimeError("offline")
        stale = self._collect(dt.timedelta(days=8))
        assert stale["pageviews"] == first["pageviews"]
        for key in REPORT_KEYS:
            assert (
                stale["reports"][key]["last_success_at"]
                == first["reports"][key]["last_success_at"]
            )
        assert (
            stale["reports"]["recognized"]["period"]
            == first["reports"]["recognized"]["period"]
        )

    def test_scope_and_bounds_remain_explicit(self) -> None:
        """Share main-namespace membership with every collector."""
        result = self._collect()
        for collector in self.collectors.values():
            assert collector.call_args.args[2] == {"Game"}
        assert self.collectors["upcoming"].call_args.args[:2] == (
            dt.date(2026, 10, 19),
            dt.date(2026, 10, 21),
        )
        assert "read_at" not in self.collectors["upcoming"].call_args.kwargs
        assert self.collectors["history"].call_args.args[:2] == (
            dt.date(2026, 7, 11),
            dt.date(2026, 10, 19),
        )
        assert self.forecasts["history"].call_args.args[:2] == (
            dt.date(2026, 10, 19),
            dt.date(2026, 10, 21),
        )
        assert "end" not in self.forecasts["dyk"].call_args.kwargs
        assert result["period"]["start"] == "2026-07-11"

    def test_configuration_validation(self) -> None:
        """Reject unknown reports and invalid refresh intervals."""
        assert set(report_intervals()) == set(REPORT_KEYS)
        for values in (
            {"unknown": 3600},
            {"dyk": 0},
            {"backlog": float("nan")},
        ):
            with self.assertRaises(ValueError):
                report_intervals(values)
        with self.assertRaises(ValueError):
            collect_dashboard(
                self.clock.date(),
                now=self.clock.replace(tzinfo=None),
            )

    def test_newsletter_facts_stay_in_the_canonical_store(self) -> None:
        """Expose newsletter status while facts stay in their store."""
        snapshot = self._collect()
        assert snapshot["newsletter"] is None
        assert "issues" not in json.dumps(snapshot)
        metadata = snapshot["reports"]["newsletter"]
        assert metadata["last_success_at"] is not None
        assert metadata["source_config_id"] is not None
        assert metadata["failed"] is False
        assert self._newsletter_facts() == self.newsletter.return_value


class TestDashboardFutureWindow(DashboardFixture):
    """Bound future reads and preserve independent daily results."""

    def test_forecast_failure_keeps_confirmed_homepage_fresh(self) -> None:
        """Refresh confirmed appearances when a schedule fails."""
        upcoming = {
            "title": "Scheduled game",
            "url": "https://zh.wikipedia.org/wiki/Scheduled_game",
            "date": "2026-10-19",
            "date_kind": "scheduled",
            "kind": "ga",
        }
        self.collectors["upcoming"].return_value = [upcoming]
        self._collect()
        self.collectors["upcoming"].side_effect = OSError("missing forecast")
        self.collectors["featured"].return_value = [
            {
                "title": "Game",
                "url": "https://zh.wikipedia.org/wiki/Game",
                "date": "2026-10-18",
                "kind": "fa",
            },
        ]
        with self.assertLogs("tasks.website.collect", level="WARNING"):
            snapshot = self._collect(dt.timedelta(hours=1))
        assert snapshot["homepage"]["featured"][0]["title"] == "Game"
        assert "upcoming" not in snapshot["homepage"]
        assert not snapshot["reports"]["recognized"]["failed"]
        [retained] = dashboard_forecasts(snapshot)["homepage"]["upcoming"]
        assert {key: retained[key] for key in upcoming} == upcoming

    def test_upcoming_reads_only_two_days_across_year_boundary(self) -> None:
        """Read only the displayed future FA/GA sources."""
        self.clock = dt.datetime(2026, 12, 31, 19, tzinfo=dt.UTC)
        self.collectors["upcoming"].side_effect = collect_upcoming
        self.reader.side_effect = None
        self.reader.return_value = ""
        self.reader.revision_id.return_value = 1
        self._collect()
        assert self.reader.call_args_list[:4] == [
            call("Wikipedia:典范条目/2027年1月1日"),
            call("Wikipedia:典范条目/2027年1月2日"),
            call("Wikipedia:优良条目/2027年1月1日"),
            call("Wikipedia:优良条目/2027年1月2日"),
        ]
        assert self.collectors["featured"].call_args.args[:2] == (
            dt.date(2026, 9, 23),
            dt.date(2027, 1, 1),
        )
        assert self.collectors["good"].call_args.args[:2] == (
            dt.date(2026, 9, 23),
            dt.date(2027, 1, 1),
        )
