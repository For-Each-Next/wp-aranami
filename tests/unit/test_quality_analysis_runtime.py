"""Verify isolated analysis workers and quarter-hour collection."""

# Observe owned process internals and explicit runtime limits.
# ruff: file-ignore[magic-value-comparison,private-member-access,pytest-unittest-raises-assertion,suspicious-subprocess-import]

from __future__ import annotations

import datetime as dt
import io
import math
import subprocess
from contextlib import nullcontext, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from typing import TYPE_CHECKING
from unittest import TestCase
from unittest.mock import ANY, Mock, call, patch

import polars as pl
from apscheduler.triggers.cron import CronTrigger
from status_fixtures import execution_record

from data.articles import current_authorship, current_quality, quality_analysis
from data.revision_invalidations import notify
from data.runtime import status
from runtime.backfills import quality_analysis as worker
from shared.config import COLLECTION_DEFINITIONS
from tasks.articles import current_authorship as authorship_sources

if TYPE_CHECKING:
    from collections.abc import Callable

_BOOT = "a" * 32
_RUN = "b" * 32


class AnalysisWorkerTests(TestCase):
    """Keep native allocation pools in the bounded worker process."""

    @staticmethod
    def test_saved_output_rebuilds_both_history_directories() -> None:
        """Restore both histories after a restriction."""
        root = Path("/runtime")
        with (
            patch.object(worker, "_refresh_saved_quality") as refresh,
            patch.object(worker, "prepare_quality_pages") as pages,
            patch.object(
                worker.quality_history, "prepare_directory"
            ) as history,
        ):
            worker.publish_saved_quality(root)
        refresh.assert_called_once_with(root)
        pages.assert_called_once_with(root)
        assert history.call_args_list == [
            call(root),
            call(root, wiki="enwiki"),
        ]

    @staticmethod
    def test_nested_worker_honors_reserved_recovery_time() -> None:
        """Fit cleanup and coverage into the parent's deadline."""
        child = Mock()
        child.wait.return_value = child.poll.return_value = 0
        with (
            patch.object(worker, "worker_deadline", return_value=100),
            patch.object(worker, "monotonic", return_value=20),
            patch.object(
                worker,
                "article_backfill_deadline",
                side_effect=lambda now: now + dt.timedelta(minutes=5),
            ),
            patch.object(
                worker,
                "collection_run",
                return_value=nullcontext(Mock(run_id=_RUN)),
            ),
            patch.object(worker, "get_boot_id", return_value=_BOOT),
            patch.object(
                worker.subprocess, "Popen", return_value=child
            ) as spawn,
        ):
            worker.refresh_quality_authorship(toolforge_job=True)
        args = spawn.call_args.args[0]
        assert math.isclose(float(args[args.index("--time-budget") + 1]), 40)
        child.wait.assert_called_once_with(timeout=50)

    @staticmethod
    def test_live_cohort_precedes_slow_metadata() -> None:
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
            "annotations",
            "metadata",
        ]
        assert collect.call_args.args == (site, members)
        assert collect.call_args.kwargs["visibility"] is visibility
        assert collect.call_args.kwargs["observed_at"] == observed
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
                "creator_observations",
                return_value=pl.DataFrame({
                    "page_id": [1],
                    "revision_id": [21],
                    "creator": ["Original"],
                }),
            ) as source,
            patch.object(
                authorship_sources,
                "editor_observations",
                return_value=pl.DataFrame(
                    [(1, 21, ["Minor editor"], [3])],
                    schema=current_authorship.EDITOR_SCHEMA,
                    orient="row",
                ),
            ) as editors,
            patch.object(worker, "observe_heads", return_value=visibility),
            patch.object(worker, "collect", side_effect=TimeoutError("prose")),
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
            source.assert_called_once_with(site, {1: 21}, runtime=runtime)
            editors.assert_called_once_with(
                site, {1: 21}, runtime=runtime, include_edit_counts=True
            )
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
            assert projected["1"]["edit_counts"] == {"Minor editor": 3}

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

    @staticmethod
    def test_prose_worker_leaves_admission_to_the_time_budget() -> None:
        """Use the worker deadline without a total first-attempt cap."""
        child = Mock()
        child.wait.return_value = child.poll.return_value = 0
        with (
            patch.object(
                worker,
                "collection_run",
                return_value=nullcontext(Mock(run_id=_RUN)),
            ),
            patch.object(
                worker.subprocess, "Popen", return_value=child
            ) as spawn,
        ):
            worker.refresh_quality_analysis()
        command = spawn.call_args.args[0]
        assert "--max-pages" not in command
        assert command[command.index("--time-budget") + 1] == "60"
        with patch.object(worker, "_collect") as collect:
            worker.main(command[command.index("--collect") :])
        collect.assert_called_once_with(
            Path.cwd(), worker.get_boot_id(), None, 60, "quality-analysis"
        )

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
        observed_at = dt.datetime(2026, 12, 12, 11, 15, 21, tzinfo=dt.UTC)
        members = object()
        site = object()
        with (
            patch.object(worker.signal, "signal") as signals,
            patch.object(worker.os, "chdir") as directory,
            patch.object(
                worker.project_base, "observed_at", return_value=observed_at
            ),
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
        assert collect.call_args.kwargs["observed_at"] == observed_at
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
    def test_cached_sources_release_time_for_rating_cutoffs() -> None:
        """Pass unused time to the later stages without raising caps."""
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
                time_budget=120,
                should_yield=ANY,
                unavailable_revisions=unavailable,
                collect_creators=False,
            )
            assert not versions.call_args.kwargs["should_yield"]()
            should_yield.return_value = True
            assert versions.call_args.kwargs["should_yield"]()
            editors.reset_mock()
            versions.reset_mock()
            worker._collect_authorship(
                site,
                members,
                Path(),
                max_pages=80,
                time_budget=240,
                should_yield=should_yield,
            )
            editors.assert_not_called()
            versions.assert_not_called()

    @staticmethod
    def test_busy_sources_share_the_window_after_worker_setup() -> None:
        """Preserve current replay and cutoff time during a backlog."""
        clock = Mock(return_value=100)
        observed = dt.datetime(2026, 12, 12, 11, 15, 21, tzinfo=dt.UTC)
        starts = []

        def membership(*_args: object) -> Mock:
            clock.return_value += 10
            return Mock()

        def consume(
            *_args: object,
            observed_at: dt.datetime,
            time_budget: float,
            should_yield: Callable[[], bool],
            **_options: object,
        ) -> None:
            assert observed_at == observed
            assert not should_yield()
            starts.append(clock.return_value)
            clock.return_value += time_budget

        with (
            patch.dict(worker.os.environ, {"ARANAMI_TOOLFORGE_WORKER": "1"}),
            patch.object(worker, "monotonic", clock),
            patch.object(worker.signal, "signal"),
            patch.object(worker.os, "chdir"),
            patch.object(
                worker,
                "collection_lease",
                return_value=nullcontext(enter_result=True),
            ),
            patch.object(
                worker.project_base, "observed_at", return_value=observed
            ),
            patch.object(worker, "configure_pywikibot"),
            patch.object(worker.pywikibot, "Site"),
            patch.object(worker, "project_cycle", return_value=nullcontext()),
            patch.object(
                worker, "query_pages_by_wikiproject", side_effect=membership
            ),
            patch.object(worker, "unavailable_heads"),
            patch.object(
                worker, "refresh_current_versions", side_effect=consume
            ) as versions,
            patch.object(
                worker, "refresh_article_editor_histories", side_effect=consume
            ) as editors,
            patch.object(
                worker, "refresh_rating_history", side_effect=consume
            ) as ranges,
            patch.object(
                worker, "refresh_rating_cutoffs", side_effect=consume
            ) as cutoffs,
        ):
            worker._collect(Path(), None, 80, 70, "quality-authorship")
        assert starts == [110, 140, 147.5, 162.5]
        assert clock.return_value == 170
        assert [
            step.call_args.kwargs["time_budget"]
            for step in (versions, editors, ranges, cutoffs)
        ] == [30, 7.5, 15, 7.5]

    @staticmethod
    def test_replay_overrun_stops_new_acquisition() -> None:
        """Respect the shared deadline when a source returns late."""
        clock = Mock(return_value=100)

        def overrun(
            *_args: object,
            time_budget: float,
            should_yield: Callable[[], bool],
            **_options: object,
        ) -> None:
            clock.return_value += time_budget
            assert should_yield()
            clock.return_value += 31

        with (
            patch.object(worker, "monotonic", clock),
            patch.object(worker, "unavailable_heads"),
            patch.object(
                worker, "refresh_current_versions", side_effect=overrun
            ),
            patch.object(
                worker, "refresh_article_editor_histories"
            ) as editors,
            patch.object(worker, "refresh_rating_history") as ranges,
            patch.object(worker, "refresh_rating_cutoffs") as cutoffs,
        ):
            worker._collect_authorship(
                Mock(),
                Mock(),
                Path(),
                max_pages=80,
                time_budget=60,
                should_yield=Event().is_set,
            )
        editors.assert_not_called()
        ranges.assert_not_called()
        cutoffs.assert_not_called()

    def test_failed_replay_keeps_late_rating_checkpoint(self) -> None:
        """Save independent history without admitting a late lookup."""
        clock = Mock(return_value=100)

        def overrun(*_args: object, **_options: object) -> None:
            clock.return_value += 61

        with (
            patch.object(worker, "monotonic", clock),
            patch.object(worker, "unavailable_heads"),
            patch.object(
                worker,
                "refresh_current_versions",
                side_effect=OSError("replay"),
            ),
            patch.object(
                worker, "refresh_article_editor_histories"
            ) as editors,
            patch.object(
                worker, "refresh_rating_history", side_effect=overrun
            ),
            patch.object(worker, "refresh_rating_cutoffs") as cutoffs,
            self.assertRaisesRegex(OSError, "replay"),
        ):
            worker._collect_authorship(
                Mock(),
                Mock(),
                Path(),
                max_pages=80,
                time_budget=60,
                should_yield=Event().is_set,
            )
        editors.assert_called_once()
        assert cutoffs.call_args.kwargs["time_budget"] == 0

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

    def test_visibility_change_releases_the_statistics_worker(self) -> None:
        """Stop at the first poll after a withdrawal."""
        root = Path(self.enterContext(TemporaryDirectory()))
        elapsed = Mock(return_value=0)
        with (
            patch.dict(
                worker.os.environ,
                {
                    "ARANAMI_TOOLFORGE_WORKER": "1",
                    "ARANAMI_FETCH_ONLY": "1",
                },
            ),
            patch.object(worker, "monotonic", elapsed),
            patch.object(worker.signal, "signal"),
            patch.object(worker.os, "chdir"),
            patch.object(worker.project_base, "observed_at"),
            patch.object(worker, "configure_pywikibot"),
            patch.object(worker.pywikibot, "Site"),
            patch.object(worker, "project_cycle", return_value=nullcontext()),
            patch.object(worker, "query_pages_by_wikiproject"),
            patch.object(worker, "_should_yield", return_value=False),
            patch.object(worker, "_collect_group") as collect,
        ):
            worker._collect(root, _BOOT, 5, 60)
            should_yield = collect.call_args.kwargs["should_yield"]
            assert not should_yield()
            notify(root)
            elapsed.return_value += 1
            assert should_yield()

    def test_slow_poll_reuses_one_generation_until_replacement(self) -> None:
        """Allow edits after a slow check and detect a new report."""
        root = Path(self.enterContext(TemporaryDirectory()))
        report = execution_record(120)
        now = dt.datetime.fromisoformat(report["updated_at"])
        wall = Mock(wraps=dt)
        wall.datetime.now.return_value = now
        elapsed = Mock(return_value=0)
        observations = []

        def read(runtime: Path, *, cache: status.StatusReadCache) -> dict:
            result = status.read_status(runtime, cache=cache)
            observations.append(result["executions"])
            elapsed.return_value += 2
            return result

        idle = execution_record(119)
        idle["task_id"] = "quality-analysis"
        assert status.save_execution_status(idle["run_id"], idle, runtime=root)
        with (
            patch.dict(
                worker.os.environ,
                {
                    "ARANAMI_TOOLFORGE_WORKER": "1",
                    "ARANAMI_FETCH_ONLY": "1",
                },
            ),
            patch.object(worker, "dt", wall),
            patch.object(worker, "monotonic", elapsed),
            patch.object(worker.signal, "signal"),
            patch.object(worker.os, "chdir"),
            patch.object(worker.project_base, "observed_at", return_value=now),
            patch.object(worker, "configure_pywikibot"),
            patch.object(worker.pywikibot, "Site"),
            patch.object(worker, "project_cycle", return_value=nullcontext()),
            patch.object(worker, "query_pages_by_wikiproject"),
            patch.object(worker, "read_status", side_effect=read),
            patch.object(worker, "_collect_group") as collect,
        ):
            worker._collect(root, _BOOT, 5, 60)
            should_yield = collect.call_args.kwargs["should_yield"]
            elapsed.return_value += 0.5
            assert not should_yield()
            assert len(observations) == 1
            elapsed.return_value += 0.5
            assert not should_yield()
            assert observations[1] is observations[0]
            assert status.save_execution_status(
                report["run_id"], report, runtime=root
            )
            elapsed.return_value += 1
            assert should_yield()
            assert report["run_id"] in observations[2]

    def test_stop_or_deadline_during_poll_blocks_startup(self) -> None:
        """Recheck the stop flag and time before reading sources."""
        elapsed = Mock(return_value=0)
        stop = Event()

        def cancel(*_args: object, **_options: object) -> bool:
            stop.set()
            return False

        def expire(*_args: object, **_options: object) -> bool:
            elapsed.return_value += 2
            return False

        for wait in (cancel, expire):
            elapsed.return_value = 0
            stop.clear()
            with (
                self.subTest(reason=wait.__name__),
                patch.dict(
                    worker.os.environ, {"ARANAMI_TOOLFORGE_WORKER": "1"}
                ),
                patch.object(worker, "Event", return_value=stop),
                patch.object(worker.signal, "signal"),
                patch.object(worker, "monotonic", elapsed),
                patch.object(
                    worker, "_should_yield", side_effect=wait
                ) as poll,
                patch.object(worker.os, "chdir") as directory,
                patch.object(worker.project_base, "observed_at") as source,
            ):
                worker._collect(Path(), _BOOT, 5, 2)
                poll.assert_called_once()
                directory.assert_not_called()
                source.assert_not_called()

    @staticmethod
    def test_pending_regular_idle_reports_interrupt_statistics() -> None:
        """Yield before regular reports have an execution record."""
        clock = Mock(UTC=dt.UTC)
        clock.datetime.now.return_value.minute = 32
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
            32,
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
    def test_quarter_hour_slots_avoid_the_protected_admission_minute() -> None:
        """Admit backfill two minutes after each refresh boundary."""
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
            ) == due + dt.timedelta(minutes=15)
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
