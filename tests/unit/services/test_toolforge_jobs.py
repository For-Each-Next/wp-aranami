"""Verify grouped manifests, source handoffs and independent retries."""

# ruff: file-ignore[pytest-unittest-raises-assertion]

import datetime as dt
import signal
import subprocess  # ruff: ignore[suspicious-subprocess-import] - Simulate source timeout.
from concurrent.futures import ThreadPoolExecutor
from contextlib import chdir
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase, mock

import polars as pl

from data.collection_leases import collection_lease
from data.runtime import completion as report_completion
from data.runtime.status import read_status
from runtime.fetch.website import REVIEWS_OUTPUT
from runtime.reporting import website
from runtime.services import hourly, hub, lifecycle, maintenance, workloads
from runtime.services.maintenance import (
    _run_backfill,  # ruff: ignore[import-private-name] - Exercise scheduled admission.
    _run_due,  # ruff: ignore[import-private-name] - Exercise scheduled admission.
    _schedule,  # ruff: ignore[import-private-name] - Check cgroup admission.
)
from shared.config import PAGEVIEWS_START_HOUR, TASK_DEFINITIONS
from shared.support.files import atomic_json
from shared.toolforge.jobs import (
    ARTICLE_ASSESSMENT_HISTORY,
    ARTICLE_DATA,
    ARTICLE_HISTORY,
    ARTICLE_STATISTICS,
    DATA_FETCH,
    HUB,
    HUB_CPU,
    HUB_MEMORY,
    JOB_DEFINITIONS,
    MAINTENANCE,
    MAINTENANCE_CPU,
    MAINTENANCE_MEMORY,
    PAGEVIEWS,
    PROJECT_HOURLY,
    PROJECT_REVISIONS,
    PROJECT_SNAPSHOT,
    REPORT_UPDATE,
    TALK_REVISIONS,
    WEB,
    WEB_MEMORY,
    WEB_QUERY,
    WEBSERVICE,
    WEBSERVICE_MEMORY,
    WEBSITE_BADGES,
    WEBSITE_FETCH,
    WEBSITE_PAGEVIEWS,
    WEBSITE_REVIEWS,
    WORKLOAD_SERVICES,
    job_definitions,
    job_name,
    save_installed_schedules,
)
from shared.toolforge.state import (
    ACTIVE_PATH,
    GROUPED_PATH,
    HOURLY_ACTIVE,
    STATE_DIRECTORY,
    article_source_deadline,
    completed,
    fetch_outcome,
    hour,
    midnight,
    pageviews_cycle,
    record_completion,
    record_fetch,
)


class TestJobDefinitions(TestCase):
    """Cover grouped workload ownership and planned memory use."""

    @staticmethod
    def test_grouped_manifest() -> None:
        """Check the four continuous services and their workloads."""
        root = Path("/data/project/aranami")
        definitions = job_definitions(root)
        assert {row["name"] for row in definitions} == {
            job_name(WEB),
            job_name(HUB),
            job_name(WEBSERVICE),
            job_name(MAINTENANCE),
        }
        frontend = definitions[0]
        assert frontend["continuous"] is True
        assert frontend["publish"] == "/"
        assert frontend["command"].endswith("/run-frontend.sh")
        assert (frontend["mem"], frontend["cpu"]) == ("256Mi", 3)
        hub = next(row for row in definitions if row["name"] == job_name(HUB))
        assert hub["continuous"] is True
        assert (hub["mem"], hub["cpu"]) == ("4096Mi", 3)
        assert "timeout" not in hub
        assert "schedule" not in hub
        backend = next(
            row for row in definitions if row["name"] == job_name(WEBSERVICE)
        )
        assert backend["continuous"] is True
        assert backend["command"].endswith("/run-web.sh --webservice")
        assert (backend["mem"], backend["cpu"], backend["port"]) == (
            "2048Mi",
            3,
            8080,
        )
        assert "publish" not in backend
        assert "schedule" not in backend
        service = next(
            row for row in definitions if row["name"] == job_name(MAINTENANCE)
        )
        assert service["continuous"] is True
        assert service["command"].endswith("data-maintenance --continuous")
        assert (service["mem"], service["cpu"]) == ("1280Mi", 3)
        assert {"timeout", "schedule", "retry"}.isdisjoint(service)
        assert JOB_DEFINITIONS.keys() <= WORKLOAD_SERVICES.keys()
        assert WORKLOAD_SERVICES[ARTICLE_STATISTICS] == MAINTENANCE
        assert WORKLOAD_SERVICES[ARTICLE_ASSESSMENT_HISTORY] == MAINTENANCE
        assert WORKLOAD_SERVICES["quality-analysis"] == DATA_FETCH
        assert WORKLOAD_SERVICES["quality-authorship"] == DATA_FETCH

    @staticmethod
    def test_scheduled_workers_fit_with_maintenance() -> None:
        """Leave room for staging alongside all continuous jobs."""
        quota_mib = 8192
        staging = 512
        required = (
            WEB_MEMORY
            + HUB_MEMORY
            + WEBSERVICE_MEMORY
            + MAINTENANCE_MEMORY
            + staging
        )
        assert required <= quota_mib


class _ServiceRuntime(TestCase):
    """Provide an isolated runtime for service admission tests."""

    def setUp(self) -> None:
        """Select an isolated runtime and a fixed UTC hour."""
        self.runtime = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(chdir(self.runtime))
        self.now = dt.datetime(2026, 11, 21, 0, 12, tzinfo=dt.UTC)
        self.cycle = hour(self.now)
        self.clock = mock.Mock(wraps=dt)
        self.clock.UTC = dt.UTC
        self.clock.datetime.now.return_value = self.now
        self.enterContext(mock.patch.object(hourly, "dt", self.clock))
        self.enterContext(mock.patch.object(maintenance, "dt", self.clock))
        self.worker = self.enterContext(
            mock.patch.object(hourly, "_run_child"),
        )

    @staticmethod
    def enable() -> None:
        """Enable only the new schedules."""
        ACTIVE_PATH.parent.mkdir(parents=True)
        ACTIVE_PATH.touch()
        GROUPED_PATH.touch()


class TestArticleDirectoryScheduling(_ServiceRuntime):
    """Verify both directories refresh under a loaded hub."""

    def test_directories_run_before_slow_talk_collection(self) -> None:
        """Refresh both directories before the talk scan."""
        self.enable()
        poll = self.cycle.replace(hour=11, minute=5)
        self.clock.datetime.now.return_value = poll
        chinese_members = pl.DataFrame({"page_id": [10]})
        stages = mock.Mock()

        def spend_metadata_window(*_args: object, **options: object) -> None:
            """Continue to the talk scan at the live metadata cutoff."""
            should_yield = options["should_yield"]
            assert callable(should_yield)
            assert not should_yield()
            self.clock.datetime.now.return_value = poll + dt.timedelta(
                seconds=100,
            )
            assert should_yield()

        def exhaust_interval(*_args: object, **_options: object) -> None:
            self.clock.datetime.now.return_value = article_source_deadline(
                poll
            )

        snapshot = mock.Mock(
            manifest={"calculated_at": poll.isoformat()},
            tables={"members": pl.DataFrame({"page_id": [17]})},
        )
        with (
            mock.patch.object(workloads, "dt", self.clock),
            mock.patch.object(workloads, "configure_pywikibot"),
            mock.patch.object(workloads.pywikibot, "Site"),
            mock.patch.object(
                workloads, "latest_snapshot", return_value=snapshot
            ),
            mock.patch.object(
                workloads,
                "_live_article_observation",
                return_value=(mock.Mock(), chinese_members, poll),
            ),
            mock.patch.object(
                workloads.english_directory, "refresh"
            ) as directory,
            mock.patch.object(
                workloads.quality_analysis,
                "collect_live_metadata",
                side_effect=spend_metadata_window,
            ) as metadata,
            mock.patch.object(
                workloads.talk_revisions,
                "refresh_inputs",
                side_effect=exhaust_interval,
            ) as talk_revisions,
        ):
            stages.attach_mock(directory, "english")
            stages.attach_mock(metadata, "chinese")
            stages.attach_mock(talk_revisions, "talk_revisions")
            workloads.run_workload("fetch", ARTICLE_DATA, poll)
        assert [call[0] for call in stages.mock_calls] == [
            "english",
            "chinese",
            "talk_revisions",
        ]
        assert directory.call_args.args[1] is snapshot.tables["members"]
        assert metadata.call_args.args[1] is chinese_members


