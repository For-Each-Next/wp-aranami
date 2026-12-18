"""Verify grouped manifests, source handoffs and independent retries."""

# ruff: file-ignore[pytest-unittest-raises-assertion]

import datetime as dt
import signal
import subprocess  # ruff: ignore[suspicious-subprocess-import] - Simulate source timeout.
from concurrent.futures import ThreadPoolExecutor
from contextlib import chdir
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
from unittest import TestCase, mock

import polars as pl

from data import project_data, revision_invalidations
from data.caching.http_views import Document, PreparedViews, prepared_for
from data.collection_leases import collection_lease
from data.runtime import completion as report_completion
from data.runtime.status import read_status
from runtime.services import hub, lifecycle, maintenance, refresh, workloads
from runtime.services.__main__ import main as launch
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
    PAGE_CACHE,
    PAGEVIEWS,
    PROJECT_REFRESH,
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
    WORKLOAD_SERVICES,
    job_definitions,
    job_name,
    save_installed_schedules,
)
from shared.toolforge.state import (
    ACTIVE_PATH,
    GROUPED_PATH,
    REFRESH_ACTIVE,
    STATE_DIRECTORY,
    article_data_cycle,
    article_history_cycle,
    article_source_deadline,
    completed,
    fetch_outcome,
    midnight,
    pageviews_cycle,
    record_completion,
    record_fetch,
    workload_receipt_path,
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
        for name in (
            "quality-analysis",
            "quality-authorship",
            PROJECT_REFRESH,
            ARTICLE_DATA,
            WEB_QUERY,
            PAGE_CACHE,
        ):
            assert WORKLOAD_SERVICES[name] == HUB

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

    minute = 4

    def setUp(self) -> None:
        """Select an isolated runtime and a fixed UTC quarter."""
        self.runtime = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(chdir(self.runtime))
        self.now = dt.datetime(2026, 11, 21, 0, self.minute, tzinfo=dt.UTC)
        self.cycle = article_data_cycle(self.now)
        self.clock = mock.Mock(wraps=dt)
        self.clock.UTC = dt.UTC
        self.clock.datetime.now.return_value = self.now
        self.enterContext(mock.patch.object(refresh, "dt", self.clock))
        self.enterContext(mock.patch.object(maintenance, "dt", self.clock))
        self.prepared = self.enterContext(
            mock.patch.object(refresh, "prepared_for", return_value=True),
        )
        self.worker = self.enterContext(
            mock.patch.object(refresh, "_run_child"),
        )

    @staticmethod
    def enable() -> None:
        """Enable only the new schedules."""
        ACTIVE_PATH.parent.mkdir(parents=True)
        ACTIVE_PATH.touch()
        GROUPED_PATH.touch()

    def phases(self) -> list[tuple[str, str]]:
        """Return dispatched worker phases and names in launch order."""
        return [call.args[:2] for call in self.worker.call_args_list]

    def fail_dispatch(self, phase: str, name: str) -> None:
        """Simulate one unavailable workload throughout this pass."""

        def fail(action: str, task: str, *_args: object) -> None:
            """Reject worker requests for the selected phase.

            Raises:
                OSError: The simulated workload cannot complete.
            """
            if (action, task) == (phase, name):
                raise OSError(name)

        self.worker.side_effect = fail
        with (
            self.assertLogs(refresh.__name__, level="ERROR"),
            self.assertRaisesRegex(RuntimeError, name),
        ):
            refresh.run_refresh()

    def confirm_project(self, cycle: dt.datetime) -> None:
        """Seed exact live and daily receipts for the traffic job."""
        record_completion(self.runtime, f"fetch-{PROJECT_REFRESH}", cycle)
        record_completion(self.runtime, PROJECT_SNAPSHOT, midnight(cycle))


class TestArticleDirectoryScheduling(_ServiceRuntime):
    """Verify both directories refresh under a loaded hub."""

    def test_missing_live_evidence_blocks_reconciliation(self) -> None:
        """Require current Replica observations for both cohorts."""
        self.enable()
        members = pl.DataFrame({"page_id": [10]})
        with (
            mock.patch.object(workloads, "dt", self.clock),
            mock.patch.object(workloads, "configure_pywikibot"),
            mock.patch.object(workloads.pywikibot, "Site"),
            mock.patch.object(
                workloads, "query_pages_by_wikiproject", return_value=members
            ),
            mock.patch.object(
                workloads.project_base, "observed_at", return_value=None
            ),
            mock.patch.object(
                workloads, "current_snapshot", return_value=None
            ),
            mock.patch.object(
                workloads.history_reconciliation, "reconcile_history"
            ) as reconcile,
            mock.patch.object(workloads.talk_revisions, "refresh_inputs"),
            self.assertLogs(workloads.__name__, level="ERROR"),
            self.assertRaises(ExceptionGroup) as failures,
        ):
            self.clock.datetime.now.return_value = self.cycle
            workloads.run_workload("fetch", ARTICLE_DATA, self.cycle)
        assert [type(error) for error in failures.exception.exceptions] == [
            ValueError,
            ValueError,
        ]
        reconcile.assert_not_called()

    def test_talk_heads_and_histories_bracket_the_directories(self) -> None:
        """Bound live talk checks and retain each source instant."""
        self.enable()
        poll = self.cycle.replace(hour=11, minute=15)
        self.clock.datetime.now.return_value = poll
        chinese_members = pl.DataFrame({"page_id": [10]})
        chinese_query = poll + dt.timedelta(seconds=1)
        english_query = poll + dt.timedelta(seconds=2)
        stages = mock.Mock()

        def spend_metadata_window(*_args: object, **options: object) -> None:
            """Reach the live metadata cutoff after the talk scan."""
            should_yield = options["should_yield"]
            assert callable(should_yield)
            assert not should_yield()
            self.clock.datetime.now.return_value += dt.timedelta(seconds=100)
            assert should_yield()

        def spend_talk_window(*_args: object, **options: object) -> bool:
            """Exercise the separate talk and history cutoffs.

            Returns:
                A complete pass after the source window expires.
            """
            should_yield = options["should_yield"]
            assert callable(should_yield)
            assert not should_yield()
            if options.get("historical"):
                self.clock.datetime.now.return_value = article_source_deadline(
                    poll
                )
            else:
                self.clock.datetime.now.return_value += dt.timedelta(
                    seconds=70
                )
            assert should_yield()
            return True

        snapshot = mock.Mock(
            manifest={"calculated_at": english_query.isoformat()},
            tables={
                "members": pl.DataFrame({
                    "page_id": [17],
                    "rev_id": [42],
                    "talk_page_rev": [50],
                }),
                "categories": pl.DataFrame({"page_id": [17]}),
            },
        )
        with (
            mock.patch.object(workloads, "dt", self.clock),
            mock.patch.object(workloads, "configure_pywikibot"),
            mock.patch.object(workloads.pywikibot, "Site"),
            mock.patch.object(
                workloads, "current_snapshot", return_value=snapshot
            ),
            mock.patch.object(
                workloads.history_reconciliation, "reconcile_history"
            ) as reconcile,
            mock.patch.object(
                workloads,
                "query_pages_by_wikiproject",
                return_value=chinese_members,
            ),
            mock.patch.object(
                workloads.project_base,
                "observed_at",
                return_value=chinese_query,
            ) as read,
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
                side_effect=spend_talk_window,
            ) as talk_revisions,
        ):
            stages.attach_mock(reconcile, "reconcile")
            stages.attach_mock(directory, "english")
            stages.attach_mock(metadata, "chinese")
            stages.attach_mock(talk_revisions, "talk_revisions")
            workloads.run_workload("fetch", ARTICLE_DATA, poll)
        assert [call[0] for call in stages.mock_calls] == [
            "talk_revisions",
            "reconcile",
            "english",
            "reconcile",
            "chinese",
            "talk_revisions",
        ]
        read.assert_called_once_with("zhwiki", cycle=poll)
        assert directory.call_args.args[1] is snapshot.tables["members"]
        assert directory.call_args.args[2] == english_query
        assert (
            directory.call_args.kwargs["categories"]
            is snapshot.tables["categories"]
        )
        assert metadata.call_args.args[1] is chinese_members
        assert metadata.call_args.kwargs["observed_at"] == chinese_query
        assert [call.args[3] for call in reconcile.call_args_list] == [
            english_query,
            chinese_query,
        ]
        assert reconcile.call_args_list[0].args[2].to_dicts() == [
            {"page_id": 17, "page_revision": 42, "talk_revision": 50}
        ]

    def test_article_refresh_resumes_history_after_current_failures(
        self,
    ) -> None:
        """Resume the due sweep after current source errors."""
        self.enable()
        poll = self.cycle.replace(hour=11, minute=15)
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
                "_live_article_observation",
                return_value=(mock.Mock(), membership, poll),
            ),
            mock.patch.object(workloads, "_refresh_english_directory"),
            mock.patch.object(
                workloads.history_reconciliation, "reconcile_history"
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
            assert [type(error) for error in errors] == [ValueError, OSError]
            assert not completed(self.runtime, ARTICLE_HISTORY, boundary)
            self.clock.datetime.now.return_value = poll + dt.timedelta(
                minutes=8,
                seconds=40,
            )
            assert metadata.call_args.kwargs["should_yield"]()
            assert not revisions.call_args.kwargs["should_yield"]()
            self.clock.datetime.now.return_value = poll.replace(minute=30)
            workloads.run_workload(
                "fetch",
                ARTICLE_DATA,
                poll.replace(minute=30),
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


class TestHubStartup(_ServiceRuntime):
    """Verify the hub's admission, UTC clocks and launch behavior."""

    def test_hub_starts_now_then_on_utc_quarters(self) -> None:
        """Schedule a coalesced pass alongside daily traffic checks."""
        scheduler = mock.Mock()
        started = self.now.replace(hour=11, minute=32)
        hub._schedule(scheduler, started, Event())  # ruff: ignore[private-member-access]
        jobs = {
            call.kwargs["id"]: call
            for call in scheduler.add_job.call_args_list
        }
        probe = jobs.pop(PAGE_CACHE)
        assert probe.args[0] is refresh.run_visibility_recovery
        assert probe.kwargs["coalesce"]
        previous = started
        for second in (7, 22, 37, 52):
            boundary = started.replace(second=second)
            assert (
                probe.args[1].get_next_fire_time(previous, previous)
                == boundary
            )
            previous = boundary
        assert set(jobs) == {"refresh", PAGEVIEWS}
        for job in jobs.values():
            assert job.kwargs["next_run_time"] == started
            assert job.kwargs["max_instances"] == 1
            assert job.kwargs["coalesce"]
        trigger = jobs["refresh"].args[1]
        previous = started
        for hour_value, minute in ((11, 45), (12, 0), (12, 15), (12, 30)):
            boundary = started.replace(hour=hour_value, minute=minute)
            assert trigger.get_next_fire_time(previous, previous) == boundary
            previous = boundary
        traffic = jobs[PAGEVIEWS].args[1]
        assert traffic.get_next_fire_time(started, started) == started.replace(
            hour=12, minute=0
        )

    def test_launcher_validates_service_phase_and_utc_slot(self) -> None:
        """Reject invalid launches before entering the worker."""
        cycle = self.cycle.replace(minute=15)
        arguments = ["--worker", "fetch", PROJECT_REFRESH]
        invalid = [
            [DATA_FETCH],
            [REPORT_UPDATE],
            [PROJECT_SNAPSHOT],
            [WEB_QUERY],
            ["--worker", "unknown", PROJECT_REFRESH, cycle.isoformat()],
            [*arguments, "invalid"],
            [*arguments, cycle.replace(tzinfo=None).isoformat()],
            [*arguments, cycle.replace(minute=16).isoformat()],
            [*arguments, cycle.replace(second=1).isoformat()],
            [
                *arguments,
                cycle.astimezone(
                    dt.timezone(dt.timedelta(hours=8))
                ).isoformat(),
            ],
        ]
        with (
            mock.patch.object(workloads, "run_workload") as run,
            mock.patch("sys.stderr"),
        ):
            for args in invalid:
                with self.subTest(args=args), self.assertRaises(SystemExit):
                    launch(args)
            run.assert_not_called()
            launch([*arguments, cycle.isoformat()])
        run.assert_called_once_with("fetch", PROJECT_REFRESH, cycle)

    def test_phase_rejects_invalid_workloads_before_the_lease(self) -> None:
        """Disallow unknown work and incompatible phase selections."""
        with mock.patch.object(workloads, "collection_lease") as lease:
            for phase, name in (
                ("fetch", "unknown"),
                ("fetch", PAGE_CACHE),
                ("analyze", PROJECT_REFRESH),
                ("audit", "dyks"),
            ):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    workloads.run_workload(phase, name, self.cycle)
        lease.assert_not_called()

    def test_paused_services_make_no_requests(self) -> None:
        """Keep the hub idle when admission is paused or draining."""
        refresh.run_refresh()
        refresh.run_pageviews()
        self.enable()
        stopped = Event()
        stopped.set()
        refresh.run_refresh(stopped)
        refresh.run_pageviews(stopped)
        self.worker.assert_not_called()

    def test_hub_checks_both_workflows_at_startup(self) -> None:
        """Start both UTC callbacks and drain them on shutdown."""
        fetch_started, pageviews_started = Event(), Event()

        def wait_for_start(runtime: Path, _stopped: Event) -> None:
            """Stop the hub after both callbacks start."""
            assert runtime == self.runtime
            assert fetch_started.wait(5)
            assert pageviews_started.wait(5)

        with (
            mock.patch.object(
                hub,
                "run_refresh",
                side_effect=lambda _stopped: fetch_started.set(),
            ) as capture,
            mock.patch.object(
                hub,
                "run_pageviews",
                side_effect=lambda _stopped: pageviews_started.set(),
            ) as pageviews,
            mock.patch.object(
                lifecycle,
                "_wait_for_stop",
                side_effect=wait_for_start,
            ),
        ):
            hub.run()
        capture.assert_called_once_with(mock.ANY)
        pageviews.assert_called_once_with(mock.ANY)

    def test_live_owner_is_exclusive(self) -> None:
        """Skip a launch while another worker owns the pass."""
        self.enable()
        with collection_lease(self.runtime, "refresh-service") as acquired:
            assert acquired
            refresh.run_refresh()
        self.worker.assert_not_called()

    def test_late_start_respects_the_remaining_worker_budget(self) -> None:
        """Protect views when acquisition can no longer fit."""
        self.enable()
        self.clock.datetime.now.return_value = article_source_deadline(
            self.cycle
        )
        with self.assertRaisesRegex(RuntimeError, ARTICLE_DATA):
            refresh.run_refresh()
        phases = self.phases()
        assert phases[0] == ("fetch", PROJECT_REFRESH)
        assert ("fetch", ARTICLE_DATA) not in phases
        assert ("analyze", PAGE_CACHE) not in phases
        assert ("analyze", "dyks") not in phases
        assert completed(self.runtime, "assessment_log", self.cycle)
        self.clock.datetime.now.return_value = self.cycle.replace(minute=15)
        refresh.run_refresh()
        assert completed(
            self.runtime, PAGE_CACHE, self.cycle.replace(minute=15)
        )


class TestHandoff(_ServiceRuntime):
    """Simulate scheduled phases without any wiki requests."""

    def test_unreadable_fetch_result_is_unknown(self) -> None:
        """Keep maintenance blocked by a malformed outcome."""
        self.enable()
        atomic_json(
            self.runtime / STATE_DIRECTORY / "fetch-status.json",
            {"cycle": self.cycle.isoformat(), "outcome": []},
            max_bytes=512,
        )
        assert fetch_outcome(self.runtime, self.cycle) is None

    def test_input_receipts_require_the_active_schema(self) -> None:
        """Recover live data and preserve daily publication facts."""
        self.enable()
        for name in (
            f"fetch-{PROJECT_REFRESH}",
            "fetch-dyks",
            "dyks",
            PAGE_CACHE,
            "fetch-assessment_lists",
            "assessment_log",
        ):
            atomic_json(
                workload_receipt_path(self.runtime, name),
                {"cycle": self.cycle.isoformat()},
                max_bytes=512,
            )
        refresh.run_refresh()
        phases = self.phases()
        assert phases.count(("fetch", PROJECT_REFRESH)) == 1
        assert ("fetch", "dyks") in phases
        assert ("analyze", "dyks") in phases
        assert ("analyze", PAGE_CACHE) in phases
        assert ("fetch", "assessment_lists") in phases
        assert ("fetch", "assessment_log") not in phases
        assert ("analyze", "assessment_log") not in phases
        assert completed(self.runtime, "assessment_log", self.cycle)

    def test_base_and_page_preparation_receive_one_cycle(self) -> None:
        """Give acquisition and page precomputation the same slot."""
        cycle = self.cycle.replace(minute=30)
        with (
            mock.patch.object(workloads.project_data, "run") as capture,
            mock.patch.object(workloads, "prepare_pages") as prepare,
            mock.patch.object(
                workloads, "quality_pages_ready", return_value=True
            ),
            mock.patch.object(
                workloads.quality_analysis, "publish_saved_quality"
            ) as project,
        ):
            workloads.run_workload("fetch", PROJECT_REFRESH, cycle)
            workloads.run_workload("analyze", PAGE_CACHE, cycle)
        capture.assert_called_once_with(now=cycle, repair_invalid=True)
        prepare.assert_called_once_with(self.runtime, cycle, expected_epoch=())
        project.assert_not_called()

    def test_capture_and_publication_share_one_cycle(self) -> None:
        """Build the shared views before the report edits the wiki."""
        self.enable()
        refresh.run_refresh()
        phases = self.phases()
        assert phases[0] == ("fetch", PROJECT_REFRESH)
        assert phases.count(("fetch", PROJECT_REFRESH)) == 1
        assert ("fetch", PROJECT_SNAPSHOT) not in phases
        assert ("fetch", PAGEVIEWS) not in phases
        assert ("fetch", WEBSITE_PAGEVIEWS) in phases
        for name in TASK_DEFINITIONS.keys() - {PAGEVIEWS}:
            assert phases.index(("fetch", name)) < phases.index((
                "analyze",
                name,
            ))
        assert all(
            call.args[2] == self.cycle for call in self.worker.call_args_list
        )
        for chain in (
            [
                ("fetch", ARTICLE_DATA),
                ("analyze", workloads.ARTICLE_OUTPUT),
                ("fetch", WEB_QUERY),
                ("analyze", PAGE_CACHE),
                ("fetch", "dyks"),
                ("analyze", "dyks"),
            ],
            [
                ("fetch", WEBSITE_FETCH),
                ("analyze", "website"),
                ("analyze", PAGE_CACHE),
            ],
        ):
            positions = [phases.index(step) for step in chain]
            assert positions == sorted(positions)
        assert completed(self.runtime, PROJECT_SNAPSHOT, self.cycle)
        assert completed(self.runtime, PAGE_CACHE, self.cycle)
        assert completed(self.runtime, REPORT_UPDATE, self.cycle)
        assert fetch_outcome(self.runtime, self.cycle) == "succeeded"
        assert not completed(self.runtime, REFRESH_ACTIVE, self.cycle)

    def test_repeat_and_quarter_rollover(self) -> None:
        """Reuse a completed pass until the next UTC quarter."""
        self.enable()
        refresh.run_refresh()
        self.worker.reset_mock()
        with mock.patch.object(refresh, "record_fetch") as telemetry:
            refresh.run_refresh()
            telemetry.assert_not_called()
        self.worker.assert_not_called()
        for minute in (15, 30, 45):
            cycle = self.cycle.replace(minute=minute)
            self.clock.datetime.now.return_value = cycle
            refresh.run_refresh()
            phases = self.phases()
            assert phases[0] == ("fetch", PROJECT_REFRESH)
            assert phases.count(("fetch", PROJECT_REFRESH)) == 1
            assert phases.count(("analyze", PAGE_CACHE)) == 1
            assert phases.count(("analyze", "dyks")) == 1
            cache = ("analyze", PAGE_CACHE)
            fetch = ("fetch", "assessment_lists")
            publish = ("analyze", "assessment_lists")
            assert phases.count(fetch) == phases.count(publish) == 1
            assert (
                phases.index(cache)
                < phases.index(fetch)
                < phases.index(publish)
            )
            assert ("fetch", WEBSITE_PAGEVIEWS) not in phases
            assert ("fetch", WEBSITE_BADGES) in phases
            assert ("fetch", "newsletter-history") in phases
            assert {name for _, name in phases}.isdisjoint(
                TASK_DEFINITIONS.keys() - {"dyks", "assessment_lists"}
            )
            assert completed(self.runtime, PROJECT_SNAPSHOT, self.cycle)
            assert completed(self.runtime, PAGE_CACHE, cycle)
            assert completed(self.runtime, "fetch-assessment_lists", cycle)
            assert completed(self.runtime, "assessment_lists", cycle)
            assert completed(self.runtime, REPORT_UPDATE, cycle)
            self.worker.reset_mock()
            refresh.run_refresh()
            self.worker.assert_not_called()

    def test_missing_pages_rebuild_from_current_receipts(self) -> None:
        """Rebuild the current slot after a restart or cache loss."""
        self.enable()
        refresh.run_refresh()
        self.worker.reset_mock()
        self.prepared.return_value = False
        refresh.run_refresh()
        self.worker.assert_called_once_with(
            "analyze", PAGE_CACHE, self.cycle, mock.ANY
        )
        assert completed(self.runtime, "dyks", self.cycle)

    def test_midnight_rolls_both_clocks(self) -> None:
        """Refresh live views with the new daily boundary."""
        self.enable()
        previous = self.cycle - dt.timedelta(minutes=15)
        self.clock.datetime.now.return_value = previous
        refresh.run_refresh()
        assert completed(self.runtime, PAGE_CACHE, previous)
        self.clock.datetime.now.return_value = self.cycle
        self.worker.reset_mock()
        refresh.run_refresh()
        assert self.worker.call_args_list[0].args[:3] == (
            "fetch",
            PROJECT_REFRESH,
            self.cycle,
        )
        for name in (PROJECT_SNAPSHOT, "assessment_log", "dyks", PAGE_CACHE):
            assert completed(self.runtime, name, self.cycle)

    def test_website_pageviews_collects_without_publishing(self) -> None:
        """Give dashboard publication one owner after the fetch."""
        with (
            mock.patch.object(workloads.sources, "fetch_pageviews") as fetch,
            mock.patch.object(workloads.output, "publish") as publish,
        ):
            workloads.run_workload("fetch", WEBSITE_PAGEVIEWS, self.cycle)
        fetch.assert_called_once_with(self.cycle)
        publish.assert_not_called()

    def test_article_refresh_respects_backfill_lease(self) -> None:
        """Prevent overlapping writes while preserving daily reports."""
        self.enable()
        with collection_lease(
            self.runtime, job_name(ARTICLE_STATISTICS)
        ) as acquired:
            assert acquired
            with self.assertRaises(RuntimeError):
                refresh.run_refresh()
        phases = self.phases()
        assert ("fetch", ARTICLE_DATA) not in phases
        assert ("analyze", PAGE_CACHE) not in phases
        assert ("analyze", "dyks") not in phases
        assert completed(self.runtime, "assessment_log", self.cycle)
        self.worker.reset_mock()
        refresh.run_refresh()
        phases = self.phases()
        assert ("fetch", PROJECT_REFRESH) not in phases
        assert ("analyze", "assessment_log") not in phases
        assert ("fetch", ARTICLE_DATA) in phases
        assert ("analyze", "dyks") in phases

    def test_failed_cache_generation_keeps_the_previous_receipts(self) -> None:
        """Retry cache generation without repeating successful work."""
        self.enable()
        previous = self.cycle - dt.timedelta(minutes=15)
        receipts = (PAGE_CACHE, "dyks", "assessment_lists")
        for name in receipts:
            record_completion(self.runtime, name, previous)

        self.fail_dispatch("analyze", PAGE_CACHE)
        for name in receipts:
            assert completed(self.runtime, name, previous)
        assert {name for _, name in self.phases()}.isdisjoint({
            "dyks",
            "assessment_lists",
        })
        assert completed(self.runtime, "assessment_log", self.cycle)
        self.worker.reset_mock(side_effect=True)
        refresh.run_refresh()
        phases = self.phases()
        assert ("fetch", PROJECT_REFRESH) not in phases
        assert ("analyze", "assessment_log") not in phases
        assert phases.index(("analyze", PAGE_CACHE)) < phases.index((
            "analyze",
            "dyks",
        ))

    def test_same_cycle_repair_rechecks_the_affected_stages(self) -> None:
        """Honor audit requests after earlier success in this slot."""
        self.enable()
        refresh.run_refresh()
        self.worker.reset_mock()
        atomic_json(
            self.runtime / STATE_DIRECTORY / "completeness.json",
            {
                "observed_at": self.now.isoformat(),
                "repair_requests": [PROJECT_SNAPSHOT, "website"],
            },
            max_bytes=16 * 1024,
        )
        refresh.run_refresh()
        phases = self.phases()
        assert ("fetch", PROJECT_REFRESH) in phases
        assert ("analyze", "website") in phases
        assert ("analyze", PAGE_CACHE) in phases
        assert not any(name in TASK_DEFINITIONS for _, name in phases)
        assert maintenance.pending_repairs(self.runtime, self.now) == {}

    def test_hub_retries_failed_audit_repairs(self) -> None:
        """Acknowledge repairs after the corresponding stage commits."""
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

        self.fail_dispatch("analyze", "website")
        assert self.worker.call_args_list[0].args[:2] == (
            "fetch",
            PROJECT_REFRESH,
        )
        assert maintenance.pending_repairs(self.runtime, self.now) == {
            "website": self.now,
        }
        self.worker.reset_mock(side_effect=True)
        refresh.run_refresh()
        phases = self.phases()
        assert ("fetch", PROJECT_REFRESH) not in phases
        assert ("analyze", "website") in phases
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
        refresh.run_refresh()
        calls = self.phases()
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


class TestPublicationRecovery(_ServiceRuntime):
    """Check publication preconditions, retries and daily cutoffs."""

    def test_pageviews_waits_for_a_daily_snapshot(self) -> None:
        """Defer traffic without a confirmed daily project snapshot."""
        self.enable()
        start = self.cycle.replace(hour=PAGEVIEWS_START_HOUR)
        self.clock.datetime.now.return_value = start
        self.confirm_project(start - dt.timedelta(minutes=15))
        record_fetch(self.runtime, start, "failed")
        with mock.patch.object(
            refresh, "sleep", side_effect=AssertionError
        ) as wait:
            refresh.run_pageviews()
        wait.assert_not_called()
        self.worker.assert_not_called()

        def finish_capture(_seconds: float) -> None:
            self.confirm_project(start)

        record_fetch(self.runtime, start, "running")
        with mock.patch.object(
            refresh, "sleep", side_effect=finish_capture
        ) as wait:
            refresh.run_pageviews()
        wait.assert_called_once()
        assert completed(self.runtime, PAGEVIEWS, start)

    def test_pageviews_save_failure_requires_a_fresh_baseline(self) -> None:
        """Fetch new destination text after a failed traffic edit."""
        self.enable()
        start = self.cycle.replace(hour=PAGEVIEWS_START_HOUR)
        slot = start.replace(minute=30)
        self.clock.datetime.now.return_value = slot.replace(minute=32)
        self.confirm_project(slot)
        self.worker.side_effect = [None, OSError("Edit conflict")]
        with self.assertRaises(RuntimeError):
            refresh.run_pageviews()
        assert not completed(self.runtime, "fetch-pageviews", slot)
        assert not completed(self.runtime, PAGEVIEWS, start)
        self.worker.reset_mock(side_effect=True)
        refresh.run_pageviews()
        assert [call.args[:3] for call in self.worker.call_args_list] == [
            ("fetch", PAGEVIEWS, slot),
            ("analyze", PAGEVIEWS, slot),
        ]
        assert completed(self.runtime, PAGEVIEWS, start)

    def test_pageviews_retries_until_the_daily_cycle_succeeds(self) -> None:
        """Start at 19:00 and retry across midnight if needed."""
        self.enable()
        start = self.cycle.replace(hour=PAGEVIEWS_START_HOUR)
        record_completion(
            self.runtime,
            PAGEVIEWS,
            start - dt.timedelta(days=1),
        )
        self.clock.datetime.now.return_value = start - dt.timedelta(hours=1)
        refresh.run_pageviews()
        self.worker.assert_not_called()

        for elapsed in (0, 1):
            self.clock.datetime.now.return_value = start + dt.timedelta(
                hours=elapsed,
            )
            self.confirm_project(self.clock.datetime.now.return_value)
            self.worker.side_effect = OSError("Pageviews unavailable")
            with self.assertRaisesRegex(RuntimeError, "needs a retry"):
                refresh.run_pageviews()
        assert not completed(self.runtime, PAGEVIEWS, start)

        retry = midnight(start + dt.timedelta(days=1))
        self.confirm_project(retry)
        self.clock.datetime.now.return_value = retry
        self.worker.side_effect = None
        refresh.run_pageviews()
        assert self.worker.call_args.args == (
            "analyze",
            PAGEVIEWS,
            retry,
            None,
        )
        assert completed(self.runtime, PAGEVIEWS, start)
        self.worker.reset_mock()
        self.clock.datetime.now.return_value = retry + dt.timedelta(hours=1)
        refresh.run_pageviews()
        self.worker.assert_not_called()

    def test_refresh_recovers_a_missing_daily_snapshot(self) -> None:
        """Recover the day's capture after a missed launch."""
        self.enable()
        cycle = self.cycle.replace(hour=6, minute=15)
        self.clock.datetime.now.return_value = cycle
        refresh.run_refresh()
        assert completed(self.runtime, PROJECT_SNAPSHOT, midnight(cycle))
        assert completed(self.runtime, f"fetch-{PROJECT_REFRESH}", cycle)
        phases = self.phases()
        assert phases[0] == ("fetch", PROJECT_REFRESH)
        assert phases.count(("fetch", PROJECT_REFRESH)) == 1

    def test_daily_failure_retries_and_preserves_success(self) -> None:
        """Retry failed daily output while preserving successes."""
        self.enable()

        self.fail_dispatch("analyze", "enwp_key_articles")
        assert not completed(self.runtime, "enwp_key_articles", self.cycle)
        assert completed(self.runtime, "assessment_log", self.cycle)
        assert not completed(
            self.runtime, "fetch-enwp_key_articles", self.cycle
        )
        self.worker.reset_mock(side_effect=True)
        refresh.run_refresh()
        calls = self.phases()
        assert calls == [
            ("fetch", "enwp_key_articles"),
            ("analyze", "enwp_key_articles"),
        ]

    def test_failed_capture_blocks_every_consumer(self) -> None:
        """Reject stale success receipts after a failed base query."""
        self.enable()
        previous = self.cycle - dt.timedelta(minutes=15)
        record_completion(self.runtime, f"fetch-{PROJECT_REFRESH}", previous)
        record_fetch(self.runtime, previous, "succeeded")
        self.worker.side_effect = OSError("Replica unavailable")
        with self.assertRaises(RuntimeError):
            refresh.run_refresh()
        self.worker.assert_called_once_with(
            "fetch", PROJECT_REFRESH, self.cycle, mock.ANY
        )
        assert fetch_outcome(self.runtime, self.cycle) == "failed"
        assert completed(self.runtime, f"fetch-{PROJECT_REFRESH}", previous)
        assert not completed(self.runtime, REFRESH_ACTIVE, self.cycle)
        for name in (PROJECT_SNAPSHOT, PAGE_CACHE, REPORT_UPDATE, "dyks"):
            assert not completed(self.runtime, name, self.cycle)

    def test_report_fetch_failure_preserves_successful_publication(
        self,
    ) -> None:
        """Keep web receipts when the destination read fails."""
        self.check_publication_recovery("fetch")

    def test_report_save_failure_preserves_successful_publication(
        self,
    ) -> None:
        """Keep published web receipts after a failed save."""
        self.check_publication_recovery("analyze")

    def check_publication_recovery(self, failure_phase: str) -> None:
        """Retry the report without refreshing committed data again."""
        self.enable()

        self.fail_dispatch(failure_phase, "dyks")
        assert completed(self.runtime, PAGE_CACHE, self.cycle)
        assert completed(self.runtime, DATA_FETCH, self.cycle)
        assert not completed(self.runtime, REPORT_UPDATE, self.cycle)
        assert not completed(self.runtime, "fetch-dyks", self.cycle)
        assert fetch_outcome(self.runtime, self.cycle) == "succeeded"
        self.worker.reset_mock(side_effect=True)
        refresh.run_refresh()
        assert self.phases() == [
            ("fetch", "dyks"),
            ("analyze", "dyks"),
        ]
        assert completed(self.runtime, REPORT_UPDATE, self.cycle)

    def test_newsletter_reads_data_committed_after_hour_start(self) -> None:
        """Read the source record using the publication clock."""
        website = workloads.output
        observed = self.cycle + dt.timedelta(minutes=2)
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
        assert query["job_name"] == job_name(HUB)
        assert (
            query["next_run_at"] == self.cycle.replace(minute=15).isoformat()
        )
        assert query["memory_limit_bytes"] == HUB_MEMORY * 1024**2
        assert "queued_since" not in plan["collections"]["website"]
        record_completion(self.runtime, REFRESH_ACTIVE, self.cycle)
        record_completion(self.runtime, f"fetch-{PROJECT_REFRESH}", self.cycle)
        queued = read_status(self.runtime, as_of=self.now)[
            "toolforge_schedules"
        ]
        assert queued["collections"]["website"]["queued_since"] == (
            self.cycle.isoformat()
        )
        assert "queued_since" not in queued["collections"][PROJECT_REFRESH]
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
            == self.cycle.replace(minute=15).isoformat()
        )
        assert plan["routines"][PAGEVIEWS]["next_run_at"] == (
            self.cycle.replace(hour=PAGEVIEWS_START_HOUR).isoformat()
        )
        quarter = self.cycle.replace(minute=15)
        record_completion(self.runtime, "assessment_lists", quarter)
        plan = read_status(self.runtime, as_of=self.now.replace(minute=19))[
            "toolforge_schedules"
        ]
        assessment = plan["routines"]["assessment_lists"]
        assert assessment["job_name"] == job_name(HUB)
        assert (
            assessment["next_run_at"] == quarter.replace(minute=30).isoformat()
        )


class TestWorkerAdmission(_ServiceRuntime):
    """Exercise real worker sharing between scheduled callbacks."""

    def test_slow_badge_source_leaves_publication_available(self) -> None:
        """Publish current pages while a Wikidata check is busy."""
        self.enable()
        page_cache = Event()

        def work(phase: str, name: str, *_args: object) -> None:
            if (phase, name) == ("fetch", WEBSITE_BADGES):
                assert page_cache.wait(5)
            elif (phase, name) == ("analyze", PAGE_CACHE):
                page_cache.set()

        self.worker.side_effect = work
        refresh.run_refresh()
        assert completed(self.runtime, f"fetch-{WEBSITE_BADGES}", self.cycle)
        assert completed(self.runtime, PAGE_CACHE, self.cycle)

    def test_slow_daily_sources_leave_live_updates_available(self) -> None:
        """Allow live pages to use earlier complete daily inputs."""
        self.enable()
        ready = Event()

        def work(phase: str, name: str, *_args: object) -> None:
            if (phase, name) == ("fetch", delayed):
                assert ready.wait(5)
            elif (phase, name) == ("analyze", PAGE_CACHE):
                ready.set()

        self.worker.side_effect = work
        for index, delayed in enumerate((
            WEBSITE_PAGEVIEWS,
            workloads.NEWSLETTER,
        )):
            ready.clear()
            cycle = self.cycle + dt.timedelta(days=index)
            self.clock.datetime.now.return_value = cycle
            refresh.run_refresh()
            assert completed(self.runtime, f"fetch-{delayed}", cycle)
            assert completed(self.runtime, PAGE_CACHE, cycle)

    def test_newsletter_consumes_saved_daily_inputs(self) -> None:
        """Keep the completed-day newsletter behind its fetch."""
        self.enable()

        def work(phase: str, name: str, *_args: object) -> None:
            if (phase, name) == ("fetch", "newsletter-daily"):
                assert completed(
                    self.runtime, "fetch-newsletter-history", self.cycle
                )
            elif (phase, name) == ("analyze", "newsletter-daily"):
                assert completed(
                    self.runtime, "fetch-newsletter-daily", self.cycle
                )

        self.worker.side_effect = work
        refresh.run_refresh()
        assert completed(self.runtime, "newsletter-daily", self.cycle)

    def test_midnight_report_publishes_during_prior_cycle_pageviews(
        self,
    ) -> None:
        """Keep a slot free for the midnight reports."""
        self.enable()
        traffic_started, finish_traffic = Event(), Event()
        midnight_report, dashboard_started = Event(), Event()
        prior = pageviews_cycle(self.cycle)
        self.confirm_project(prior)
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
                dashboard_started.set()

        self.worker.side_effect = work
        with ThreadPoolExecutor(max_workers=1) as pool:
            traffic = pool.submit(refresh.run_pageviews)
            try:
                assert traffic_started.wait(5)
                self.clock.datetime.now.return_value = self.now
                refresh.run_refresh()
                assert dashboard_started.is_set()
                assert midnight_report.is_set()
                assert completed(self.runtime, "assessment_log", self.cycle)
                assert not completed(self.runtime, PAGEVIEWS, prior)
            finally:
                finish_traffic.set()
            traffic.result(timeout=5)
        assert completed(self.runtime, PAGEVIEWS, prior)

    def test_wiki_edits_serialize_without_blocking_web_data(self) -> None:
        """Continue preparing pages while one wiki edit is in flight."""
        self.enable()
        slot = self.cycle.replace(hour=PAGEVIEWS_START_HOUR, minute=15)
        self.confirm_project(slot)
        self.clock.datetime.now.return_value = slot
        editing, waiting, finish = Event(), Event(), Event()
        writer = Lock()

        def acquire(*, timeout: float) -> bool:
            """Detect a competing publisher at the shared lock.

            Returns:
                Whether the caller obtained the publication lease.
            """
            if writer.locked():
                waiting.set()
            return writer.acquire(timeout=timeout)

        def work(phase: str, name: str, *_args: object) -> None:
            if (phase, name) == ("analyze", PAGEVIEWS):
                editing.set()
                assert finish.wait(5)
            if (phase, name) == ("analyze", "dyks"):
                assert finish.is_set()

        self.worker.side_effect = work
        with (
            mock.patch.object(refresh, "_PUBLICATION") as publication,
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            publication.acquire.side_effect = acquire
            publication.release.side_effect = writer.release
            traffic = pool.submit(refresh.run_pageviews)
            try:
                assert editing.wait(5)
                update = pool.submit(refresh.run_refresh)
                assert waiting.wait(5)
                assert completed(self.runtime, PAGE_CACHE, slot)
                assert not completed(self.runtime, "dyks", slot)
            finally:
                finish.set()
            traffic.result(timeout=5)
            update.result(timeout=5)
        assert completed(self.runtime, PAGEVIEWS, pageviews_cycle(slot))
        assert completed(self.runtime, "dyks", slot)

    def test_overlapping_start_does_not_run_another_capture(self) -> None:
        """Block the second invocation while the first owns the pass."""
        self.enable()
        started, finish = Event(), Event()

        def work(phase: str, name: str, *_args: object) -> None:
            if (phase, name) == ("fetch", PROJECT_REFRESH):
                started.set()
                assert finish.wait(5)

        self.worker.side_effect = work
        with ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(refresh.run_refresh)
            try:
                assert started.wait(5)
                assert completed(self.runtime, REFRESH_ACTIVE, self.cycle)
                refresh.run_refresh()
                assert self.worker.call_count == 1
            finally:
                finish.set()
            first.result(timeout=5)
        assert completed(self.runtime, PAGE_CACHE, self.cycle)

    def test_refresh_drains_after_committed_capture(self) -> None:
        """Resume after a clean stop without recapturing the slot."""
        self.enable()
        stopped = Event()
        self.worker.side_effect = lambda *_args, **_options: stopped.set()
        refresh.run_refresh(stopped)
        self.worker.assert_called_once_with(
            "fetch", PROJECT_REFRESH, self.cycle, mock.ANY, stopped=stopped
        )
        assert completed(self.runtime, f"fetch-{PROJECT_REFRESH}", self.cycle)
        assert not completed(self.runtime, PAGE_CACHE, self.cycle)
        self.worker.reset_mock(side_effect=True)
        refresh.run_refresh()
        phases = self.phases()
        assert ("fetch", PROJECT_REFRESH) not in phases
        assert completed(self.runtime, PAGE_CACHE, self.cycle)

    def test_pageviews_drain_keeps_fetch_receipt_and_does_not_publish(
        self,
    ) -> None:
        """Give an exiting hub's traffic input time to commit safely."""
        self.enable()
        stopped = Event()
        cycle = pageviews_cycle(self.now)
        self.confirm_project(cycle)
        self.clock.datetime.now.return_value = cycle
        self.worker.side_effect = lambda *_args, **_options: stopped.set()

        refresh.run_pageviews(stopped)

        self.worker.assert_called_once_with(
            "fetch", PAGEVIEWS, cycle, None, stopped=stopped
        )
        assert completed(self.runtime, "fetch-pageviews", cycle)
        assert not completed(self.runtime, PAGEVIEWS, cycle)
        self.worker.reset_mock(side_effect=True)
        refresh.run_pageviews(Event())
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

    def test_recovery_epoch_is_isolated_to_one_worker(self) -> None:
        """Pin a recovery render independently of foreground work."""
        child = mock.MagicMock()
        child.__enter__.return_value = child
        child.wait.return_value = 0
        key = "ARANAMI_WORKER_EXPECTED_VISIBILITY"
        with (
            mock.patch.dict(lifecycle.os.environ, {key: "old"}),
            mock.patch.object(
                subprocess, "Popen", return_value=child
            ) as popen,
        ):
            lifecycle.run_worker(
                "analyze", PAGE_CACHE, self.cycle, 90, expected_epoch=(1, 2)
            )
            assert popen.call_args.kwargs["env"][key] == "(1, 2)"
            lifecycle.run_worker("analyze", PAGE_CACHE, self.cycle, 90)
            assert key not in popen.call_args.kwargs["env"]
            assert lifecycle.expected_visibility() == "old"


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

    def test_confirmed_new_pages_skips_both_phases_until_midnight(
        self,
    ) -> None:
        """Show the next day's launch and preserve live updates."""
        self.enable()
        self.install_hub()
        now = dt.datetime(2026, 11, 28, 14, 4, tzinfo=dt.UTC)
        tomorrow = dt.datetime(2026, 11, 29, tzinfo=dt.UTC)
        self.clock.datetime.now.return_value = now
        assert self.confirm_new_pages(now) == tomorrow

        refresh.run_refresh()
        calls = self.phases()
        assert ("fetch", "new_pages") not in calls
        assert ("analyze", "new_pages") not in calls
        assert ("analyze", "dyks") in calls

        record_completion(
            self.runtime, REFRESH_ACTIVE, article_data_cycle(now)
        )
        local = now.astimezone(dt.timezone(dt.timedelta(hours=8)))
        schedules = self.report_schedules(local)
        assert schedules["new_pages"]["next_run_at"] == tomorrow.isoformat()
        assert "queued_since" not in schedules["new_pages"]
        assert (
            schedules["dyks"]["next_run_at"]
            == now.replace(minute=15).isoformat()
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

        self.fail_dispatch("analyze", "new_pages")
        assert not completed(self.runtime, "fetch-new_pages", midnight_run)
        assert not completed(self.runtime, "new_pages", midnight_run)
        retry = midnight_run + dt.timedelta(hours=1)
        assert (
            self.report_schedules(now)["new_pages"]["next_run_at"]
            == retry.isoformat()
        )

        self.clock.datetime.now.return_value = now.replace(minute=15)
        self.worker.reset_mock()
        refresh.run_refresh()
        calls = self.phases()
        assert ("fetch", "new_pages") not in calls
        assert ("analyze", "dyks") in calls

        later = now + dt.timedelta(days=3)
        self.clock.datetime.now.return_value = later
        self.worker.reset_mock(side_effect=True)
        refresh.run_refresh()
        calls = self.phases()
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


class TestVisibilityRecovery(_ServiceRuntime):
    """Restore invalidated HTTP variants between foreground passes."""

    minute = 9

    def setUp(self) -> None:
        """Project one slot with an initially usable selector."""
        super().setUp()
        self.enable()
        self.confirm_project(self.cycle)
        for name in (
            workloads.ARTICLE_OUTPUT,
            "website",
            f"fetch-{WEB_QUERY}",
            PAGE_CACHE,
        ):
            record_completion(self.runtime, name, self.cycle)
        record_fetch(self.runtime, self.cycle, "succeeded")
        self.stop = Event()
        self.pages = PreparedViews(self.runtime)
        self.pages.publish(
            self.cycle, lambda: {"page": (1,)}, lambda _: Document(b"first")
        )
        self.prepare = self.enterContext(
            mock.patch.object(
                workloads, "prepare_pages", side_effect=self._publish
            )
        )
        self.project = self.enterContext(
            mock.patch.object(
                workloads.quality_analysis, "publish_saved_quality"
            )
        )
        self.ready = self.enterContext(
            mock.patch.object(
                workloads, "quality_pages_ready", return_value=True
            )
        )
        self.worker.side_effect = self._run
        self.prepared.side_effect = prepared_for
        self.archive = self.enterContext(
            mock.patch.object(maintenance, "database_name", return_value="db")
        )
        self.dispatch = self.enterContext(
            mock.patch.object(maintenance, "run_worker", side_effect=self._run)
        )

    def _publish(
        self,
        runtime: Path,
        cycle: dt.datetime,
        *,
        expected_epoch: tuple[int, ...],
    ) -> None:
        """Use fixture bytes with the real cache selector."""
        assert runtime == self.runtime
        self.project.assert_called_once_with(runtime)
        assert expected_epoch == revision_invalidations.restriction_identity(
            runtime
        )
        self.pages.publish(
            cycle,
            lambda: {"page": (1,)},
            lambda _: Document(b"recovered"),
            expected_epoch=expected_epoch,
        )

    def _run(
        self,
        phase: str,
        name: str,
        cycle: dt.datetime,
        _seconds: float,
        *,
        stopped: Event,
        expected_epoch: tuple[int, ...] | None = None,
    ) -> None:
        """Withdraw a source and run the local output path.

        Raises:
            subprocess.CalledProcessError: The statistics worker failed.
        """
        assert stopped is self.stop
        assert cycle == self.cycle
        if phase == "analyze":
            for lease in ("refresh-service", job_name(ARTICLE_STATISTICS)):
                with collection_lease(self.runtime, lease) as acquired:
                    assert not acquired
            pin = None if expected_epoch is None else str(expected_epoch)
            with mock.patch.object(
                lifecycle, "expected_visibility", return_value=pin
            ):
                workloads.run_workload(phase, name, cycle)
            if name == workloads.ARTICLE_OUTPUT:
                self.clock.datetime.now.return_value += dt.timedelta(
                    seconds=35
                )
            return
        revision_invalidations.notify(self.runtime)
        self.clock.datetime.now.return_value = self.now + dt.timedelta(
            seconds=2
        )
        if name == ARTICLE_STATISTICS:
            raise subprocess.CalledProcessError(1, name)

    def test_revision_slice_restores_before_statistics(self) -> None:
        """Restore within a slice and preserve unrelated receipts."""
        _run_backfill(self.stop)
        _run_backfill(self.stop)
        self.dispatch.assert_called_once_with(
            "fetch", PROJECT_REVISIONS, self.cycle, 55, stopped=self.stop
        )
        with mock.patch.object(refresh, "record_completion") as record:
            refresh.run_visibility_recovery(self.stop)
            refresh.run_visibility_recovery(self.stop)
        assert self.worker.call_args_list == [
            mock.call(
                "analyze",
                workloads.ARTICLE_OUTPUT,
                self.cycle,
                308,
                stopped=self.stop,
            ),
            mock.call(
                "analyze",
                PAGE_CACHE,
                self.cycle,
                318,
                stopped=self.stop,
                expected_epoch=revision_invalidations.restriction_identity(
                    self.runtime
                ),
            ),
        ]
        record.assert_called_once_with(self.runtime, PAGE_CACHE, self.cycle)
        assert prepared_for(self.runtime, self.cycle)
        assert self.pages.read("page", compressed=False) == Document(
            b"recovered"
        )
        assert fetch_outcome(self.runtime, self.cycle) == "succeeded"
        assert not completed(self.runtime, REPORT_UPDATE, self.cycle)

    def test_statistics_error_still_restores_with_reserved_time(self) -> None:
        """Reacquire the writer after a failed statistics child."""
        self.archive.return_value = None
        with self.assertLogs(maintenance.__name__, level="ERROR"):
            _run_backfill(self.stop)
        self.dispatch.assert_called_once_with(
            "fetch", ARTICLE_STATISTICS, self.cycle, 250, stopped=self.stop
        )
        refresh.run_visibility_recovery(self.stop)
        assert self.phases() == [
            ("analyze", workloads.ARTICLE_OUTPUT),
            ("analyze", PAGE_CACHE),
        ]
        assert prepared_for(self.runtime, self.cycle)

    def test_mirror_failure_blocks_only_the_interrupted_quarter(self) -> None:
        """Wait for normal reconciliation if a mirror write failed."""

        def interrupt(*_args: object, **_options: object) -> None:
            """Stop just after a withdrawal.

            Raises:
                OSError: The mirror could not finish the update.
            """
            revision_invalidations.notify(self.runtime)
            raise OSError

        self.dispatch.side_effect = interrupt
        with self.assertLogs(maintenance.__name__, level="ERROR"):
            _run_backfill(self.stop)
        active = maintenance.PROJECT_REVISIONS_ACTIVE
        assert completed(self.runtime, active, self.cycle)
        refresh.run_visibility_recovery(self.stop)
        self.worker.assert_not_called()
        with (
            self.assertLogs(workloads.__name__, level="ERROR"),
            self.assertRaisesRegex(ValueError, "interrupted mirror"),
        ):
            workloads.run_workload("analyze", PAGE_CACHE, self.cycle)
        record_completion(
            self.runtime, active, self.cycle - dt.timedelta(minutes=15)
        )
        refresh.run_visibility_recovery(self.stop)
        assert prepared_for(self.runtime, self.cycle)

    def test_restart_retries_only_after_validating_publication(self) -> None:
        """Retain restrictions and receipts during a failed repair."""
        revision_invalidations.notify(self.runtime)
        workload_receipt_path(self.runtime, PAGE_CACHE).unlink()
        self.worker.side_effect = None
        with self.assertLogs(refresh.__name__, level="ERROR"):
            refresh.run_visibility_recovery(self.stop)
        assert not completed(self.runtime, PAGE_CACHE, self.cycle)
        assert not prepared_for(self.runtime, self.cycle)
        self.worker.side_effect = self._run
        refresh.run_visibility_recovery(self.stop)
        assert completed(self.runtime, PAGE_CACHE, self.cycle)
        assert prepared_for(self.runtime, self.cycle)
        assert self.phases() == [
            ("analyze", workloads.ARTICLE_OUTPUT),
            ("analyze", PAGE_CACHE),
            ("analyze", workloads.ARTICLE_OUTPUT),
            ("analyze", PAGE_CACHE),
        ]

    def test_recovery_respects_leases_receipts_and_deadlines(self) -> None:
        """Reject unsafe overlap, old web inputs and exhausted slots."""
        revision_invalidations.notify(self.runtime)
        for lease in ("refresh-service", job_name(ARTICLE_STATISTICS)):
            with collection_lease(self.runtime, lease):
                refresh.run_visibility_recovery(self.stop)
        with refresh._SLOTS, refresh._SLOTS:  # ruff: ignore[private-member-access]
            refresh.run_visibility_recovery(self.stop)
        for minute in (0, 1, 14):
            self.clock.datetime.now.return_value = self.now.replace(
                minute=minute
            )
            refresh.run_visibility_recovery(self.stop)
        self.clock.datetime.now.return_value = self.now
        record_fetch(self.runtime, self.cycle, "running")
        refresh.run_visibility_recovery(self.stop)
        record_fetch(self.runtime, self.cycle, "failed")
        workload_receipt_path(self.runtime, "website").unlink()
        refresh.run_visibility_recovery(self.stop)
        self.worker.assert_not_called()
        assert not prepared_for(self.runtime, self.cycle)

    def test_healthy_generation_needs_no_output_worker(self) -> None:
        """Skip projection when visible evidence is unchanged."""
        self.dispatch.side_effect = None
        _run_backfill(self.stop)
        assert [call.args[:2] for call in self.dispatch.call_args_list] == [
            ("fetch", PROJECT_REVISIONS),
            ("fetch", ARTICLE_STATISTICS),
        ]
        self.dispatch.reset_mock()
        self.clock.datetime.now.return_value = self.now.replace(minute=13)
        _run_backfill(self.stop)
        self.dispatch.assert_not_called()
        refresh.run_visibility_recovery(self.stop)
        self.worker.assert_not_called()
        self.project.assert_not_called()
        assert prepared_for(self.runtime, self.cycle)

    def test_unsettled_withdrawals_block_page_output(self) -> None:
        """Refuse an unfinished queue or a racing visibility change."""
        with (
            mock.patch.object(
                workloads, "drain_pending", side_effect=ValueError
            ),
            self.assertLogs(workloads.__name__, level="ERROR"),
            self.assertRaises(ValueError),
        ):
            workloads.run_workload("analyze", PAGE_CACHE, self.cycle)
        self.project.assert_not_called()
        self.ready.return_value = False
        self.project.side_effect = revision_invalidations.notify
        with (
            self.assertLogs(workloads.__name__, level="ERROR"),
            self.assertRaisesRegex(ValueError, "visibility changed"),
        ):
            workloads.run_workload("analyze", PAGE_CACHE, self.cycle)
        self.prepare.assert_not_called()

    def test_recovery_refuses_changed_or_unavailable_presets(self) -> None:
        """Keep article projection out of the recovery renderer."""
        self.ready.return_value = False
        for pin in ("(42,)", "()"):
            with (
                mock.patch.object(
                    lifecycle, "expected_visibility", return_value=pin
                ),
                self.assertLogs(workloads.__name__, level="ERROR"),
                self.assertRaisesRegex(ValueError, "before HTTP recovery"),
            ):
                workloads.run_workload("analyze", PAGE_CACHE, self.cycle)
        self.project.assert_not_called()
        self.prepare.assert_not_called()


class TestProseHistoryScheduling(_ServiceRuntime):
    """Share the idle revision window with history remeasurement."""

    minute = 12

    def test_prose_history_uses_its_idle_share(self) -> None:
        """Allocate idle time while preserving statistics work."""
        self.enable()
        stop = Event()
        self.confirm_project(self.cycle)
        record_fetch(self.runtime, self.cycle, "succeeded")
        for wiki in ("enwiki", "zhwiki"):
            record_completion(
                self.runtime,
                f"{PROJECT_REVISIONS}-sweep-{wiki}",
                article_history_cycle(self.cycle),
            )

        def spend_window(
            _phase: str,
            _name: str,
            _cycle: dt.datetime,
            seconds: float,
            **_options: object,
        ) -> None:
            """Consume the full budget before returning."""
            self.clock.datetime.now.return_value += dt.timedelta(
                seconds=seconds
            )

        with (
            mock.patch.object(
                maintenance, "run_worker", side_effect=spend_window
            ) as worker,
            mock.patch.object(maintenance, "database_name", return_value="db"),
            mock.patch.object(maintenance, "backfill_complete") as complete,
            mock.patch.object(
                maintenance.prose_history, "pending", return_value=True
            ),
        ):
            for spent, done, budgets in (
                (
                    0,
                    False,
                    [(PROJECT_REVISIONS, 87.5), (ARTICLE_STATISTICS, 87.5)],
                ),
                (
                    59,
                    False,
                    [(PROJECT_REVISIONS, 56), (ARTICLE_STATISTICS, 60)],
                ),
                (0, True, [(PROJECT_REVISIONS, 175)]),
            ):
                with self.subTest(spent=spent, statistics_done=done):
                    self.clock.datetime.now.return_value = (
                        self.now + dt.timedelta(seconds=spent)
                    )
                    complete.return_value = done
                    worker.reset_mock()
                    _run_backfill(stop)
                    assert worker.call_args_list == [
                        mock.call(
                            "fetch", name, self.cycle, seconds, stopped=stop
                        )
                        for name, seconds in budgets
                    ]

    def test_prose_history_reclaims_the_unused_sweep_window(self) -> None:
        """Reserve and later reclaim the ordinary sweep's share."""
        self.enable()
        with (
            mock.patch.object(workloads, "dt", self.clock),
            mock.patch.object(workloads, "configure_pywikibot"),
            mock.patch.object(workloads.pywikibot, "Site"),
            mock.patch.object(workloads, "project_archive"),
            mock.patch.object(workloads.project_base, "members"),
            mock.patch.object(workloads, "monotonic", return_value=100) as now,
            mock.patch.object(lifecycle, "worker_deadline", return_value=310),
            mock.patch.object(workloads.prose_history, "advance") as history,
            mock.patch.object(
                workloads.project_revisions, "refresh", return_value=True
            ) as sweep,
        ):
            workloads.run_workload("fetch", PROJECT_REVISIONS, self.cycle)
            sweeps = 2
            assert sweep.call_count == sweeps
            deadlines = [200, 300]
            for call, deadline in zip(
                history.call_args_list, deadlines, strict=True
            ):
                should_yield = call.kwargs["should_yield"]
                now.return_value = deadline - 1
                assert not should_yield()
                now.return_value = deadline
                assert should_yield()

            now.return_value = 100
            history.reset_mock()
            sweep.reset_mock()
            workloads.run_workload("fetch", PROJECT_REVISIONS, self.cycle)
            history.assert_called_once()
            sweep.assert_not_called()
            should_yield = history.call_args.kwargs["should_yield"]
            now.return_value = deadlines[-1] - 1
            assert not should_yield()
            now.return_value = deadlines[-1]
            assert should_yield()


class TestMaintenance(_ServiceRuntime):
    """Verify maintenance admission and independent recovery."""

    minute = 12

    def test_audit_respects_snapshot_retention(self) -> None:
        """Audit a complete week after normal raw list pruning."""
        now = dt.datetime(2026, 12, 13, 0, 38, tzinfo=dt.UTC)
        members = pl.DataFrame(
            [{"page_id": 1, "page_namespace": 0, "page_title": "Game"}],
            schema=project_data.SCHEMA,
        )
        for offset in reversed(range(7)):
            observed = now - dt.timedelta(days=offset)
            for wiki, project in (
                ("zhwiki", "电子游戏"),
                ("enwiki", "Video games"),
            ):
                project_data.ensure_snapshot(
                    wiki,
                    project,
                    observed.date(),
                    load_members=lambda _: members,
                    observed_at=observed,
                    runtime=self.runtime,
                )
        raw = self.runtime / "data/raw"
        assert sorted(raw.glob("enwiki-*.parquet")) == [
            raw / "enwiki-20261211.parquet",
            raw / "enwiki-20261212.parquet",
        ]
        assert maintenance.audit(self.runtime, now)["snapshot_gaps"] == []

        (self.runtime / "data/archive/20261206.parquet").unlink()
        (raw / "enwiki-20261211.parquet").unlink()
        result = maintenance.audit(self.runtime, now)
        assert [
            (gap["wiki"], gap["date"], gap["status"])
            for gap in result["snapshot_gaps"]
        ] == [
            ("zhwiki", "2026-12-06", "missing"),
            ("enwiki", "2026-12-11", "missing"),
        ]
        assert PROJECT_SNAPSHOT not in result["repair_requests"]

    def test_audit_snapshot_repairs_at_activation(self) -> None:
        """Report unreadable files without asking for replacement."""
        now = dt.datetime(2026, 11, 3, 0, 38, tzinfo=dt.UTC)
        for failure, status, repair in (
            (None, "missing", True),
            (ValueError(), "invalid", True),
            (OSError(), "unreadable", False),
        ):
            with (
                self.subTest(status=status),
                mock.patch.object(
                    maintenance,
                    "read_snapshot",
                    side_effect=[object(), failure],
                ),
            ):
                result = maintenance.audit(self.runtime, now)
                assert result["snapshot_gaps"] == [
                    {
                        "wiki": "enwiki",
                        "project": "Video games",
                        "date": "2026-11-02",
                        "status": status,
                    }
                ]
                assert (
                    PROJECT_SNAPSHOT in result["repair_requests"]
                ) is repair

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

    def test_audit_checks_the_previous_quarter(self) -> None:
        """Accept a one-cycle delay and flag older results."""
        previous = self.cycle - dt.timedelta(minutes=15)
        record_completion(self.runtime, f"fetch-{PROJECT_REFRESH}", self.cycle)
        record_completion(self.runtime, DATA_FETCH, previous)
        record_completion(
            self.runtime, REPORT_UPDATE, previous - dt.timedelta(minutes=15)
        )
        audit = maintenance.audit(self.runtime, self.now)
        assert audit["previous_cycle"] == previous.isoformat()
        assert audit["services"] == {
            PROJECT_SNAPSHOT: False,
            f"fetch-{PROJECT_REFRESH}": True,
            DATA_FETCH: True,
            REPORT_UPDATE: False,
        }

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

    def test_backfill_waits_for_current_refresh(self) -> None:
        """Wait for current membership and fetch before a slice."""
        self.enable()
        stop = Event()
        previous = self.cycle - dt.timedelta(minutes=15)
        with mock.patch.object(maintenance, "run_worker") as worker:
            record_completion(
                self.runtime,
                f"fetch-{PROJECT_REFRESH}",
                previous,
            )
            record_fetch(self.runtime, self.cycle, "succeeded")
            _run_backfill(stop)
            record_completion(
                self.runtime,
                f"fetch-{PROJECT_REFRESH}",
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
            stopped=stop,
        )

    def test_revision_backfill_requires_settled_project_inputs(self) -> None:
        """Resume an unfinished sweep after the hub releases it."""
        self.enable()
        stop = Event()
        with (
            mock.patch.object(maintenance, "run_worker") as worker,
            mock.patch.object(
                maintenance, "backfill_complete", return_value=True
            ),
            mock.patch.object(
                maintenance,
                "database_name",
                return_value="s12345__aranami_project_revisions",
            ),
        ):
            record_fetch(self.runtime, self.cycle, "failed")
            _run_backfill(stop)
            record_completion(
                self.runtime, f"fetch-{PROJECT_REFRESH}", self.cycle
            )
            record_fetch(self.runtime, self.cycle, "running")
            _run_backfill(stop)
            worker.assert_not_called()
            record_fetch(self.runtime, self.cycle, "succeeded")
            _run_backfill(stop)
            for wiki in ("enwiki", "zhwiki"):
                record_completion(
                    self.runtime,
                    f"{PROJECT_REVISIONS}-sweep-{wiki}",
                    self.cycle - dt.timedelta(hours=1),
                )
            _run_backfill(stop)
        worker.assert_called_once_with(
            "fetch",
            PROJECT_REVISIONS,
            self.cycle,
            175,
            stopped=stop,
        )

    def test_migration_can_outlive_a_sweep_and_fail_independently(
        self,
    ) -> None:
        """Keep statistics eligible after an unreadable checkpoint."""
        self.enable()
        stop = Event()
        record_completion(self.runtime, f"fetch-{PROJECT_REFRESH}", self.cycle)
        record_fetch(self.runtime, self.cycle, "succeeded")
        for wiki in ("enwiki", "zhwiki"):
            record_completion(
                self.runtime,
                f"{PROJECT_REVISIONS}-sweep-{wiki}",
                self.cycle - dt.timedelta(hours=1),
            )
        migration = maintenance.revision_migration
        with (
            mock.patch.object(maintenance, "run_worker") as worker,
            mock.patch.object(
                maintenance, "backfill_complete", return_value=False
            ),
            mock.patch.object(maintenance, "database_name", return_value="db"),
            mock.patch.object(migration, "_admitted", return_value=True),
        ):
            with mock.patch.object(migration, "pending", return_value=True):
                _run_backfill(stop)
            assert [call.args[1] for call in worker.call_args_list] == [
                PROJECT_REVISIONS,
                ARTICLE_STATISTICS,
            ]
            worker.reset_mock()
            with (
                mock.patch.object(
                    migration, "read_json_object", side_effect=OSError
                ),
                self.assertLogs(migration.__name__, level="WARNING"),
            ):
                _run_backfill(stop)
            assert [call.args[1] for call in worker.call_args_list] == [
                ARTICLE_STATISTICS
            ]

    def test_revision_backfill_preserves_the_statistics_window(self) -> None:
        """Keep both workers eligible when statistics is also due."""
        self.enable()
        stop = Event()
        record_completion(self.runtime, f"fetch-{PROJECT_REFRESH}", self.cycle)
        record_fetch(self.runtime, self.cycle, "succeeded")
        with (
            mock.patch.object(maintenance, "run_worker") as worker,
            mock.patch.object(maintenance, "database_name", return_value="db"),
        ):
            self.clock.datetime.now.side_effect = [
                self.now,
                self.now,
                self.now + dt.timedelta(seconds=55),
            ]
            _run_backfill(stop)
        assert worker.call_args_list == [
            mock.call(
                "fetch", PROJECT_REVISIONS, self.cycle, 55, stopped=stop
            ),
            mock.call(
                "fetch", ARTICLE_STATISTICS, self.cycle, 120, stopped=stop
            ),
        ]

    def test_invalid_revision_configuration_leaves_statistics_due(
        self,
    ) -> None:
        """Isolate archive failure from eligible article maintenance."""
        self.enable()
        record_completion(self.runtime, f"fetch-{PROJECT_REFRESH}", self.cycle)
        record_fetch(self.runtime, self.cycle, "succeeded")
        with (
            mock.patch.object(maintenance, "run_worker") as worker,
            mock.patch.object(
                maintenance, "database_name", side_effect=ValueError
            ),
            self.assertLogs(maintenance.__name__, level="ERROR"),
        ):
            _run_backfill(Event())
        assert worker.call_args.args[:2] == ("fetch", ARTICLE_STATISTICS)

    def test_revision_worker_shares_its_deadline_between_wikis(self) -> None:
        """Share the window and alternate the first wiki."""
        self.enable()
        self.clock.datetime.now.side_effect = None
        with (
            mock.patch.object(workloads, "dt", self.clock),
            mock.patch.object(workloads, "configure_pywikibot"),
            mock.patch.object(workloads.pywikibot, "Site"),
            mock.patch.object(workloads, "project_archive") as archive,
            mock.patch.object(workloads.project_base, "members"),
            mock.patch.object(workloads, "monotonic") as now,
            mock.patch.object(lifecycle, "worker_deadline", return_value=170),
            mock.patch.object(
                workloads.project_revisions, "refresh", return_value=False
            ) as fill,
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

    def test_completed_wiki_sweep_waits_for_next_boundary(self) -> None:
        """Resume only unfinished wikis in the history window."""
        self.enable()
        with (
            mock.patch.object(workloads, "dt", self.clock),
            mock.patch.object(workloads, "configure_pywikibot"),
            mock.patch.object(workloads.pywikibot, "Site"),
            mock.patch.object(workloads, "project_archive"),
            mock.patch.object(workloads.project_base, "members") as members,
            mock.patch.object(
                workloads.project_revisions,
                "refresh",
                side_effect=[True, False, True, True, True],
            ),
        ):
            for _ in range(3):
                workloads.run_workload("fetch", PROJECT_REVISIONS, self.cycle)
            assert [call.args[0] for call in members.call_args_list] == [
                "zhwiki",
                "enwiki",
                "enwiki",
            ]
            assert all(
                call.kwargs["cycle"] == self.cycle
                for call in members.call_args_list
            )
            boundary = self.cycle.replace(hour=11)
            self.clock.datetime.now.return_value = boundary
            members.reset_mock()
            workloads.run_workload("fetch", PROJECT_REVISIONS, boundary)
            assert {call.args[0] for call in members.call_args_list} == {
                "zhwiki",
                "enwiki",
            }

    def test_backfill_uses_free_slots_until_complete(self) -> None:
        """Keep incomplete work due in each eligible window."""
        self.enable()
        stop = Event()

        def ready(minute: int) -> dt.datetime:
            """Prepare project and foreground receipts for one slot.

            Returns:
                The UTC cycle of the test clock.
            """
            now = self.cycle.replace(minute=minute)
            self.clock.datetime.now.return_value = now
            cycle = article_data_cycle(now)
            record_completion(self.runtime, f"fetch-{PROJECT_REFRESH}", cycle)
            record_fetch(self.runtime, cycle, "succeeded")
            return cycle

        with (
            mock.patch.object(maintenance, "run_worker") as worker,
            mock.patch.object(
                maintenance,
                "backfill_complete",
                return_value=False,
            ) as done,
        ):
            for minute in (0, 1, 14, 15, 29, 30, 37, 38, 44, 45, 57, 58):
                ready(minute)
                _run_backfill(stop)
            worker.assert_not_called()
            eligible_minutes = (13, 28, 36, 43, 56)
            expected = []
            for minute in eligible_minutes:
                cycle = ready(minute)
                expected.append(
                    mock.call(
                        "fetch", ARTICLE_STATISTICS, cycle, 115, stopped=stop
                    )
                )
                _run_backfill(stop)
            assert worker.call_args_list == expected
            done.return_value = True
            _run_backfill(stop)
            done.return_value = False
            stop.set()
            _run_backfill(stop)
            assert worker.call_count == len(eligible_minutes)
            done.assert_called_with(
                self.runtime, self.cycle.replace(minute=45)
            )

    def test_backfill_skips_an_occupied_worker_slot(self) -> None:
        """Run at most one isolated maintenance worker at a time."""
        self.enable()
        stop = Event()
        cycle = self.cycle.replace(minute=30)
        record_completion(self.runtime, f"fetch-{PROJECT_REFRESH}", cycle)
        record_fetch(self.runtime, cycle, "succeeded")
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
        record_completion(self.runtime, f"fetch-{PROJECT_REFRESH}", self.cycle)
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

    def test_talk_backfill_uses_the_archive_lease(self) -> None:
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
        collect.assert_called_once_with(boundary)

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
