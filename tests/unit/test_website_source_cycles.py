"""Verify source reuse across newsletter and website collection."""

# ruff: file-ignore[private-member-access, pytest-unittest-raises-assertion]

from __future__ import annotations

import datetime as dt
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch

import polars as pl

from data.website import REPORT_KEYS
from runtime.fetch import newsletter_history, website as website_job
from runtime.reporting import website as website_output
from shared.config import PROJECT_TALK_PAGES, WEBSITE_REFRESH_INTERVALS
from shared.review_sources import COMMUNITY_SOURCES
from shared.sources.cycle import read_top_pageviews
from shared.sources.pageviews import TopPageviews
from tasks.website import review_sources
from tasks.website.collect import LIVE_REPORTS, report_intervals


class WebsiteSourceCycleTests(TestCase):
    """Verify source reuse during independent collection passes."""

    @staticmethod
    def test_highlights_every_quarter_and_newsletter_remains_daily() -> None:
        """Keep independently timed website products separate."""
        assert report_intervals() == WEBSITE_REFRESH_INTERVALS
        assert WEBSITE_REFRESH_INTERVALS.keys() == set(REPORT_KEYS)
        assert all(
            WEBSITE_REFRESH_INTERVALS[report]
            == dt.timedelta(
                minutes=15,
            ).total_seconds()
            for report in ("recognized", "dyk", "news_history")
        )
        assert (
            WEBSITE_REFRESH_INTERVALS["newsletter"]
            == dt.timedelta(
                days=1,
            ).total_seconds()
        )

    def test_selected_review_visibility_and_activity(self) -> None:
        """One Replica snapshot supplies all review sources."""
        now = dt.datetime(2026, 11, 28, 1, 15, tzinfo=dt.UTC)
        site = Mock()
        site.dbName.return_value = "zhwiki"
        central = PROJECT_TALK_PAGES["zhwiki"]
        source_ids = {
            source: index
            for index, source in enumerate(
                [*COMMUNITY_SOURCES.values(), central], start=1
            )
        }
        keys = {
            title: (103 if title == central else 4, title.split(":", 1)[1])
            for title in source_ids
        }
        pages = pl.DataFrame(
            [
                (*keys[title], revision, now, 0)
                for title, revision in source_ids.items()
            ],
            schema=[
                "page_namespace",
                "page_title",
                "page_latest",
                "touched",
                "deleted",
            ],
            orient="row",
        )
        base = SimpleNamespace(observed_at=now, pages=pages)
        members = pl.DataFrame({
            "full_title": ["A", "B", "C", "Talk:D"],
            "talk_title": ["Talk:A", "Talk:B", "Talk:C", None],
            "page_namespace": [0, 0, 0, 1],
            "talk_revision": [51, 52, 53, 54],
            "talk_deleted": [0, 1, 0, 0],
            "talk_touched": [now, now, now - dt.timedelta(days=31), now],
        })
        with (
            patch.object(review_sources, "selected_base", return_value=base),
            patch.object(
                review_sources,
                "Page",
                side_effect=lambda _site, title: Mock(
                    title=Mock(return_value=title)
                ),
            ),
            patch.object(
                review_sources,
                "title_key",
                side_effect=lambda page: keys[page.title()],
            ),
        ):
            selected = review_sources.observe_review_sources(
                site, members, now
            )
            assert selected.discussions == {
                central: source_ids[central],
                "Talk:A": 51,
                "Talk:D": 54,
            }
            assert selected.reviews["Talk:C"] == members["talk_revision"][2]
            assert selected.reviews["Talk:B"] is None
            assert all(
                selected.reviews[title] == source_ids[title]
                for title in COMMUNITY_SOURCES.values()
            )
            base.pages = pages.with_columns(pl.lit(1).alias("deleted"))
            with self.assertRaisesRegex(ValueError, "community review"):
                review_sources.observe_review_sources(site, members, now)
        site.simple_request.assert_not_called()

    @staticmethod
    def test_recognition_uses_the_current_replica_clock() -> None:
        """Retain project evidence without regenerating drafts."""
        stamp = dt.datetime(2026, 10, 31, 13, tzinfo=dt.UTC)
        cycle = stamp - dt.timedelta(seconds=2)
        members = pl.DataFrame({"page_id": [1]})

        def collect(
            _site: object,
            observed: pl.DataFrame,
            *,
            now: dt.datetime,
            path: Path,
        ) -> pl.DataFrame:
            """Check archive settings and repeat a shared metadata read.

            Returns:
                Synthetic recorded events without writing files.
            """
            assert now is stamp
            assert path == Path(
                "data/parsed/article-history.parquet",
            )
            assert observed.equals(members)
            return pl.DataFrame({"kind": ["dyk", "news"]})

        with (
            patch.object(
                newsletter_history.project_base,
                "observed_at",
                return_value=stamp,
            ) as source_time,
            patch.object(newsletter_history, "collection_run"),
            patch.object(newsletter_history.pywikibot, "Site") as site,
            patch.object(
                newsletter_history,
                "query_pages_by_wikiproject",
                return_value=members,
            ) as query,
            patch.object(
                newsletter_history,
                "history_membership",
                return_value=members,
            ) as history_scope,
            patch.object(
                newsletter_history,
                "collect_article_history",
                side_effect=collect,
            ) as archive,
            patch.object(
                newsletter_history,
                "enrich_milestones",
            ) as recognition,
            patch.object(
                newsletter_history,
                "sync_current_assessments",
            ) as assessments,
            patch.object(newsletter_history, "reconcile_scope") as scope,
            patch.object(newsletter_history._LOGGER, "info") as logged,
        ):
            site.return_value.dbName.return_value = "zhwiki"
            newsletter_history.run(now=cycle)
            newsletter_history.run(now=cycle)
        assert history_scope.call_args.kwargs["cycle"] == cycle
        assert site.call_args_list == [call("zh", "wikipedia")] * 2
        assert (
            query.call_args_list == [call(site.return_value, "电子游戏")] * 2
        )
        assert archive.call_count == 2  # ruff: ignore[magic-value-comparison]
        assert history_scope.call_count == 2  # ruff: ignore[magic-value-comparison]
        assert recognition.call_count == 2  # ruff: ignore[magic-value-comparison]
        assert assessments.call_count == 2  # ruff: ignore[magic-value-comparison]
        assert recognition.call_args.kwargs == {"max_requests": 10}
        assert assessments.call_args.args[0].equals(members)
        assert (
            assessments.call_args.args[1] == newsletter_history.MILESTONES_PATH
        )
        assert assessments.call_args.kwargs == {
            "observed_at": stamp,
            "profile": newsletter_history.assessment_profile(
                "zhwiki",
                "电子游戏",
            ),
        }
        assert scope.call_args.args[0].equals(members)
        assert (
            scope.call_args.args[1]
            == newsletter_history.MILESTONES_PATH.parent
        )
        assert scope.call_args.kwargs == {"observed_at": stamp}
        source_time.assert_called_with("zhwiki", cycle=cycle)
        logged.assert_called_with(
            "Recognition scan retained %d project events.",
            2,
        )

    @staticmethod
    def test_daily_newsletter_reuses_reads_in_its_source_cycle() -> None:
        """Collect just newsletter facts in the daily source cycle."""
        now = dt.datetime(2026, 10, 31, 18, tzinfo=dt.UTC)
        measured = now.replace(hour=0, second=19, microsecond=123456)
        daily = SimpleNamespace(
            manifest={"calculated_at": measured.isoformat()}
        )
        fetch = Mock(
            return_value=TopPageviews(
                "zh.wikipedia.org",
                ("2026", "10", "19"),
                pl.DataFrame({"views": [12]}),
            ),
        )

        def collect(*_args: object, **kwargs: object) -> dict:
            """Repeat one source read within the newsletter collection.

            Returns:
                Status for a successful newsletter source pass.
            """
            assert kwargs["only_reports"] == frozenset({"newsletter"})
            assert kwargs["draft_archive_path"] is None
            assert kwargs["source_observed_at"] == measured
            for _ in range(2):
                read_top_pageviews(
                    "zh.wikipedia.org",
                    ("2026", "10", "19"),
                    fetch,
                )
            return {"reports": {"newsletter": {"failed": False}}}

        with (
            patch.object(website_job, "collection_run"),
            patch.object(
                website_job.project_base,
                "observed_at",
                return_value=now.replace(hour=17, minute=41, second=53),
            ) as live_time,
            patch.object(
                website_job.project_data, "read_snapshot", return_value=daily
            ) as source,
            patch.object(
                website_job,
                "collect_dashboard",
                side_effect=collect,
            ),
            patch.object(
                website_job,
                "project_cycle",
                wraps=website_job.project_cycle,
            ) as cycle,
        ):
            website_job.fetch(now, newsletter=True)
        cycle.assert_called_once_with(daily=True, now=now)
        source.assert_called_once_with("zhwiki", "电子游戏", now.date())
        live_time.assert_not_called()
        fetch.assert_called_once()

    def test_missing_daily_newsletter_snapshot_keeps_saved_facts(self) -> None:
        """Require the exact daily boundary even on a later retry."""
        now = dt.datetime(2026, 10, 31, 18, tzinfo=dt.UTC)
        with (
            patch.object(website_job, "collection_run"),
            patch.object(
                website_job.project_data, "read_snapshot", return_value=None
            ),
            patch.object(website_job.project_base, "observed_at") as live_time,
            patch.object(website_job, "collect_dashboard") as collect,
            self.assertRaisesRegex(
                RuntimeError, "selected project observation"
            ),
        ):
            website_job.fetch(now, newsletter=True)
        live_time.assert_not_called()
        collect.assert_not_called()