class TestHandoff(_ServiceRuntime):
    """Simulate scheduled phases without any wiki requests."""

    def test_paused_services_make_no_requests(self) -> None:
        """Staged CronJobs cannot dispatch while admission is paused."""
        hourly.run_service(PROJECT_SNAPSHOT)
        self.worker.assert_not_called()

    @staticmethod
    def test_hub_checks_both_workflows_at_startup() -> None:
        """Start both UTC callbacks and drain them on shutdown."""
        fetch_started, pageviews_started = Event(), Event()

        def wait_for_start(*_args: object) -> None:
            """Stop the hub after both callbacks start."""
            assert fetch_started.wait(5)
            assert pageviews_started.wait(5)

        with (
            mock.patch.object(
                hub,
                "run_hourly",
                side_effect=lambda _stopped: fetch_started.set(),
            ),
            mock.patch.object(hub, "run_article_data"),
            mock.patch.object(
                hub,
                "run_service",
                side_effect=lambda _name, _stopped: pageviews_started.set(),
            ) as pageviews,
            mock.patch.object(
                lifecycle,
                "_wait_for_stop",
                side_effect=wait_for_start,
            ),
        ):
            hub.run()
        pageviews.assert_called_once_with(PAGEVIEWS, mock.ANY)

    def test_live_owner_is_exclusive(self) -> None:
        """Skip a launch while another worker owns the service."""
        self.enable()
        with collection_lease(
            self.runtime,
            f"{PROJECT_SNAPSHOT}-service",
        ) as acquired:
            assert acquired
            hourly.run_service(PROJECT_SNAPSHOT)
        self.worker.assert_not_called()

    def test_query_job_defers_during_routine_fetch(self) -> None:
        """Dispatch the query worker separately from routine fetch."""
        self.enable()
        record_fetch(self.runtime, self.cycle, "running")
        hourly.run_service(WEB_QUERY)
        self.worker.assert_not_called()
        assert not completed(self.runtime, WEB_QUERY, self.cycle)
        record_fetch(self.runtime, self.cycle, "succeeded")
        hourly.run_service(WEB_QUERY)
        self.worker.assert_called_once_with(
            "fetch",
            WEB_QUERY,
            self.cycle,
            mock.ANY,
        )
        assert completed(self.runtime, WEB_QUERY, self.cycle)
        assert fetch_outcome(self.runtime, self.cycle) == "succeeded"

    def test_fetch_and_analysis_follow_the_same_hour(self) -> None:
        """Run the snapshot, fetch and publication in one pass."""
        self.enable()
        with mock.patch.object(hourly, "sleep") as wait:
            hourly.run_hourly()
        wait.assert_not_called()
        assert fetch_outcome(self.runtime, self.cycle) == "succeeded"
        assert mock.call("fetch", PAGEVIEWS, mock.ANY, mock.ANY) not in (
            self.worker.call_args_list
        )
        assert completed(
            self.runtime, f"fetch-{WEBSITE_PAGEVIEWS}", self.cycle
        )
        hourly.run_service(PAGEVIEWS)
        phases = [call.args[:2] for call in self.worker.call_args_list]
        assert phases[0] == ("fetch", PROJECT_SNAPSHOT)
        assert phases.index(("fetch", PROJECT_HOURLY)) < phases.index((
            "fetch",
            "dyks",
        ))
        assert all(("fetch", task) in phases for task in TASK_DEFINITIONS)
        assert phases.index(("fetch", "dyks")) < phases.index((
            "analyze",
            "dyks",
        ))
        assert phases[-2:] == [("fetch", PAGEVIEWS), ("analyze", PAGEVIEWS)]
        assert self.worker.call_args.args[-1] is None
        assert completed(self.runtime, REPORT_UPDATE, self.cycle)

    def test_ready_report_publishes_while_unrelated_source_is_busy(
        self,
    ) -> None:
        """Refill an available slot without waiting for every source."""
        self.enable()
        published = Event()

        def work(phase: str, name: str, *_args: object) -> None:
            """Keep the website source active until DYK publishes."""
            if (phase, name) == ("fetch", "website-fetch"):
                assert published.wait(5)
            elif (phase, name) == ("analyze", "dyks"):
                published.set()

        self.worker.side_effect = work
        hourly.run_hourly()
        assert published.is_set()
        assert completed(self.runtime, "website", self.cycle)

    def test_website_pageviews_can_publish_while_website_fetch_is_busy(
        self,
    ) -> None:
        """Publish top lists during the general website fetch."""
        with (
            collection_lease(self.runtime, job_name(WEBSITE_FETCH)) as fetch,
            mock.patch.object(workloads.sources, "fetch_pageviews") as refresh,
            mock.patch.object(
                workloads.output, "pageviews_pending", return_value=True
            ),
            mock.patch.object(workloads.output, "publish") as publish,
        ):
            assert fetch
            workloads.run_workload("fetch", WEBSITE_PAGEVIEWS, self.cycle)
        refresh.assert_called_once_with(self.cycle)
        publish.assert_called_once_with(self.cycle)

    def test_website_pageviews_projects_saved_data_when_refresh_fails(
        self,
    ) -> None:
        """Publish accepted data after a failed source refresh."""
        with (
            mock.patch.object(
                workloads.sources,
                "fetch_pageviews",
                side_effect=OSError("source unavailable"),
            ),
            mock.patch.object(
                workloads.output, "pageviews_pending", return_value=True
            ),
            mock.patch.object(workloads.output, "publish") as publish,
            self.assertRaisesRegex(OSError, "source unavailable"),
        ):
            workloads.run_workload("fetch", WEBSITE_PAGEVIEWS, self.cycle)
        publish.assert_called_once_with(self.cycle)

    def test_article_refresh_uses_only_an_idle_slot(self) -> None:
        """Start the five-minute job when the article writer is idle."""
        self.enable()
        stop = Event()
        self.clock.datetime.now.return_value = self.cycle
        hourly.run_article_data(stop)
        self.worker.assert_not_called()
        self.clock.datetime.now.return_value = self.now
        lease = job_name(ARTICLE_STATISTICS)
        with collection_lease(self.runtime, lease) as acquired:
            assert acquired
            hourly.run_article_data(stop)
            self.worker.assert_not_called()
        hourly.run_article_data(stop)
        poll = self.cycle.replace(minute=10)
        expected = [
            mock.call("fetch", ARTICLE_DATA, poll, 115, stopped=stop),
            mock.call(
                "analyze", workloads.ARTICLE_OUTPUT, poll, 175, stopped=stop
            ),
        ]
        assert self.worker.call_args_list == expected
        stop.set()
        hourly.run_article_data(stop)
        assert self.worker.call_args_list == expected

    def test_article_output_runs_after_a_source_timeout(self) -> None:
        """Give web publication a separate deadline."""
        self.enable()
        poll = self.cycle.replace(hour=11, minute=5)
        deadline = article_source_deadline(poll)
        self.clock.datetime.now.return_value = poll

        def work(phase: str, *_args: object, **_options: object) -> None:
            """Consume the entire fetch budget before yielding.

            Raises:
                TimeoutExpired: The source work ran out of time.
            """
            if phase == "fetch":
                self.clock.datetime.now.return_value = deadline
                raise subprocess.TimeoutExpired(ARTICLE_DATA, 235)

        self.worker.side_effect = work
        stop = Event()
        with self.assertLogs(hourly.__name__, level="ERROR"):
            hourly.run_article_data(stop)
        assert self.worker.call_args_list == [
            mock.call("fetch", ARTICLE_DATA, poll, 235, stopped=stop),
            mock.call(
                "analyze", workloads.ARTICLE_OUTPUT, poll, 60, stopped=stop
            ),
        ]

    def test_article_refresh_resumes_history_after_current_failures(
        self,
    ) -> None:
        """Resume the due sweep after current source errors."""
        self.enable()
        poll = self.cycle.replace(hour=11, minute=5)
        boundary = poll.replace(minute=0)
        membership = pl.DataFrame({"page_id": [10]})
        with (
            mock.patch.object(workloads, "dt", self.clock),
            mock.patch.object(workloads, "configure_pywikibot"),
            mock.patch.object(
                workloads.pywikibot,
                "Site",
                return_value=mock.Mock(),
            ),
            mock.patch.object(
                workloads,
                "query_pages_by_wikiproject",
                return_value=membership,
            ),
            mock.patch.object(
                workloads.talk_revisions,
                "refresh_inputs",
                side_effect=[
                    ValueError("talk source unavailable"),
                    False,
                    True,
                    True,
                ],
            ) as revisions,
            mock.patch.object(
                workloads.quality_analysis,
                "collect_live_metadata",
                side_effect=[OSError("metadata unavailable"), None],
            ) as metadata,
        ):
            self.clock.datetime.now.return_value = poll
            with (
                self.assertLogs(workloads.__name__, level="ERROR"),
                self.assertRaises(ExceptionGroup) as failures,
            ):
                workloads.run_workload("fetch", ARTICLE_DATA, poll)
            errors = failures.exception.exceptions
            assert [type(error) for error in errors] == [OSError, ValueError]
            assert not completed(self.runtime, ARTICLE_HISTORY, boundary)
            self.clock.datetime.now.return_value = poll + dt.timedelta(
                minutes=3,
                seconds=40,
            )
            assert metadata.call_args.kwargs["should_yield"]()
            assert not revisions.call_args.kwargs["should_yield"]()
            self.clock.datetime.now.return_value = poll.replace(minute=10)
            workloads.run_workload(
                "fetch",
                ARTICLE_DATA,
                poll.replace(minute=10),
            )
        polls = 2
        assert metadata.call_count == polls
        assert metadata.call_args.args[1] is membership
        historical_calls = [
            call
            for call in revisions.call_args_list
            if call.kwargs.get("historical")
        ]
        assert [call.args[0] for call in historical_calls] == [
            boundary,
            boundary,
        ]
        assert completed(self.runtime, ARTICLE_HISTORY, boundary)

    @staticmethod
    def test_article_refresh_starts_at_the_next_poll_after_restart() -> None:
        """Favor the next full poll slot after an off-boundary start."""
        scheduler = mock.Mock()
        started = dt.datetime(2026, 11, 21, 11, 32, tzinfo=dt.UTC)
        hub._schedule(scheduler, started, Event())  # ruff: ignore[private-member-access]
        article = next(
            call
            for call in scheduler.add_job.call_args_list
            if call.kwargs["id"] == ARTICLE_DATA
        )
        assert "next_run_time" not in article.kwargs
        trigger = article.args[1]
        assert trigger.get_next_fire_time(None, started) == started.replace(
            minute=35,
        )

    def test_hub_retries_failed_audit_repairs(self) -> None:
        """Acknowledge repairs after they succeed."""
        self.enable()
        dashboard = self.runtime / "data/parsed/dashboard.json"
        dashboard.parent.mkdir(parents=True)
        dashboard.write_text("{}", encoding="utf-8")
        result = maintenance.audit(self.runtime, self.now)
        assert {"dataset": "dashboard", "status": "invalid"} in (
            result["invalid_datasets"]
        )
        assert result["repair_requests"] == [PROJECT_SNAPSHOT, "website"]
        atomic_json(
            self.runtime / STATE_DIRECTORY / "completeness.json",
            result,
            max_bytes=16 * 1024,
        )

        def fail_dashboard(phase: str, name: str, *_args: object) -> None:
            """Fail the first attempt to rebuild the dashboard.

            Raises:
                OSError: The dashboard has not been rebuilt.
            """
            if (phase, name) == ("repair", "website"):
                message = "Dashboard unavailable"
                raise OSError(message)

        self.worker.side_effect = fail_dashboard
        hourly.run_hourly()
        assert self.worker.call_args_list[0].args[:2] == (
            "repair",
            PROJECT_SNAPSHOT,
        )
        assert maintenance.pending_repairs(self.runtime, self.now) == {
            "website": self.now,
        }
        self.worker.reset_mock(side_effect=True)
        hourly.run_hourly()
        self.worker.assert_called_once_with(
            "repair",
            "website",
            self.cycle,
            mock.ANY,
        )
        assert maintenance.pending_repairs(self.runtime, self.now) == {}

    def test_refresh_failure_retries_without_republishing(self) -> None:
        """Publish ready inputs and retry missing sources once."""
        self.enable()

        def fetch(phase: str, name: str, *_args: object) -> None:
            """Fail the first newsletter-history attempt only.

            Raises:
                OSError: The source is temporarily unavailable.
            """
            call = mock.call(
                "fetch",
                "newsletter-history",
                self.cycle,
                mock.ANY,
            )
            if (phase, name) == (
                "fetch",
                "newsletter-history",
            ) and self.worker.call_args_list.count(call) == 1:
                message = "Newsletter history temporarily unavailable"
                raise OSError(message)

        self.worker.side_effect = fetch
        hourly.run_hourly()
        calls = [call.args[:2] for call in self.worker.call_args_list]
        assert calls.count(("analyze", "dyks")) == 1
        initial_and_retry = 2
        assert (
            calls.count(("fetch", "newsletter-history")) == initial_and_retry
        )
        assert calls.index(("fetch", "newsletter-daily")) < calls.index((
            "analyze",
            "newsletter-daily",
        ))
        assert completed(self.runtime, DATA_FETCH, self.cycle)
        assert completed(self.runtime, REPORT_UPDATE, self.cycle)

    def test_pageviews_retries_until_the_daily_cycle_succeeds(self) -> None:
        """Start at 19:00 and retry across midnight if needed."""
        self.enable()
        start = self.cycle.replace(hour=PAGEVIEWS_START_HOUR)
        record_completion(
            self.runtime,
            PAGEVIEWS,
            start - dt.timedelta(hours=7),
        )
        hourly.dt.datetime.now.return_value = start - dt.timedelta(hours=1)
        hourly.run_service(PAGEVIEWS)
        self.worker.assert_not_called()

        for elapsed in (0, 1):
            hourly.dt.datetime.now.return_value = start + dt.timedelta(
                hours=elapsed,
            )
            self.worker.side_effect = OSError("Pageviews unavailable")
            with self.assertRaisesRegex(RuntimeError, "needs a retry"):
                hourly.run_service(PAGEVIEWS)
        assert not completed(self.runtime, PAGEVIEWS, start)

        retry = midnight(start + dt.timedelta(days=1))
        hourly.dt.datetime.now.return_value = retry
        self.worker.side_effect = None
        hourly.run_service(PAGEVIEWS)
        assert self.worker.call_args.args == (
            "analyze",
            PAGEVIEWS,
            retry,
            None,
        )
        assert completed(self.runtime, PAGEVIEWS, start)
        self.worker.reset_mock()
        hourly.dt.datetime.now.return_value = retry + dt.timedelta(hours=1)
        hourly.run_service(PAGEVIEWS)
        self.worker.assert_not_called()

    def test_hourly_fetch_recovers_a_missing_daily_snapshot(self) -> None:
        """Recover the day's capture after a missed launch."""
        self.enable()
        hourly.dt.datetime.now.return_value = self.now.replace(hour=6)
        cycle = hour(hourly.dt.datetime.now(dt.UTC))
        record_completion(self.runtime, DATA_FETCH, cycle)
        hourly.run_service(DATA_FETCH)
        assert completed(self.runtime, PROJECT_SNAPSHOT, midnight(cycle))
        assert completed(self.runtime, f"fetch-{PROJECT_HOURLY}", cycle)
        phases = [call.args[:2] for call in self.worker.call_args_list]
        assert phases[0] == ("fetch", PROJECT_SNAPSHOT)
        assert ("fetch", PROJECT_HOURLY) in phases

    def test_daily_failure_retries_and_preserves_success(self) -> None:
        """Retry failed daily output while preserving successes."""
        self.enable()
        hourly.run_service(PROJECT_SNAPSHOT)
        hourly.run_service(DATA_FETCH)

        def analyze(phase: str, name: str, *_args: object) -> None:
            """Fail a single workload.

            Raises:
                OSError: The assessment list publication is unavailable.
            """
            if phase == "analyze" and name == "assessment_lists":
                message = "Publication unavailable"
                raise OSError(message)

        self.worker.side_effect = analyze
        with self.assertRaises(RuntimeError):
            hourly.run_service(REPORT_UPDATE)
        assert not completed(self.runtime, "assessment_lists", self.cycle)
        assert completed(self.runtime, "assessment_log", self.cycle)
        self.worker.reset_mock(side_effect=True)
        hourly.run_service(REPORT_UPDATE)
        calls = [call.args[:2] for call in self.worker.call_args_list]
        assert ("analyze", "assessment_lists") in calls
        assert ("analyze", "assessment_log") not in calls

    def test_stale_fetch_cannot_release_analysis(self) -> None:
        """Wait for this hour even when the prior hour succeeded."""
        self.enable()
        record_completion(self.runtime, PROJECT_SNAPSHOT, self.cycle)
        record_fetch(
            self.runtime,
            self.cycle - dt.timedelta(hours=1),
            "succeeded",
        )
        with (
            mock.patch.object(hourly, "sleep", side_effect=TimeoutError),
            self.assertRaises(TimeoutError),
        ):
            hourly.run_service(REPORT_UPDATE)
        self.worker.assert_not_called()

    def test_newsletter_reads_data_committed_after_hour_start(self) -> None:
        """Read the source record using the publication clock."""
        observed = self.cycle + dt.timedelta(minutes=8)
        record = {"observed_at": observed.isoformat(), "data": {}}
        clock = mock.Mock(wraps=dt)
        clock.datetime.now.return_value = self.now
        with (
            mock.patch.object(website, "dt", clock),
            mock.patch.object(
                website,
                "read_report_cache",
                return_value=record,
            ) as read,
            mock.patch.object(website, "NewsletterDraftArchive") as archive,
            mock.patch.object(website, "prepare_newsletter_charts"),
        ):
            workloads.run_workload("analyze", "newsletter-daily", self.cycle)
        assert read.call_args.args[-1] == self.now
        archive.return_value.save.assert_called_once_with(
            {},
            generated_at=observed,
        )

    def test_installed_schedules_show_grouped_owners(self) -> None:
        """Show the hub and its internally scheduled workloads."""
        self.enable()
        job = {
            "name": "job",
            "resources": {"limits": {"memory": "4Gi", "cpu": "3"}},
        }
        frontend_job = {
            "name": "job",
            "resources": {"limits": {"memory": "256Mi", "cpu": "3"}},
        }
        backend_job = {
            "name": "job",
            "resources": {"limits": {"memory": "2048Mi", "cpu": "3"}},
        }
        maintenance_job = {
            "name": "job",
            "resources": {"limits": {"memory": "1280Mi", "cpu": "3"}},
        }
        items = [
            {
                "kind": "Deployment",
                "metadata": {"name": job_name(name)},
                "spec": {"template": {"spec": {"containers": [container]}}},
            }
            for name, container in (
                (WEB, frontend_job),
                (WEBSERVICE, backend_job),
                (HUB, job),
                (MAINTENANCE, maintenance_job),
            )
        ]
        save_installed_schedules(self.runtime, {"items": items})
        plan = read_status(self.runtime, as_of=self.now)["toolforge_schedules"]
        assert set(plan["services"]) == {WEB, WEBSERVICE, HUB, MAINTENANCE}
        service = plan["services"][HUB]
        assert service["state"] == "continuous"
        assert service["memory_limit_bytes"] == HUB_MEMORY * 1024**2
        assert round(service["cpu_limit"] * 1000) == HUB_CPU
        assert service["next_run_at"] is None
        service = plan["services"][MAINTENANCE]
        assert service["state"] == "continuous"
        assert (service["cron"], service["next_run_at"]) == (None, None)
        assert service["memory_limit_bytes"] == MAINTENANCE_MEMORY * 1024**2
        assert round(service["cpu_limit"] * 1000) == MAINTENANCE_CPU
        assert plan["routines"]["dyks"]["job_name"] == job_name(HUB)
        assert plan["collections"]["newsletter-history"][
            "job_name"
        ] == job_name(HUB)
        query = plan["collections"][WEB_QUERY]
        assert query["job_name"] == job_name(WEBSERVICE)
        assert query["next_run_at"] is None
        assert query["memory_limit_bytes"] == WEBSERVICE_MEMORY * 1024**2
        assert "queued_since" not in plan["collections"]["website"]
        record_completion(self.runtime, HOURLY_ACTIVE, self.cycle)
        record_completion(self.runtime, "fetch-project-hourly", self.cycle)
        queued = read_status(self.runtime, as_of=self.now)[
            "toolforge_schedules"
        ]
        assert queued["collections"]["website"]["queued_since"] == (
            self.cycle.isoformat()
        )
        assert "queued_since" not in queued["collections"][PROJECT_HOURLY]
        assert queued["collections"][WEBSITE_BADGES]["queued_since"] == (
            self.cycle.isoformat()
        )
        record_completion(
            self.runtime,
            f"fetch-{WEBSITE_BADGES}",
            midnight(self.now),
        )
        record_completion(self.runtime, PAGEVIEWS, pageviews_cycle(self.now))
        plan = read_status(self.runtime, as_of=self.now)["toolforge_schedules"]
        badge_schedule = plan["collections"][WEBSITE_BADGES]
        assert "queued_since" not in badge_schedule
        assert (
            badge_schedule["next_run_at"]
            == (midnight(self.now) + dt.timedelta(days=1)).isoformat()
        )
        assert plan["routines"][PAGEVIEWS]["next_run_at"] == (
            self.cycle.replace(hour=PAGEVIEWS_START_HOUR).isoformat()
        )


