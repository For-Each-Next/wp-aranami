"""Publish runtime-owned schedules separately from routine outcomes."""

from __future__ import annotations

import datetime as dt
import logging
from itertools import count
from threading import RLock
from typing import TYPE_CHECKING

from apscheduler.schedulers.base import STATE_PAUSED, STATE_STOPPED
from apscheduler.triggers.interval import IntervalTrigger

from data.runtime.status import get_boot_id, save_status, utc_now
from runtime.scheduling.idle_scheduler import IdleScheduler
from shared.config import (
    COLLECTION_DEFINITIONS,
    TASK_DEFINITIONS,
    configuration_id,
)

if TYPE_CHECKING:
    from apscheduler.job import Job

_LOGGER = logging.getLogger(__name__)
_SEQUENCE = count(1)
_LOCK = RLock()


def write_schedule_status(
    scheduler: object,
    *,
    dry: bool = False,
    started_at: dt.datetime | None = None,
) -> None:
    """Expose actual next runs without source reads.

    Args:
        scheduler: Scheduler supplying actual registered jobs.
        dry: Preview schedulers never replace live observations.
        started_at: Actual start of this monitor session, if known.
    """
    with _LOCK:
        _write_schedule(scheduler, started_at, dry=dry)


def _write_schedule(
    scheduler: object,
    started_at: dt.datetime | None,
    *,
    dry: bool,
) -> None:
    """Serialize one scheduler observation under the writer lock."""
    state = {
        STATE_STOPPED: "stopped",
        STATE_PAUSED: "paused",
    }.get(scheduler.state, "running")
    stopping_at = (
        getattr(scheduler, "stopping_at", None)
        if isinstance(scheduler, IdleScheduler)
        else None
    )
    stopped_at = (
        getattr(scheduler, "stopped_at", None)
        if isinstance(scheduler, IdleScheduler)
        else None
    )
    if stopping_at is not None and stopped_at is None:
        state = "draining"
    stopping = state in {"stopped", "draining"}

    def job_record(name: str) -> tuple[Job | None, dict[str, str | None]]:
        """Read the common scheduler state for one configured job.

        Returns:
            The job with its state, next run and queue timestamp.
        """
        job = None if stopping else scheduler.get_job(name)
        next_run = getattr(job, "next_run_time", None)
        queued = (
            scheduler.pending_since(name)
            if isinstance(scheduler, IdleScheduler) and not stopping
            else None
        )
        return job, {
            "state": "stopped"
            if stopping
            else "missing"
            if job is None
            else (
                "paused"
                if next_run is None or state == "paused"
                else "scheduled"
            ),
            "next_run_at": (
                next_run.astimezone(dt.UTC).isoformat()
                if next_run is not None
                else None
            ),
            "queued_since": queued.isoformat() if queued is not None else None,
        }

    routines = {}
    for name, definition in TASK_DEFINITIONS.items():
        _, observation = job_record(name)
        routines[name] = {
            **observation,
            "hour": definition.hour,
            "minute": definition.minute,
            "pages": dict(definition.pages),
            "prefixes": definition.prefixes,
            "idle": definition.idle,
        }
    collections = {}
    for name, definition in COLLECTION_DEFINITIONS.items():
        job, observation = job_record(name)
        collections[name] = {
            **observation,
            "hour": definition.hour,
            "minute": definition.minute,
            "interval": job.trigger.interval.total_seconds()
            if job is not None and isinstance(job.trigger, IntervalTrigger)
            else definition.interval,
            "cutoff": definition.cutoff,
            "idle": definition.idle,
            "idle_priority": definition.idle_priority,
            "blocks_reports": definition.blocks_reports,
        }
    observed = utc_now()
    save_status(
        "services",
        "scheduler",
        {
            "service_id": "scheduler",
            "boot_id": get_boot_id(),
            "started_at": started_at.astimezone(dt.UTC).isoformat()
            if started_at
            else None,
            "heartbeat_at": observed,
            "stopping_at": stopping_at.isoformat() if stopping_at else None,
            "stopped_at": stopped_at.isoformat() if stopped_at else None,
            "lifecycle": state,
            "config_id": configuration_id(),
            "schedules": {"routines": routines, "collections": collections},
            "resources": None,
            "updated_at": observed,
            "sequence": next(_SEQUENCE),
        },
        dry=dry,
    )
