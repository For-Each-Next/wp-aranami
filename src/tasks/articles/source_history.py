"""Resolve article history and editor inputs by exact head."""

from __future__ import annotations

from functools import partial
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING

import polars as pl

from data.articles import revision_history
from shared.sources.quarry.assessment import listing_revisions
from shared.sources.quarry.revisions import (
    ArticleHistoryLimitError,
    article_histories,
    article_replay_history,
    article_revision_creators,
    article_revision_editors,
)

if TYPE_CHECKING:
    import datetime as dt
    from collections.abc import Mapping

    from pywikibot.site import BaseSite

    from shared.sources.quarry.revisions import ArticleRevision


def article_history(
    site: BaseSite,
    page_id: int,
    revision_id: int,
    *,
    runtime: Path = Path(),
) -> list[ArticleRevision]:
    """Reuse saved public history or read the missing tail.

    Returns:
        Exact ordered inputs, including hidden-text placeholders.

    Raises:
        ValueError: The requested page no longer owns this revision.
    """  # ruff: ignore[docstring-extraneous-exception] - Raised by the locked builder.

    def build(previous: list[ArticleRevision]) -> list[ArticleRevision]:
        if previous:
            contains_target = any(
                row.revision_id == revision_id for row in previous
            )
            if any(row.user_hidden is None for row in previous):
                head = (
                    previous[-1].revision_id
                    if contains_target
                    else revision_id
                )
                fresh = article_replay_history(site, page_id, head)
                if any(row.revision_id == revision_id for row in fresh):
                    return fresh
                message = "The requested revision is absent from this page."
                raise ValueError(message)
            if contains_target:
                return previous
            anchor = previous[-1]
            tail = article_histories(
                site,
                {page_id: revision_id},
                anchor=anchor,
            ).get(page_id)
            if not tail:
                # A historical import may precede the saved tail.
                full = article_replay_history(
                    site, page_id, anchor.revision_id
                )
                if any(row.revision_id == revision_id for row in full):
                    return full
                message = "The requested revision is absent from this page."
                raise ValueError(message)
            if tail[0] == anchor and all(
                right.parent_id == left.revision_id
                for left, right in pairwise(tail)
            ):
                return [*previous, *tail[1:]]
        return article_replay_history(site, page_id, revision_id)

    rows = revision_history.update(runtime, site.dbName(), page_id, build)
    if rows[-1].revision_id == revision_id:
        return rows
    end = next(
        i for i, row in enumerate(rows) if row.revision_id == revision_id
    )
    return rows[: end + 1]


def _initial(
    fresh: list[ArticleRevision],
    previous: list[ArticleRevision],
) -> list[ArticleRevision]:
    """Keep a concurrent capture when both writers saw a miss.

    Returns:
        The first complete public history for the page.
    """
    return previous or fresh


def bounded_histories(
    site: BaseSite,
    heads: Mapping[int, int],
) -> tuple[dict[int, list[ArticleRevision]], set[int]]:
    """Split unusually large histories into smaller source batches.

    Returns:
        Verified public histories and the pages beyond the replay bound.
        Missing target revisions remain absent from both results.
    """
    if not heads:
        return {}, set()
    try:
        return article_histories(site, heads), set()
    except ArticleHistoryLimitError:
        if len(heads) == 1:
            return {}, set(heads)
        middle = len(heads) // 2
        pairs = list(heads.items())
        first, left = bounded_histories(site, dict(pairs[:middle]))
        second, right = bounded_histories(site, dict(pairs[middle:]))
        return first | second, left | right


def prime_histories(
    site: BaseSite,
    heads: Mapping[int, int],
    *,
    runtime: Path,
) -> set[int]:
    """Acquire a first batch of article histories with exact coverage.

    Returns:
        IDs of pages requiring aggregate-only reads because a single
        public history exceeded the source row limit.
    """
    wiki = site.dbName()
    missing = {}
    for page_id, head in heads.items():
        try:
            if not revision_history.read(runtime, wiki, page_id).is_empty():
                continue
        except ValueError, pl.exceptions.PolarsError:
            pass
        missing[page_id] = head
    histories, oversized = bounded_histories(site, missing)
    for page_id, rows in histories.items():
        revision_history.update(
            runtime,
            wiki,
            page_id,
            partial(_initial, rows),
        )
    return oversized


