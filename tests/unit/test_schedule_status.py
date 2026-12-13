"""Verify service heartbeat and actual schedule observations."""

import datetime as dt
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from apscheduler.schedulers.base import (
    STATE_PAUSED,
    STATE_RUNNING,
    STATE_STOPPED,
)
from apscheduler.triggers.interval import IntervalTrigger
from status_fixtures import execution_record

from data.runtime.completion import new_pages_identity, record_completion
from data.runtime.status import (
    WEB_STATUS_NAME,
    StatusReadCache,
    read_status,
    read_web_status,
    status_path,
    update_status,
)
from runtime.observability.schedule_status import write_schedule_status
from runtime.scheduling.idle_scheduler import IdleScheduler
from shared.config import COLLECTION_DEFINITIONS, TASK_DEFINITIONS
from shared.support.files import encode_json


def _web_observation(started: dt.datetime, sequence: int) -> dict:
    """Provide one observed Web heartbeat.

    Returns:
        A Web status record accepted by either writer.
    """
    stamp = started.isoformat(timespec="microseconds")
    return {
        "service_id": "web",
        "boot_id": "1" * 32,
        "lifecycle": "running",
        "started_at": stamp,
        "heartbeat_at": stamp,
        "updated_at": stamp,
        "sequence": sequence,
        "config_id": None,
        "schedules": {"routines": {}, "collections": {}},
        "resources": None,
    }


