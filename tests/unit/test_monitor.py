"""Verify UTC report schedules and monitor lifecycle offline."""

# Keep the repository's unittest runner and exception assertions.
# ruff: file-ignore[pytest-unittest-raises-assertion]

import datetime as dt
from contextlib import ExitStack
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest import TestCase
from unittest.mock import Mock, patch

from apscheduler.schedulers.base import STATE_PAUSED
from apscheduler.triggers.cron import CronTrigger

from data.runtime.status import read_status
from runtime.observability.schedule_status import write_schedule_status
from runtime.reporting import (
    assessment_lists,
    assessment_log,
    dyks,
    enwp_key_articles,
    new_pages,
    pageviews,
    pexbot,
)
from runtime.scheduling import monitor
from runtime.scheduling.idle_scheduler import IdleScheduler

_PAGEVIEWS_GRACE_SECONDS = 3_500
_FUTURE_SCHEDULE_YEAR = 2099


def _complete(
    finished: Event,
    *,
    mode: bool,
    **options: bool,
) -> None:
    """Signal a scheduled mock after checking its requested output mode.

    Args:
        finished: Event recording dispatch completion.
        mode: Expected preview mode.
        **options: Dispatch options, including preview selection.
    """
    if options["dry"] == mode:
        finished.set()


class _PausedScheduler(IdleScheduler):
    """Validate APScheduler registration without executing reports."""

    def start(self, *, paused: bool = False) -> None:
        """Start a paused scheduler whose due jobs remain unexecuted."""
        del paused
        super().start(paused=True)


