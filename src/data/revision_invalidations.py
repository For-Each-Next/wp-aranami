"""Retire dependent observations after verified history changes."""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import uuid4

import polars as pl

from shared.support.files import atomic_json, file_identity
lazy from data import revision_queue
lazy from data.articles import (
    assessment_facts,
    attribution_checkpoints,
    current_authorship,
    enwiki_assessment_dates,
    enwiki_directory,
    enwiki_listing_dates,
    history_store,
    milestone_store,
    prose_measurements,
    quality_analysis,
    revision_timeline,
    storage,
)

if TYPE_CHECKING:
    from pathlib import Path


_EPOCH = "data/revisions/restricted-epoch"


def restriction_identity(runtime: Path) -> tuple[int, ...]:
    """Return a cross-pod identity for the last evidence restriction."""
    marker = file_identity(runtime / _EPOCH)
    return marker[1:] if marker else ()


def notify(runtime: Path) -> None:
    """Expire prepared pages after a confirmed restriction."""
    (runtime / "data/revisions").mkdir(parents=True, exist_ok=True)
    atomic_json(
        runtime / _EPOCH,
        {"generation": uuid4().hex},
        max_bytes=128,
    )


def invalidate(
    runtime: Path,
    wiki: str,
    page_ids: set[int],
    *,
    restricted: dict[int, int] | None = None,
    reset: bool = False,
) -> None:
    """Invalidate exact-page results after a change to their inputs.

    Args:
        runtime: Runtime owning the retained observations.
        wiki: Source database.
        page_ids: Former and current subject page identities.
        restricted: Hidden, deleted or transferred revisions mapped
            to the page whose measurements must be cleared.
        reset: Discard previously visible attribution state, including
            changes affecting a public editor or revision ownership.

    Raises:
        ValueError: The source wiki does not have an article pipeline.
    """
    if wiki not in {"zhwiki", "enwiki"}:
        message = "History changes require a supported source wiki."
        raise ValueError(message)
    if not page_ids:
        return
    with revision_queue.withdrawal(
        runtime, wiki, restricted, pages=page_ids, reset=reset
    ):
        if restricted or reset:
            for page_id in page_ids:
                edits = (
                    None
                    if reset
                    else {
                        rev
                        for rev, page in (restricted or {}).items()
                        if page == page_id
                    }
                )
                attribution_checkpoints.invalidate(
                    runtime, wiki, page_id, restricted=edits
                )
        if restricted:
            prose_measurements.invalidate(
                runtime,
                wiki,
                pl.DataFrame(
                    list(restricted.items()),
                    schema={"revision_id": pl.Int64, "page_id": pl.Int64},
                    orient="row",
                ),
            )
        if wiki == "zhwiki":
            current_authorship.invalidate_history(runtime, page_ids)
            if restricted:
                milestone_store.invalidate(
                    runtime / storage.MILESTONES_PATH, restricted
                )
            quality_analysis.invalidate_history(
                runtime, page_ids, restricted=restricted
            )
        else:
            enwiki_directory.invalidate_history(runtime, page_ids)
        revision_timeline.invalidate_history(runtime, page_ids, wiki=wiki)


def invalidate_talks(
    runtime: Path,
    wiki: str,
    restricted: dict[int, int],
) -> None:
    """Withdraw banner and event facts for affected talk revisions."""
    if not restricted:
        return
    with revision_queue.withdrawal(runtime, wiki, restricted):
        if wiki == "zhwiki":
            milestone_store.invalidate(
                runtime / storage.MILESTONES_PATH, restricted
            )
            quality_analysis.invalidate_history(
                runtime, set(), restricted=restricted
            )
        else:
            enwiki_listing_dates.invalidate(runtime, restricted)
            enwiki_assessment_dates.invalidate(runtime, restricted)
        assessment_facts.invalidate(
            runtime,
            wiki,
            restricted.values(),
            revision_ids=restricted,
        )
        path = (
            storage.HISTORY_PATH
            if wiki == "zhwiki"
            else storage.ENGLISH_HISTORY_PATH
        )
        history_store.invalidate(
            runtime / path,
            pl.DataFrame(
                list(restricted.items()),
                schema={"revision_id": pl.Int64, "page_id": pl.Int64},
                orient="row",
            ),
        )
