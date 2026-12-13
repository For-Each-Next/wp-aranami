"""Verify daily membership selection and quarter-hour isolation."""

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
    """Keep current observations separate from completed-day facts."""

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

    def test_identical_assessment_input_skips_recalculation(self) -> None:
        """Skip another comparison after the quarter has committed."""
        runtime = Path(self.enterContext(TemporaryDirectory()))
        stamp = dt.datetime(2026, 11, 3, tzinfo=dt.UTC)
        result = pl.DataFrame(schema=assessment_comparison.SCHEMA)
        with patch.object(
            assessment_comparison, "compare", return_value=result
        ) as compare_rows:
            for _ in range(2):
                assessment_comparison.save(
                    result,
                    result,
                    category_observed_at=stamp,
                    pageassessments_observed_at=stamp,
                    runtime=runtime,
                )
        compare_rows.assert_called_once()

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
    def test_refresh_controls_its_own_report_retries() -> None:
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
        """Retry until the latest eligible top list arrives."""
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
        rows = pl.DataFrame({"rev_id": [51], "talk_page_rev": [92]})
        snapshot = _snapshot(rows)
        with (
            patch(
                "runtime.fetch.project_observations.project_data.read_snapshot",
                return_value=snapshot,
            ) as capture,
            project_cycle(now=instant, daily=True, dry=True),
        ):
            first = read_membership(site, "Games")
            second = read_membership(site, "Games")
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
            "zhwiki",
            "Games",
            instant.date(),
            dry=True,
        )
        assert project_snapshot_references() == []
        assert expired.run(project_snapshot_references) == []

    def test_no_current_capture_cannot_fall_back_to_another_query(
        self,
    ) -> None:
        """A failed capture blocks dependent membership acquisition."""
        site = Mock()
        site.dbName.return_value = "zhwiki"
        with (
            patch(
                "runtime.fetch.project_observations.project_base.read",
                return_value=None,
            ),
            project_cycle(now=dt.datetime(2026, 11, 4, 0, 15, tzinfo=dt.UTC)),
            self.assertRaises(FileNotFoundError),
        ):
            read_membership(site, "Games")

    def test_failed_daily_capture_has_no_live_fallback(self) -> None:
        """Defer failed daily work without a live fallback."""
        with (
            patch(
                "runtime.fetch.project_observations.project_data.read_snapshot",
                side_effect=ValueError("Incomplete daily snapshot"),
            ),
            project_cycle(
                now=dt.datetime(2026, 11, 4, 18, tzinfo=dt.UTC),
                daily=True,
            ),
            self.assertRaises(ValueError),
        ):
            read_membership(Mock(), "Games")

    def test_absent_historical_boundary_never_uses_live_rows(self) -> None:
        """Reject missing history without collecting new rows."""
        site = Mock()
        site.dbName.return_value = "zhwiki"
        for boundary in (dt.date(2026, 11, 2), dt.date(2026, 11, 3)):
            with (
                self.subTest(boundary=boundary),
                TemporaryDirectory() as directory,
                chdir(directory),
                patch(
                    "tasks.project_data.query_project_base",
                ) as query,
                project_cycle(
                    now=dt.datetime(2026, 11, 4, 20, tzinfo=dt.UTC),
                    boundary_date=boundary,
                ),
                self.assertRaisesRegex(ValueError, "No complete daily"),
            ):
                read_membership(site, "Games")
            query.assert_not_called()


class TestProjectCollection(TestCase):
    """Recover each database independently at the current UTC date."""

    @staticmethod
    def test_before_activation_never_constructs_clients() -> None:
        """Skip pre-activation source collection."""
        with patch.object(collection_job.project_capture, "refresh") as load:
            collection_job.run(now=dt.datetime(2026, 11, 2, tzinfo=dt.UTC))
        load.assert_not_called()

    def test_restart_continues_other_databases_on_partial_failure(
        self,
    ) -> None:
        """Commit a healthy database and defer dependent workers."""
        instant = dt.datetime(2026, 11, 5, 17, tzinfo=dt.UTC)
        captured = SimpleNamespace(observed_at=instant, members=pl.DataFrame())
        with (
            patch.object(collection_job, "collection_run"),
            patch.object(
                collection_job,
                "PROJECT_DATA_SCOPES",
                (
                    ("zh", "Games"),
                    ("zh", "Other"),
                    ("en", "Video games"),
                ),
            ),
            patch.object(
                collection_job.project_capture,
                "refresh",
                side_effect=[ConnectionError("replica"), captured],
            ) as load,
            patch.object(
                collection_job.project_capture, "capture"
            ) as snapshot,
            patch.object(collection_job.project_links, "refresh") as links,
            patch.object(collection_job._LOGGER, "exception"),  # ruff: ignore[private-member-access]
            self.assertRaises(ExceptionGroup),
        ):
            collection_job.run(now=instant)
        assert [call.args for call in load.call_args_list] == [
            ("zhwiki", ("Games", "Other"), instant),
            ("enwiki", ("Video games",), instant),
        ]
        snapshot.assert_called_once_with(
            "enwiki",
            "Video games",
            instant.date(),
            observed_at=instant,
            repair_invalid=False,
        )
        links.assert_not_called()