class TestScheduleStatus(TestCase):
    """Keep actual predictions separate from measured work outcomes."""

    def setUp(self) -> None:
        """Use one isolated status home."""
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch("pathlib.Path.cwd", return_value=self.root))
        self.started = dt.datetime.now(dt.UTC)

    def service(self) -> dict:
        """Return the validated scheduler service observation."""
        return read_status(self.root)["services"]["scheduler"]

    def test_footer_selects_newest_web_generation_and_expires(self) -> None:
        """Read Web lifecycle precedence and expiry independently."""
        shared_sequence = 2
        current_sequence = 3
        shared = _web_observation(self.started, shared_sequence)
        assert update_status(
            {"services": {"web": shared}, "datasets": {}},
            runtime=self.root,
        )
        assert update_status(
            {"services": {"web": {**shared, "sequence": 1}}},
            runtime=self.root,
        )
        shared_cache = Mock(spec=StatusReadCache, wraps=StatusReadCache())
        options = {
            "cache": shared_cache,
            "heartbeat_cache": StatusReadCache(),
        }
        with patch(
            "data.runtime.status.installed_schedules",
            side_effect=AssertionError("Footer needs Web status only"),
        ):
            earlier = read_web_status(self.root, as_of=self.started, **options)
            assert set(earlier) == {"as_of", "services"}
            assert earlier["services"]["web"]["sequence"] == shared_sequence
            assert update_status(
                {
                    "services": {
                        "web": {**shared, "sequence": current_sequence}
                    }
                },
                runtime=self.root,
            )
            latest = read_web_status(self.root, as_of=self.started, **options)
            assert latest["services"]["web"]["sequence"] == current_sequence
            assert latest["services"]["web"]["freshness"] == "current"
            run = execution_record()
            assert update_status(
                {"executions": {run["run_id"]: run}},
                runtime=self.root,
            )
            later = self.started + dt.timedelta(seconds=91)
            stale = read_web_status(self.root, as_of=later, **options)
            assert stale["services"]["web"]["freshness"] == "stale"
            shared_cache.read.assert_called_once_with(status_path(self.root))
            status_path(self.root).with_name(WEB_STATUS_NAME).write_text("{")
            fallback = read_web_status(
                self.root,
                as_of=self.started,
                **options,
            )
            assert fallback["services"]["web"] == earlier["services"]["web"]

    def test_footer_validates_legacy_and_newer_shared_status(self) -> None:
        """Confirm shared Web data against the full envelope."""
        independent_sequence, shared_sequence = 1, 2
        independent = _web_observation(self.started, independent_sequence)
        shared = _web_observation(self.started, shared_sequence)
        assert update_status(
            {"services": {"web": independent}},
            runtime=self.root,
        )
        assert update_status(
            {"services": {"web": shared}, "datasets": {}},
            runtime=self.root,
        )
        path = status_path(self.root)
        saved = json.loads(path.read_bytes())
        path.write_text(json.dumps(saved, indent=2), encoding="utf-8")
        legacy = read_web_status(self.root, as_of=self.started)
        assert legacy["services"]["web"]["sequence"] == shared_sequence

        path.write_bytes(encode_json({**saved, "executions": []}))
        corrupt = read_web_status(self.root, as_of=self.started)
        assert corrupt["services"]["web"]["sequence"] == independent_sequence

    def test_idle_queue_and_actual_postponement_are_retained(self) -> None:
        """Retain both queue eligibility and actual next recurrence."""
        queued = self.started - dt.timedelta(minutes=1)
        recurrence = self.started + dt.timedelta(days=1)
        scheduler = Mock(spec=IdleScheduler, state=STATE_RUNNING)
        scheduler.get_job.return_value = Mock(next_run_time=recurrence)
        scheduler.pending_since.side_effect = lambda name: (
            queued
            if name in {"assessment_lists", "newsletter-daily"}
            else None
        )
        write_schedule_status(scheduler, started_at=self.started)
        service = self.service()
        row = service["schedules"]["routines"]["assessment_lists"]
        assert row["idle"] is True
        assert row["queued_since"] == queued.isoformat()
        assert row["next_run_at"] == recurrence.isoformat()
        newsletter = service["schedules"]["collections"]["newsletter-daily"]
        assert newsletter["idle"] is True
        assert newsletter["queued_since"] == queued.isoformat()
        assert newsletter["next_run_at"] == recurrence.isoformat()
        assert service["freshness"] == "current"
        stale = read_status(
            self.root,
            as_of=self.started + dt.timedelta(minutes=5),
        )
        assert stale["services"]["scheduler"]["freshness"] == "stale"
        assert stale["services"]["scheduler"]["lifecycle"] == "running"

    def test_pausing_never_changes_execution_outcomes(self) -> None:
        """Disjoint service writes preserve completed task facts."""
        run = execution_record(outcome="succeeded")
        update_status({"executions": {run["run_id"]: run}}, runtime=self.root)
        before = read_status(self.root)["executions"]
        scheduler = Mock(state=STATE_RUNNING)
        scheduler.get_job.return_value = Mock(next_run_time=self.started)
        write_schedule_status(scheduler, started_at=self.started)
        scheduler.state = STATE_PAUSED
        write_schedule_status(scheduler, started_at=self.started)
        saved = self.service()
        assert saved["lifecycle"] == "paused"
        assert set(saved["schedules"]["routines"]) == set(TASK_DEFINITIONS)
        assert set(saved["schedules"]["collections"]) == set(
            COLLECTION_DEFINITIONS,
        )
        assert read_status(self.root)["executions"] == before

    def test_recovery_reports_roll_forward_at_their_eligible_boundaries(
        self,
    ) -> None:
        """Apply confirmed coverage and the read clock to checks."""
        observed = dt.datetime(2026, 11, 28, 14, 12, tzinfo=dt.UTC)
        midnight = dt.datetime(2026, 11, 29, tzinfo=dt.UTC)
        next_hour = observed.replace(hour=15, minute=0)
        scheduler = Mock(spec=IdleScheduler, state=STATE_RUNNING)
        scheduler.get_job.return_value = Mock(next_run_time=next_hour)
        scheduler.pending_since.side_effect = lambda name: (
            observed if name == "new_pages" else None
        )
        record_completion(
            new_pages_identity(),
            routine="new_pages",
            through=dt.date(2026, 11, 27),
            now=observed,
            confirmed_save=False,
            dry=False,
        )
        with patch(
            "runtime.observability.schedule_status.utc_now",
            return_value=observed.isoformat(),
        ):
            write_schedule_status(scheduler, started_at=observed)
        routines = read_status(self.root, as_of=observed)["services"][
            "scheduler"
        ]["schedules"]["routines"]
        assert routines["new_pages"]["next_run_at"] == midnight.isoformat()
        assert routines["new_pages"]["queued_since"] is None
        assert routines["dyks"]["next_run_at"] == next_hour.isoformat()
        assert (
            routines["pageviews"]["next_run_at"]
            == observed.replace(
                hour=19,
                minute=0,
            ).isoformat()
        )

        scheduler.pending_since.return_value = None
        scheduler.pending_since.side_effect = None
        scheduler.get_job.return_value.next_run_time = midnight
        with patch(
            "runtime.observability.schedule_status.utc_now",
            return_value=(midnight - dt.timedelta(seconds=10)).isoformat(),
        ):
            write_schedule_status(scheduler, started_at=observed)
        later = read_status(
            self.root, as_of=midnight + dt.timedelta(seconds=1)
        )
        row = later["services"]["scheduler"]["schedules"]["routines"][
            "new_pages"
        ]
        assert (
            row["next_run_at"]
            == (midnight + dt.timedelta(hours=1)).isoformat()
        )

    def test_stopped_and_preview_services_are_separate(self) -> None:
        """Record stop honestly and isolate preview heartbeat writes."""
        scheduler = Mock(state=STATE_STOPPED)
        write_schedule_status(scheduler, started_at=self.started)
        stopped = self.service()
        assert stopped["lifecycle"] == "stopped"
        assert all(
            row["next_run_at"] is None
            for row in stopped["schedules"]["routines"].values()
        )
        before = status_path(self.root).read_bytes()
        write_schedule_status(scheduler, started_at=self.started, dry=True)
        assert status_path(self.root).read_bytes() == before
        assert status_path(self.root, dry=True).exists()

    def test_collection_interval_is_the_actual_registered_trigger(
        self,
    ) -> None:
        """Retain actual registered trigger intervals."""
        interval = 90
        scheduler = Mock(state=STATE_RUNNING)
        job = Mock(
            next_run_time=self.started,
            trigger=IntervalTrigger(seconds=interval, timezone=dt.UTC),
        )
        scheduler.get_job.side_effect = lambda name: (
            job if name == "website" else None
        )
        write_schedule_status(scheduler, started_at=self.started)
        schedules = self.service()["schedules"]
        assert schedules["collections"]["website"]["interval"] == interval
        assert (
            schedules["collections"]["newsletter-daily"]["state"] == "missing"
        )
        assert all(
            row["state"] == "missing" for row in schedules["routines"].values()
        )
