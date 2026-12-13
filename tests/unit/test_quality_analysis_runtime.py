"""Verify isolated analysis workers and hourly idle collection."""

# Observe owned process internals and explicit runtime limits.
# ruff: file-ignore[magic-value-comparison,private-member-access,pytest-unittest-raises-assertion,suspicious-subprocess-import]

from __future__ import annotations

import datetime as dt
import io
import subprocess
from contextlib import nullcontext, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, call, patch

import polars as pl
from apscheduler.triggers.cron import CronTrigger

from data.articles import current_authorship, current_quality, quality_analysis
from runtime.backfills import quality_analysis as worker
from shared.config import COLLECTION_DEFINITIONS
from tasks.articles import current_authorship as authorship_sources

_BOOT = "a" * 32
_RUN = "b" * 32


class AnalysisWorkerTests(TestCase):
    """Keep native allocation pools in the bounded worker process."""

    @staticmethod
    def test_live_cohort_and_activity_precede_slow_metadata() -> None:
        """Verify early checkpoints before slow metadata."""
        stop = Event()
        site, members = Mock(), Mock()
        visibility = Mock()
        observed = dt.datetime(2026, 12, 10, 11, 5, tzinfo=dt.UTC)
        steps = Mock()
        with (
            patch.object(worker, "refresh_article_creators") as creators,
            patch.object(
                worker, "observe_heads", return_value=visibility
            ) as heads,
            patch.object(worker, "collect") as collect,
            patch.object(
                worker, "refresh_article_editor_histories"
            ) as editors,
            patch.object(
                worker, "refresh_quality_author_activity"
            ) as activity,
            patch.object(worker, "refresh_quality_annotations") as annotations,
            patch.object(
                worker,
                "_collect_metadata",
                side_effect=lambda *_args, **_options: stop.set(),
            ) as metadata,
            patch.object(worker, "refresh_rating_history") as ratings,
        ):
            steps.attach_mock(creators, "creators")
            steps.attach_mock(heads, "heads")
            steps.attach_mock(collect, "collect")
            steps.attach_mock(editors, "editors")
            steps.attach_mock(activity, "activity")
            steps.attach_mock(annotations, "annotations")
            steps.attach_mock(metadata, "metadata")
            worker.collect_live_metadata(
                site,
                members,
                runtime=Path(),
                observed_at=observed,
                should_yield=stop.is_set,
            )
        assert [stage for stage, _, _ in steps.mock_calls] == [
            "creators",
            "heads",
            "collect",
            "editors",
            "activity",
            "annotations",
            "metadata",
        ]
        assert collect.call_args.args == (site, members)
        assert collect.call_args.kwargs["visibility"] is visibility
        assert collect.call_args.kwargs["observed_at"] == observed
        activity.assert_called_once_with(site, runtime=Path())
        ratings.assert_not_called()

    def test_later_metadata_timeout_keeps_publishable_creators(self) -> None:
        """Keep early evidence and avoid rereading creators."""
        site = Mock()
        observed = dt.datetime(2026, 12, 12, 6, 45, tzinfo=dt.UTC)
        members = pl.DataFrame({
            "page_id": [1],
            "page_revision": [21],
            "page_namespace": [0],
            "page_is_redirect": [0],
            "pa_class": ["乙"],
            "full_title": ["Game"],
        })
        articles = pl.DataFrame(
            [
                {
                    "page_id": 1,
                    "title": "Game",
                    "grade": "B",
                    "importance": "Mid",
                    "article_revision_id": 21,
                    "observed_at": observed,
                    "measurement_contract": "fixture",
                }
            ],
            schema=quality_analysis.ARTICLE_SCHEMA,
        )
        visibility = Mock(
            unavailable=pl.DataFrame(
                schema=dict.fromkeys(current_authorship.KEY, pl.Int64)
            )
        )
        with (
            TemporaryDirectory() as directory,
            patch.object(
                authorship_sources,
                "article_revision_creators",
                return_value=pl.DataFrame({
                    "page_id": [1],
                    "revision_id": [21],
                    "creator": ["Original"],
                }),
            ) as source,
            patch.object(
                authorship_sources,
                "article_revision_editors",
                return_value=pl.DataFrame(
                    [(1, 21, ["Minor editor"])],
                    schema=current_authorship.EDITOR_SCHEMA,
                    orient="row",
                ),
            ) as editors,
            patch.object(worker, "observe_heads", return_value=visibility),
            patch.object(worker, "collect", side_effect=TimeoutError("prose")),
            patch.object(worker, "refresh_quality_author_activity"),
            patch.object(worker, "refresh_quality_annotations"),
            patch.object(worker, "_collect_metadata"),
            patch.object(worker, "refresh_rating_history"),
            patch.object(worker, "refresh_rating_cutoffs"),
            patch.object(worker, "refresh_current_versions") as versions,
        ):
            runtime = Path(directory)
            quality_analysis.checkpoint(
                runtime, members=articles, observed_at=observed
            )
            with self.assertRaises(ExceptionGroup) as failure:
                worker.collect_live_metadata(
                    site,
                    members,
                    runtime=runtime,
                    observed_at=observed,
                    should_yield=Event().is_set,
                )
            assert [type(error) for error in failure.exception.exceptions] == [
                TimeoutError,
            ]
            source.assert_called_once_with(site, {1: 21})
            editors.assert_called_once_with(site, {1: 21})
            assert versions.call_args.kwargs["collect_creators"] is False
            assert current_authorship.load_creators(runtime)[
                "creator"
            ].item() == ("Original")
            assert current_quality.refresh_saved_quality(runtime)
            projected = current_quality.read_current_quality(
                runtime, all_grades=True
            )["analysis"]["article_metadata"]
            assert projected["1"]["creator"] == "Original"
            assert projected["1"]["public_editors"] == ["Minor editor"]

    @staticmethod
    def test_yield_before_or_after_creators_stops_later_reads() -> None:
        """Honor the live window before attempting another source."""
        stop = Event()
        stop.set()
        observed = dt.datetime(2026, 12, 12, 6, 45, tzinfo=dt.UTC)
        with (
            patch.object(
                worker,
                "refresh_article_creators",
                side_effect=lambda *_args, **_options: stop.set(),
            ) as creators,
            patch.object(worker, "observe_heads") as heads,
            patch.object(
                worker, "refresh_quality_author_activity"
            ) as activity,
        ):
            for _ in range(2):
                worker.collect_live_metadata(
                    Mock(),
                    Mock(),
                    runtime=Path(),
                    observed_at=observed,
                    should_yield=stop.is_set,
                )
                stop.clear()
        creators.assert_called_once()
        heads.assert_not_called()
        activity.assert_not_called()

    def test_saved_report_errors_do_not_prevent_startup_or_worker_progress(
        self,
    ) -> None:
        """Keep optional projection errors at the runtime boundary."""
        for error in (
            OSError("storage unavailable"),
            ValueError("bad saved input"),
        ):
            with (
                patch.object(
                    worker,
                    "_refresh_saved_quality",
                    side_effect=error,
                ),
                self.assertLogs(worker.__name__, level="WARNING"),
            ):
                assert worker.refresh_saved_quality(Path("/runtime")) is False

    @staticmethod
    def test_child_pins_source_without_capturing_output() -> None:
        """Inherit diagnostics and reap the pinned interpreter."""
        child = Mock()
        child.wait.return_value = child.poll.return_value = 0
        with (
            patch.object(
                worker,
                "collection_run",
                return_value=nullcontext(Mock(run_id=_RUN)),
            ) as execution,
            patch.object(worker, "get_boot_id", return_value=_BOOT),
            patch.object(
                worker.subprocess,
                "Popen",
                return_value=child,
            ) as spawn,
            patch.dict(worker.os.environ, {"PYTHONPATH": "/unreviewed"}),
        ):
            worker.refresh_quality_analysis()
        args, options = spawn.call_args
        assert args[0][:4] == [
            worker.sys.executable,
            "-B",
            "-m",
            "runtime.backfills.quality_analysis",
        ]
        assert args[0][args[0].index("--owner-boot") + 1] == _BOOT
        assert options["cwd"] == Path.cwd().resolve()
        assert options["env"]["PYTHONPATH"] == str(
            Path(worker.__file__).resolve().parents[2],
        )
        assert options["env"]["PYTHONDONTWRITEBYTECODE"] == "1"
        assert options["env"]["ARANAMI_DATASET_RUN_ID"] == _RUN
        assert options["env"]["POLARS_MAX_THREADS"]
        assert not {"stdout", "stderr", "shell"} & set(options)
        child.wait.assert_called_once_with(timeout=180)
        child.terminate.assert_not_called()
        execution.assert_called_once_with(
            "quality-analysis",
            trigger="scheduled",
        )

    def test_timeout_terminates_and_reaps_before_returning(self) -> None:
        """Retain ownership until a timed-out child actually exits."""
        child = Mock()
        child.poll.return_value = None
        child.wait.side_effect = [
            subprocess.TimeoutExpired("worker", 180),
            0,
        ]
        with (
            patch.object(
                worker,
                "collection_run",
                return_value=nullcontext(Mock(run_id=_RUN)),
            ),
            patch.object(worker.subprocess, "Popen", return_value=child),
            self.assertRaises(subprocess.TimeoutExpired),
        ):
            worker.refresh_quality_analysis()
        child.terminate.assert_called_once_with()
        child.kill.assert_not_called()
        assert child.wait.call_args_list == [
            call(timeout=180),
            call(timeout=10),
        ]

    def test_interrupted_worker_is_killed_if_it_ignores_stop(self) -> None:
        """Reap unresponsive children on parent cancellation."""
        child = Mock()
        child.poll.return_value = None
        child.wait.side_effect = [
            KeyboardInterrupt,
            subprocess.TimeoutExpired("worker", 10),
            0,
        ]
        with (
            patch.object(
                worker,
                "collection_run",
                return_value=nullcontext(Mock(run_id=_RUN)),
            ),
            patch.object(worker.subprocess, "Popen", return_value=child),
            self.assertRaises(KeyboardInterrupt),
        ):
            worker.refresh_quality_analysis()
        child.terminate.assert_called_once_with()
        child.kill.assert_called_once_with()
        assert child.wait.call_args_list[-1] == call()

    def test_nonzero_child_is_reported_after_reaping(self) -> None:
        """Report failed workers after preserving their checkpoints."""
        child = Mock()
        child.wait.return_value = child.poll.return_value = 7
        with (
            patch.object(
                worker,
                "collection_run",
                return_value=nullcontext(Mock(run_id=_RUN)),
            ),
            patch.object(worker.subprocess, "Popen", return_value=child),
            self.assertRaises(subprocess.CalledProcessError) as raised,
        ):
            worker.refresh_quality_analysis()
        assert raised.exception.returncode == 7
        child.terminate.assert_not_called()

    def test_help_and_invalid_bounds_never_collect(self) -> None:
        """Inspect invalid commands without collecting sources."""
        with patch.object(worker, "_collect") as collect:
            with redirect_stdout(io.StringIO()), self.assertRaises(SystemExit):
                worker.main(["--help"])
            for options in (
                [],
                ["--collect", "--max-pages", "501"],
                ["--collect", "--time-budget", "nan"],
                ["--collect", "--owner-boot", "unknown"],
            ):
                with self.assertRaises(SystemExit):
                    worker.main(options)
            collect.assert_not_called()

    @staticmethod
    def test_worker_reuses_a_shared_cycle_with_bounded_collection() -> None:
        """Acquire only inside the child and expose cooperative stop."""
        root = Path.cwd()
        members = object()
        site = object()
        with (
            patch.object(worker.signal, "signal") as signals,
            patch.object(worker.os, "chdir") as directory,
            patch.object(worker, "configure_pywikibot") as configure,
            patch.object(worker.pywikibot, "Site", return_value=site),
            patch.object(
                worker,
                "project_cycle",
                return_value=nullcontext(),
            ) as cycle,
            patch.object(
                worker,
                "query_pages_by_wikiproject",
                return_value=members,
            ) as membership,
            patch.object(worker, "collect") as collect,
        ):
            worker._collect(root, None, 5, 2)
        configure.assert_called_once_with()
        directory.assert_called_once_with(root)
        assert cycle.call_args.kwargs["now"].tzinfo is dt.UTC
        membership.assert_called_once_with(site, "电子游戏")
        assert collect.call_args.args == (site, members)
        options = collect.call_args.kwargs
        assert {
            key: options[key]
            for key in (
                "runtime",
                "max_pages",
                "time_budget",
            )
        } == {"runtime": root, "max_pages": 5, "time_budget": 2}
        assert not options["should_yield"]()
        signals.call_args_list[0].args[1](worker.signal.SIGTERM, None)
        assert options["should_yield"]()

    @staticmethod
    def test_drain_before_start_constructs_no_source_clients() -> None:
        """Leave saved data untouched when the owner is stopping."""
        with (
            patch.object(worker.signal, "signal"),
            patch.object(worker, "_should_yield", return_value=True),
            patch.object(worker, "configure_pywikibot") as configure,
            patch.object(worker, "collect") as collect,
        ):
            worker._collect(Path(), _BOOT, 5, 2)
        configure.assert_not_called()
        collect.assert_not_called()


