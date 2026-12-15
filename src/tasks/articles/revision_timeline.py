"""Prepare article charts from replica metadata and verified text."""

from __future__ import annotations

import datetime as dt
import logging
from time import monotonic
from typing import TYPE_CHECKING

import polars as pl
from pywikibot.exceptions import Error
from sqlalchemy.exc import SQLAlchemyError

from data import revision_invalidations
from data.articles import (
    enwiki_directory,
    revision_history,
    revision_timeline as store,
)
from data.articles.prose_measurements import ZH_LIST_GRADES
from data.collection_leases import collection_lease
from data.revisions import RevisionStore
from shared.assessment_profiles import ZHWIKI_VIDEO_GAMES, assessment_profile
from shared.config import REFRESH_SECONDS
from shared.sources.quarry.revisions import (
    ARTICLE_TIMELINE_BATCH_SIZE,
    ArticleHistoryLimitError,
    article_revision_years,
    revision_text_visibility,
)
from tasks.articles import source_history
from tasks.prose import measure_batch

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from pywikibot.site import BaseSite


_LOG = logging.getLogger(__name__)
_PASS_SECONDS = 30
_MAX_BATCHES = 8
_PROSE_BATCH = 50
_RECONCILE = dt.timedelta(days=7)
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
        else profile.expression("pa_class", "class").is_in(ZH_LIST_GRADES)
    )
    return membership.filter(
        (pl.col("page_namespace") == 0)
        & (pl.col("page_is_redirect") == 0)
        & is_article.fill_null(value=wiki == "enwiki")
        & (pl.col(head) > 0),
    ).select(
        "page_id",
        pl.col(head).alias("head"),
        (
            (pl.col("page_deleted").cast(pl.Int64) & 1) == 0
            if "page_deleted" in membership.columns
            else pl.lit(None, pl.Boolean)
        ).alias("head_visible"),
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
    """Select changed heads, due scans and missing day indexes.

    Returns:
        Ordered targets with their exact head and revision anchors.
        Full scans also detect imports or removals with an unchanged
        head. Unchanged recent histories require no source query.
    """
    now = dt.datetime.now(dt.UTC)
    joined = (
        scope
        .join(
            store.heads(runtime, wiki=wiki).rename({"head": "previous"}),
            on="page_id",
            how="left",
            validate="1:1",
        )
        .with_columns(
            pl.col("previous", "maximum_id").fill_null(0),
            pl.col("aggregate").fill_null(value=False),
            pl.col("needs_days").fill_null(value=False),
            (pl.col("reconciled_at") <= now - _RECONCILE)
            .fill_null(value=False)
            .alias("due"),
        )
        .with_columns(
            (pl.col("head") != pl.col("previous")).alias("changed"),
        )
    )
    # Give one of every four positions to rebuilding annual-only
    # histories. Either queue can use all slots if the other runs out.
    migrate = pl.col("needs_days") & ~pl.col("changed")
    position = pl.int_range(pl.len()).over(migrate)
    # Rotate even if the previous quarter verified no rebuilds.
    quarter = int(now.timestamp()) // REFRESH_SECONDS
    rebuild_position = (position - quarter) % pl.len().over(migrate)
    return (
        joined
        .filter(pl.col("changed") | pl.col("due") | pl.col("needs_days"))
        .sort(
            "changed",
            "reconciled_at",
            "rank",
            "grade_order",
            "page_id",
            descending=[True, False, True, False, False],
            nulls_last=[False, False, True, True, True],
        )
        .sort(
            pl
            .when(migrate)
            .then(rebuild_position * 4 + 3)
            .otherwise(position * 4 // 3)
        )
        .select(
            "page_id",
            "head",
            *(
                pl
                .when(
                    (pl.col("due") | pl.col("needs_days"))
                    & (pl.col("previous") <= pl.col("head"))
                )
                .then(0)
                .otherwise(pl.col(name))
                .alias(name)
                for name in ("previous", "maximum_id")
            ),
            "aggregate",
        )
    )


def _visibility(
    site: BaseSite,
    scope: pl.DataFrame,
    samples: pl.DataFrame,
) -> pl.DataFrame:
    """Apply shared public head flags and check uncovered samples.

    Returns:
        Verified owners and text visibility for the selected batch.
    """
    known = (
        scope
        .filter(pl.col("head_visible").is_not_null())
        .select(
            "page_id",
            pl.col("head").alias("revision_id"),
            pl.col("head_visible").alias("text_visible"),
        )
        .join(samples, on="revision_id", how="semi")
    )
    unknown = samples.join(known, on="revision_id", how="anti")
    if unknown.is_empty():
        return known
    return pl.concat([
        known,
        revision_text_visibility(site, unknown["revision_id"]),
    ])


def _withdraw(
    site: BaseSite,
    runtime: Path,
    scope: pl.DataFrame,
    withdrawn: pl.DataFrame,
    stopped: Callable[[], bool],
) -> None:
    """Revoke stale chart dependencies and repair changed histories."""
    wiki = site.dbName()
    pages = set(withdrawn["page_id"])
    confirmed = withdrawn.filter(pl.col("owner").is_not_null())
    if not confirmed.is_empty():
        archive = RevisionStore.for_wiki(runtime, wiki)
        for revision in confirmed.filter(~pl.col("text_visible"))[
            "revision_id"
        ]:
            archive.unavailable(revision, queue=False)
    for page_id in pages:
        revision_history.discard(runtime, wiki, page_id)
    revision_invalidations.invalidate(
        runtime,
        wiki,
        pages,
        restricted=dict(
            confirmed.select("revision_id", "page_id").iter_rows()
        ),
    )
    if not stopped():
        _collect_edits(
            site,
            runtime,
            scope.join(withdrawn, on="page_id", how="semi"),
            1,
            stopped,
        )


def _collect_prose(
    site: BaseSite,
    runtime: Path,
    scope: pl.DataFrame,
    stopped: Callable[[], bool],
) -> None:
    """Verify ownership before reusing any selected sample."""
    wiki = site.dbName()
    now = dt.datetime.now(dt.UTC)
    epoch = revision_invalidations.restriction_identity(runtime)
    pending, previous = store.pending_prose(
        runtime,
        scope,
        wiki=wiki,
        now=now,
        limit=_PROSE_BATCH,
    )
    selected = pl.concat([pending, previous])
    if selected.is_empty() or stopped():
        return
    observed = _visibility(site, scope, selected)
    checked = selected.join(
        observed.rename({"page_id": "owner"}),
        on="revision_id",
        how="left",
        validate="m:1",
    )
    public = (
        pl.col("text_visible") & (pl.col("page_id") == pl.col("owner"))
    ).fill_null(value=False)
    withdrawn = checked.filter(~public)
    if not withdrawn.is_empty():
        _withdraw(site, runtime, scope, withdrawn, stopped)
        return
    retained = (
        checked
        .filter(pl.col("count").is_not_null())
        .select(*store.PROSE_SCHEMA)
        .with_columns(pl.lit(now).alias("checked_at"))
    )
    missing = checked.filter(pl.col("count").is_null())
    if not missing.is_empty() and not stopped():
        counts = measure_batch(site, runtime, missing, stopped=stopped)
        measured = counts.join(
            missing.select("page_id", "revision_id", "at"),
            on=["page_id", "revision_id"],
            validate="1:1",
        ).select(*store.PROSE_SCHEMA)
        retained = pl.concat([retained, measured])
    if not retained.is_empty():
        with store.writer(runtime, wiki):
            if epoch == revision_invalidations.restriction_identity(runtime):
                store.commit_prose(runtime, retained, wiki=wiki)


def _annual(
    page_id: int, history: pl.DataFrame, previous: int, watermark: int
) -> pl.DataFrame:
    """Summarize only the new suffix of a verified local history.

    Returns:
        Ordered public samples, daily and annual counts. A missing or
        altered anchor requests replacement of the entire series.
    """
    head = history["revision_id"][-1]
    anchor = history["revision_id"].index_of(previous)
    if (
        anchor is None
        or previous >= head
        or history["revision_id"].head(anchor + 1).max() != watermark
    ):
        previous = 0
    else:
        history = history.slice(anchor + 1)
    visible = pl.col("text_visible") & pl.col("source_bytes").is_not_null()
    return (
        history
        .group_by(pl.col("timestamp").dt.year().alias("year"))
        .agg(
            pl.len().alias("edits"),
            pl
            .col("timestamp")
            .dt.date()
            .alias("day")
            .value_counts(name="edits")
            .sort()
            .alias("days"),
            pl.col("timestamp").first().alias("first_edit"),
            pl.col("timestamp").last().alias("last_edit"),
            *(
                pl
                .col(column)
                .filter(visible)
                .get(position, null_on_oob=True)
                .alias(prefix + suffix)
                for prefix, position in (("first_size", 0), ("size", -1))
                for column, suffix in (
                    ("timestamp", "_at"),
                    ("revision_id", "_revision"),
                    ("source_bytes", "_bytes"),
                )
            ),
        )
        .with_columns(
            pl.lit(page_id).alias("page_id"),
            pl.lit(head).alias("head"),
            pl.lit(previous).alias("after"),
            pl.lit(history["revision_id"].max()).alias("maximum_id"),
        )
        .select(*store.UPDATE_SCHEMA)
        .cast(pl.Schema(store.UPDATE_SCHEMA))
    )


def _collect_batch(
    site: BaseSite,
    runtime: Path,
    batch: pl.DataFrame,
    stopped: Callable[[], bool],
) -> tuple[list[pl.DataFrame], pl.DataFrame | None]:
    """Acquire missing history once, then calculate local annual facts.

    Returns:
        Per-page local observations and a bounded aggregate for pages
        that exceed the archive limit or require rollback confirmation.
    """
    wiki = site.dbName()
    requested = {
        page: head
        for page, head, previous, _, aggregate in batch.iter_rows()
        if previous < head and not aggregate
    }
    oversize = (
        source_history.prime_histories(site, requested, runtime=runtime)
        if requested
        else set()
    )
    fallback = {}
    local = []
    for page, head, prior, maximum, aggregate in batch.iter_rows():
        if stopped():
            break
        if aggregate or page in oversize or prior >= head:
            fallback[page] = (head, prior, maximum)
            continue
        anchor = prior
        history = revision_history.read(runtime, wiki, page)
        if history.is_empty():
            continue
        limit = history["revision_id"].index_of(head)
        if limit is None:
            baseline = history
            try:
                source_history.article_history(
                    site, page, head, runtime=runtime
                )
            except ArticleHistoryLimitError:
                fallback[page] = (head, prior, maximum)
                continue
            except ValueError:
                _LOG.warning("Unverified %s history for page %d.", wiki, page)
                continue
            history = revision_history.read(runtime, wiki, page)
            if not history.head(baseline.height).equals(baseline):
                anchor = 0
            limit = history["revision_id"].index_of(head)
        if limit is not None:
            local.append(
                _annual(page, history.head(limit + 1), anchor, maximum)
            )
    return local, (
        article_revision_years(site, fallback)
        if fallback and not stopped()
        else None
    )


def _publish_updates(
    runtime: Path,
    wiki: str,
    updated: list[pl.DataFrame],
    aggregate: list[pl.DataFrame],
    epoch: tuple[int, ...],
) -> None:
    """Keep changed restrictions ahead of in-flight observations."""
    with store.writer(runtime, wiki):
        if epoch != revision_invalidations.restriction_identity(runtime):
            _LOG.info("Article visibility changed during collection.")
            return
        if updated:
            store.commit(runtime, pl.concat(updated), wiki=wiki)
        if aggregate:
            store.commit(
                runtime,
                pl.concat(aggregate),
                wiki=wiki,
                checked_at=dt.datetime.now(dt.UTC),
            )


def _collect_edits(
    site: BaseSite,
    runtime: Path,
    scope: pl.DataFrame,
    batch_limit: int,
    stopped: Callable[[], bool],
) -> None:
    """Advance local edit counts and exact sample selection."""
    wiki = site.dbName()
    epoch = revision_invalidations.restriction_identity(runtime)
    pending = _pending(runtime, scope, wiki)
    updated = []
    aggregate = []
    try:
        for batch in pending.head(
            batch_limit * ARTICLE_TIMELINE_BATCH_SIZE,
        ).iter_slices(ARTICLE_TIMELINE_BATCH_SIZE):
            if stopped():
                break
            local, extra = _collect_batch(site, runtime, batch, stopped)
            updated.extend(local)
            if extra is not None and not extra.is_empty():
                aggregate.append(extra)
    finally:
        if updated or aggregate:
            _publish_updates(runtime, wiki, updated, aggregate, epoch)
            _LOG.info(
                "%s revision timelines used %d local histories "
                "and %d aggregate batches for %d due pages.",
                wiki,
                len(updated),
                len(aggregate),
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
            except (
                Error,
                OSError,
                SQLAlchemyError,
                ValueError,
                pl.exceptions.PolarsError,
            ) as error:
                _LOG.info("Timeline prose checkpoint unavailable: %s", error)
