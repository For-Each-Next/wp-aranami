"""Prepare article charts from replica metadata and verified text."""

from __future__ import annotations

import datetime as dt
import logging
from time import monotonic
from typing import TYPE_CHECKING

import polars as pl
from pywikibot.exceptions import Error
from sqlalchemy.exc import SQLAlchemyError

from data.articles import enwiki_directory, revision_timeline as store
from data.collection_leases import collection_lease
from data.revisions import RevisionStore
from shared.assessment_profiles import ZHWIKI_VIDEO_GAMES, assessment_profile
from shared.sources.quarry.revisions import (
    ARTICLE_TIMELINE_BATCH_SIZE,
    article_revision_years,
    revision_text_visibility,
)
from shared.sources.revisions import (
    read_revision_contents,
    revision_text_cache,
)
from shared.support.prose import extract_prose
from shared.support.words import count_chinese_units
from tasks.articles.authorship_text import english_prose_words
from tasks.prose import PROFILE

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from pywikibot.site import BaseSite

    from shared.sources.revisions import RevisionContent

_LOG = logging.getLogger(__name__)
_PASS_SECONDS = 30
_MAX_BATCHES = 8
_PROSE_BATCH = 50
_MAX_TEXT_BYTES = 4 * 1024 * 1024
_PROFILES = {
    "zhwiki": ZHWIKI_VIDEO_GAMES,
    "enwiki": assessment_profile("enwiki", "Video games"),
}


def _scope(membership: pl.DataFrame, wiki: str) -> pl.DataFrame:
    """Select article heads and their prose policies from membership.

    Returns:
        Current article identities and their measurement priorities.
    """
    profile = _PROFILES[wiki]
    is_article = profile.expression(
        "pa_class", "class", field="is_article", preserve_unknown=False
    )
    head = (
        "page_revision" if "page_revision" in membership.columns else "rev_id"
    )
    list_prose = (
        enwiki_directory.list_prose()
        if wiki == "enwiki"
        else profile.expression("pa_class", "class").is_in(["FL", "AL", "BL"])
    )
    return membership.filter(
        (pl.col("page_namespace") == 0)
        & (pl.col("page_is_redirect") == 0)
        & is_article.fill_null(value=wiki == "enwiki")
        & (pl.col(head) > 0),
    ).select(
        "page_id",
        pl.col(head).alias("head"),
        profile.expression(
            "pa_class",
            "class",
            field="rank",
            preserve_unknown=False,
        ).alias("rank"),
        profile.expression(
            "pa_class",
            "class",
            field="order",
            preserve_unknown=False,
        ).alias("grade_order"),
        list_prose.fill_null(value=False).alias("list_prose"),
    )


def _pending(runtime: Path, scope: pl.DataFrame, wiki: str) -> pl.DataFrame:
    """Select changed heads with their saved incremental anchors.

    Returns:
        Target and previous heads in descending grade order.
    """
    return (
        scope
        .join(
            store.heads(runtime, wiki=wiki).rename({"head": "previous"}),
            on="page_id",
            how="left",
            validate="1:1",
        )
        .with_columns(pl.col("previous").fill_null(0))
        .filter(pl.col("head") != pl.col("previous"))
        .sort(
            "rank",
            "grade_order",
            "page_id",
            descending=[True, False, False],
            nulls_last=True,
        )
        .select("page_id", "head", "previous")
    )


def _measure(
    site: BaseSite, sample: dict, body: RevisionContent | None
) -> int | None:
    """Count prose only from an exact selected revision sample.

    Returns:
        Chinese character units or English words for valid text.
    """
    if (
        body is None
        or body.page_id != sample["page_id"]
        or body.revision_id != sample["revision_id"]
        or body.timestamp != sample["at"]
        or len(body.text.encode()) > _MAX_TEXT_BYTES
    ):
        return None
    try:
        if site.dbName() == "enwiki":
            return english_prose_words(
                body.text, site, include_template_values=sample["list_prose"]
            )
        return count_chinese_units(
            extract_prose(
                body.text,
                site=site,
                profile=PROFILE,
                include_template_values=sample["list_prose"],
            ),
        )
    except (Error, OSError, RecursionError, ValueError) as error:
        _LOG.info("Timeline prose source could not be parsed: %s", error)
        return None


def _recheck_prose(
    site: BaseSite, measured: pl.DataFrame, now: dt.datetime
) -> pl.DataFrame:
    """Check the recorded visibility of previously measured samples.

    Returns:
        Confirmed restrictions clear the count. Unknown coverage keeps
        its last accepted count. A failed read yields no updates.
    """
    if measured.is_empty():
        return measured
    try:
        observed = revision_text_visibility(site, measured["revision_id"])
    except (OSError, SQLAlchemyError, ValueError) as error:
        _LOG.info("Timeline prose visibility unavailable: %s", error)
        return measured.head(0)
    return (
        measured
        .join(
            observed.rename({"page_id": "observed_page"}),
            on="revision_id",
            how="left",
            validate="1:1",
        )
        .with_columns(
            pl
            .when(
                pl.col("text_visible").is_null()
                | (
                    pl.col("text_visible")
                    & (pl.col("page_id") == pl.col("observed_page"))
                ),
            )
            .then(pl.col("count"))
            .alias("count"),
            pl.lit(now).alias("checked_at"),
        )
        .select(*store.PROSE_SCHEMA)
    )


