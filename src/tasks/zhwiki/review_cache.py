"""Reuse parsed review sources while their wiki revisions are unchanged.

The dashboard collector reuses current visible IDs and downloads only
changed revisions. Checkpoints include confirmed empty parses. A
completed pass releases stale entries and leaves unchanged files intact.
"""

from __future__ import annotations

import logging
from dataclasses import replace
from itertools import batched
from time import monotonic
from typing import TYPE_CHECKING

import polars as pl
from pywikibot import Page

from data.caching.extracts import MAX_EXTRACT_BYTES
from data.website import REVIEW_RESULTS
from shared.review_sources import (
    COMMUNITY_SOURCES,
    DISCUSSION_TEXT_LIMIT,
    DISCUSSION_VARIANTS,
)
from shared.sources.quarry.revisions import page_info
from shared.sources.revisions import has_revision_cache, read_revision_contents
from shared.support.cache import ParquetCache

if TYPE_CHECKING:
    import datetime as dt
    from collections.abc import Callable, Mapping
    from pathlib import Path

    from pywikibot.site import BaseSite

_LOGGER = logging.getLogger(__name__)
_MAX_BYTES = 32 * 1024 * 1024
_MAX_ROWS = 10_000
_MAX_SOURCES = 32_000
_BATCH_SIZE = 50
_CHECKPOINT_SECONDS = 30
_MAX_QUESTION_BYTES = 16 * 1024
_MAX_ACCOUNT_BYTES = 1000
_MAX_URL_BYTES = 4096
_BAD_ACCOUNT = r"[:#\[\]{}|<>\x00-\x1f\x7f]"
ITEM_SCHEMA = {
    **dict.fromkeys(
        (
            "title",
            "review_type",
            "board_kind",
            "review_url",
            "started_at",
            "ends_at",
            "closed_at",
            "result",
            "replied_at",
            "latest_comment_at",
            "latest_comment_by",
            "latest_comment_url",
        ),
        pl.String,
    ),
    "participant_count": pl.Int64,
    "comment_count": pl.Int64,
    "section_bytes": pl.Int64,
    "replied_by": pl.String,
    "replied_url": pl.String,
    "extract": pl.String,
    "nominator": pl.String,
    "contributors": pl.List(pl.String),
    "question": pl.String,
}
_SCHEMA = {
    "source": pl.String,
    "kind": pl.String,
    "revision": pl.Int64,
    "items": pl.List(pl.Struct(ITEM_SCHEMA)),
    "used_at": pl.Int64,
}
_CACHE = ParquetCache(
    schema=_SCHEMA,
    contract="review-sources:14:signed-board-closures",
    observe=False,
    max_rows=_MAX_SOURCES,
    max_bytes=_MAX_BYTES,
)
_VARIANTS = pl.Struct(dict.fromkeys(DISCUSSION_VARIANTS, pl.String))
DISCUSSION_SCHEMA = ITEM_SCHEMA | {
    "title_variants": _VARIANTS,
    "extract_variants": _VARIANTS,
}
_DISCUSSION_CACHE = replace(
    _CACHE,
    schema=_SCHEMA | {"items": pl.List(pl.Struct(DISCUSSION_SCHEMA))},
    contract="review-sources:discussion-variants:2:archived-gar",
)

_LINK_SCHEMA = {
    "revision": pl.Int64,
    "targets": pl.List(
        pl.Struct({
            "author": pl.String,
            "timestamp": pl.String,
            "anchors": pl.List(pl.String),
        }),
    ),
    "used_at": pl.Int64,
}
_LINK_CACHE = ParquetCache(
    schema=_LINK_SCHEMA,
    contract="review-comment-links",
    observe=False,
    max_rows=_MAX_SOURCES,
    max_bytes=_MAX_BYTES,
)


