"""Refresh the website's cross-language badge observation."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from data import project_data
from data.articles import badges
from runtime.observability.collection_status import collection_run
from shared.identity import configure_pywikibot
from shared.toolforge.jobs import WEBSITE_BADGES
from tasks.enwiki import badges as source


def fetch(cycle: dt.datetime) -> None:
    """Collect badges from committed English project scope.

    Raises:
        RuntimeError: The scheduled project membership is unavailable.
    """
    runtime = Path.cwd()
    boundary = cycle.date()
    with collection_run(WEBSITE_BADGES, trigger="scheduled"):
        scope = project_data.read_snapshot(
            "enwiki",
            "Video games",
            boundary,
            runtime=runtime,
        )
        if scope is None:
            message = "Article badges require the daily English project scope."
            raise RuntimeError(message)
        configure_pywikibot()
        frame = source.collect(scope.tables["members"])
        badges.save(
            runtime,
            badges.BadgeObservation(boundary, dt.datetime.now(dt.UTC), frame),
        )