class TestWorkerAdmission(_ServiceRuntime):
    """Exercise real worker sharing between scheduled callbacks."""

    def test_daily_newsletter_finishes_during_dashboard_fetch(self) -> None:
        """Publish the draft while the dashboard is busy."""
        self.enable()
        dashboard_started, draft_published = Event(), Event()

        def work(phase: str, name: str, *_args: object) -> None:
            if (phase, name) == ("fetch", "newsletter-history"):
                assert dashboard_started.wait(5)
            elif (phase, name) == ("fetch", WEBSITE_FETCH):
                dashboard_started.set()
                assert draft_published.wait(5)
            elif (phase, name) == ("fetch", "newsletter-daily"):
                assert completed(
                    self.runtime, "fetch-newsletter-history", self.cycle
                )
                assert completed(self.runtime, "fetch-dyks", self.cycle)
            elif (phase, name) == ("analyze", "newsletter-daily"):
                assert completed(
                    self.runtime, "fetch-newsletter-daily", self.cycle
                )
                draft_published.set()

        self.worker.side_effect = work
        hourly.run_hourly()
        assert completed(self.runtime, "newsletter-daily", self.cycle)

    def test_midnight_report_publishes_during_prior_cycle_pageviews(
        self,
    ) -> None:
        """Keep a slot free for the midnight reports."""
        self.enable()
        traffic_started, finish_traffic = Event(), Event()
        midnight_report, dashboard_started = Event(), Event()
        prior = pageviews_cycle(self.cycle)
        self.clock.datetime.now.return_value = prior

        def work(
            phase: str, name: str, *_args: object, **_options: object
        ) -> None:
            if (phase, name) == ("fetch", PAGEVIEWS):
                traffic_started.set()
                assert finish_traffic.wait(5)
            elif (phase, name) == ("analyze", "assessment_log"):
                assert completed(self.runtime, PROJECT_SNAPSHOT, self.cycle)
                assert not finish_traffic.is_set()
                midnight_report.set()
            elif (phase, name) == ("fetch", WEBSITE_FETCH):
                assert midnight_report.is_set()
                dashboard_started.set()

        self.worker.side_effect = work
        with ThreadPoolExecutor(max_workers=1) as pool:
            traffic = pool.submit(hourly.run_service, PAGEVIEWS)
            try:
                assert traffic_started.wait(5)
                self.clock.datetime.now.return_value = self.now
                hourly.run_hourly()
                assert dashboard_started.is_set()
                assert completed(self.runtime, "assessment_log", self.cycle)
                assert not completed(self.runtime, PAGEVIEWS, prior)
            finally:
                finish_traffic.set()
            traffic.result(timeout=5)
        assert completed(self.runtime, PAGEVIEWS, prior)

    def test_assessment_log_can_publish_while_hourly_inputs_are_busy(
        self,
    ) -> None:
        """Run the assessment phases from the daily snapshot."""
        self.enable()
        assessment_published = Event()

        def work(phase: str, name: str, *_args: object) -> None:
            if (phase, name) == ("fetch", PROJECT_HOURLY):
                assert assessment_published.wait(5)
            elif (phase, name) == ("analyze", "assessment_log"):
                assert completed(self.runtime, PROJECT_SNAPSHOT, self.cycle)
                assert not completed(
                    self.runtime, f"fetch-{PROJECT_HOURLY}", self.cycle
                )
                assessment_published.set()

        self.worker.side_effect = work
        hourly.run_hourly()
        assert assessment_published.is_set()

    def test_pageviews_drain_keeps_fetch_receipt_and_does_not_publish(
        self,
    ) -> None:
        """Give an exiting hub's traffic input time to commit safely."""
        self.enable()
        stopped = Event()
        cycle = pageviews_cycle(self.now)
        self.clock.datetime.now.return_value = cycle
        self.worker.side_effect = lambda *_args, **_options: stopped.set()

        hourly.run_service(PAGEVIEWS, stopped)

        self.worker.assert_called_once_with(
            "fetch", PAGEVIEWS, cycle, None, stopped=stopped
        )
        assert completed(self.runtime, "fetch-pageviews", cycle)
        assert not completed(self.runtime, PAGEVIEWS, cycle)
        self.worker.reset_mock(side_effect=True)
        hourly.run_service(PAGEVIEWS, Event())
        assert self.worker.call_count == 1
        assert self.worker.call_args.args[:3] == ("analyze", PAGEVIEWS, cycle)
        assert completed(self.runtime, PAGEVIEWS, cycle)

    def test_long_worker_is_reaped_after_shutdown_grace(self) -> None:
        """Bound the drain of a running Pageviews download."""
        stopped = Event()

        def time_out(*, timeout: float) -> None:
            """Keep the child busy after shutdown starts.

            Raises:
                TimeoutExpired: The child is still running.
            """
            stopped.set()
            raise subprocess.TimeoutExpired(PAGEVIEWS, timeout)

        worker = mock.MagicMock(pid=101)
        worker.__enter__.return_value = worker
        worker.wait.side_effect = time_out
        with (
            mock.patch.object(subprocess, "Popen", return_value=worker),
            mock.patch.object(lifecycle.os, "killpg") as kill_group,
            self.assertRaises(subprocess.TimeoutExpired),
        ):
            lifecycle.run_worker(
                "fetch", PAGEVIEWS, self.cycle, None, stopped=stopped
            )
        assert worker.wait.call_args_list == [
            mock.call(timeout=5),
            mock.call(timeout=15),
        ]
        kill_group.assert_called_once_with(101, signal.SIGKILL)

    def test_bounded_worker_includes_launch_time(self) -> None:
        """Wait only until the same deadline passed to the child."""
        worker = mock.MagicMock()
        worker.__enter__.return_value = worker
        worker.wait.return_value = 0
        with (
            mock.patch.object(
                subprocess, "Popen", return_value=worker
            ) as popen,
            mock.patch.object(lifecycle, "monotonic", side_effect=[100, 110]),
        ):
            lifecycle.run_worker("fetch", PROJECT_REVISIONS, self.cycle, 55)
        environment = popen.call_args.kwargs["env"]
        assert environment["ARANAMI_WORKER_MONOTONIC_DEADLINE"] == "155"
        worker.wait.assert_called_once_with(timeout=45)


