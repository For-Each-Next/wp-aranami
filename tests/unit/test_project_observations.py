"""Verify daily membership selection and temporary hourly isolation."""

# Assertions follow the project's unittest conventions.
# ruff: file-ignore[pytest-unittest-raises-assertion]

import datetime as dt
from contextlib import chdir
from contextvars import copy_context
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import polars as pl

from data.articles import assessment_comparison
from data.articles.assessment_comparison import compare
from data.observations import (
    membership_observed_at,
    project_snapshot_references,
)
from runtime.fetch import project_data as collection_job
from runtime.fetch.project_observations import project_cycle
from shared.sources.cycle import read_membership
from tasks.website import collect


def _snapshot(rows: pl.DataFrame) -> SimpleNamespace:
    """Create a complete immutable-source reference fixture.

    Returns:
        Stored rows with actual observation and boundary metadata.
    """
    return SimpleNamespace(
        tables={"members": rows},
        manifest={
            "metadata": {
                "snapshot_date": "2026-11-02",
                "boundary_date": "2026-11-03",
                "scheduled_for": "2026-11-03T00:00:00+00:00",
            },
            "calculated_at": "2026-11-03T00:00:04+00:00",
            "sha256": "a" * 64,
            "generation": "20261103T000004Z",
        },
    )