class TestMonitor(TestCase):
    """Verify dispatch times, output mode, and safe singleton reuse."""

    def setUp(self) -> None:
        """Isolate the singleton, paths, and paused schedulers."""
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.schedulers: list[_PausedScheduler] = []
        for replacement in (
            patch("pathlib.Path.cwd", return_value=self.root),
            patch.object(monitor, "_scheduler", None),
            patch.object(monitor, "_dry", None),
            patch.object(
                monitor,
                "IdleScheduler",
                side_effect=self._create_scheduler,
            ),
        ):
            replacement.start()
            self.addCleanup(replacement.stop)
        self.addCleanup(self._stop_schedulers)

    def _create_scheduler(self, *, timezone: dt.tzinfo) -> _PausedScheduler:
        """Retain a paused scheduler for deterministic cleanup.

        Args:
            timezone: Explicit time zone supplied by the monitor.

        Returns:
            Paused scheduler using production cron registration.
        """
        scheduler = _PausedScheduler(timezone=timezone)
        self.schedulers.append(scheduler)
        return scheduler

    def _stop_schedulers(self) -> None:
        """Join every scheduler thread before restoring test patches."""
        for scheduler in self.schedulers:
            if scheduler.running:
                scheduler.shutdown(wait=True)

    def test_natural_logs_record_actual_start_and_shutdown_once(self) -> None:
        """Reuse a monitor without duplicate lifecycle messages."""
        scheduler = monitor.start(dry=True)
        assert monitor.start(dry=True) is scheduler
        scheduler.shutdown(wait=True)
        content = "".join(
            path.read_text()
            for path in (self.root / "logs/diagnostics").glob("*.log")
        )
        assert content.count("Aranami monitor started") == 1
        assert content.count("Aranami monitor stopped.") == 1
        assert "in preview mode" in content
        assert not list((self.root / "logs").glob("project.*.log"))

    def test_session_start_survives_reuse_and_resets_after_restart(
        self,
    ) -> None:
        """Retain session start until a fresh monitor is created."""
        scheduler = monitor.start(run_immediately=False)
        first = read_status(self.root)["services"]["scheduler"]
        assert first["started_at"] is not None
        assert monitor.start(run_immediately=False) is scheduler
        reused = read_status(self.root)["services"]["scheduler"]
        assert reused["started_at"] == first["started_at"]
        scheduler.shutdown(wait=True)
        stopped = read_status(self.root)["services"]["scheduler"]
        assert stopped["started_at"] == first["started_at"]
        assert stopped["lifecycle"] == "stopped"
        monitor.start(run_immediately=False)
        restarted = read_status(self.root)["services"]["scheduler"]
        assert restarted["started_at"] != first["started_at"]

    def test_shutdown_records_draining_until_workers_finish(self) -> None:
        """Retain stop-request timing until the executor finishes."""
        scheduler = monitor.start(run_immediately=False)
        first = read_status(self.root)["services"]["scheduler"]
        draining, release = Event(), Event()
        executor = scheduler._work  # ruff: ignore[private-member-access]
        shutdown = executor.shutdown

        def drain(*, wait: bool = True) -> None:
            """Hold shutdown after the scheduler changes its state."""
            draining.set()
            assert release.wait(5)
            shutdown(wait=wait)

        thread = Thread(target=scheduler.shutdown, kwargs={"wait": True})
        with patch.object(
            executor,
            "shutdown",
            side_effect=lambda wait: drain(wait=wait),
        ):
            thread.start()
            try:
                assert draining.wait(2)
                requested = read_status(self.root)["services"]["scheduler"]
                assert requested["lifecycle"] == "draining"
                assert requested["stopping_at"] is not None
                assert requested["stopped_at"] is None
                assert requested["started_at"] == first["started_at"]
                assert not scheduler.running
                write_schedule_status(
                    scheduler,
                    started_at=dt.datetime.fromisoformat(first["started_at"]),
                )
                refreshed = read_status(self.root)["services"]["scheduler"]
                assert refreshed["lifecycle"] == "draining"
                assert refreshed["stopping_at"] == requested["stopping_at"]
                assert refreshed["sequence"] > requested["sequence"]
            finally:
                release.set()
                thread.join(2)
        assert not thread.is_alive()
        stopped = read_status(self.root)["services"]["scheduler"]
        assert stopped["lifecycle"] == "stopped"
        assert stopped["stopping_at"] == requested["stopping_at"]
        assert stopped["stopped_at"] >= stopped["stopping_at"]

    @staticmethod
    def test_registered_jobs_match_standalone_routines() -> None:
        """Register all report functions with separate live contexts."""
        scheduler = monitor.start()
        expected = {
            "dyks": dyks.run,
            "new_pages": new_pages.run,
            "assessment_lists": assessment_lists.run,
            "assessment_log": assessment_log.run,
            "pageviews": pageviews.run,
            "enwp_key_articles": enwp_key_articles.run,
            "pexbot": pexbot.run,
        }
        jobs = {job.id: job for job in scheduler.get_jobs()}
        assert set(jobs) == set(expected)
        for name in expected:
            job = jobs[name]
            assert job.func is monitor.dispatch_scheduled_report
            assert job.args == (name,)
            assert job.kwargs == {"dry": False}
            assert job.max_instances == 1
            assert job.coalesce is True
            assert job.trigger.timezone == dt.UTC
        assert len({job.next_run_time for job in jobs.values()}) == 1
        assert jobs["pageviews"].misfire_grace_time == _PAGEVIEWS_GRACE_SECONDS
        for name in (
            "dyks",
            "new_pages",
            "assessment_log",
            "assessment_lists",
            "enwp_key_articles",
            "pexbot",
        ):
            assert jobs[name].misfire_grace_time is None

    @staticmethod
    def test_cron_times_follow_explicit_utc_schedule() -> None:
        """Resolve local timestamps into the UTC dispatch times."""
        now = dt.datetime(
            2026,
            10,
            3,
            8,
            1,
            tzinfo=dt.timezone(dt.timedelta(hours=8)),
        )
        expected = {
            "dyks": dt.datetime(2026, 10, 3, 0, 15, tzinfo=dt.UTC),
            "new_pages": dt.datetime(2026, 10, 3, 1, 0, tzinfo=dt.UTC),
            "assessment_lists": dt.datetime(
                2026,
                10,
                4,
                0,
                0,
                tzinfo=dt.UTC,
            ),
            "pageviews": dt.datetime(2026, 10, 3, 1, 0, tzinfo=dt.UTC),
            "assessment_log": dt.datetime(2026, 10, 4, 0, 0, tzinfo=dt.UTC),
            "enwp_key_articles": dt.datetime(
                2026,
                10,
                4,
                0,
                0,
                tzinfo=dt.UTC,
            ),
            "pexbot": dt.datetime(2026, 10, 4, 0, 0, tzinfo=dt.UTC),
        }
        for schedule in monitor.SCHEDULES:
            fire_time = schedule.trigger().get_next_fire_time(None, now)
            assert fire_time == expected[schedule.name]
        assessment = next(
            schedule
            for schedule in monitor.SCHEDULES
            if schedule.name == "assessment_lists"
        ).trigger()
        first = expected["assessment_lists"]
        actual = []
        previous = None
        for _ in range(5):
            previous = assessment.get_next_fire_time(
                previous,
                previous or first,
            )
            assert previous is not None
            actual.append(previous)
        assert actual == [
            dt.datetime(2026, 10, day, 0, 0, tzinfo=dt.UTC)
            for day in range(4, 9)
        ]

    @staticmethod
    def test_start_does_not_execute_and_dispatches_selected_job() -> None:
        """Start without wiki work, then dispatch one selected job."""
        callbacks = {schedule.name: Mock() for schedule in monitor.SCHEDULES}
        with ExitStack() as patches:
            for name, callback in callbacks.items():
                patches.enter_context(
                    patch(f"runtime.reporting.{name}.run", callback),
                )
            scheduler = monitor.start(dry=True)
        for callback in callbacks.values():
            callback.assert_not_called()
        job = scheduler.get_job("new_pages")
        assert job is not None
        with patch(
            "runtime.reporting.new_pages.run",
            callbacks["new_pages"],
        ):
            job.func(*job.args, **job.kwargs)
        callbacks["new_pages"].assert_called_once_with(
            dry=True,
            automatic=True,
        )
        for name, callback in callbacks.items():
            if name != "new_pages":
                callback.assert_not_called()
        assert all(job.kwargs == {"dry": True} for job in scheduler.get_jobs())

    def test_repeated_start_reuses_running_or_paused_monitor(self) -> None:
        """Preserve paused jobs when startup timing changes."""
        for dry in (False, True):
            for run_immediately in (False, True):
                with self.subTest(dry=dry, run_immediately=run_immediately):
                    first = monitor.start(
                        dry=dry,
                        run_immediately=run_immediately,
                    )
                    initial_times = {
                        job.id: job.next_run_time for job in first.get_jobs()
                    }
                    assert (
                        monitor.start(
                            dry=dry,
                            run_immediately=not run_immediately,
                        )
                        is first
                    )
                    assert {
                        job.id: job.next_run_time for job in first.get_jobs()
                    } == initial_times
                    assert len(first.get_jobs()) == len(monitor.SCHEDULES)
                    assert first.state == STATE_PAUSED
                    first.shutdown(wait=True)
        assert len(self.schedulers) == 4  # ruff: ignore[magic-value-comparison]

    def test_dispatch_hook_cannot_replace_an_active_monitor(self) -> None:
        """Require shutdown before changing the dispatch callback."""
        scheduler = monitor.start(run_immediately=False)
        dispatch = Mock(return_value=None)
        with self.assertRaisesRegex(ValueError, "dispatch callback"):
            monitor.start(dispatch=dispatch)
        scheduler.shutdown(wait=True)
        scheduler = monitor.start(
            dispatch=dispatch,
            run_immediately=False,
        )
        assert monitor.start(dispatch=dispatch) is scheduler
        job = scheduler.get_job("dyks")
        assert job is not None
        assert job.func is dispatch
        job.func(*job.args, **job.kwargs)
        dispatch.assert_called_once_with("dyks", dry=False)
        with self.assertRaisesRegex(ValueError, "dispatch callback"):
            monitor.start()

    @staticmethod
    def test_fresh_monitors_check_all_jobs_immediately_by_default() -> None:
        """Queue default startup checks in live and preview modes."""
        for dry in (False, True):
            before = dt.datetime.now(dt.UTC)
            scheduler = monitor.start(dry=dry)
            after = dt.datetime.now(dt.UTC)
            initial_times = {
                job.id: job.next_run_time for job in scheduler.get_jobs()
            }
            assert set(initial_times) == set(monitor.TASK_DEFINITIONS)
            assert all(
                before <= time <= after for time in initial_times.values()
            )
            assert monitor.start(dry=dry, run_immediately=False) is scheduler
            assert {
                job.id: job.next_run_time for job in scheduler.get_jobs()
            } == initial_times
            for schedule in monitor.SCHEDULES:
                job = scheduler.get_job(schedule.name)
                assert job is not None
                assert (
                    job.trigger.get_next_fire_time(
                        job.next_run_time,
                        job.next_run_time,
                    )
                    > job.next_run_time
                )
            scheduler.shutdown(wait=True)

    @staticmethod
    def test_delayed_start_waits_for_cron_times_in_both_modes() -> None:
        """Start both output modes at their next UTC cron times."""
        for dry in (False, True):
            before = dt.datetime.now(dt.UTC)
            scheduler = monitor.start(dry=dry, run_immediately=False)
            for job in scheduler.get_jobs():
                assert job.next_run_time >= before
                assert job.next_run_time.second == 0
                assert job.next_run_time.microsecond == 0
                assert job.next_run_time == job.trigger.get_next_fire_time(
                    None,
                    before,
                )
            scheduler.shutdown(wait=True)

    @staticmethod
    def test_immediate_start_dispatches_each_job_once_in_both_modes() -> None:
        """Execute startup mocks once before their future cron times."""
        for dry in (False, True):
            completed = {
                schedule.name: Event() for schedule in monitor.SCHEDULES
            }
            callbacks = {
                name: Mock(side_effect=partial(_complete, finished, mode=dry))
                for name, finished in completed.items()
            }
            trigger = CronTrigger(year=_FUTURE_SCHEDULE_YEAR, timezone=dt.UTC)
            with ExitStack() as patches:
                for name, callback in callbacks.items():
                    patches.enter_context(
                        patch(
                            f"runtime.reporting.{name}.run",
                            callback,
                        ),
                    )
                patches.enter_context(
                    patch.object(
                        monitor.RoutineSchedule,
                        "trigger",
                        return_value=trigger,
                    ),
                )
                scheduler = monitor.start(dry=dry, run_immediately=True)
                assert (
                    monitor.start(dry=dry, run_immediately=False) is scheduler
                )
                scheduler.resume()
                assert all(
                    finished.wait(timeout=5) for finished in completed.values()
                )
                scheduler.pause()
                assert all(
                    job.next_run_time.year == _FUTURE_SCHEDULE_YEAR
                    for job in scheduler.get_jobs()
                )
                assert (
                    monitor.start(dry=dry, run_immediately=True) is scheduler
                )
                scheduler.shutdown(wait=True)
            for name, callback in callbacks.items():
                options = (
                    {"automatic": True}
                    if name in {"new_pages", "pageviews"}
                    else {}
                )
                callback.assert_called_once_with(dry=dry, **options)

    def test_active_monitor_rejects_output_mode_change(self) -> None:
        """Require shutdown before switching dry or live mode."""
        for initial_dry in (False, True):
            scheduler = monitor.start(dry=initial_dry)
            with self.assertRaisesRegex(ValueError, "shutdown"):
                monitor.start(dry=not initial_dry)
            assert monitor.start(dry=initial_dry) is scheduler
            scheduler.shutdown(wait=True)

    def test_shutdown_allows_new_monitor_and_output_mode(self) -> None:
        """Replace stopped schedulers and allow a new output mode."""
        first = monitor.start(dry=True)
        first.shutdown(wait=True)
        second = monitor.start(dry=False)
        assert second is not first
        assert self.schedulers == [first, second]
        assert all(job.kwargs == {"dry": False} for job in second.get_jobs())

    def test_cache_clearing_precedes_new_scheduler_start(self) -> None:
        """Clear cache once while keeping logs and proposals."""
        for name in ("cache", "logs", "dry-run"):
            directory = self.root / name
            directory.mkdir()
            (directory / "keep.txt").write_text("data", encoding="utf-8")
        with patch.object(
            monitor,
            "clear_runtime_cache",
            wraps=monitor.clear_runtime_cache,
        ) as clear:
            scheduler = monitor.start(clear_cache=True)
            assert not (self.root / "cache").exists()
            assert (self.root / "logs" / "keep.txt").exists()
            assert (self.root / "dry-run" / "keep.txt").exists()
            with self.assertRaisesRegex(ValueError, "shutdown"):
                monitor.start(clear_cache=True)
            assert monitor.start() is scheduler
        clear.assert_called_once_with()

    def test_clear_caches_rejects_active_monitor(self) -> None:
        """Prevent cache removal while scheduled jobs may run."""
        monitor.start()
        with (
            patch.object(monitor, "clear_runtime_cache") as clear,
            self.assertRaisesRegex(ValueError, "shutdown"),
        ):
            monitor.clear_caches()
        clear.assert_not_called()

    @staticmethod
    def test_clear_caches_allows_stopped_monitor() -> None:
        """Allow one-shot cache clearing after scheduled jobs finish."""
        scheduler = monitor.start()
        scheduler.shutdown(wait=True)
        with patch.object(monitor, "clear_runtime_cache") as clear:
            monitor.clear_caches()
        clear.assert_called_once_with()