class ReplyLinkCache:
    """Reuse comment anchors for checked review revisions."""

    def __init__(
        self,
        path: Path | None,
        now: dt.datetime,
        *,
        should_yield: Callable[[], bool] | None = None,
    ) -> None:
        """Load bounded comment anchors without source requests."""
        self.path = path
        self.now = int(now.timestamp())
        self.should_yield = should_yield
        self._active: set[int] = set()
        self._dirty = 0
        frame = _LINK_CACHE.read(path).filter(
            (pl.col("revision") > 0)
            & (pl.col("used_at") <= self.now)
            & pl.col("targets").is_not_null(),
        )
        self.rows = {row["revision"]: row for row in frame.to_dicts()}

    def read(
        self,
        revision: int,
        fetch: Callable[[], dict[tuple[str, str], list[str]]],
    ) -> dict[tuple[str, str], list[str]]:
        """Reuse a complete result or fetch once on a cache miss.

        Returns:
            Verified author/time anchors, including a confirmed empty
            result. Failed lookups are not cached.
        """
        self._active.add(revision)
        row = self.rows.get(revision)
        if row is None:
            if self.should_yield is not None and self.should_yield():
                return {}
            targets = fetch()
            row = {
                "used_at": self.now,
                "revision": revision,
                "targets": [
                    {"author": author, "timestamp": stamp, "anchors": ids}
                    for (author, stamp), ids in targets.items()
                ],
            }
            self.rows[revision] = row
            self._dirty += 1
            if self._dirty >= _BATCH_SIZE:
                self.save(complete=False)
        return {
            (target["author"], target["timestamp"]): target["anchors"]
            for target in row["targets"]
        }

    def save(self, *, complete: bool = True) -> None:
        """Checkpoint changed anchors and prune inactive revisions."""
        if self.path is None:
            return
        if complete:
            for revision in self.rows.keys() - self._active:
                del self.rows[revision]
                self._dirty += 1
        if not self._dirty:
            return
        frame = pl.DataFrame(list(self.rows.values()), schema=_LINK_SCHEMA)
        frame = frame.sort("used_at", descending=True).head(_MAX_SOURCES)
        try:
            _LINK_CACHE.write(self.path, frame)
            self._dirty = 0
        except OSError, ValueError, pl.exceptions.PolarsError:
            _LOGGER.warning("Could not save review comment links.")


def _invalid_variant(code: str) -> pl.Expr:
    """Identify incomplete or unsafe private discussion labels.

    Returns:
        A rejection predicate. A pending conversion has two null slots.
    """
    title = pl.col("title_variants").struct.field(code)
    excerpt = pl.col("extract_variants").struct.field(code)
    return (
        excerpt.is_not_null().ne(
            title.is_not_null() & pl.col("extract").is_not_null()
        )
        | (title.str.len_chars() > DISCUSSION_TEXT_LIMIT)
        | (excerpt.str.len_bytes() > MAX_EXTRACT_BYTES)
        | title.str.contains(r"^\s*$|[\x00-\x1f\x7f]")
        | excerpt.str.contains(r"^\s*$|[\x00-\x1f\x7f]")
    )