class TestProjectObservations(TestCase):
    """Keep temporary hourly reads separate from daily facts."""

    @staticmethod
    def test_grade_comparison_accepts_cached_enum_membership() -> None:
        """Compare Enum assessments containing missing grades."""
        members = pl.DataFrame(
            {
                "page_id": [1, 2],
                "page_namespace": [0, 0],
                "page_is_redirect": [0, 0],
                "page_title": ["Game", "Series"],
                "pa_class": ["小作品", None],
            },
            schema_overrides={"pa_class": pl.Enum(["小作品"])},
        )
        categories = pl.DataFrame(
            schema={
                "name": pl.String,
                "page_namespace": pl.Int64,
                "article_page_id": pl.Int64,
                "page_id": pl.Int64,
                "page_title": pl.String,
            },
        )
        observed = compare(members, categories)["pageassessments_grade"]
        assert observed.to_list() == ["Stub", ""]

    def test_english_grade_comparison_keeps_latest_snapshot(self) -> None:
        """Retain the English comparison for the latest snapshot."""
        runtime = Path(self.enterContext(TemporaryDirectory()))
        stamp = dt.datetime(2026, 11, 3, tzinfo=dt.UTC)
        members = pl.DataFrame({
            "page_id": [1, 2, 3, 4, 5],
            "page_namespace": [0, 0, 0, 0, 0],
            "page_is_redirect": [0, 0, 0, 0, 0],
            "page_title": [
                "Talk_Mapped",
                "Only_PA",
                "Blank",
                "Missing",
                "Index",
            ],
            "pa_class": ["GA", "Stub", "", None, "SIA"],
        })
        categories = pl.DataFrame({
            "name": [
                "FA-Class_video_game_articles",
                "B-Class_video_game_articles",
                "Unassessed_video_game_articles",
                "Unassessed_video_game_articles",
            ],
            "page_namespace": [1, 0, 0, 0],
            "article_page_id": [1, None, None, None],
            "page_id": [101, 6, 3, 4],
            "page_title": ["Talk_Mapped", "Only_Category", "Blank", "Missing"],
        })
        assessment_comparison.save(
            members,
            categories,
            category_observed_at=stamp,
            pageassessments_observed_at=stamp,
            runtime=runtime,
            wiki="enwiki",
        )
        assessment_comparison.save(
            members,
            categories.clear(),
            category_observed_at=stamp + dt.timedelta(minutes=1),
            pageassessments_observed_at=stamp - dt.timedelta(days=1),
            runtime=runtime,
            wiki="enwiki",
        )
        result = assessment_comparison.read(runtime, wiki="enwiki")
        assert result["pageassessments_observed_at"] == stamp.isoformat()
        assert result["category_observed_at"] == stamp.isoformat()
        assert {row["page_id"]: row["kind"] for row in result["rows"]} == {
            1: "grade_mismatch",
            2: "only_pageassessments",
            4: "grade_mismatch",
            6: "only_categories",
        }
        assert (
            next(
                row["pageassessments_grade"]
                for row in result["rows"]
                if row["title"] == "Missing"
            )
            is None
        )
        assert not assessment_comparison.read(runtime)["available"]

    @staticmethod
    def test_midnight_invalidates_every_website_dataset() -> None:
        """Refresh every website section at the next boundary."""
        before = dt.datetime(2026, 11, 3, 23, 59, tzinfo=dt.UTC)
        after = dt.datetime(2026, 11, 4, tzinfo=dt.UTC)
        with patch.object(collect, "read_report_cache", return_value=None):
            previous = collect._report_plan(  # ruff: ignore[private-member-access]
                None,
                collect.report_intervals(),
                100,
                before,
            )
            current = collect._report_plan(  # ruff: ignore[private-member-access]
                None,
                collect.report_intervals(),
                100,
                after,
            )
        for name in collect.REPORT_KEYS:
            assert previous["identities"][name] != current["identities"][name]

    @staticmethod
    def test_hourly_fetch_controls_its_own_report_retries() -> None:
        """Retry a recent failure on the hub's clock."""
        clock = dt.datetime(2026, 11, 22, 4, 20, tzinfo=dt.UTC)
        intervals = collect.report_intervals()
        plan = collect._report_plan  # ruff: ignore[private-member-access]
        with patch.object(collect, "read_report_cache", return_value=None):
            identity = plan(None, intervals, 100, clock)["identities"][
                "newsletter"
            ]
        failed = {
            "observed_at": None,
            "attempted_at": clock.isoformat(),
            "config_id": identity,
            "attempt_config_id": identity,
            "failed": True,
        }
        with patch.object(
            collect,
            "read_report_cache",
            side_effect=lambda _path, name, *_args: (
                failed if name == "newsletter" else None
            ),
        ):
            assert "newsletter" not in plan(None, intervals, 100, clock)["due"]
            retry = plan(None, intervals, 100, clock, retry_failed=True)
        assert "newsletter" in retry["due"]

    def test_popularity_retries_stale_days_across_midnight(self) -> None:
        """Retry hourly until the latest eligible top list arrives."""
        attempted = dt.datetime(2026, 11, 29, 19, 5, tzinfo=dt.UTC)
        plan = collect._report_plan  # ruff: ignore[private-member-access]
        intervals = collect.report_intervals()
        with patch.object(collect, "read_report_cache", return_value=None):
            identity = plan(None, intervals, 100, attempted)["identities"][
                "pageviews"
            ]
        for hours, day, due in (
            (0, "2026-11-27", False),
            (1, "2026-11-27", True),
            (5, "2026-11-27", True),
            (5, "2026-11-28", False),
            (24, "2026-11-28", True),
        ):
            clock = attempted + dt.timedelta(hours=hours)
            record = {
                "attempted_at": attempted.isoformat(),
                "observed_at": attempted.isoformat(),
                "config_id": identity,
                "attempt_config_id": identity,
                "failed": False,
                "data": {"date": day},
            }
            with (
                self.subTest(clock=clock, day=day),
                patch.object(
                    collect,
                    "read_report_cache",
                    side_effect=lambda _path, name, *_args, current=record: (
                        current if name == "pageviews" else None
                    ),
                ),
            ):
                current = plan(None, intervals, 100, clock)
                assert ("pageviews" in current["due"]) == due

    @staticmethod
    def test_daily_capture_is_reused_and_preserves_revision_fields() -> None:
        """Reuse selected rows with source-native revision names."""
        instant = dt.datetime(2026, 11, 3, tzinfo=dt.UTC)
        site = Mock()
        site.dbName.return_value = "zhwiki"
        site.dbName.return_value = "zhwiki"
        rows = pl.DataFrame({"rev_id": [51], "talk_page_rev": [92]})
        snapshot = _snapshot(rows)
        fetch = Mock(side_effect=AssertionError("Live fallback"))
        with (
            patch(
                "runtime.fetch.project_observations.project_capture.capture",
                return_value=snapshot,
            ) as capture,
            project_cycle(now=instant, dry=True),
        ):
            first = read_membership("zhwiki", "Games", fetch, site=site)
            second = read_membership("zhwiki", "Games", fetch, site=site)
            assert membership_observed_at("zhwiki", "Games") == (
                instant + dt.timedelta(seconds=4)
            )
            references = project_snapshot_references()
            references[0]["wiki"] = "modified"
            assert project_snapshot_references()[0]["wiki"] == "zhwiki"
            with project_cycle(now=instant):
                assert project_snapshot_references() == []
            assert project_snapshot_references()[0]["wiki"] == "zhwiki"
            expired = copy_context()
        assert first.equals(second)
        assert first["page_revision"].to_list() == [51]
        assert first["talk_revision"].to_list() == [92]
        capture.assert_called_once_with(
            site,
            "Games",
            instant.date(),
            dry=True,
        )
        fetch.assert_not_called()
        assert project_snapshot_references() == []
        assert expired.run(project_snapshot_references) == []

    def test_hourly_and_pre_activation_passes_remain_temporary(self) -> None:
        """Keep legacy and hourly reads temporary."""
        for instant in (
            dt.datetime(2026, 11, 2, tzinfo=dt.UTC),
            dt.datetime(2026, 11, 3, 1, tzinfo=dt.UTC),
        ):
            with self.subTest(instant=instant):
                fetch = Mock(return_value=pl.DataFrame({"page_id": [1]}))
                with (
                    patch(
                        "runtime.fetch.project_observations.project_capture.capture",
                    ) as capture,
                    patch(
                        "runtime.fetch.project_observations.collect_project_membership",
                        side_effect=lambda *_, read=fetch, **__: read(),
                    ),
                    project_cycle(now=instant),
                ):
                    read_membership("zhwiki", "Games", fetch, site=Mock())
                    read_membership("zhwiki", "Games", fetch, site=Mock())
                fetch.assert_called_once()
                capture.assert_not_called()

    def test_failed_daily_capture_has_no_live_fallback(self) -> None:
        """Defer failed daily work without a live fallback."""
        fetch = Mock()
        with (
            patch(
                "runtime.fetch.project_observations.project_capture.capture",
                side_effect=ValueError("Incomplete daily snapshot"),
            ),
            project_cycle(
                now=dt.datetime(2026, 11, 4, 18, tzinfo=dt.UTC),
                daily=True,
            ),
            self.assertRaises(ValueError),
        ):
            read_membership("zhwiki", "Games", fetch, site=Mock())
        fetch.assert_not_called()

    def test_absent_historical_boundary_never_uses_live_rows(self) -> None:
        """Reject missing history without collecting new rows."""
        site = Mock()
        site.dbName.return_value = "zhwiki"
        site.dbName.return_value = "zhwiki"
        fetch = Mock()
        for boundary in (dt.date(2026, 11, 2), dt.date(2026, 11, 3)):
            with (
                self.subTest(boundary=boundary),
                TemporaryDirectory() as directory,
                chdir(directory),
                patch(
                    "tasks.project_data.query_pages_by_wikiproject",
                ) as query,
                project_cycle(
                    now=dt.datetime(2026, 11, 4, 20, tzinfo=dt.UTC),
                    boundary_date=boundary,
                ),
                self.assertRaisesRegex(ValueError, "Only today's activated"),
            ):
                read_membership("zhwiki", "Games", fetch, site=site)
            query.assert_not_called()
        fetch.assert_not_called()

    @staticmethod
    def test_capture_reads_current_source_outside_its_own_selector() -> None:
        """Read current replica rows without recursing."""
        site = Mock()
        site.dbName.return_value = "zhwiki"
        fetch = Mock(return_value=pl.DataFrame({"rev_id": [7]}))

        def capture(*_args: object, **_kwargs: object) -> SimpleNamespace:
            """Simulate the daily store's source adapter read.

            Returns:
                Snapshot created from a fresh raw source observation.
            """
            observed = read_membership("zhwiki", "Games", fetch, site=site)
            return _snapshot(
                observed.with_columns(
                    pl.lit(None, dtype=pl.Int64).alias("talk_page_rev"),
                ),
            )

        with (
            patch(
                "runtime.fetch.project_observations.project_capture.capture",
                side_effect=capture,
            ),
            project_cycle(now=dt.datetime(2026, 11, 4, tzinfo=dt.UTC)),
        ):
            observed = read_membership("zhwiki", "Games", fetch, site=site)
        assert observed["page_revision"].to_list() == [7]
        fetch.assert_called_once()


