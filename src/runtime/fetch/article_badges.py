"""Refresh the website's cross-language badge observation."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from data import project_data
from data.articles import badges
from runtime.observability.collection_status import collection_run
from shared.identity import configure_pywikibot
from shared.toolforge.jobs import WEBSITE_BADGES
from tasks.articles import badges as source


def fetch(cycle: dt.datetime) -> None:
    """Collect Wikidata sitelinks and saved Chinese assessments.

    Raises:
        RuntimeError: The scheduled Chinese assessments are unavailable.
    """
    runtime = Path.cwd()
    boundary = cycle.date()
    with collection_run(WEBSITE_BADGES, trigger="scheduled"):
        scope = project_data.read_snapshot(
            "zhwiki",
            "电子游戏",
            boundary,
            runtime=runtime,
        )
        if scope is None:
            message = "Article badges require the daily Chinese assessments."
            raise RuntimeError(message)
        configure_pywikibot()
        sitelinks, languages = source.collect(scope.tables["members"])
        badges.save(
            runtime,
            badges.BadgeObservation(
                boundary, dt.datetime.now(dt.UTC), sitelinks, languages
            ),
        )