class AuthorWorkerTests(TestCase):
    """Keep current attribution independent of recognition."""

    @staticmethod
    def test_toolforge_worker_reserves_time_for_backfill_checkpoint() -> None:
        """Finish authorship cleanup before the next live poll."""
        clock = Mock(wraps=dt)
        clock.datetime.now.return_value = dt.datetime(
            2026,
            11,
            21,
            11,
            43,
            tzinfo=dt.UTC,
        )
        child = Mock()
        child.wait.return_value = child.poll.return_value = 0
        with (
            patch.object(worker, "dt", clock),
            patch.object(
                worker,
                "collection_run",
                return_value=nullcontext(Mock(run_id=_RUN)),
            ),
            patch.object(
                worker.subprocess,
                "Popen",
                return_value=child,
            ) as spawn,
        ):
            worker.refresh_quality_authorship(toolforge_job=True)
        command = spawn.call_args.args[0]
        assert command[command.index("--time-budget") + 1] == "75.0"
        child.wait.assert_called_once_with(timeout=85)

    @staticmethod
    def test_authorship_worker_has_larger_bounded_throughput() -> None:
        """Isolate useful bounded backfill capacity in a child."""
        child = Mock()
        child.wait.return_value = child.poll.return_value = 0
        with (
            patch.object(
                worker,
                "collection_run",
                return_value=nullcontext(Mock(run_id=_RUN)),
            ) as execution,
            patch.object(
                worker.subprocess,
                "Popen",
                return_value=child,
            ) as spawn,
        ):
            worker.refresh_quality_authorship()
        command = spawn.call_args.args[0]
        assert command[command.index("--task") + 1] == "quality-authorship"
        assert command[command.index("--max-pages") + 1] == "120"
        assert command[command.index("--time-budget") + 1] == "360"
        with patch.object(worker, "_collect") as collect:
            worker.main(command[command.index("--collect") :])
        collect.assert_called_once_with(
            Path.cwd(),
            worker.get_boot_id(),
            120,
            360,
            "quality-authorship",
        )
        child.wait.assert_called_once_with(timeout=480)
        execution.assert_called_once_with(
            "quality-authorship",
            trigger="scheduled",
        )

    @staticmethod
    def test_cached_ranges_leave_time_for_current_credit() -> None:
        """Give the remaining budget to local authorship analysis."""
        site, members, unavailable = object(), object(), object()
        should_yield = Mock(return_value=False)
        with (
            patch.object(worker, "monotonic", return_value=100),
            patch.object(worker, "refresh_rating_history") as ranges,
            patch.object(worker, "refresh_rating_cutoffs") as cutoffs,
            patch.object(worker, "refresh_current_versions") as versions,
            patch.object(
                worker, "refresh_article_editor_histories"
            ) as editors,
            patch.object(
                worker,
                "unavailable_heads",
                return_value=unavailable,
            ),
            patch.object(
                worker,
                "refresh_quality_author_activity",
            ) as activity,
        ):
            worker._collect_authorship(
                site,
                members,
                Path(),
                max_pages=80,
                time_budget=240,
                should_yield=should_yield,
            )
            editors.assert_called_once_with(
                site,
                members,
                runtime=Path(),
                time_budget=15,
                should_yield=should_yield,
                unavailable_revisions=unavailable,
            )
            ranges.assert_called_once_with(
                site,
                members,
                runtime=Path(),
                max_requests=80,
                time_budget=90,
                should_yield=should_yield,
            )
            cutoffs.assert_called_once_with(
                site,
                members,
                runtime=Path(),
                max_requests=80,
                time_budget=240,
                should_yield=should_yield,
            )
            versions.assert_called_once_with(
                site,
                members,
                runtime=Path(),
                max_requests=80,
                time_budget=240,
                should_yield=should_yield,
                unavailable_revisions=unavailable,
            )
            activity.assert_called_once_with(site, runtime=Path())
            activity.reset_mock()
            editors.reset_mock()
            versions.reset_mock()
            should_yield.return_value = True
            worker._collect_authorship(
                site,
                members,
                Path(),
                max_pages=80,
                time_budget=240,
                should_yield=should_yield,
            )
            activity.assert_not_called()
            editors.assert_not_called()
            versions.assert_not_called()

    @staticmethod
    def test_range_time_reduces_the_remaining_overall_deadline() -> None:
        """Use the remaining slice for current attribution."""
        for clock, expected in (
            ([100, 130, 150, 180], 160),
            ([100, 341, 341], None),
        ):
            with (
                patch.object(
                    worker,
                    "monotonic",
                    side_effect=clock,
                ),
                patch.object(worker, "refresh_rating_history"),
                patch.object(worker, "refresh_rating_cutoffs"),
                patch.object(worker, "refresh_current_versions") as versions,
                patch.object(worker, "refresh_article_editor_histories"),
                patch.object(worker, "unavailable_heads"),
                patch.object(
                    worker,
                    "refresh_quality_author_activity",
                ) as activity,
            ):
                worker._collect_authorship(
                    object(),
                    object(),
                    Path(),
                    max_pages=80,
                    time_budget=240,
                    should_yield=Mock(return_value=False),
                )
            if expected is None:
                versions.assert_not_called()
            else:
                assert versions.call_args.kwargs["time_budget"] == expected
                assert versions.call_args.kwargs["max_requests"] == 80
            activity.assert_called_once()

    @staticmethod
    def test_authorship_lease_precedes_any_source_client() -> None:
        """Skip a rival collector without reloading membership."""
        with (
            patch.object(worker.signal, "signal"),
            patch.object(worker.os, "chdir"),
            patch.object(
                worker,
                "collection_lease",
                return_value=nullcontext(enter_result=False),
            ) as lease,
            patch.object(worker, "configure_pywikibot") as configure,
            patch.object(worker, "query_pages_by_wikiproject") as membership,
            patch.object(worker, "_collect_authorship") as collect,
        ):
            worker._collect(Path(), None, 80, 240, "quality-authorship")
        lease.assert_called_once_with(Path(), "quality-authorship")
        configure.assert_not_called()
        membership.assert_not_called()
        collect.assert_not_called()


