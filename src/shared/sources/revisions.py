"""Read exact revision contents and reuse verified source text.

Batch known revision IDs without rediscovering current page metadata.
Store only immutable raw text, so parser changes need no invalidation.
Shared source passes check SQL ownership and visibility before reusing
text. Standalone newsletter caches require fresh API hashes. Hidden
content never falls back to cached text.
"""

# Response contract violations consistently use ValueError.
# ruff: file-ignore[type-check-without-type-error]

from __future__ import annotations

import datetime as dt
import hashlib
import logging
import re
import urllib.request
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from http.client import HTTPException
from itertools import batched
from time import time_ns
from typing import TYPE_CHECKING, Protocol, runtime_checkable
from urllib.parse import urlsplit

import polars as pl
from pywikibot.exceptions import APIError
from sqlalchemy.exc import SQLAlchemyError

from shared.identity import USER_AGENT
from shared.sources.quarry.heads import current_heads
from shared.sources.quarry.revisions import revision_metadata
from shared.sources.revision_transport import revision_json
from shared.support.activity import report_activity
from shared.support.cache import ParquetCache, cache_key
from shared.support.timestamps import parse_aware_timestamp
lazy from shared.sources.project_revision_records import (
    read_project_revision_records,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Mapping
    from pathlib import Path
    from typing import ClassVar, TypeGuard

    from pywikibot.site import BaseSite

_LOGGER = logging.getLogger(__name__)
_MAX_BYTES = 16 * 1024 * 1024
_MAX_ROWS = 5000
_MAX_TEXT = 1_000_000
_RETENTION = 30 * 24 * 3600
_REVISION_BATCH_SIZE = 50
_REST_RESPONSE_LIMIT = 16 * 1024 * 1024
_MAX_TITLE_TEXT = 1000
_FIRST_PRINTABLE = 32
_SCHEMA = {
    "revision": pl.Int64,
    "sha1": pl.String,
    "text": pl.String,
    "used_at": pl.Int64,
}
_CACHE = ParquetCache(
    schema=_SCHEMA,
    contract="newsletter-revision-text:1",
    max_rows=_MAX_ROWS,
    max_bytes=_MAX_BYTES,
    observe=False,
)
_CACHES: ContextVar[tuple[Path | None, dict, Callable | None] | None] = (
    ContextVar(
        "source_revision_caches",
        default=None,
    )
)


@contextmanager
def revision_text_cache(
    directory: Path | None,
    *,
    factory: Callable | None = None,
) -> Iterator[None]:
    """Share SQL-validated revision text during one source pass.

    Args:
        directory: Mode-specific persistent root, or none for memory.
        factory: Optional runtime-owned persistent store per wiki.

    Yields:
        Control with independent per-wiki text caches. Successful reads
        survive later failures; preview callers supply a separate root.
    """
    caches = {}
    token = _CACHES.set((directory, caches, factory))
    try:
        yield
    finally:
        _CACHES.reset(token)
        for cache in caches.values():
            cache.save()


def has_revision_cache() -> bool:
    """Return whether SQL-backed source acquisition is active."""
    return _CACHES.get() is not None


def revision_cache(site: BaseSite) -> RevisionTextCache | None:
    """Load this pass's isolated wiki cache on first use.

    Returns:
        A bounded cache, or none outside a source pass.
    """
    scope = _CACHES.get()
    if scope is None:
        return None
    directory, caches, factory = scope
    wiki = site.dbName()
    if wiki not in caches:
        caches[wiki] = (
            factory(wiki)
            if factory
            else RevisionTextCache(
                directory / cache_key("revision-text", wiki)
                if directory is not None
                else None,
                dt.datetime.now(dt.UTC),
            )
        )
    return caches[wiki]


@runtime_checkable
class _ProjectMirror(Protocol):
    """Support bulk reads and exact updates for the project scope."""

    def mirror_targets(self, owners: Mapping[int, int]) -> dict[int, int]:
        """Select source owners covered by the project mirror."""

    def mirrored_texts(
        self, owners: Mapping[int, int]
    ) -> dict[int, str | None]:
        """Read saved main slots by their verified owners."""

    def retain_mirrored(self, records: Iterable[dict]) -> dict[int, dict]:
        """Commit and reopen exact revision records."""


def _retained_contents(
    metadata: Mapping[int, dict],
    cache: RevisionTextCache,
) -> dict[int, RevisionContent | None]:
    """Reuse content after SQL checks ownership and visibility.

    Returns:
        Cached and explicitly hidden rows with fresh Replica metadata.
    """
    result = {}
    mirror = cache if isinstance(cache, _ProjectMirror) else None
    packed = (
        mirror.mirrored_texts({
            identifier: row["page_id"]
            for identifier, row in metadata.items()
            if row["text_visible"]
        })
        if mirror is not None
        else {}
    )
    for identifier, row in metadata.items():
        if not row["text_visible"]:
            cache.unavailable(identifier)
            result[identifier] = None
            continue
        if identifier in packed:
            text = packed[identifier]
        else:
            text = cache.verified_text(identifier, page_id=row["page_id"])
        if text is not None:
            result[identifier] = RevisionContent(
                row["page_id"],
                row["title"],
                identifier,
                row["timestamp"],
                hashlib.sha1(text.encode(), usedforsecurity=False).hexdigest(),
                text,
                row["parent_id"],
            )
    return result


@dataclass(frozen=True, slots=True)
class RevisionContent:
    """Carry one exact readable revision with its source identity.

    Attributes:
        page_id: Positive identifier of the revision's owning page.
        title: Canonical title returned with that owning page.
        revision_id: Exact requested revision identifier.
        timestamp: Aware UTC timestamp of the revision.
        sha1: Base-16 SHA-1 of the main-slot text.
        text: Complete main-slot content, including empty text.
        parent_id: Actual parent revision when supplied by the source.
        read_started_ns: Start time of the live content request.
        reported_sha1: MediaWiki's digest when it differed from the text
            confirmed by both source reads.
    """

    page_id: int
    title: str
    revision_id: int
    timestamp: dt.datetime
    sha1: str
    text: str
    parent_id: int | None = None
    read_started_ns: int | None = field(
        default=None,
        compare=False,
        repr=False,
    )
    reported_sha1: str | None = None

    def store_fields(self) -> dict[str, object]:
        """Prepare the exact content record accepted by the text store.

        Returns:
            Immutable content, source coordinates and request clock.
        """
        fields: dict[str, object] = {
            "revision_id": self.revision_id,
            "page_id": self.page_id,
            "title": self.title,
            "timestamp": self.timestamp.isoformat(),
            "parent_id": self.parent_id,
            "sha1": self.sha1,
            "text": self.text,
            "read_started_ns": self.read_started_ns,
        }
        if self.reported_sha1 is not None:
            fields["reported_sha1"] = self.reported_sha1
        return fields


def read_retained_revision_contents(
    site: BaseSite,
    metadata: Mapping[int, dict],
    *,
    refresh_mirror: bool = False,
) -> dict[int, RevisionContent | None]:
    """Read saved bodies selected by fresh replica metadata.

    Args:
        site: Wiki that owns the selected revisions.
        metadata: Fresh replica rows keyed by exact revision ID.
        refresh_mirror: Commit and reread misses in the project scope.

    Returns:
        Verified cached bodies and explicit hidden results. Missing or
        damaged cache records are omitted so the caller can fetch them.
    """
    cache = revision_cache(site) if metadata else None
    if cache is not None:
        metadata = _enforce_heads(site, metadata, dict(metadata))
    result = _retained_contents(metadata, cache) if cache is not None else {}
    if refresh_mirror and isinstance(cache, _ProjectMirror):
        result.update(
            _refresh_mirrored_contents(site, cache, metadata, result)
        )
    return result


def _refresh_mirrored_contents(
    site: BaseSite,
    mirror: _ProjectMirror,
    metadata: Mapping[int, dict],
    retained: Mapping[int, RevisionContent | None],
    deferred: set[int] | None = None,
) -> dict[int, RevisionContent | None]:
    """Complete project misses through the committed archive.

    Returns:
        Newly retained text or explicit unavailable outcomes.

    Raises:
        OSError: The committed owner or exact result changed.
    """
    requested = mirror.mirror_targets({
        revision: row["page_id"]
        for revision, row in metadata.items()
        if revision not in retained and row["text_visible"]
    })
    if not requested:
        return {}
    result = {}
    for keys in batched(requested, _REVISION_BATCH_SIZE, strict=False):
        owners = {revision: requested[revision] for revision in keys}
        incoming = (
            read_project_revision_records(site, owners)
            if deferred is None
            else read_project_revision_records(site, owners, deferred=deferred)
        )
        for revision, record in incoming.items():
            if record["status"] == "available":
                _verify_identity(
                    metadata[revision],
                    record["page_id"],
                    _timestamp(record["timestamp"]),
                    record["parent_id"],
                )
        saved = mirror.retain_mirrored(incoming.values()) if incoming else {}
        for revision, page in owners.items():
            if deferred is not None and revision in deferred:
                continue
            row = saved.get(revision)
            if row is None or row["page_id"] != page:
                message = "The committed project revision identity changed."
                raise OSError(message)
            main = row["slots"].get("main", {})
            text = main.get("text")
            result[revision] = (
                RevisionContent(
                    page,
                    metadata[revision].get("title", row["title"]),
                    revision,
                    _timestamp(row["timestamp"]),
                    hashlib.sha1(
                        text.encode(), usedforsecurity=False
                    ).hexdigest(),
                    text,
                    row["parent_id"],
                    row["observed_ns"],
                    main.get("reported_sha1"),
                )
                if isinstance(text, str)
                else None
            )
    return result


def _retain_content(
    cache: RevisionTextCache,
    content: RevisionContent,
) -> RevisionContent:
    """Commit exact source metadata and return the verified stored body.

    Returns:
        The source revision with its retained body.
    """
    text = cache.put_content(content.store_fields())
    return replace(content, text=text)


def retain_revision_content(
    site: BaseSite,
    content: RevisionContent,
) -> RevisionContent:
    """Retain a complete revision fetched by a live source adapter.

    Args:
        site: Wiki that owns the revision.
        content: Fresh source body and its exact revision metadata.

    Returns:
        The retained body during a cache pass, or the live body when it
        exceeds that cache's size limit.
    """
    cache = revision_cache(site)
    if cache is None or len(content.text.encode()) > cache.text_byte_limit:
        return content
    return _retain_content(cache, content)


def mark_revision_hidden(site: BaseSite, revision_id: int) -> None:
    """Invalidate text explicitly hidden by the live source.

    Args:
        site: Wiki that owns the restricted revision.
        revision_id: Exact ID whose text the live source marked hidden.
    """
    cache = revision_cache(site)
    if cache is not None:
        cache.unavailable(revision_id)


def _replica_metadata(site: BaseSite, identifiers: list[int]) -> dict:
    """Check current ownership and visibility for retained exact IDs.

    Returns:
        Fresh rows or no authorization to reuse an unpinned cache.

    Raises:
        OSError: A pinned observation is unreadable.
        SQLAlchemyError: Supplemental metadata failed during a pass.
    """
    try:
        return revision_metadata(site, identifiers)
    except OSError, SQLAlchemyError:
        if current_heads(site) is not None:
            raise
        return {}


def _positive_identifier(value: object) -> TypeGuard[int]:
    """Check the integer identity required by revision responses.

    Returns:
        Whether the identifier is a positive integer excluding booleans.
    """
    return type(value) is int and value > 0


def _timestamp(value: object) -> dt.datetime:
    """Validate an explicit revision instant and normalize it to UTC.

    Returns:
        The original instant represented in UTC.

    Raises:
        ValueError: The timestamp is missing, malformed or naive.
    """
    stamp = parse_aware_timestamp(value)
    if stamp is None:
        message = "Revision contents require aware timestamps."
        raise ValueError(message)
    return stamp.astimezone(dt.UTC)


def _valid_title(value: object) -> bool:
    """Check a canonical source title before retaining its identity.

    Returns:
        Whether the bounded title is nonempty and has no controls.
    """
    return (
        isinstance(value, str)
        and 0 < len(value) <= _MAX_TITLE_TEXT
        and not any(ord(char) < _FIRST_PRINTABLE for char in value)
    )


def _revision_content(
    page: dict,
    revision: dict,
) -> tuple[RevisionContent | None, bool]:
    """Decode main-slot content and track explicit restrictions.

    Returns:
        Exact content when present and whether the API withheld it.

    Raises:
        ValueError: Content, timestamp or hash fields are malformed.
    """
    stamp = _timestamp(revision.get("timestamp"))
    if any(flag in revision for flag in ("texthidden", "sha1hidden")):
        return None, True
    parent = revision.get("parentid")
    if parent is not None and (
        type(parent) is not int or parent < 0 or parent == revision["revid"]
    ):
        message = "The revision parent identifier is malformed."
        raise ValueError(message)
    slots = revision.get("slots")
    if slots is None:
        return None, False
    if not isinstance(slots, dict):
        message = "Revision slots must be structured content records."
        raise ValueError(message)
    main = slots.get("main")
    if main is None:
        return None, False
    if not isinstance(main, dict):
        message = "The main revision slot must be a content record."
        raise ValueError(message)
    if any(flag in main for flag in ("texthidden", "sha1hidden")):
        return None, True
    text = main.get("content")
    if text is None:
        return None, False
    # Older responses may only include the revision-wide hash.
    sha1 = main.get("sha1", revision.get("sha1"))
    if (
        not isinstance(text, str)
        or not isinstance(sha1, str)
        or not re.fullmatch(r"[0-9a-fA-F]{40}", sha1)
    ):
        message = "Revision contents require text and a base-16 SHA-1."
        raise ValueError(message)
    return (
        RevisionContent(
            page["pageid"],
            page["title"],
            revision["revid"],
            stamp,
            sha1.lower(),
            text,
            parent,
        ),
        False,
    )


def _missing_revisions(value: object) -> set[int]:
    """Decode explicit missing revision identities from MediaWiki.

    Returns:
        Positive revision identifiers reported unavailable.

    Raises:
        ValueError: Missing-revision records are malformed.
    """
    if not isinstance(value, dict):
        message = "Missing revisions must have explicit identities."
        raise ValueError(message)
    result = set()
    for key, row in value.items():
        if (
            not isinstance(row, dict)
            or not _positive_identifier(identifier := row.get("revid"))
            or key != str(identifier)
            or row.get("missing") is not True
        ):
            message = "A missing revision identity is malformed."
            raise ValueError(message)
        result.add(identifier)
    return result


def _revision_response(
    value: object,
    requested: list[int],
) -> tuple[dict[int, RevisionContent | None], set[int]]:
    """Require complete, unique revision identities in a batch result.

    Returns:
        Exact contents in order and IDs explicitly hidden or missing.

    Raises:
        ValueError: Results are erroneous, malformed or inconsistent.
    """
    if (
        not isinstance(value, dict)
        or "error" in value
        or not isinstance(query := value.get("query"), dict)
    ):
        message = "The revision content query returned no complete result."
        raise ValueError(message)
    continued = value.get("continue")
    partial = isinstance(continued, dict) and "rvcontinue" in continued
    unavailable = _missing_revisions(query.get("badrevids", {}))
    pages = query.get("pages", [])
    if not isinstance(pages, list) or not (pages or unavailable):
        message = "The revision content query returned no revision records."
        raise ValueError(message)
    result = dict.fromkeys(unavailable)
    for page in pages:
        if (
            not isinstance(page, dict)
            or not _positive_identifier(page.get("pageid"))
            or not _valid_title(page.get("title"))
        ):
            message = "The revision content page identity is malformed."
            raise ValueError(message)
        revisions = page.get("revisions", [])
        if not isinstance(revisions, list) or (not partial and not revisions):
            message = "The revision content page has no revisions."
            raise ValueError(message)
        for revision in revisions:
            if (
                not isinstance(revision, dict)
                or not _positive_identifier(
                    identifier := revision.get("revid")
                )
                or identifier in result
                or identifier not in requested
            ):
                message = "Revision results have inconsistent identities."
                raise ValueError(message)
            content, hidden = _revision_content(page, revision)
            result[identifier] = content
            if hidden:
                unavailable.add(identifier)
    complete = result.keys() == set(requested)
    if not (
        (complete and "continue" not in value)
        or (partial and result and result.keys() < set(requested))
    ):
        message = "The revision content query omitted or added identities."
        raise ValueError(message)
    ordered = {
        identifier: result[identifier]
        for identifier in requested
        if identifier in result
    }
    return ordered, unavailable


def _rest_revision_response(site: BaseSite, revision_id: int) -> object:
    """Read one bounded revision source outside Pywikibot's Action API.

    Pywikibot's revision methods use the Action API, which can normalize
    historical content. MediaWiki's REST endpoint exposes the source
    independently of that API's response formatting.

    Returns:
        The decoded REST response for the exact revision.

    Raises:
        ValueError: The origin, status, size, or JSON is invalid.
    """
    path = f"{site.scriptpath()}/rest.php/v1/revision/{revision_id}"
    url = site.base_url(path, protocol="https")
    origin = urlsplit(url)
    if origin.scheme != "https" or origin.netloc != site.ssl_hostname():
        message = "The revision source must use the configured HTTPS wiki."
        raise ValueError(message)
    request = urllib.request.Request(  # ruff: ignore[suspicious-url-open-usage] - Checked wiki HTTPS origin.
        url,
        headers={
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
            "User-Agent": USER_AGENT,
        },
    )
    return revision_json(request, timeout=15, limit=_REST_RESPONSE_LIMIT)


def _rest_matches_revision(value: object, content: RevisionContent) -> bool:
    """Check that REST returned the same public revision and wikitext.

    Returns:
        Whether the returned identity, timestamp, and text all agree.
    """
    if (
        not isinstance(value, dict)
        or any(
            flag in value
            for flag in ("texthidden", "sha1hidden", "suppressed")
        )
        or value.get("content_model") != "wikitext"
        or not _positive_identifier(value.get("id"))
        or value.get("id") != content.revision_id
    ):
        return False
    page = value.get("page")
    return (
        isinstance(page, dict)
        and _positive_identifier(page.get("id"))
        and page.get("id") == content.page_id
        and parse_aware_timestamp(value.get("timestamp")) == content.timestamp
        and value.get("source") == content.text
    )


def verify_revision_content(
    site: BaseSite,
    content: RevisionContent,
) -> RevisionContent:
    """Confirm a historical digest mismatch through exact REST source.

    Returns:
        The original content or the independently confirmed payload hash
        with the original digest preserved as evidence.

    Raises:
        ValueError: The alternate source cannot confirm the same body.
    """
    digest = hashlib.sha1(
        content.text.encode(),
        usedforsecurity=False,
    ).hexdigest()
    if digest == content.sha1:
        return content
    identifier = content.revision_id
    report_activity(
        "mediawiki",
        "revision_text_confirmation",
        wiki=site.dbName(),
        target=str(identifier),
        references=[("revision", identifier)],
    )
    message = f"Unconfirmed source SHA-1 mismatch for revision {identifier}."
    try:
        response = _rest_revision_response(site, identifier)
    except (OSError, HTTPException, ValueError, RecursionError) as error:
        raise ValueError(message) from error
    if not _rest_matches_revision(response, content):
        raise ValueError(message)
    return replace(content, sha1=digest, reported_sha1=content.sha1)


def _selected_metadata(
    identifiers: list[int],
    metadata: Mapping[int, dict],
) -> dict[int, dict]:
    """Validate supplied owner, visibility and source coordinates.

    Returns:
        Only the requested selection, in caller order.

    Raises:
        ValueError: A supplied selection is incomplete or malformed.
    """
    selected = {}
    for identifier in identifiers:
        row = metadata.get(identifier)
        if (
            not isinstance(row, dict)
            or not _positive_identifier(row.get("page_id"))
            or not _positive_identifier(row.get("revision_id", identifier))
            or row.get("revision_id", identifier) != identifier
            or type(row.get("text_visible")) is not bool
        ):
            message = "Incomplete source ownership or visibility."
            raise ValueError(message)
        if not row["text_visible"]:
            selected[identifier] = row
            continue
        stamp = row.get("timestamp")
        parent = row.get("parent_id")
        invalid_stamp = "timestamp" in row and (
            not isinstance(stamp, dt.datetime) or stamp.utcoffset() is None
        )
        invalid_parent = parent is not None and (
            type(parent) is not int or parent < 0
        )
        if (
            ("title" in row and not _valid_title(row["title"]))
            or invalid_stamp
            or invalid_parent
        ):
            message = "Invalid source revision metadata."
            raise ValueError(message)
        selected[identifier] = row
    return selected


def _verify_identity(
    row: dict,
    page_id: int,
    stamp: dt.datetime,
    parent_id: int | None,
) -> None:
    """Check a public result against its selected Replica identity.

    Raises:
        ValueError: Ownership, timestamp or revision ancestry changed.
    """
    if (
        page_id != row["page_id"]
        or stamp != row.get("timestamp", stamp)
        or (
            parent_id is not None
            and row.get("parent_id") is not None
            and parent_id != row["parent_id"]
        )
    ):
        message = "The API revision identity differs from the Replica."
        raise ValueError(message)


def _enforce_heads(
    site: BaseSite,
    identifiers: Iterable[int],
    selected: dict[int, dict],
) -> dict[int, dict]:
    """Honor current visibility for frozen or historical selections.

    Returns:
        Supplied metadata restricted by the active Replica heads.
    """
    heads = current_heads(site)
    if heads is None:
        return selected
    for row in heads.select("revision_id", identifiers).iter_rows(named=True):
        identifier = row["revision_id"]
        original = selected.get(identifier)
        if original is None or not row["text_visible"]:
            # Let the API supply the canonical title for this key.
            del row["title"]
            selected[identifier] = row
        elif original["text_visible"]:
            _verify_identity(
                original, row["page_id"], row["timestamp"], row["parent_id"]
            )
    return selected


def _download(
    site: BaseSite,
    batch: list[int],
    metadata: Mapping[int, dict],
    *,
    require_availability: bool,
    deferred: set[int] | None,
) -> tuple[dict[int, RevisionContent | None], set[int]]:
    """Validate a batch before retaining any newly public content.

    Returns:
        Exact results and confirmed unavailable identities.

    Raises:
        ValueError: The API response failed or could not be verified.
    """
    report_activity(
        "mediawiki",
        "revision_text",
        wiki=site.dbName(),
        target=", ".join(map(str, batch)),
        references=[("revision", identifier) for identifier in batch],
    )
    started = time_ns()
    try:
        response = site.simple_request(
            action="query",
            prop="revisions",
            revids=batch,
            rvprop="ids|timestamp|sha1|slotsha1|content",
            rvslots="main",
            formatversion=2,
            maxlag=5,
        ).submit()
    except APIError as error:
        message = "The revision content query failed."
        raise ValueError(message) from error
    contents, unavailable = _revision_response(response, batch)
    for identifier, content in tuple(contents.items()):
        if content is None:
            if require_availability and identifier not in unavailable:
                message = (
                    "The API omitted wikitext without confirming absence."
                )
                raise ValueError(message)
            continue
        row = metadata.get(identifier)
        candidate = content
        if row is not None:
            _verify_identity(
                row, content.page_id, content.timestamp, content.parent_id
            )
            candidate = replace(
                content,
                title=row.get("title", content.title),
                parent_id=row.get("parent_id")
                if content.parent_id is None
                else content.parent_id,
            )
        try:
            verified = verify_revision_content(site, candidate)
        except ValueError:
            if deferred is None:
                raise
            deferred.add(identifier)
            del contents[identifier]
            continue
        contents[identifier] = replace(verified, read_started_ns=started)
    return contents, unavailable


def _reuse(
    site: BaseSite,
    cache: RevisionTextCache | None,
    selected: Mapping[int, dict],
    deferred: set[int] | None,
) -> dict[int, RevisionContent | None]:
    """Honor restrictions even when local text reuse is disabled.

    Returns:
        Confirmed unavailable identities and verified retained text.
    """
    if cache is None:
        return {
            identifier: None
            for identifier, row in selected.items()
            if not row["text_visible"]
        }
    # An inventory can supply ownership alone for known misses.
    reusable = {
        identifier: row
        for identifier, row in selected.items()
        if not row["text_visible"]
        or ("title" in row and "timestamp" in row and "parent_id" in row)
    }
    result = _retained_contents(reusable, cache) if reusable else {}
    if isinstance(cache, _ProjectMirror):
        result.update(
            _refresh_mirrored_contents(site, cache, selected, result, deferred)
        )
    return result


def read_revision_contents(  # ruff: ignore[too-many-arguments] - Keep retry policy explicit for collectors.
    site: BaseSite,
    revision_ids: Iterable[int],
    *,
    require_availability: bool = False,
    use_cache: bool = True,
    metadata: Mapping[int, dict] | None = None,
    defer_unverified: bool = False,
) -> dict[int, RevisionContent | None]:
    """Read known revision contents in batches of at most fifty.

    Pywikibot's high-level revision loader requires all IDs to belong to
    one Page. This narrow adapter permits exact IDs across pages without
    another current-revision query. Historical selection stays with the
    caller. Shared source passes reuse SQL-validated text. Hidden
    contents never fall back to previously cached text.

    Args:
        site: Existing authenticated read-only wiki client.
        revision_ids: Positive exact revision IDs from source metadata.
        require_availability: Fail on omitted content without an
            explicit absence or suppression result.
        use_cache: Enable the enclosing source pass's cache if present.
        metadata: Fresh owner and visibility observations keyed by exact
            ID for this wiki. Supply title, timestamp and parent ID for
            local reuse. An explicit selection bypasses SQL.
        defer_unverified: Omit unverified individual bodies for retry
            without marking them unavailable or trying a second route.

    Returns:
        First-requested identity order with duplicate inputs removed.
        Missing or hidden contents have explicit none values.

    Raises:
        ValueError: IDs, API errors or response identities are invalid.
    """
    identifiers = list(revision_ids)
    if not all(_positive_identifier(value) for value in identifiers):
        message = "Revision content reads require positive integer IDs."
        raise ValueError(message)
    identifiers = list(dict.fromkeys(identifiers))
    cache = revision_cache(site) if identifiers and use_cache else None
    if metadata is None and cache is not None:
        selected = _replica_metadata(site, identifiers)
    else:
        selected = _enforce_heads(
            site,
            identifiers,
            _selected_metadata(identifiers, metadata)
            if metadata is not None
            else {},
        )
    deferred = set() if defer_unverified else None
    result = _reuse(site, cache, selected, deferred)

    def pending_ids(requested: list[int]) -> list[int]:
        """Return IDs still awaiting a source response."""
        return [
            key
            for key in requested
            if key not in result and (deferred is None or key not in deferred)
        ]

    pending = pending_ids(identifiers)
    for group in batched(pending, _REVISION_BATCH_SIZE, strict=False):
        batch = list(group)
        while batch:
            contents, unavailable = _download(
                site,
                batch,
                selected,
                require_availability=require_availability,
                deferred=deferred,
            )
            if cache is not None:
                for identifier in unavailable:
                    cache.unavailable(identifier)
                for identifier, content in contents.items():
                    if (
                        content is not None
                        and len(content.text.encode()) <= cache.text_byte_limit
                    ):
                        contents[identifier] = _retain_content(cache, content)
            result.update(contents)
            batch = pending_ids(batch)
    return {key: result[key] for key in identifiers if key in result}


def _load(path: Path | None, now: int) -> pl.DataFrame:
    """Read bounded unexpired text, treating corruption as a cache miss.

    Returns:
        Valid cached rows, or an empty frame for unavailable storage.
    """
    frame = _CACHE.read(path)
    invalid = frame.filter(
        pl.any_horizontal(pl.all().is_null())
        | (pl.col("revision") <= 0)
        | ~pl.col("sha1").str.contains(r"^[0-9a-f]{40}$")
        | (pl.col("text").str.len_bytes() > _MAX_TEXT)
        | (pl.col("used_at") > now),
    )
    if not invalid.is_empty() or frame["revision"].n_unique() != frame.height:
        return pl.DataFrame(schema=_SCHEMA)
    return frame.filter(pl.col("used_at") >= now - _RETENTION)


class RevisionTextCache:
    """Retain one wiki's immutable revision texts for thirty days.

    Attributes:
        text_byte_limit: Maximum UTF-8 body size retained by the cache.
    """

    text_byte_limit: ClassVar[int] = _MAX_TEXT

    def __init__(self, path: Path | None, now: dt.datetime) -> None:
        """Load disposable data without source requests.

        Args:
            path: Mode-specific Parquet destination, or none for memory.
            now: Actual aware collection time for retention.
        """
        self.path = path
        self.now = int(now.timestamp())
        self._rows = {
            row["revision"]: row for row in _load(path, self.now).to_dicts()
        }
        self._bytes = sum(
            len(row["text"].encode()) + 128 for row in self._rows.values()
        )

    def get(self, revision: int, sha1: str | None) -> str | None:
        """Return text only when fresh wiki evidence matches its digest.

        Args:
            revision: Exact revision selected at the historical cutoff.
            sha1: Fresh API hash, absent for unavailable content.

        Returns:
            Verified source text, or none requiring a source download.
        """
        row = self._rows.get(revision)
        if (
            row is None
            or sha1 is None
            or row["sha1"] != sha1
            or hashlib.sha1(
                row["text"].encode(),
                usedforsecurity=False,
            ).hexdigest()
            != sha1
        ):
            return None
        row["used_at"] = self.now
        return row["text"]

    def put(self, revision: int, text: str) -> None:
        """Retain one successfully downloaded exact revision.

        Args:
            revision: Source revision identifier.
            text: Complete source content, including empty text.
        """
        size = len(text.encode())
        if size > _MAX_TEXT:
            return
        previous = self._rows.pop(revision, None)
        if previous is not None:
            self._bytes -= len(previous["text"].encode()) + 128
        while self._rows and (
            len(self._rows) >= _MAX_ROWS
            or self._bytes + size + 128 > _MAX_BYTES // 2
        ):
            removed = self._rows.pop(next(iter(self._rows)))
            self._bytes -= len(removed["text"].encode()) + 128
        self._rows[revision] = {
            "revision": revision,
            "sha1": hashlib.sha1(
                text.encode(),
                usedforsecurity=False,
            ).hexdigest(),
            "text": text,
            "used_at": self.now,
        }
        self._bytes += size + 128

    def put_content(self, content: dict) -> str:
        """Cache exact content in memory.

        Returns:
            Text from the verified source record.
        """
        self.put(content["revision_id"], content["text"])
        return content["text"]

    def unavailable(self, revision: int) -> None:
        """Discard text that the source no longer exposes."""
        row = self._rows.pop(revision, None)
        if row is not None:
            self._bytes -= len(row["text"].encode()) + 128

    def verified_text(
        self,
        revision: int,
        *,
        page_id: int | None = None,  # ruff: ignore[unused-method-argument] - The disposable cache has no stored owner.
    ) -> str | None:
        """Read verified text after the caller checks SQL visibility.

        Returns:
            Unmodified cached text, or none for absent or damaged data.
            A revision ID alone never authorizes using this method.
        """
        row = self._rows.get(revision)
        return self.get(revision, row["sha1"]) if row is not None else None

    def save(self) -> None:
        """Save bounded rows without failing report collection."""
        if self.path is None:
            return
        frame = (
            pl
            .DataFrame(list(self._rows.values()), schema=_SCHEMA)
            .sort("used_at", "revision", descending=True)
            .head(_MAX_ROWS)
            .filter(
                (
                    pl.col("text").str.len_bytes().cast(pl.UInt64) + 128
                ).cum_sum()
                <= _MAX_BYTES // 2,
            )
        )
        try:
            _CACHE.write(self.path, frame)
        except OSError, ValueError, pl.exceptions.PolarsError:
            _LOGGER.warning("Could not save source revision cache.")
