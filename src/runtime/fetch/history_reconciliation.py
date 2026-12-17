"""Reconcile retained histories against public project observations."""

from __future__ import annotations

import datetime as dt
import logging
from functools import partial
from typing import TYPE_CHECKING

import polars as pl

from data import project_base, revision_invalidations
from data.articles import revision_history
from data.collection_leases import collection_lease
from data.revisions import RevisionStore
from shared.article_revision import ArticleRevision
from shared.config import PROJECT_DATA_SCOPES
from shared.sources.quarry.revisions import (
    ARTICLE_TIMELINE_BATCH_SIZE,
)
from shared.support.files import atomic_json, read_json_object
from shared.toolforge.state import STATE_DIRECTORY
from tasks.articles.source_history import bounded_histories

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from pywikibot.site import BaseSite

_LOG = logging.getLogger(__name__)
_MAX_BYTES = 1024
_PROJECTS = {
    f"{language}wiki": project for language, project in PROJECT_DATA_SCOPES
}
_EXACT = [
    "page_id",
    "page_revision",
    "page_deleted",
    "page_parent_id",
    "page_rev_timestamp",
    "page_user",
    "page_user_id",
    "page_minor",
    "page_length",
]


def _apply_head(
    head: ArticleRevision,
    previous: list[ArticleRevision],
) -> list[ArticleRevision]:
    """Advance a known contiguous revision without another SQL query.

    Returns:
        The new public prefix or the prior prefix when a gap remains.
    """
    if not previous:
        return previous
    last = previous[-1]
    if last.revision_id == head.revision_id:
        return [*previous[:-1], head]
    if head.parent_id == last.revision_id and (
        head.timestamp,
        head.revision_id,
    ) > (last.timestamp, last.revision_id):
        return [*previous, head]
    return previous


def _changed_heads(
    runtime: Path,
    wiki: str,
    members: pl.DataFrame,
) -> pl.DataFrame:
    """Locate changed dependencies including edits to visibility.

    Returns:
        New identities with the last saved owner of each exact head.
    """
    try:
        previous = project_base.members(
            wiki,
            _PROJECTS[wiki],
            runtime=runtime,
            previous=True,
        )
    except FileNotFoundError:
        return pl.DataFrame()
    return (
        members
        .select(_EXACT)
        .join(previous.select(_EXACT), on=_EXACT, how="anti", nulls_equal=True)
        .join(
            previous.select(
                "page_revision",
                pl.col("page_id").alias("prior_page"),
            ),
            on="page_revision",
            how="left",
            validate="m:1",
        )
    )


def _advance_heads(
    runtime: Path,
    wiki: str,
    changed: pl.DataFrame,
    should_yield: Callable[[], bool],
) -> None:
    """Incorporate contiguous edits and revoke changed public fields."""
    affected = set()
    restricted = {}
    reset = False
    for row in changed.iter_rows(named=True):
        page_id = row["page_id"]
        flags = row["page_deleted"]
        identifier = row["page_revision"]
        prior = row["prior_page"]
        if prior is not None:
            affected.update((prior, page_id))
            reset |= prior != page_id or flags is None or bool(flags & 4)
            if prior != page_id or flags is None or flags & 1:
                restricted[identifier] = prior
        if flags is not None and flags & 1:
            RevisionStore.for_wiki(runtime, wiki).unavailable(
                identifier, queue=False
            )
    if affected:
        for page_id in affected:
            revision_history.discard(runtime, wiki, page_id)
        revision_invalidations.invalidate(
            runtime,
            wiki,
            affected,
            restricted=restricted,
            reset=reset,
        )
    for row in changed.iter_rows(named=True):
        if should_yield():
            break
        page_id = row["page_id"]
        if (
            row["prior_page"] is not None
            or any(
                row[key] is None
                for key in (
                    "page_rev_timestamp",
                    "page_parent_id",
                    "page_deleted",
                    "page_minor",
                )
            )
            or not revision_history.path_for(runtime, wiki, page_id).exists()
        ):
            continue
        head = ArticleRevision(
            row["page_revision"],
            row["page_rev_timestamp"],
            row["page_parent_id"],
            not row["page_deleted"] & 1,
            row["page_user_id"],
            row["page_user"],
            None,
            row["page_minor"],
            None if row["page_deleted"] & 1 else row["page_length"],
            user_hidden=bool(row["page_deleted"] & 4),
        )
        revision_history.update(
            runtime, wiki, page_id, partial(_apply_head, head)
        )