class AnalysisAdmissionTests(TestCase):
    """Yield to ordinary work and deployment."""

    @staticmethod
    def test_pending_regular_idle_reports_interrupt_statistics() -> None:
        """Yield before regular reports have an execution record."""
        clock = Mock(UTC=dt.UTC)
        clock.datetime.now.return_value.minute = 30
        schedule = {"queued_since": "2026-11-15T03:00:00+00:00"}
        scheduler = {
            "boot_id": _BOOT,
            "lifecycle": "running",
            "schedules": {"routines": {"assessment_lists": schedule}},
        }
        with (
            patch.object(worker, "dt", clock),
            patch.object(
                worker,
                "read_status",
                return_value={"services": {"scheduler": scheduler}},
            ),
        ):
            assert worker._should_yield(Path(), _BOOT, Event())
            scheduler["schedules"]["routines"] = {
                "quality-authorship": schedule,
            }
            assert not worker._should_yield(Path(), _BOOT, Event())

    @staticmethod
    def test_clock_foreground_and_owner_lifecycle() -> None:
        """Admit the selected recovery monitor during an idle minute."""
        clock = Mock(UTC=dt.UTC)
        clock.datetime.now.return_value = dt.datetime(
            2026,
            11,
            13,
            12,
            30,
            tzinfo=dt.UTC,
        )
        saved = {
            "services": {
                "scheduler": {
                    "boot_id": _BOOT,
                    "lifecycle": "running",
                },
            },
            "executions": {
                "self": {
                    "boot_id": _BOOT,
                    "task_id": "quality-analysis",
                    "outcome": "running",
                },
            },
        }
        stop = Event()
        with (
            patch.object(worker, "dt", clock),
            patch.object(worker, "read_status", return_value=saved) as read,
        ):
            assert not worker._should_yield(Path(), _BOOT, stop)
            saved["executions"]["self"]["task_id"] = "quality-authorship"
            assert not worker._should_yield(
                Path(),
                _BOOT,
                stop,
                "quality-authorship",
            )
            saved["executions"]["self"]["task_id"] = "quality-analysis"
            saved["executions"]["foreground"] = {
                "boot_id": _BOOT,
                "task_id": "project-data",
                "outcome": "queued",
            }
            assert worker._should_yield(Path(), _BOOT, stop)
            saved["executions"].pop("foreground")
            saved["services"]["scheduler"]["lifecycle"] = "draining"
            assert worker._should_yield(Path(), _BOOT, stop)
            saved["services"]["scheduler"].update(
                lifecycle="running",
                boot_id="b" * 32,
            )
            assert worker._should_yield(Path(), _BOOT, stop)
            read.reset_mock()
            clock.datetime.now.return_value = dt.datetime(
                2026,
                11,
                13,
                12,
                59,
                tzinfo=dt.UTC,
            )
            assert worker._should_yield(Path(), _BOOT, stop)
            read.assert_not_called()
            assert not worker._should_yield(Path(), None, stop)
            stop.set()
            assert worker._should_yield(Path(), None, stop)

    @staticmethod
    def test_hourly_phase_is_outside_the_protected_admission_minute() -> None:
        """Admit fast idle hours at their scheduled trigger."""
        boundary = dt.datetime(2026, 11, 13, 12, tzinfo=dt.UTC)
        clock = Mock(UTC=dt.UTC)
        for name in ("quality-analysis", "quality-authorship"):
            definition = COLLECTION_DEFINITIONS[name]
            trigger = CronTrigger(
                hour=definition.hour,
                minute=definition.minute,
                second=0,
                timezone=dt.UTC,
            )
            due = trigger.get_next_fire_time(None, boundary)
            assert due == boundary + dt.timedelta(minutes=2)
            assert trigger.get_next_fire_time(
                due,
                due + dt.timedelta(seconds=1),
            ) == due + dt.timedelta(hours=1)
            clock.datetime.now.return_value = due
            saved = {
                "services": {
                    "scheduler": {
                        "boot_id": _BOOT,
                        "lifecycle": "running",
                    },
                },
                "executions": {
                    "self": {
                        "boot_id": _BOOT,
                        "task_id": name,
                        "outcome": "running",
                    },
                },
            }
            with (
                patch.object(worker, "dt", clock),
                patch.object(worker, "read_status", return_value=saved),
            ):
                clock.datetime.now.return_value = boundary
                assert worker._should_yield(Path(), _BOOT, Event(), name)
                clock.datetime.now.return_value = due
                assert not worker._should_yield(Path(), _BOOT, Event(), name)