def _measure_samples(
    site: BaseSite,
    runtime: Path,
    pending: pl.DataFrame,
    now: dt.datetime,
    stopped: Callable[[], bool],
) -> pl.DataFrame:
    """Read and measure exact visible revisions in one bounded batch.

    Returns:
        Attempted samples with counts only where measurement succeeds.
    """
    if pending.is_empty() or stopped():
        return pending.head(0)
    try:
        with revision_text_cache(
            None,
            factory=lambda source: RevisionStore.for_wiki(runtime, source),
        ):
            bodies = read_revision_contents(
                site, pending["revision_id"], require_availability=True
            )
    except (Error, OSError, SQLAlchemyError, ValueError) as error:
        _LOG.info("Timeline prose source unavailable: %s", error)
        return pending.with_columns(pl.lit(now).alias("checked_at"))
    updates = []
    for sample in pending.select(
        "page_id", "revision_id", "at", "list_prose"
    ).iter_rows(named=True):
        if updates and stopped():
            break
        updates.append({
            **sample,
            "checked_at": now,
            "count": _measure(site, sample, bodies.get(sample["revision_id"])),
        })
    return pl.DataFrame(updates, schema=store.PROSE_SCHEMA)


def _collect_prose(
    site: BaseSite,
    runtime: Path,
    scope: pl.DataFrame,
    stopped: Callable[[], bool],
) -> None:
    """Advance independent batches of sampled counts and visibility."""
    wiki = site.dbName()
    now = dt.datetime.now(dt.UTC)
    pending, previous = store.pending_prose(
        runtime,
        scope,
        wiki=wiki,
        now=now,
        limit=_PROSE_BATCH,
    )
    if not stopped():
        rechecked = _recheck_prose(site, previous, now)
        measured = _measure_samples(site, runtime, pending, now, stopped)
        store.commit_prose(
            runtime, pl.concat([measured, rechecked]), wiki=wiki
        )


def _collect_edits(
    site: BaseSite,
    runtime: Path,
    scope: pl.DataFrame,
    batch_limit: int,
    stopped: Callable[[], bool],
) -> None:
    """Advance replica edit counts and exact sample selection."""
    wiki = site.dbName()
    pending = _pending(runtime, scope, wiki)
    updated = []
    try:
        for batch in pending.head(
            batch_limit * ARTICLE_TIMELINE_BATCH_SIZE,
        ).iter_slices(ARTICLE_TIMELINE_BATCH_SIZE):
            if stopped():
                break
            rows = article_revision_years(
                site,
                {
                    page_id: (head, previous)
                    for page_id, head, previous in batch.iter_rows()
                },
            )
            if not rows.is_empty():
                updated.append(rows)
    finally:
        if updated:
            rows = pl.concat(updated)
            store.commit(runtime, rows, wiki=wiki)
            _LOG.info(
                "Article revision timelines updated for %s/%s due pages.",
                rows["page_id"].n_unique(),
                pending.height,
            )


def refresh(
    site: BaseSite,
    membership: pl.DataFrame,
    *,
    runtime: Path,
    should_yield: Callable[[], bool] | None = None,
    batch_limit: int = _MAX_BATCHES,
) -> None:
    """Advance a bounded slice of new and changed article chart data.

    Args:
        site: Read-only client for the Chinese or English project.
        membership: Project membership and expected subject heads.
        runtime: Runtime directory for facts and the collection lease.
        should_yield: Check cancellation before each replica batch.
        batch_limit: Maximum number of independently bounded reads.

    Raises:
        ValueError: The supplied site or saved timeline is invalid.
    """
    wiki = site.dbName()
    if wiki not in _PROFILES:
        message = (
            "Article revision timelines require a supported project wiki."
        )
        raise ValueError(message)
    if not 1 <= batch_limit <= _MAX_BATCHES:
        message = "Article revision timelines require a bounded batch count."
        raise ValueError(message)
    lease = "article-revision-timeline"
    if wiki == "enwiki":
        lease = f"{wiki}-{lease}"
    with collection_lease(runtime, lease) as acquired:
        if not acquired:
            return
        deadline = monotonic() + _PASS_SECONDS

        def stopped() -> bool:
            return monotonic() >= deadline or bool(
                should_yield and should_yield()
            )

        scope = _scope(membership, wiki)
        _collect_edits(site, runtime, scope, batch_limit, stopped)
        if not stopped():
            try:
                _collect_prose(site, runtime, scope, stopped)
            except (OSError, ValueError, pl.exceptions.PolarsError) as error:
                _LOG.info("Timeline prose checkpoint unavailable: %s", error)