def _select(
    current: list[ArticleRevision],
    anchor: int,
    previous: list[ArticleRevision],
) -> list[ArticleRevision]:
    """Return verified inputs unless a different writer has advanced."""
    if not previous or previous[-1].revision_id != anchor:
        return previous
    return current


def _sweep(
    runtime: Path,
    site: BaseSite,
    cursor: tuple[int, int],
) -> tuple[int, int]:
    """Recheck a bounded public prefix even when the head is stable.

    Returns:
        The continuation cursor for the next successful capture.
    """
    wiki = site.dbName()
    heads, continuation = revision_history.due_pages(
        runtime, wiki, cursor, ARTICLE_TIMELINE_BATCH_SIZE
    )
    if heads:
        histories, oversize = bounded_histories(site, heads)
        missing = heads.keys() - histories.keys() - oversize
        if missing:
            for page_id in missing:
                revision_history.discard(runtime, wiki, page_id)
            revision_invalidations.invalidate(
                runtime,
                wiki,
                missing,
                reset=True,
                restricted={heads[page]: page for page in missing},
            )
        for page_id, history in histories.items():
            revision_history.update(
                runtime,
                wiki,
                page_id,
                partial(_select, history, heads[page_id]),
            )
    _LOG.info(
        "%s checked %d archived histories in shard %d.",
        wiki,
        len(heads),
        cursor[0],
    )
    return continuation


def _resume(path: Path) -> tuple[dt.datetime | None, tuple[int, int]]:
    """Restart a bounded audit safely after a missing or bad receipt.

    Returns:
        The last observation and the next eligible range.
    """
    try:
        receipt = read_json_object(path, _MAX_BYTES)
        shard, page, stamp = (
            receipt["shard"],
            receipt["page"],
            receipt["observed_at"],
        )
        if (
            type(shard) is int
            and 0 <= shard < revision_history.SHARDS
            and type(page) is int
            and page >= 0
            and isinstance(stamp, str)
        ):
            previous = dt.datetime.fromisoformat(stamp)
            if previous.tzinfo is not None:
                return previous, (shard, page)
    except FileNotFoundError, ValueError, KeyError:
        pass
    return None, (0, 0)


def reconcile_history(
    runtime: Path,
    site: BaseSite,
    members: pl.DataFrame,
    observed_at: dt.datetime,
    *,
    should_yield: Callable[[], bool],
) -> None:
    """Apply a fresh base observation and one rotating history slice."""
    if (
        should_yield()
        or members.is_empty()
        or not set(_EXACT).issubset(members.columns)
    ):
        return
    wiki = site.dbName()
    name = f"article-history-recheck-{wiki}"
    with collection_lease(runtime, name) as acquired:
        if not acquired:
            return
        RevisionStore.for_wiki(runtime, wiki).drain_invalidations()
        path = runtime / STATE_DIRECTORY / f"{name}.json"
        previous, cursor = _resume(path)
        if previous is not None and previous >= observed_at:
            return
        active = members.filter(
            (pl.col("page_namespace") == 0) & (pl.col("page_is_redirect") == 0)
        )
        changed = _changed_heads(runtime, wiki, active)
        _advance_heads(runtime, wiki, changed, should_yield)
        if should_yield():
            return
        shard, page = _sweep(runtime, site, cursor)
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_json(
            path,
            {
                "observed_at": observed_at.isoformat(),
                "shard": shard,
                "page": page,
            },
            max_bytes=_MAX_BYTES,
        )