class TestReportEligibility(_ServiceRuntime):
    """Compare dispatch with the published Toolforge report schedule."""

    def install_hub(self, *, replicas: int = 1) -> None:
        """Record the hub with the selected installation state."""
        save_installed_schedules(
            self.runtime,
            {
                "items": [
                    {
                        "kind": "Deployment",
                        "metadata": {"name": job_name(HUB)},
                        "spec": {"replicas": replicas},
                    }
                ]
            },
        )

    @staticmethod
    def confirm_new_pages(verified: dt.datetime) -> dt.datetime | None:
        """Record coverage verified through the previous UTC date.

        Returns:
            The next eligible check after completion.
        """
        return report_completion.record_completion(
            report_completion.new_pages_identity(),
            routine="new_pages",
            through=report_completion.latest_required_date(
                "new_pages", verified
            ),
            now=verified,
            confirmed_save=True,
            dry=False,
        )

    def report_schedules(self, now: dt.datetime) -> dict:
        """Read report schedules as the status page does.

        Returns:
            Installed schedules keyed by report name.
        """
        return read_status(self.runtime, as_of=now)["toolforge_schedules"][
            "routines"
        ]

    def test_confirmed_new_pages_skips_both_hourly_phases_until_midnight(
        self,
    ) -> None:
        """Show the next day's launch and preserve hourly work."""
        self.enable()
        self.install_hub()
        now = dt.datetime(2026, 11, 28, 14, 12, tzinfo=dt.UTC)
        tomorrow = dt.datetime(2026, 11, 29, tzinfo=dt.UTC)
        self.clock.datetime.now.return_value = now
        assert self.confirm_new_pages(now) == tomorrow

        hourly.run_hourly()
        calls = [call.args[:2] for call in self.worker.call_args_list]
        assert ("fetch", "new_pages") not in calls
        assert ("analyze", "new_pages") not in calls
        assert ("analyze", "dyks") in calls

        record_completion(self.runtime, HOURLY_ACTIVE, hour(now))
        local = now.astimezone(dt.timezone(dt.timedelta(hours=8)))
        schedules = self.report_schedules(local)
        assert schedules["new_pages"]["next_run_at"] == tomorrow.isoformat()
        assert "queued_since" not in schedules["new_pages"]
        assert (
            schedules["dyks"]["next_run_at"]
            == now.replace(
                hour=15,
                minute=0,
            ).isoformat()
        )

        self.install_hub(replicas=0)
        suspended = self.report_schedules(now)["new_pages"]
        assert suspended["state"] == "paused"
        assert suspended["next_run_at"] is None
        assert "queued_since" not in suspended

        save_installed_schedules(self.runtime, {"items": []})
        assert "new_pages" not in self.report_schedules(now)

    def test_unconfirmed_new_pages_retries_after_midnight(self) -> None:
        """Retry at 01:00 when midnight publication fails to confirm."""
        self.enable()
        self.install_hub()
        midnight_run = dt.datetime(2026, 11, 29, tzinfo=dt.UTC)
        self.confirm_new_pages(midnight_run - dt.timedelta(hours=2))
        now = midnight_run + dt.timedelta(minutes=6)
        self.clock.datetime.now.return_value = now

        def unconfirmed(phase: str, name: str, *_args: object) -> None:
            """Fail the report after the source phase retains inputs.

            Raises:
                OSError: The report publication did not confirm.
            """
            if (phase, name) == ("analyze", "new_pages"):
                message = "Report confirmation unavailable"
                raise OSError(message)

        self.worker.side_effect = unconfirmed
        with self.assertRaisesRegex(RuntimeError, "new_pages"):
            hourly.run_hourly()
        assert completed(self.runtime, "fetch-new_pages", midnight_run)
        assert not completed(self.runtime, "new_pages", midnight_run)
        retry = midnight_run + dt.timedelta(hours=1)
        assert (
            self.report_schedules(now)["new_pages"]["next_run_at"]
            == retry.isoformat()
        )

        later = now + dt.timedelta(days=3)
        self.clock.datetime.now.return_value = later
        self.worker.reset_mock(side_effect=True)
        hourly.run_hourly()
        calls = [call.args[:2] for call in self.worker.call_args_list]
        assert ("fetch", "new_pages") in calls
        assert ("analyze", "new_pages") in calls
        # A workload receipt alone leaves the hourly retry eligible.
        assert (
            self.report_schedules(later)["new_pages"]["next_run_at"]
            == (retry + dt.timedelta(days=3)).isoformat()
        )

    def test_pageviews_completed_cycle_preserves_ready_boundary_and_retries(
        self,
    ) -> None:
        """Keep the 19:00 start and any unfinished retries."""
        self.enable()
        self.install_hub()
        boundary = dt.datetime(
            2026, 11, 28, PAGEVIEWS_START_HOUR, tzinfo=dt.UTC
        )
        record_completion(
            self.runtime, PAGEVIEWS, boundary - dt.timedelta(days=1)
        )
        assert self.report_schedules(boundary.replace(hour=14))[PAGEVIEWS][
            "next_run_at"
        ] == (boundary.isoformat())
        assert (
            self.report_schedules(boundary + dt.timedelta(minutes=10))[
                PAGEVIEWS
            ]["next_run_at"]
            == (boundary + dt.timedelta(hours=1)).isoformat()
        )
        record_completion(self.runtime, PAGEVIEWS, boundary)
        assert (
            self.report_schedules(boundary + dt.timedelta(minutes=10))[
                PAGEVIEWS
            ]["next_run_at"]
            == (boundary + dt.timedelta(days=1)).isoformat()
        )