class TestProjectCollection(TestCase):
    """Recover only today's snapshots and isolate project failures."""

    @staticmethod
    def test_before_activation_never_constructs_clients() -> None:
        """Keep pre-activation source collection unchanged."""
        clock = Mock(UTC=dt.UTC)
        clock.datetime.now.return_value = dt.datetime(
            2026,
            11,
            2,
            tzinfo=dt.UTC,
        )
        with (
            patch.object(collection_job, "dt", clock),
            patch.object(collection_job.pywikibot, "Site") as site,
        ):
            collection_job.run()
        site.assert_not_called()

    def test_restart_only_captures_today_and_continues_other_projects(
        self,
    ) -> None:
        """Keep successful projects when another source fails."""
        instant = dt.datetime(2026, 11, 5, 17, tzinfo=dt.UTC)
        clock = Mock(UTC=dt.UTC)
        clock.datetime.now.return_value = instant
        with (
            patch.object(collection_job, "dt", clock),
            patch.object(collection_job, "configure_pywikibot"),
            patch.object(
                collection_job,
                "PROJECT_DATA_SCOPES",
                (
                    ("zh", "Games"),
                    ("zh", "Games/Subproject"),
                ),
            ),
            patch.object(collection_job.pywikibot, "Site"),
            patch.object(collection_job, "collect_project_membership"),
            patch.object(collection_job, "collect_project_categories"),
            patch.object(
                collection_job.project_capture,
                "capture",
                side_effect=[ConnectionError("replica"), Mock()],
            ) as capture,
            patch.object(collection_job._LOGGER, "exception"),  # ruff: ignore[private-member-access]
            self.assertRaises(ExceptionGroup),
        ):
            collection_job.run()
        assert [call.args[1] for call in capture.call_args_list] == [
            "Games",
            "Games/Subproject",
        ]
        assert all(
            call.args[2] == instant.date() and "observed_at" not in call.kwargs
            for call in capture.call_args_list
        )

    @staticmethod
    def test_delayed_snapshot_preserves_current_membership() -> None:
        """Keep newer hourly observations during midnight recovery."""
        instant = dt.datetime(2026, 11, 21, 7, tzinfo=dt.UTC)
        with (
            patch.object(collection_job, "configure_pywikibot"),
            patch.object(
                collection_job,
                "PROJECT_DATA_SCOPES",
                (("zh", "Games"),),
            ),
            patch.object(collection_job.pywikibot, "Site") as site,
            patch.object(collection_job.project_capture, "capture") as capture,
            patch.object(collection_job, "link_rollover_membership") as link,
            patch.object(
                collection_job,
                "collect_project_membership",
            ) as hourly,
        ):
            collection_job.run(now=instant, work="snapshot")
        capture.assert_called_once_with(
            site.return_value,
            "Games",
            instant.date(),
            repair_invalid=False,
        )
        link.assert_called_once_with(
            site.return_value,
            "Games",
            instant.date(),
        )
        hourly.assert_not_called()
