"""Resume attribution from the last verified public revision prefix."""

from __future__ import annotations

import datetime as dt
import hashlib
import logging
from dataclasses import dataclass
from itertools import batched
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING

import polars as pl

from data.articles.attribution_checkpoints import checkpoint, invalidate
from data.articles.authorship_store import HIDDEN_EDITOR
from shared.sources.revisions import (
    read_revision_contents,
    revision_text_cache,
)
from tasks.articles.source_history import article_history
from tasks.articles.token_attribution import Attribution, tokens_at_head

if TYPE_CHECKING:
    from pywikibot.site import BaseSite

    from data.articles.attribution_checkpoints import Checkpoint, Source
    from data.revisions import RevisionStore
    from shared.sources.assessment_history import HistoryBudget
    from shared.sources.quarry.revisions import ArticleRevision

_BATCH_SIZE = 50
_MAX_FETCH_BATCHES = 2
_LOG = logging.getLogger(__name__)
TOKEN_SCHEMA = {
    "editor": pl.String,
    "day": pl.Date,
    "origin": pl.Int64,
    "text": pl.String,
}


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


@dataclass(slots=True)
class _Bodies:
    """Read only verified suffix bodies and repair bounded misses."""

    site: BaseSite
    archive: RevisionStore
    page_id: int
    title: str
    budget: HistoryBudget
    fetches: int = 0

    def check(self) -> None:
        """Yield between completed edits on cancellation or timeout.

        Raises:
            ReplayDeferredError: The caller's admission window ended.
        """
        if (
            self.budget.deadline is not None
            and monotonic() >= self.budget.deadline
        ) or (
            self.budget.should_yield is not None and self.budget.should_yield()
        ):
            message = "Local attribution is ready for the next pass."
            raise ReplayDeferredError(message)

    def retire(self, omitted: set[int]) -> None:
        """Withdraw retained bodies whose exact IDs are now hidden."""
        if not omitted:
            return
        for revision, saved in self.archive.metadata_many(omitted).items():
            if (
                saved.get("page_id") == self.page_id
                and saved["status"] != "unavailable"
            ):
                self.check()
                self.archive.unavailable(revision)

    def read(self, batch: tuple[ArticleRevision, ...]) -> dict[int, str]:
        """Reuse public bodies and fetch only the missing exact IDs.

        Returns:
            Verified bodies keyed by revision ID.
        """
        owners = {row.revision_id: self.page_id for row in batch}
        packed = self.archive.mirrored_texts(owners)
        result = {}
        missing = []
        for row in batch:
            revision = row.revision_id
            text = packed[revision]
            if text is None:
                missing.append(row)
            else:
                result[revision] = text
        if missing:
            result.update(self._download(missing))
        return result

    def _download(self, missing: list[ArticleRevision]) -> dict[int, str]:
        """Check API identities against the pinned history observation.

        Returns:
            Newly archived public text by revision.

        Raises:
            ReplayDeferredError: This slice exhausted its API budget.
            ValueError: An exact revision is missing or changed.
        """
        if self.fetches >= _MAX_FETCH_BATCHES or not self.budget.admit():
            message = "Local attribution is waiting for the revision archive."
            raise ReplayDeferredError(message)
        self.fetches += 1
        metadata = {
            row.revision_id: {
                "revision_id": row.revision_id,
                "page_id": self.page_id,
                "title": self.title,
                "timestamp": row.timestamp,
                "parent_id": row.parent_id,
                "text_visible": row.text_visible,
            }
            for row in missing
        }
        mirrored = bool(
            self.archive.mirror_targets(dict.fromkeys(metadata, self.page_id))
        )
        with revision_text_cache(None, factory=lambda _wiki: self.archive):
            contents = read_revision_contents(
                self.site,
                list(metadata),
                require_availability=True,
                use_cache=mirrored,
                metadata=metadata,
            )
        result = {}
        for row in missing:
            body = contents[row.revision_id]
            if (
                body is None
                or body.revision_id != row.revision_id
                or body.page_id != self.page_id
                or body.timestamp != row.timestamp
                or body.parent_id != row.parent_id
            ):
                message = "Revision content differs from the selected history."
                raise ValueError(message)
            result[row.revision_id] = (
                body.text
                if mirrored
                else self.archive.put_content(body.store_fields())
            )
        return result