class TestMaintenance(_ServiceRuntime):
    """Verify maintenance admission and independent recovery."""

    def test_audit_runs_without_waiting_for_revision_collection(self) -> None:
        """Audit at :38 even when the daily snapshot is missing."""
        self.enable()
        stop = Event()
        self.clock.datetime.now.return_value = self.cycle.replace(minute=38)
        with mock.patch.object(maintenance, "run_worker") as worker:
            _run_due(stop)
            _run_due(stop)
        worker.assert_called_once_with(
            "audit",
            MAINTENANCE,
            self.cycle,
            mock.ANY,
        )
        assert completed(self.runtime, MAINTENANCE, self.cycle)

    def test_audit_retries_after_a_failed_attempt(self) -> None:
        """Checkpoint the audit only after its worker succeeds."""
        self.enable()
        self.clock.datetime.now.return_value = self.cycle.replace(minute=38)
        record_completion(self.runtime, PROJECT_SNAPSHOT, midnight(self.now))
        stop = Event()
        with mock.patch.object(
            maintenance,
            "run_worker",
            side_effect=[OSError("workspace unavailable"), None],
        ) as worker:
            _run_due(stop)
            assert not completed(self.runtime, MAINTENANCE, self.cycle)
            _run_due(stop)
        assert [call.args[:2] for call in worker.call_args_list] == [
            ("audit", MAINTENANCE),
            ("audit", MAINTENANCE),
        ]
        assert completed(self.runtime, MAINTENANCE, self.cycle)

    def test_backfill_schedule_requires_its_allocation(self) -> None:
        """Keep archive and audit scheduled on a smaller container."""
        for limit, expected in (
            (512 * 1024**2, [MAINTENANCE]),
            (MAINTENANCE_MEMORY * 1024**2, [MAINTENANCE, ARTICLE_STATISTICS]),
            (None, [MAINTENANCE, ARTICLE_STATISTICS]),
        ):
            scheduler = mock.Mock()
            with mock.patch.object(
                maintenance,
                "container_memory_limit",
                return_value=limit,
            ):
                _schedule(scheduler, self.now, Event())
            assert [
                call.kwargs["id"] for call in scheduler.add_job.call_args_list
            ] == expected

    def test_backfill_waits_for_current_hour_fetch(self) -> None:
        """Wait for current membership and fetch before a slice."""
        self.enable()
        stop = Event()
        previous = self.cycle - dt.timedelta(hours=1)
        with mock.patch.object(maintenance, "run_worker") as worker:
            record_completion(
                self.runtime,
                f"fetch-{PROJECT_HOURLY}",
                previous,
            )
            record_fetch(self.runtime, self.cycle, "succeeded")
            _run_backfill(stop)
            record_completion(
                self.runtime,
                f"fetch-{PROJECT_HOURLY}",
                self.cycle,
            )
            record_fetch(self.runtime, previous, "succeeded")
            _run_backfill(stop)
            record_fetch(self.runtime, self.cycle, "running")
            _run_backfill(stop)
            worker.assert_not_called()
            record_fetch(self.runtime, self.cycle, "failed")
            _run_backfill(stop)
        worker.assert_called_once_with(
            "fetch",
            ARTICLE_STATISTICS,
            self.cycle,
            175,
        )

    def test_revision_backfill_can_use_the_saved_daily_snapshot(self) -> None:
        """Use the idle window when statistics has no work ready."""
        self.enable()
        stop = Event()
        with (
            mock.patch.object(maintenance, "run_worker") as worker,
            mock.patch.object(
                maintenance,
                "database_name",
                return_value="s12345__aranami_project_revisions",
            ),
        ):
            _run_backfill(stop)
        worker.assert_called_once_with(
            "fetch",
            PROJECT_REVISIONS,
            self.cycle,
            175,
            stopped=stop,
        )

    def test_revision_backfill_preserves_the_statistics_window(self) -> None:
        """Keep both workers eligible when statistics is also due."""
        self.enable()
        stop = Event()
        record_completion(self.runtime, f"fetch-{PROJECT_HOURLY}", self.cycle)
        record_fetch(self.runtime, self.cycle, "succeeded")
        with (
            mock.patch.object(maintenance, "run_worker") as worker,
            mock.patch.object(maintenance, "database_name", return_value="db"),
        ):
            self.clock.datetime.now.side_effect = [
                self.now,
                self.now + dt.timedelta(seconds=55),
            ]
            _run_backfill(stop)
        assert worker.call_args_list == [
            mock.call(
                "fetch", PROJECT_REVISIONS, self.cycle, 55, stopped=stop
            ),
            mock.call("fetch", ARTICLE_STATISTICS, self.cycle, 120),
        ]

    def test_revision_worker_shares_its_deadline_between_wikis(self) -> None:
        """Share the window and alternate the first wiki."""
        self.enable()
        self.clock.datetime.now.side_effect = None
        with (
            mock.patch.object(workloads, "dt", self.clock),
            mock.patch.object(workloads, "configure_pywikibot"),
            mock.patch.object(workloads.pywikibot, "Site"),
            mock.patch.object(workloads, "project_archive") as archive,
            mock.patch.object(workloads, "latest_snapshot"),
            mock.patch.object(workloads, "monotonic") as now,
            mock.patch.object(lifecycle, "worker_deadline", return_value=170),
            mock.patch.object(workloads.project_revisions, "refresh") as fill,
        ):
            for minute, order in (
                (12, ["zhwiki", "enwiki"]),
                (17, ["enwiki", "zhwiki"]),
            ):
                self.clock.datetime.now.return_value = self.now.replace(
                    minute=minute
                )
                now.return_value = 100
                workloads.run_workload("fetch", PROJECT_REVISIONS, self.cycle)
                assert [
                    call.args[1] for call in archive.call_args_list
                ] == order
                for call, deadline in zip(
                    fill.call_args_list, [130, 160], strict=True
                ):
                    should_yield = call.kwargs["should_yield"]
                    now.return_value = deadline - 1
                    assert not should_yield()
                    now.return_value = deadline
                    assert should_yield()
                fill.reset_mock()
                archive.reset_mock()

    def test_backfill_uses_free_slots_until_complete(self) -> None:
        """Keep incomplete work due in each eligible window."""
        self.enable()
        stop = Event()
        record_completion(self.runtime, f"fetch-{PROJECT_HOURLY}", self.cycle)
        record_fetch(self.runtime, self.cycle, "succeeded")
        with (
            mock.patch.object(maintenance, "run_worker") as worker,
            mock.patch.object(
                maintenance,
                "backfill_complete",
                return_value=False,
            ) as done,
        ):
            for minute in (8, 29, 30, 37, 38, 39, 40, 49, 50, 57, 58):
                self.clock.datetime.now.return_value = self.cycle.replace(
                    minute=minute,
                )
                _run_backfill(stop)
            worker.assert_not_called()
            eligible_minutes = (28, 36, 43, 48, 56)
            for minute in eligible_minutes:
                self.clock.datetime.now.return_value = self.cycle.replace(
                    minute=minute,
                )
                _run_backfill(stop)
            assert worker.call_args_list == [
                mock.call("fetch", ARTICLE_STATISTICS, self.cycle, 115),
            ] * len(eligible_minutes)
            done.return_value = True
            _run_backfill(stop)
            done.return_value = False
            stop.set()
            _run_backfill(stop)
            assert worker.call_count == len(eligible_minutes)
            done.assert_called_with(self.runtime, self.cycle)

    def test_backfill_skips_an_occupied_worker_slot(self) -> None:
        """Run at most one isolated maintenance worker at a time."""
        self.enable()
        stop = Event()
        record_completion(self.runtime, f"fetch-{PROJECT_HOURLY}", self.cycle)
        record_fetch(self.runtime, self.cycle, "succeeded")
        self.clock.datetime.now.return_value = self.cycle.replace(minute=38)

        def audit(_phase: str, name: str, *_args: object) -> None:
            """Probe for an article slice during the audit."""
            assert name == MAINTENANCE
            self.clock.datetime.now.return_value = self.cycle.replace(
                minute=41,
            )
            _run_backfill(stop)

        with mock.patch.object(
            maintenance,
            "run_worker",
            side_effect=audit,
        ) as worker:
            _run_due(stop)
            worker.assert_called_once_with(
                "audit",
                MAINTENANCE,
                self.cycle,
                mock.ANY,
            )
            worker.side_effect = None
            _run_backfill(stop)
        assert worker.call_args.args[:2] == ("fetch", ARTICLE_STATISTICS)

    def test_article_slice_uses_the_existing_backfill_lease(self) -> None:
        """Acquire the shared article writer lease before a slice."""
        self.enable()
        record_completion(self.runtime, f"fetch-{PROJECT_HOURLY}", self.cycle)
        record_fetch(self.runtime, self.cycle, "succeeded")
        lease = job_name(ARTICLE_STATISTICS)
        with (
            mock.patch.object(maintenance, "run_worker") as worker,
            mock.patch.object(
                workloads.article_statistics,
                "advance",
            ) as advance,
        ):
            with (
                collection_lease(self.runtime, lease) as acquired,
                self.assertRaises(RuntimeError),
            ):
                assert acquired
                _run_backfill(Event())
                worker.assert_not_called()
                workloads.run_workload("fetch", ARTICLE_STATISTICS, self.cycle)
            advance.assert_not_called()
            workloads.run_workload("fetch", ARTICLE_STATISTICS, self.cycle)
        advance.assert_called_once_with(self.runtime, self.cycle)

    def test_maintenance_respects_pause_and_midnight(self) -> None:
        """Wait during staging, protected minutes and shutdown."""
        stop = Event()
        with mock.patch.object(maintenance, "run_worker") as worker:
            _run_due(stop)
            self.enable()
            for moment in (
                self.cycle - dt.timedelta(seconds=1),
                self.cycle,
                self.cycle + dt.timedelta(minutes=1, seconds=59),
            ):
                self.clock.datetime.now.return_value = moment
                record_completion(
                    self.runtime,
                    PROJECT_SNAPSHOT,
                    midnight(moment),
                )
                _run_due(stop)
            self.clock.datetime.now.return_value = self.cycle.replace(
                minute=38,
            )
            stop.set()
            _run_due(stop)
        worker.assert_not_called()

    @staticmethod
    def test_maintenance_checks_due_work_on_start_and_drains() -> None:
        """Wait for active work when a new generation is selected."""
        entered, finished = Event(), Event()

        def work(stopped: Event) -> None:
            """Confirm the scheduler releases a running callback."""
            entered.set()
            assert stopped.wait(5)
            finished.set()

        def switch_source(*_args: object) -> None:
            """Select a new source while the startup pass is active."""
            assert entered.wait(5)

        with (
            mock.patch.object(maintenance, "_run_due", side_effect=work),
            mock.patch.object(
                lifecycle,
                "_wait_for_stop",
                side_effect=switch_source,
            ),
        ):
            maintenance.run_service()
        assert finished.is_set()

    def test_talk_backfill_uses_the_hourly_archive_lease(self) -> None:
        """Serialize manual recovery with the archive writer."""
        boundary = self.now.date()
        with mock.patch.object(maintenance.talk_revisions, "run") as collect:
            with collection_lease(
                self.runtime,
                job_name(TALK_REVISIONS),
            ) as acquired:
                assert acquired
                with self.assertRaises(RuntimeError):
                    maintenance.run(talk_backfill=boundary)
                collect.assert_not_called()
            maintenance.run(talk_backfill=boundary)
        collect.assert_called_once_with(mock.ANY, backfill=boundary)

    def test_audit_worker_uses_one_off_audit_lease(self) -> None:
        """Use the existing audit lease and persist repairs."""
        with collection_lease(self.runtime, MAINTENANCE) as acquired:
            assert acquired
            with self.assertRaises(RuntimeError):
                workloads.run_workload("audit", MAINTENANCE, self.cycle)
        with mock.patch.object(workloads, "dt", self.clock):
            workloads.run_workload("audit", MAINTENANCE, self.cycle)
        assert set(
            maintenance.pending_repairs(
                self.runtime,
                self.now,
            ),
        ) == {PROJECT_SNAPSHOT, "website"}


