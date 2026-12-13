"""Collect article recognition history for newsletter preparation."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

import polars as pl
import pywikibot

from data import project_base, revision_invalidations
from data.articles.milestone_store import sync_current_assessments
from data.articles.scope import reconcile_scope
from data.articles.storage import MILESTONES_PATH
from data.revisions import RevisionStore
from runtime.fetch.project_observations import project_cycle
from runtime.observability.collection_status import collection_run
from shared.assessment_profiles import assessment_profile
from shared.identity import configure_pywikibot
from shared.sources.quarry.projects import query_pages_by_wikiproject
from shared.toolforge.state import completed, record_completion
from tasks.articles.history import (
    DEFAULT_PATH,
    collect_article_history,
    history_membership,
)
from tasks.articles.milestones import enrich_milestones

if TYPE_CHECKING:
    import datetime as dt

_LOGGER = logging.getLogger(__name__)


def _withdraw_redirect_talks(runtime: Path, members: pl.DataFrame) -> None:
    """Retire hidden talk sources from the daily redirect scan."""
    if "redirect_observed_at" not in members.columns:
        return
    hidden = members.filter(
        pl.col("redirect_observed_at").is_not_null()
        & (pl.col("talk_revision") > 0)
        & (pl.col("talk_page_id") > 0)
        & ((pl.col("talk_deleted") & 1) != 0).fill_null(value=True),
    )
    if hidden.is_empty():
        return
    observed = hidden.item(0, "redirect_observed_at")
    receipt = "redirect-talk-restrictions"
    if completed(runtime, receipt, observed):
        return
    restricted = dict(hidden.select("talk_revision", "talk_page_id").rows())
    archive = RevisionStore.for_wiki(runtime, "zhwiki")
    for revision in restricted:
        archive.unavailable(revision, queue=False)
    revision_invalidations.invalidate_talks(runtime, "zhwiki", restricted)
    record_completion(runtime, receipt, observed)


def run(*, now: dt.datetime) -> None:
    """Maintain project recognition evidence for the selected cycle.

    Preserve recorded years; idle workers fill missing author credits.
    Newsletter preparation reads the saved evidence separately.

    Args:
        now: UTC source cycle selected for this invocation.

    Raises:
        RuntimeError: The selected project observation is unavailable.
    """
    with (
        collection_run("newsletter-history", trigger="scheduled"),
        project_cycle(now=now),
    ):
        observed = project_base.observed_at("zhwiki", cycle=now)
        if observed is None:
            message = (
                "Recognition history requires the selected project cycle."
            )
            raise RuntimeError(message)
        configure_pywikibot()
        site = pywikibot.Site("zh", "wikipedia")
        membership = query_pages_by_wikiproject(site, "电子游戏")
        history_members = history_membership(site, membership, cycle=now)
        _withdraw_redirect_talks(Path.cwd(), history_members)
        reconcile_scope(
            history_members,
            MILESTONES_PATH.parent,
            observed_at=observed,
        )
        events = collect_article_history(
            site,
            history_members,
            now=observed,
            path=DEFAULT_PATH,
        )
        enrich_milestones(events, site, max_requests=10)
        sync_current_assessments(
            membership,
            MILESTONES_PATH,
            observed_at=observed,
            profile=assessment_profile(site.dbName(), "电子游戏"),
        )
        _LOGGER.info(
            "Recognition scan retained %d project events.",
            events.height,
        )