class WebsitePublicationTests(TestCase):
    """Only publish complete, source-aligned dashboard generations."""

    def setUp(self) -> None:
        """Supply a complete set of sections from one quarter hour."""
        self.cycle = dt.datetime(2026, 11, 28, 12, 15, tzinfo=dt.UTC)
        self.observed = self.cycle + dt.timedelta(seconds=13, microseconds=47)
        self.snapshot = {
            "reports": {
                name: {
                    "failed": False,
                    "last_success_at": self.observed.isoformat(),
                }
                for name in LIVE_REPORTS
            }
        }
        self.enterContext(patch.object(website_output, "collection_run"))
        self.enterContext(patch.object(website_job, "collection_run"))
        self.clock = self.enterContext(
            patch.object(
                website_output.project_base,
                "observed_at",
                return_value=self.observed,
            )
        )
        self.load = self.enterContext(
            patch.object(
                website_output, "collect_dashboard", return_value=self.snapshot
            )
        )
        self.enterContext(
            patch.object(
                website_output,
                "validate_dashboard_snapshot",
                return_value=True,
            )
        )
        self.save = self.enterContext(
            patch.object(website_output, "save_dashboard_snapshot")
        )

    def test_no_collector_fallback_without_base(self) -> None:
        """A missed source handoff keeps the previous data selected."""
        self.clock.return_value = None
        with (
            patch.object(website_job, "collect_dashboard") as collect,
            patch.object(website_job, "project_cycle"),
            self.assertRaisesRegex(RuntimeError, "project observation"),
        ):
            website_job.fetch(self.cycle)
        collect.assert_not_called()

    def test_publication_uses_replica_instant_without_collection(self) -> None:
        """Reuse every section and preserve microseconds."""
        website_output.publish(self.cycle)
        self.clock.assert_called_once_with("zhwiki", cycle=self.cycle)
        assert self.load.call_args.kwargs["only_reports"] == frozenset()
        self.save.assert_called_once_with(
            website_job.DEFAULT_OUTPUT, self.snapshot
        )
        assert self.snapshot["updated_at"] == self.observed.isoformat()

    def test_partial_or_mixed_generation_is_rejected(self) -> None:
        """A delayed section keeps the previous dashboard."""
        review = self.snapshot["reports"]["reviews"]
        for name, value in (
            ("last_success_at", self.cycle.isoformat()),
            ("last_success_at", None),
            ("failed", True),
        ):
            with (
                self.subTest(name=name, value=value),
                patch.dict(review, {name: value}),
                self.assertRaisesRegex(ValueError, "complete project cycle"),
            ):
                website_output.publish(self.cycle)
        self.save.assert_not_called()