def _valid_items(frame: pl.DataFrame) -> bool:
    """Reject malformed cached subjects, review links, and timestamps.

    Returns:
        Whether all nested records satisfy the parsed-source contract.
    """
    items = (
        frame
        .select("kind", "items")
        .explode("items", empty_as_null=True)
        .filter(pl.col("items").is_not_null())
        .unnest("items")
    )
    if "title_variants" in items.columns:
        archive = (
            (pl.col("review_type") == "gan")
            & (pl.col("board_kind") == "gar")
            & pl.col("started_at").is_not_null()
            & pl.col("closed_at").is_not_null()
            & pl.col("result").is_not_null()
            & pl.col("replied_at").is_null()
        ).fill_null(value=False)
        if not items.filter(
            (pl.col("kind") != "discussion")
            | (~archive & pl.col("replied_at").is_null())
            | (pl.col("extract").str.len_chars() > DISCUSSION_TEXT_LIMIT // 2)
            | pl.col("extract").str.contains(r"^\s*$|[\x00-\x1f\x7f]")
            | pl.any_horizontal(
                _invalid_variant(code) for code in DISCUSSION_VARIANTS
            )
        ).is_empty():
            return False
        items = items.with_columns(
            pl
            .when(archive)
            .then(pl.lit("gan"))
            .otherwise("kind")
            .alias("kind")
        )
    return items.filter(
        pl.any_horizontal(
            pl.col("title", "review_type", "review_url").is_null(),
        )
        | pl.col("title").str.strip_chars().eq("")
        | (pl.col("review_type") != pl.col("kind"))
        | (
            pl
            .col("board_kind")
            .replace_strict(
                {
                    "fac": "fac",
                    "far": "fac",
                    "flc": "flc",
                    "flrc": "flc",
                    "gan": "gan",
                    "gar": "gan",
                },
                default="",
            )
            .ne(pl.col("kind"))
            & pl.col("board_kind").is_not_null()
        )
        | ~pl.col("review_url").str.starts_with(
            "https://zh.wikipedia.org/wiki/",
        )
        | pl.col("review_url").str.contains(r"[\x00-\x20\\]")
        | (
            pl.any_horizontal(
                pl.col(
                    "started_at",
                    "ends_at",
                    "closed_at",
                    "replied_at",
                    "latest_comment_at",
                ).is_not_null()
                & pl
                .col(
                    "started_at",
                    "ends_at",
                    "closed_at",
                    "replied_at",
                    "latest_comment_at",
                )
                .str.to_datetime(
                    "%Y-%m-%dT%H:%M:%S%:z",
                    strict=False,
                )
                .is_null(),
            )
        )
        | (pl.col("replied_at") < pl.col("started_at"))
        | (pl.col("ends_at") <= pl.col("started_at"))
        | (pl.col("closed_at") < pl.col("started_at"))
        | (
            pl.col("result").is_not_null()
            & ~pl.col("result").is_in(REVIEW_RESULTS)
        )
        | (pl.col("latest_comment_at") < pl.col("replied_at"))
        | (
            pl.col("latest_comment_by").is_not_null()
            & (
                pl.col("latest_comment_by").str.contains(_BAD_ACCOUNT)
                | ~pl
                .col("latest_comment_by")
                .str.len_bytes()
                .is_between(
                    1,
                    _MAX_ACCOUNT_BYTES,
                )
            )
        )
        | (
            pl.col("latest_comment_url").is_not_null()
            & (
                ~pl.col("latest_comment_url").str.starts_with(
                    "https://zh.wikipedia.org/wiki/",
                )
                | pl.col("latest_comment_url").str.contains(r"[\x00-\x20\\]")
                | (
                    pl.col("latest_comment_url").str.len_bytes()
                    > _MAX_URL_BYTES
                )
            )
        )
        | (pl.col("participant_count") < 1)
        | (pl.col("participant_count") > _MAX_ROWS)
        | (pl.col("section_bytes") <= 0)
        | (pl.col("section_bytes") > 64 * 1024 * 1024)
        | (pl.col("nominator").str.contains(_BAD_ACCOUNT)).fill_null(
            value=False,
        )
        | (pl.col("nominator").str.len_bytes() > _MAX_ACCOUNT_BYTES).fill_null(
            value=False,
        )
        | pl
        .col("contributors")
        .list.eval(
            pl.element().is_null()
            | pl.element().str.contains(_BAD_ACCOUNT)
            | ~pl.element().str.len_bytes().is_between(1, _MAX_ACCOUNT_BYTES),
        )
        .list.any()
        .fill_null(value=False)
        | pl
        .col("question")
        .str.contains(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
        .fill_null(value=False)
        | (pl.col("question").str.len_bytes() > _MAX_QUESTION_BYTES).fill_null(
            value=False,
        )
        | (
            pl.col("replied_at").is_not_null()
            & (pl.col("participant_count") <= 1)
            & (pl.col("review_type") != "discussion")
        ),
    ).is_empty()


def _load(
    path: Path | None, now: int, cache: ParquetCache = _CACHE
) -> pl.DataFrame:
    """Read bounded cached parses, discarding invalid or expired rows.

    Returns:
        A typed frame; a corrupt cache behaves like a missing cache.
    """
    empty = pl.DataFrame(schema=cache.schema)
    try:
        frame = cache.read(path)
        invalid = frame.filter(
            pl.any_horizontal(pl.all().is_null())
            | (pl.col("revision") <= 0)
            | (pl.col("used_at") > now)
            | (pl.col("items").list.len() > _MAX_ROWS),
        )
        if not invalid.is_empty() or not _valid_items(frame):
            return empty
        return frame.unique(
            ["source", "kind"],
            keep="last",
        )
    except OSError, ValueError, pl.exceptions.PolarsError:
        _LOGGER.warning("Ignoring unreadable review-source cache.")
        return empty


type CommunityParse = tuple[int, list[dict[str, object]]]


def cached_community(
    site: BaseSite, directory: Path, now: dt.datetime
) -> dict[str, CommunityParse]:
    """Read parsed board entries with their declared workflows.

    Returns:
        Revision IDs and review entries by source board. Callers must
        compare each revision to the selected public head before reuse.
    """
    records = _load(directory / "review-sources-anchors", int(now.timestamp()))
    return {
        row["kind"]: (row["revision"], row["items"])
        for row in records.iter_rows(named=True)
        if row["kind"] in COMMUNITY_SOURCES
        and row["source"] == Page(site, COMMUNITY_SOURCES[row["kind"]]).title()
    }


class ReviewCache:
    """Check revisions in batches and reuse unchanged source parses."""

    def __init__(
        self,
        site: BaseSite,
        path: Path | None,
        now: dt.datetime,
        *,
        should_yield: Callable[[], bool] | None = None,
        convert_discussions: Callable[[list[dict]], bool] | None = None,
    ) -> None:
        """Load saved parses without starting wiki requests.

        Args:
            site: Existing read-only Chinese Wikipedia client.
            path: Metadata destination, or none for memory only.
            now: Actual aware refresh time.
            should_yield: Leave time for checkpointing before expiry.
            convert_discussions: Fill missing display variants in
                current items and report whether any labels changed.
        """
        self.site = site
        self.path = path
        self.now = int(now.timestamp())
        self._convert_discussions = convert_discussions
        self._cache = _DISCUSSION_CACHE if convert_discussions else _CACHE
        self._rows = {
            (row["source"], row["kind"]): row
            for row in _load(path, self.now, self._cache).to_dicts()
        }
        self._revisions: dict[str, int | None] = {}
        self._active: set[tuple[str, str]] = set()
        self.should_yield = should_yield
        self._dirty = False
        self._texts: dict[int, str] = {}

    def _pages(self, **parameters: object) -> list[dict[str, object]]:
        """Read a complete page batch, rejecting API errors.

        Returns:
            The API's page observations.

        Raises:
            ValueError: A batch has no valid query result.
        """
        result = self.site.simple_request(
            action="query",
            formatversion=2,
            **parameters,
        ).submit()
        pages = result.get("query", {}).get("pages")
        if "error" in result or not isinstance(pages, list):
            message = "Review source query returned no complete result."
            raise ValueError(message)
        return pages

    def _check(self, sources: list[str]) -> None:
        """Check each distinct canonical title once in this refresh.

        Raises:
            ValueError: A requested page's revision is unavailable.
        """
        pending = [s for s in sources if s not in self._revisions]
        if not pending:
            return
        if has_revision_cache():
            self._revisions.update({
                row["title"]: row.get("lastrevid")
                for row in page_info(self.site, pending)
            })
            return
        for batch in batched(pending, 50, strict=False):
            found = {}
            for page in self._pages(prop="info", titles=list(batch)):
                title, revision = page.get("title"), page.get("lastrevid")
                if page.get("missing") is True:
                    found[title] = None
                elif type(revision) is int and revision > 0:
                    found[title] = revision
            if any(source not in found for source in batch):
                message = "Review revision check omitted a source page."
                raise ValueError(message)
            self._revisions.update(found)

    def _fetch(self, revisions: list[int]) -> None:
        """Download exact changed revisions, never mixing IDs and text.

        Raises:
            ValueError: A requested revision has no readable content.
        """
        pending = list(
            dict.fromkeys(
                revision
                for revision in revisions
                if revision not in self._texts
            ),
        )
        if not pending:
            return
        if has_revision_cache():
            contents = read_revision_contents(
                self.site, pending, require_availability=True
            )
            if any(content is None for content in contents.values()):
                message = "Review source revision content is unavailable."
                raise ValueError(message)
            self._texts.update({
                revision: content.text
                for revision, content in contents.items()
                if content is not None
            })
            return
        for batch in batched(pending, 50, strict=False):
            for page in self._pages(
                prop="revisions",
                revids=list(batch),
                rvprop="ids|content",
                rvslots="main",
            ):
                for revision in page.get("revisions", []):
                    text = (
                        revision
                        .get("slots", {})
                        .get("main", {})
                        .get(
                            "content",
                        )
                    )
                    if isinstance(text, str):
                        self._texts[revision["revid"]] = text
            if any(revision not in self._texts for revision in batch):
                message = "Review source revision content is unavailable."
                raise ValueError(message)

    def read(
        self,
        requests: Mapping[tuple[str, str], Callable[[str], list[dict]]],
        *,
        required: bool = True,
        include_sources: bool = False,
        enrich: Callable[[str, int, list[dict]], list[dict]] | None = None,
        observed: Mapping[str, int | None] | None = None,
    ) -> list[dict[str, object]]:
        """Return current parsed facts for source and review-type pairs.

        Args:
            requests: Canonical source/type keys and their text parsers.
            required: Reject missing community sources; missing talk
                pages instead receive the parser's empty-text fallback.
            include_sources: Attach verified source identities.
            enrich: Optional revision-aware changed-source enrichment.
                Failure leaves that source's prior cached parse intact.
            observed: Revision heads verified for this observation.

        Returns:
            Complete parsed rows, including confirmed empty results.

        Raises:
            ValueError: A required source page is missing.
        """
        self._active.update(requests)
        sources = list(dict.fromkeys(source for source, _ in requests))
        if observed is not None:
            self._revisions.update({
                source: observed[source]
                for source in sources
                if source in observed
            })
        self._check(sources)
        changed = {}
        for key, parser in requests.items():
            revision = self._revisions[key[0]]
            if revision is None and required:
                message = f"Required review source is missing: {key[0]}."
                raise ValueError(message)
            previous = self._rows.get(key)
            if previous is None or previous["revision"] != revision:
                changed[key] = parser
        self._refresh(changed, enrich)
        if self._convert_discussions is not None:
            current = [
                item for key in requests for item in self._rows[key]["items"]
            ]
            self._dirty |= self._convert_discussions(current)
        result = []
        for key in requests:
            revision = self._revisions[key[0]]
            result.extend(
                {
                    **item,
                    **(
                        {"source_title": key[0], "source_revision": revision}
                        if include_sources
                        else {}
                    ),
                }
                for item in self._rows[key]["items"]
            )
        return result

    def _refresh(
        self,
        changed: Mapping[tuple[str, str], Callable[[str], list[dict]]],
        enrich: Callable[[str, int, list[dict]], list[dict]] | None,
    ) -> None:
        """Keep completed parses if later pages are unavailable."""
        checkpoint = monotonic() + _CHECKPOINT_SECONDS
        try:
            for batch in batched(changed, _BATCH_SIZE, strict=False):
                self._parse_batch(batch, changed, enrich)
                if monotonic() >= checkpoint:
                    self.save(complete=False)
                    checkpoint = monotonic() + _CHECKPOINT_SECONDS
        finally:
            self.save(complete=False)

    def _parse_batch(
        self,
        batch: tuple[tuple[str, str], ...],
        changed: Mapping[tuple[str, str], Callable[[str], list[dict]]],
        enrich: Callable[[str, int, list[dict]], list[dict]] | None,
    ) -> None:
        """Parse a bounded set of source bodies and release the text."""
        self._check_deadline()
        self._fetch([
            revision
            for source, _ in batch
            if (revision := self._revisions[source]) is not None
        ])
        for key in batch:
            self._check_deadline()
            revision = self._revisions[key[0]]
            items = changed[key](self._texts[revision] if revision else "")
            if enrich is not None and revision is not None and items:
                items = enrich(key[0], revision, items)
            self._rows[key] = {
                "source": key[0],
                "kind": key[1],
                "revision": revision,
                "items": items,
                "used_at": self.now,
            }
            self._dirty = True
        self._texts.clear()

    def _check_deadline(self) -> None:
        """Reserve time for checkpointing before the worker stops.

        Raises:
            TimeoutError: Save progress before the worker stops.
        """
        if self.should_yield is not None and self.should_yield():
            message = "Dashboard review acquisition is checkpointed."
            raise TimeoutError(message)

    def save(self, *, complete: bool = True) -> None:
        """Checkpoint changed parses and prune inactive sources."""
        if self.path is None:
            return
        if complete:
            for key in self._rows.keys() - self._active:
                del self._rows[key]
                self._dirty = True
        if not self._dirty:
            return
        frame = (
            pl
            .DataFrame(list(self._rows.values()), schema=self._cache.schema)
            .filter(pl.col("revision").is_not_null())
            .sort("used_at", descending=True)
            .head(_MAX_SOURCES)
        )
        try:
            self._cache.write(self.path, frame)
            self._dirty = False
        except OSError, ValueError, pl.exceptions.PolarsError:
            _LOGGER.warning("Could not checkpoint dashboard review metadata.")
