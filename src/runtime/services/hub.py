"""Run the combined Toolforge updates on one internal UTC clock."""

from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

from apscheduler.triggers.cron import CronTrigger

from runtime.services.hourly import (
    run_article_data,
    run_hourly,
    run_service,
    run_website_reviews,
)
from runtime.services.lifecycle import run_clock
from shared.config import ARTICLE_REFRESH_MINUTES
from shared.toolforge.jobs import ARTICLE_DATA, HUB, PAGEVIEWS, WEBSITE_REVIEWS

if TYPE_CHECKING:
    from threading import Event

    from apscheduler.schedulers.background import BackgroundScheduler


def _schedule(
    scheduler: BackgroundScheduler,
    started: dt.datetime,
    stopped: Event,
) -> None:
    """Schedule each workflow on the hub's UTC clock."""
    trigger = CronTrigger(minute=0, second=0, timezone=dt.UTC)
    options = {
        "coalesce": True,
        "max_instances": 1,
        "misfire_grace_time": 300,
    }
    scheduler.add_job(
        run_hourly,
        trigger,
        id="hourly-update",
        args=(stopped,),
        next_run_time=started,
        **options,
    )
    scheduler.add_job(
        run_service,
        trigger,
        id=PAGEVIEWS,
        args=(PAGEVIEWS, stopped),
        next_run_time=started,
        **options,
    )
    scheduler.add_job(
        run_article_data,
        CronTrigger(
            minute=f"*/{ARTICLE_REFRESH_MINUTES}",
            second=0,
            timezone=dt.UTC,
        ),
        id=ARTICLE_DATA,
        args=(stopped,),
        coalesce=True,
        max_instances=1,
        misfire_grace_time=20,
    )
    scheduler.add_job(
        run_website_reviews,
        CronTrigger(hour="1-23", minute="2-52/10", second=0, timezone=dt.UTC),
        id=WEBSITE_REVIEWS,
        args=(stopped,),
        coalesce=True,
        max_instances=1,
        misfire_grace_time=20,
    )


def run() -> None:
    """Own the internal UTC clock and drain active work on exit."""
    run_clock(HUB, _schedule)
