"""Replay saved public article revisions with the WikiWho library."""

from __future__ import annotations

from dataclasses import dataclass
from itertools import batched
from typing import TYPE_CHECKING

import polars as pl
from WikiWho.utils import iter_rev_tokens
from WikiWho.wikiwho import Wikiwho

from shared.sources.quarry.revisions import article_replay_history
from shared.sources.revisions import (
    read_revision_contents,
    revision_text_cache,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from pywikibot.site import BaseSite

    from data.revisions import RevisionStore
    from shared.sources.assessment_history import HistoryBudget
    from shared.sources.quarry.revisions import ArticleRevision

_BATCH_SIZE = 50
_MAX_FETCH_BATCHES = 2
TOKEN_SCHEMA = {"editor": pl.String, "origin": pl.Int64, "text": pl.String}


class ReplayDeferredError(ValueError):
    """A history remains due on the next collection pass."""


@dataclass(frozen=True, slots=True)
class LocalAuthorship:
    """Retain ordered token origins and exact source boundaries."""

    tokens: pl.DataFrame
    text: str
    editors: dict[str, str]
    creation: ArticleRevision
    target: ArticleRevision


def _archive_history(
    site: BaseSite,
    archive: RevisionStore,
    page_id: int,
    history: list[ArticleRevision],
    budget: HistoryBudget,
) -> None:
    """Save missing bodies in bounded batches before replay.

    Each body commits independently. A retry skips committed revisions
    after a yield or failure partway through acquisition.

    Raises:
        ReplayDeferredError: The remaining bodies need another pass.
    """
    known = archive.metadata_many(revision.revision_id for revision in history)
    missing = []
    for revision in history:
        metadata = known.get(revision.revision_id)
        if not revision.text_visible:
            if metadata is None or metadata["status"] != "unavailable":
                archive.unavailable(revision.revision_id)
        elif (
            metadata is None
            or metadata["status"] != "available"
            or metadata.get("page_id") != page_id
        ):
            missing.append(revision)
    for index, batch in enumerate(batched(missing, _BATCH_SIZE, strict=False)):
        if index >= _MAX_FETCH_BATCHES or not budget.admit():
            message = "Local attribution is waiting for the revision archive."
            raise ReplayDeferredError(message)
        _archive_batch(site, archive, page_id, batch)


def _archive_batch(
    site: BaseSite,
    archive: RevisionStore,
    page_id: int,
    revisions: tuple[ArticleRevision, ...],
) -> None:
    """Verify API bodies against replica identities before saving.

    Raises:
        ValueError: The API history differs from the selected history.
    """
    owners = {revision.revision_id: page_id for revision in revisions}
    mirrored = bool(archive.mirror_targets(owners))
    with revision_text_cache(None, factory=lambda _wiki: archive):
        contents = read_revision_contents(
            site,
            list(owners),
            require_availability=True,
            use_cache=mirrored,
        )
    for revision in revisions:
        body = contents[revision.revision_id]
        if body is None:
            archive.unavailable(revision.revision_id)
        if (
            body is None
            or body.page_id != page_id
            or body.timestamp != revision.timestamp
            or body.parent_id != revision.parent_id
        ):
            message = "Revision content differs from the selected history."
            raise ValueError(message)
        if not mirrored:
            archive.put_content(body.store_fields())


def _replay_inputs(
    site: BaseSite,
    archive: RevisionStore,
    page_id: int,
    history: list[ArticleRevision],
    budget: HistoryBudget,
) -> Iterator[dict]:
    """Stream the ordered visible bodies in WikiWho's revision format.

    Yields:
        Verified original wikitext and its public metadata.

    Raises:
        ReplayDeferredError: Replay or body acquisition must wait.
        ValueError: A replay yielded or source verification failed.
    """
    visible = (revision for revision in history if revision.text_visible)
    for index, batch in enumerate(batched(visible, _BATCH_SIZE, strict=False)):
        if budget.should_yield is not None and budget.should_yield():
            if index == 0:
                message = "Local attribution is ready for the next pass."
                raise ReplayDeferredError(message)
            message = "Local attribution yielded during replay."
            raise ValueError(message)
        packed = archive.mirrored_texts({
            revision.revision_id: page_id for revision in batch
        })
        for revision in batch:
            identifier = revision.revision_id
            text = (
                packed[identifier]
                if identifier in packed
                else archive.verified_legacy_text(identifier, page_id=page_id)
            )
            if text is None:
                if not budget.admit():
                    message = "Local attribution is waiting for the archive."
                    raise ReplayDeferredError(message)
                _archive_batch(site, archive, page_id, (revision,))
                text = archive.verified_text(identifier, page_id=page_id)
            if text is None:
                message = "Local attribution could not verify a saved body."
                raise ValueError(message)
            yield {
                "*": text,
                "revid": identifier,
                "timestamp": revision.timestamp.isoformat(),
                **(
                    {"userid": revision.user_id or 0, "user": revision.user}
                    if revision.user is not None
                    else {}
                ),
                **({"minor": ""} if revision.minor else {}),
                "comment": revision.comment,
            }


def replay(
    site: BaseSite,
    archive: RevisionStore,
    member: dict,
    budget: HistoryBudget,
) -> LocalAuthorship:
    """Run WikiWho through the exact observed revision using saved text.

    Returns:
        Surviving WikiWho tokens, including tokens with hidden authors.

    Raises:
        ReplayDeferredError: Acquisition must continue in another pass.
        ValueError: Acquisition is incomplete or the exact target lacks
            usable token provenance.
    """
    page_id, revision_id = member["page_id"], member["revision_id"]
    if not budget.admit():
        message = "Local attribution is deferred to the next pass."
        raise ReplayDeferredError(message)
    history = article_replay_history(site, page_id, revision_id)
    _archive_history(site, archive, page_id, history, budget)
    engine = Wikiwho(member["title"])
    engine.analyse_article(
        _replay_inputs(site, archive, page_id, history, budget)
    )
    target = engine.revisions.get(revision_id)
    text = archive.verified_text(revision_id, page_id=page_id)
    if target is None or text is None:
        message = "WikiWho did not attribute the exact saved target revision."
        raise ValueError(message)
    editors = {
        str(row.user_id) if row.user_id else f"0|{row.user}": row.user
        for row in history
        if row.user
    }
    tokens = pl.DataFrame(
        [
            (
                engine.revisions[token.origin_rev_id].editor or None,
                token.origin_rev_id,
                token.value,
            )
            for token in iter_rev_tokens(target)
        ],
        schema=TOKEN_SCHEMA,
        orient="row",
    )
    return LocalAuthorship(tokens, text, editors, history[0], history[-1])
