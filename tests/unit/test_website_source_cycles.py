"""Verify source reuse across newsletter and website collection."""

# ruff: file-ignore[private-member-access, pytest-unittest-raises-assertion]

from __future__ import annotations

import contextlib
import datetime as dt
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, call, patch

import polars as pl

from data.website import REPORT_KEYS
from runtime.fetch import newsletter_history, website as website_job
from shared.config import WEBSITE_REFRESH_INTERVALS
from shared.sources.cycle import read_membership, read_top_pageviews
from shared.sources.pageviews import TopPageviews
from tasks.website.collect import report_intervals
from tasks.website.review_sources import ReviewSources


class WebsiteSourceCycleTests(TestCase):
    """Verify source reuse during independent collection passes."""

    @staticmethod
    def test_highlights_are_hourly_and_newsletter_remains_daily() -> None:
        """Keep independently timed website products separate."""
        assert report_intervals() == WEBSITE_REFRESH_INTERVALS
        assert WEBSITE_REFRESH_INTERVALS.keys() == set(REPORT_KEYS)
        assert all(
            WEBSITE_REFRESH_INTERVALS[report]
            == dt.timedelta(
                hours=1,
            ).total_seconds()
            for report in ("recognized", "dyk", "news_history")
        )
        assert (
            WEBSITE_REFRESH_INTERVALS["newsletter"]
            == dt.timedelta(
                days=1,
            ).total_seconds()
        )

    @staticmethod
    def test_hourly_recognition_uses_a_fresh_source_cycle() -> None:
        """Retain project evidence without regenerating drafts."""
        stamp = dt.datetime(2026, 10, 31, 13, tzinfo=dt.UTC)
        clock = Mock(UTC=dt.UTC)
        clock.datetime.now.return_value = stamp
        members = pl.DataFrame({"page_id": [1]})
        fetch = Mock(return_value=members)

        def membership(_site: object, project: str) -> pl.DataFrame:
            """Reuse replica data within this independent pass.

            Returns:
                The current project membership fixture.
            """
            return read_membership("zhwiki", project, fetch)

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
            assert read_membership("zhwiki", "电子游戏", fetch).equals(members)
            return pl.DataFrame({"kind": ["dyk", "news"]})

        with (
            patch.object(newsletter_history, "dt", clock),
            patch.object(newsletter_history.pywikibot, "Site") as site,
            patch.object(
                newsletter_history,
                "query_pages_by_wikiproject",
                side_effect=membership,
            ) as query,
            patch.object(
                newsletter_history,
                "history_membership",
                side_effect=lambda _site, observed: observed,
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
            newsletter_history.run()
            newsletter_history.run()
        assert fetch.call_count == 2  # ruff: ignore[magic-value-comparison]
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
        clock.datetime.now.assert_called_with(dt.UTC)
        logged.assert_called_with(
            "Hourly recognition scan retained %d project events.",
            2,
        )

    @staticmethod
    def test_daily_newsletter_reuses_reads_in_its_source_cycle() -> None:
        """Collect just newsletter facts in the daily source cycle."""
        now = dt.datetime(2026, 10, 31, 0, 2, tzinfo=dt.UTC)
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
            assert not kwargs["check_review_sources"]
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
        fetch.assert_called_once()


class LiveReviewTests(TestCase):
    """Use a metadata check to admit just the due review report."""

    def setUp(self) -> None:
        """Use offline fixtures at the scheduled source boundaries."""
        self.cycle = dt.datetime(2026, 11, 28, 12, tzinfo=dt.UTC)
        self.now = self.cycle.replace(minute=12)
        clock = Mock(wraps=dt)
        clock.datetime.now.return_value = self.now
        self.enterContext(patch.object(website_job, "dt", clock))
        self.enterContext(patch.object(website_job, "configure_pywikibot"))
        site = self.enterContext(patch.object(website_job.pywikibot, "Site"))
        self.sources = ReviewSources(site.return_value, {"Review": 1}, {})
        self.probe = self.enterContext(
            patch.object(
                website_job,
                "observe_review_sources",
                return_value=self.sources,
            ),
        )
        self.saved = {
            "failed": False,
            "observed_at": self.cycle.isoformat(),
            "review_source_signature": self.sources.signature,
        }
        self.enterContext(
            patch.object(
                website_job, "read_report_cache", return_value=self.saved
            ),
        )
        self.published = self.enterContext(
            patch.object(website_job, "completed", return_value=True),
        )
        self.collect = self.enterContext(
            patch.object(
                website_job,
                "collect_dashboard",
                return_value={"reports": {"reviews": {"failed": False}}},
            ),
        )
        for wrapper in ("collection_run", "project_cycle"):
            self.enterContext(
                patch.object(
                    website_job, wrapper, return_value=contextlib.nullcontext()
                ),
            )

    def test_unchanged_head_skips_collection_and_output(self) -> None:
        """Keep fresh saved data after an unchanged check."""
        assert not website_job.refresh_reviews(self.cycle)
        self.probe.assert_called_once_with(self.sources.site, self.now)
        self.collect.assert_not_called()

    def test_changed_head_enters_only_review_collection(self) -> None:
        """Carry the sampled head into the review-only collector."""
        self.saved["review_source_signature"] = "previous"
        assert website_job.refresh_reviews(self.cycle)
        assert self.collect.call_args.kwargs["only_reports"] == {"reviews"}
        assert self.collect.call_args.kwargs["review_sources"] is self.sources

    def test_retry_projection_reuses_committed_input(self) -> None:
        """Publish a committed result without checking the source."""
        self.published.return_value = False
        assert website_job.refresh_reviews(self.cycle)
        self.probe.assert_not_called()
        self.collect.assert_not_called()

    def test_expired_report_rechecks_unchanged_heads(self) -> None:
        """Recheck unchanged heads after the saved result expires."""
        self.saved["observed_at"] = (
            self.now - dt.timedelta(hours=1)
        ).isoformat()
        assert website_job.refresh_reviews(self.cycle)
        self.collect.assert_called_once()

    def test_failed_collection_stays_due(self) -> None:
        """Keep the earlier public snapshot when collection fails."""
        self.saved["failed"] = True
        self.collect.return_value["reports"]["reviews"]["failed"] = True
        with self.assertRaisesRegex(RuntimeError, "need a retry"):
            website_job.refresh_reviews(self.cycle)
        self.collect.assert_called_once()
