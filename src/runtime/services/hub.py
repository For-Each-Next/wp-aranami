"""Run project refreshes and daily Pageviews on one UTC clock."""

from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

from apscheduler.triggers.cron import CronTrigger

from runtime.services.lifecycle import run_clock
from runtime.services.maintenance import RECOVERY_POLL_SECONDS
from runtime.services.refresh import (
    run_pageviews,
    run_refresh,
    run_visibility_recovery,
)
from shared.config import REFRESH_MINUTE
from shared.toolforge.jobs import HUB, PAGE_CACHE, PAGEVIEWS

if TYPE_CHECKING:
    from threading import Event

    from apscheduler.schedulers.background import BackgroundScheduler


def _schedule(
    scheduler: BackgroundScheduler,
    started: dt.datetime,
    stopped: Event,
) -> None:
    """Admit the initial pass immediately and coalesce missed checks."""
    for identifier, callback, minute in (
        ("refresh", run_refresh, REFRESH_MINUTE),
        (PAGEVIEWS, run_pageviews, 0),
    ):
        scheduler.add_job(
            callback,
            CronTrigger(minute=minute, second=0, timezone=dt.UTC),
            id=identifier,
            args=(stopped,),
            next_run_time=started,
            coalesce=True,
            max_instances=1,
            misfire_grace_time=300,
        )
    scheduler.add_job(
        run_visibility_recovery,
        CronTrigger(second=f"7-59/{RECOVERY_POLL_SECONDS}", timezone=dt.UTC),
        id=PAGE_CACHE,
        args=(stopped,),
        coalesce=True,
        # A probe can skip an occupied slot while a recovery is active.
        max_instances=2,
        misfire_grace_time=RECOVERY_POLL_SECONDS,
    )


def run() -> None:
    """Own the internal UTC clock and drain active work on exit."""
    run_clock(HUB, _schedule)