def _partition(
    runtime: Path,
    wiki: str,
    heads: Mapping[int, int],
) -> tuple[dict[int, pl.DataFrame], dict[int, int]]:
    """Split bounded participation batches at exact saved targets.

    Returns:
        Matching prefixes and uncovered page-head identities.
    """
    known = {}
    missing = {}
    for page, revision in heads.items():
        try:
            rows = revision_history.read(runtime, wiki, page)
        except ValueError, pl.exceptions.PolarsError:
            missing[page] = revision
            continue
        index = rows["revision_id"].index_of(revision)
        if index is None:
            missing[page] = revision
        else:
            known[page] = rows.head(index + 1)
    return known, missing


def editor_observations(
    site: BaseSite,
    heads: Mapping[int, int],
    *,
    runtime: Path = Path(),
    include_edit_counts: bool = False,
) -> pl.DataFrame:
    """Observe public editors, querying only uncovered histories.

    Returns:
        Exact page and revision IDs with distinct public editors and
        optional parallel counts of revisions with public text.
    """
    wiki = site.dbName()
    known, missing = _partition(runtime, wiki, heads)
    if missing:
        oversized = prime_histories(site, missing, runtime=runtime)
        primed, uncovered = _partition(runtime, wiki, missing)
        known.update(primed)
        missing = {
            page: head
            for page, head in uncovered.items()
            if page in oversized
            or not revision_history.read(runtime, wiki, page).is_empty()
        }
    schema = {
        "page_id": pl.Int64,
        "revision_id": pl.Int64,
        "public_editors": pl.List(pl.String),
    }
    if include_edit_counts:
        schema["edit_counts"] = pl.List(pl.UInt32)
    observations = []
    for page, history in known.items():
        public_history = (
            history.filter(pl.col("text_visible"))
            if include_edit_counts
            else history
        )
        names = public_history["user"].drop_nulls()
        if include_edit_counts:
            counts = names.value_counts(name="edits").sort("user")
            public = (counts["user"].to_list(), counts["edits"].to_list())
        else:
            public = (names.unique().sort().to_list(),)
        observations.append((page, heads[page], *public))
    rows = pl.DataFrame(observations, schema=schema, orient="row")
    if missing:
        rows = pl.concat([
            rows,
            article_revision_editors(
                site, missing, include_edit_counts=include_edit_counts
            ),
        ])
    return rows.sort("page_id")


def creator_observations(
    site: BaseSite,
    heads: Mapping[int, int],
    *,
    runtime: Path = Path(),
    include_created_at: bool = False,
) -> pl.DataFrame:
    """Observe the first public root from local or uncovered histories.

    Returns:
        Exact page and revision IDs with nullable creator and optionally
        the time of the first surviving edit.
    """
    known, missing = _partition(runtime, site.dbName(), heads)
    rows = pl.DataFrame(
        [
            (
                page,
                heads[page],
                history["user"][0] if history["parent_id"][0] == 0 else None,
                history["timestamp"][0],
            )
            for page, history in known.items()
        ],
        schema={
            "page_id": pl.Int64,
            "revision_id": pl.Int64,
            "creator": pl.String,
            "created_at": pl.Datetime("us", "UTC"),
        },
        orient="row",
    )
    if not include_created_at:
        rows = rows.drop("created_at")
    if missing:
        rows = pl.concat([
            rows,
            article_revision_creators(
                site,
                missing,
                include_created_at=include_created_at,
            ),
        ])
    return rows.sort("page_id")


def listing_observations(
    site: BaseSite,
    cutoffs: Mapping[int, dt.datetime],
    *,
    runtime: Path,
    heads: Mapping[int, int],
) -> dict[int, tuple[int, dt.datetime, bool] | None]:
    """Find each visible revision at its historical assessment instant.

    Use only histories covering the selected subject heads. Resolve all
    remaining cutoffs in the same bounded batch as first collection.

    Returns:
        Per-page revision, timestamp and same-second tie indicator or
        none for an observed history with no eligible revision.
    """
    known, _ = _partition(
        runtime,
        site.dbName(),
        {page: heads[page] for page in cutoffs if page in heads},
    )
    missing = {
        page: instant for page, instant in cutoffs.items() if page not in known
    }
    selected = listing_revisions(site, missing) if missing else {}
    for page, history in known.items():
        rows = history.filter(
            pl.col("text_visible"), pl.col("timestamp") <= cutoffs[page]
        ).tail(2)
        if rows.is_empty():
            selected[page] = None
            continue
        stamp = rows["timestamp"][-1]
        selected[page] = (
            rows["revision_id"][-1],
            stamp,
            rows.height > 1 and rows["timestamp"][0] == stamp,
        )
    return selected
