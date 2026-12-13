"""Refresh badge assessments and advance daily Wikidata coverage."""

from __future__ import annotations

import logging
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING

import polars as pl

from data import project_base
from data.articles import badge_progress, badges
from runtime.observability.collection_status import collection_run
from runtime.services.lifecycle import worker_deadline
from shared.identity import configure_pywikibot
from shared.toolforge.jobs import WEBSITE_BADGES
from tasks.articles import badges as source

if TYPE_CHECKING:
    import datetime as dt

_LOG = logging.getLogger(__name__)
_SLICE_SECONDS = 90
_CHECKPOINT_SECONDS = 30


def _scheduled_project(runtime: Path, cycle: dt.datetime) -> source.Project:
    """Select assessments, external pages and confirmed requests.

    Returns:
        The applicable Chinese project and SQL completion time.

    Raises:
        RuntimeError: The scheduled project observation is missing.
    """
    selected = project_base.project_members(
        "zhwiki", "电子游戏", runtime=runtime, cycle=cycle
    )
    if selected is None:
        message = "Article badges require the Chinese project observation."
        raise RuntimeError(message)
    observed, members = selected
    return source.Project(
        observed,
        members,
        project_base.table("zhwiki", "pages", runtime=runtime, cycle=cycle),
        project_base.table(
            "zhwiki", "requested_titles", runtime=runtime, cycle=cycle
        ),
    )


def fetch(cycle: dt.datetime) -> None:
    """Attach live grades and advance a bounded external slice."""
    runtime = Path.cwd()
    with collection_run(WEBSITE_BADGES, trigger="scheduled"):
        project = _scheduled_project(runtime, cycle)
        day = project.observed_at.date()
        try:
            previous = badges.read(runtime)
        except FileNotFoundError, ValueError, pl.exceptions.PolarsError:
            _LOG.warning(
                "Recovering invalid badge publication.", exc_info=True
            )
            previous = None
        if previous and previous.observed_at >= project.observed_at:
            return
        coverage = None
        if previous is None or previous.scope_date < day:
            configure_pywikibot()
            deadline = monotonic() + _SLICE_SECONDS
            supervisor = worker_deadline()
            if supervisor is not None:
                deadline = min(deadline, supervisor - _CHECKPOINT_SECONDS)
            coverage = source.collect(runtime, day, previous, deadline)
        if coverage is None:
            if previous is None:
                _LOG.info("Wikidata badge discovery will resume next quarter.")
                return
            coverage = source.Coverage(
                previous.scope_date,
                previous.items,
                previous.raw_links(),
                previous.languages,
            )
        observation = source.project_observation(runtime, coverage, project)
        if observation is None:
            _LOG.info("Queued external badge titles for the next base query.")
            return
        badges.save(runtime, observation)
        if coverage.day == day and (
            previous is None or previous.scope_date < day
        ):
            badge_progress.Progress(day).save(runtime)