class TestWebsiteReviews(_ServiceRuntime):
    """Cover idle website review scheduling and ownership."""

    def test_web_review_check_needs_saved_inputs_and_an_idle_worker(
        self,
    ) -> None:
        """Use one bounded, idle slot for live review acquisition."""
        self.enable()
        stop = Event()
        poll = self.now.replace(hour=12)
        self.clock.datetime.now.return_value = poll
        hourly.run_website_reviews(stop)
        self.worker.assert_not_called()
        record_completion(self.runtime, f"fetch-{PROJECT_HOURLY}", hour(poll))
        with mock.patch.object(hourly, "_WORKER_SLOTS") as slots:
            slots.acquire.return_value = False
            hourly.run_website_reviews(stop)
            self.worker.assert_not_called()
        hourly.run_website_reviews(stop)
        self.worker.assert_called_once_with(
            "fetch",
            WEBSITE_REVIEWS,
            hour(poll),
            90,
            stopped=stop,
        )

    def test_web_review_check_skips_midnight(self) -> None:
        """Use the frozen cohort for midnight website results."""
        self.enable()
        record_completion(self.runtime, f"fetch-{PROJECT_HOURLY}", self.cycle)
        hourly.run_website_reviews(Event())
        self.worker.assert_not_called()

    def test_web_review_worker_uses_the_hourly_website_leases(self) -> None:
        """Avoid overlapping website fetch and snapshot writes."""
        with (
            mock.patch.object(workloads.sources, "refresh_reviews") as refresh,
            mock.patch.object(workloads.output, "publish_reviews") as publish,
        ):
            with (
                collection_lease(
                    self.runtime, job_name(WEBSITE_FETCH)
                ) as fetch,
                self.assertRaisesRegex(RuntimeError, "already owns"),
            ):
                assert fetch
                workloads.run_workload("fetch", WEBSITE_REVIEWS, self.cycle)
            with collection_lease(self.runtime, job_name("website")) as output:
                assert output
                workloads.run_workload("fetch", WEBSITE_REVIEWS, self.cycle)
            refresh.assert_not_called()
            publish.assert_not_called()
            refresh.return_value = True
            workloads.run_workload("fetch", WEBSITE_REVIEWS, self.cycle)
            refresh.assert_called_once_with(self.cycle)
            publish.assert_called_once_with(self.cycle)

    def test_review_receipt_requires_the_saved_dashboard(self) -> None:
        """Keep source and dashboard completion independent on retry."""
        snapshot = {
            "reports": {
                "reviews": {
                    "failed": False,
                    "last_success_at": self.now.isoformat(),
                },
            },
        }
        with (
            mock.patch.object(
                website, "collect_dashboard", return_value=snapshot
            ),
            mock.patch.object(
                website, "validate_dashboard_snapshot", return_value=True
            ),
            mock.patch.object(website, "save_dashboard_snapshot") as save,
        ):
            save.side_effect = OSError("dashboard writer unavailable")
            with self.assertRaises(OSError):
                website.publish(self.cycle)
            assert not completed(self.runtime, REVIEWS_OUTPUT, self.now)
            save.side_effect = None
            website.publish(self.cycle)
        assert completed(self.runtime, REVIEWS_OUTPUT, self.now)

    def test_live_projection_preserves_other_saved_reports(self) -> None:
        """Update review data and metadata in the existing dashboard."""
        website.publish(self.cycle)
        before = website.read_dashboard(website.DEFAULT_OUTPUT)
        observation = self.now.isoformat()
        report = {
            "config_id": "a" * 64,
            "attempt_config_id": "a" * 64,
            "observed_at": observation,
            "attempted_at": observation,
            "failed": False,
            "data": {"items": [], "discussions": []},
        }
        with (
            mock.patch.object(
                website, "read_report_cache", return_value=report
            ),
            mock.patch.object(website, "save_dashboard_snapshot") as full_save,
        ):
            website.publish_reviews(self.cycle)
        full_save.assert_not_called()
        after = website.read_dashboard(website.DEFAULT_OUTPUT)
        assert after["reviews"] == report["data"]
        assert after["reports"]["reviews"]["last_success_at"] == observation
        for key in ("consistency", "pageviews", "homepage"):
            assert after[key] == before[key]
        assert completed(self.runtime, REVIEWS_OUTPUT, self.now)

    @staticmethod
    def test_web_reviews_use_ten_minute_offsets_after_midnight() -> None:
        """Run web checks between the daily and hourly jobs."""
        scheduler = mock.Mock()
        started = dt.datetime(2026, 11, 21, 0, 12, tzinfo=dt.UTC)
        hub._schedule(scheduler, started, Event())  # ruff: ignore[private-member-access]
        review = next(
            call
            for call in scheduler.add_job.call_args_list
            if call.kwargs["id"] == WEBSITE_REVIEWS
        )
        assert review.kwargs["max_instances"] == 1
        trigger = review.args[1]
        first = trigger.get_next_fire_time(None, started)
        assert first == started.replace(hour=1, minute=2)
        assert trigger.get_next_fire_time(first, first) == first.replace(
            minute=12,
        )