def _public_sources(
    history: list[ArticleRevision],
) -> tuple[list[ArticleRevision], list[Source], set[int]]:
    """Build replay boundaries and retain exact rows for source reads.

    Returns:
        Public revisions, their replay boundaries and the omitted IDs.
    """
    public = []
    sources = []
    omitted = {}
    previous = 0
    for row in history:
        parent = row.parent_id
        if not row.text_visible:
            omitted[row.revision_id] = omitted.get(parent, parent)
            continue
        # A confirmed hidden chain can lead to the preceding public body
        # or to the creation boundary before the first public body.
        if omitted.get(parent) == previous:
            parent = previous
        public.append(row)
        sources.append((
            row.revision_id,
            row.timestamp.isoformat(),
            parent,
            True,
        ))
        previous = row.revision_id
    return public, sources, set(omitted)


def _project(
    state: Checkpoint,
    history: list[ArticleRevision],
    text: str,
    *,
    creation: ArticleRevision,
) -> LocalAuthorship:
    """Resolve token owners against the latest public usernames.

    New material first seen without a verified predecessor is uncertain.
    Represent confirmed hidden editors with one virtual owner.

    Returns:
        Exact target tokens with the current public editor mapping.
    """
    owners = {}
    editors = {}
    public = {0}
    for edit, row in zip(state.edits, history, strict=True):
        if edit.source[2] in public and (row.user_hidden or row.user):
            owner = HIDDEN_EDITOR
            if row.user:
                owner = str(row.user_id) if row.user_id else f"0|{row.user}"
                editors[owner] = row.user
            owners[row.revision_id] = (
                owner,
                row.timestamp.astimezone(dt.UTC).date(),
            )
        public.add(row.revision_id)
    tokens = pl.DataFrame(
        [
            (*owners.get(origin, (None, None)), origin, word)
            for origin, word in tokens_at_head(state)
        ],
        schema=TOKEN_SCHEMA,
        orient="row",
    )
    return LocalAuthorship(tokens, text, editors, creation, history[-1])


def replay(
    site: BaseSite,
    archive: RevisionStore,
    member: dict,
    budget: HistoryBudget,
) -> LocalAuthorship:
    """Attribute the exact target from saved tokens and changed bodies.

    Returns:
        Surviving tokens, including tokens with hidden authors.

    Raises:
        ReplayDeferredError: Acquisition must continue in another pass.
        ValueError: The target or source identity cannot be verified.
    """
    page_id, revision_id = member["page_id"], member["revision_id"]
    runtime = archive.runtime if archive.runtime is not None else Path()
    if site.dbName() != archive.wiki:
        message = "Article history and revision archive wikis differ."
        raise ValueError(message)
    if not budget.admit():
        message = "Local attribution is deferred to the next pass."
        raise ReplayDeferredError(message)
    history = article_history(site, page_id, revision_id, runtime=runtime)
    if not history or history[-1].revision_id != revision_id:
        message = "History lacks the exact saved target revision."
        raise ValueError(message)
    public, sources, omitted = _public_sources(history)
    reader = _Bodies(site, archive, page_id, member["title"], budget)
    if revision_id in omitted:
        archive.unavailable(revision_id)
        invalidate(runtime, archive.wiki, page_id, restricted=omitted)
        message = "Cannot attribute the exact saved target revision."
        raise ValueError(message)
    with checkpoint(runtime, archive.wiki, page_id, sources) as state:
        reader.check()
        reader.retire(omitted)
        prefix = len(state.edits)
        if prefix == len(public):
            text = reader.read((public[-1],))[revision_id]
            if (
                hashlib.sha256(text.encode()).hexdigest()
                != state.edits[-1].digest
            ):
                # The archive verifies the retained body independently.
                # Rebuild a conflicting projection from its predecessor.
                prefix -= 1
                state.truncate(prefix)
                Attribution(state).advance(sources[-1], text)
        else:
            engine = Attribution(state)
            for batch in batched(public[prefix:], _BATCH_SIZE, strict=False):
                bodies = reader.read(batch)
                for row in batch:
                    reader.check()
                    engine.advance(
                        sources[len(state.edits)], bodies[row.revision_id]
                    )
            text = bodies[revision_id]
        _LOG.debug(
            "Attribution %s/%d reused %d, processed %d, fetched %d batches.",
            archive.wiki,
            page_id,
            prefix,
            len(public) - prefix,
            reader.fetches,
        )
        return _project(state, public, text, creation=history[0])
