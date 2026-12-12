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
import json
import logging
import re
import urllib.error
import urllib.request
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from http import HTTPStatus
from http.client import HTTPException
from itertools import batched
from time import time_ns
from typing import TYPE_CHECKING, Protocol, runtime_checkable
from urllib.parse import urlsplit

import polars as pl
from pywikibot.exceptions import APIError
from sqlalchemy.exc import SQLAlchemyError

from shared.identity import USER_AGENT
from shared.sources.quarry.revisions import revision_metadata
from shared.support.activity import report_activity
from shared.support.cache import ParquetCache, cache_key
from shared.support.timestamps import parse_aware_timestamp
lazy from shared.sources.project_revision_records import (
    read_project_revision_records,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Mapping
    from pathlib import Path
    from typing import ClassVar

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
)
_CACHES: ContextVar[tuple[Path | None, dict, object] | None] = ContextVar(
    "source_revision_caches",
    default=None,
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


def _text_cache(site: BaseSite) -> RevisionTextCache | None:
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

    def verified_legacy_text(
        self, revision: int, *, page_id: int
    ) -> str | None:
        """Read a legacy body when the mirror has no exact record."""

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
            read = (
                mirror.verified_legacy_text
                if mirror is not None
                else cache.verified_text
            )
            text = read(identifier, page_id=row["page_id"])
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
    cache = _text_cache(site) if metadata else None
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
        incoming = read_project_revision_records(site, owners)
        saved = mirror.retain_mirrored(incoming.values())
        for revision, page in owners.items():
            row = saved.get(revision)
            if row is None or row["page_id"] != page:
                message = "The committed project revision identity changed."
                raise OSError(message)
            main = row["slots"].get("main", {})
            text = main.get("text")
            result[revision] = (
                RevisionContent(
                    page,
                    row["title"],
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
    cache = _text_cache(site)
    if cache is None or len(content.text.encode()) > cache.text_byte_limit:
        return content
    return _retain_content(cache, content)


def mark_revision_hidden(site: BaseSite, revision_id: int) -> None:
    """Invalidate text explicitly hidden by the live source.

    Args:
        site: Wiki that owns the restricted revision.
        revision_id: Exact ID whose text the live source marked hidden.
    """
    cache = _text_cache(site)
    if cache is not None:
        cache.unavailable(revision_id)


def _replica_metadata(site: BaseSite, identifiers: list[int]) -> dict:
    """Check current ownership and visibility for retained exact IDs.

    Returns:
        Fresh replica rows, or an empty mapping after a query failure.
    """
    try:
        return revision_metadata(site, identifiers)
    except OSError, SQLAlchemyError:
        return {}


def _positive_identifier(value: object) -> bool:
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
            revision.get("parentid"),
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
            or not _positive_identifier(row.get("revid"))
            or key != str(row["revid"])
            or row.get("missing") is not True
        ):
            message = "A missing revision identity is malformed."
            raise ValueError(message)
        result.add(row["revid"])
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
        or "continue" in value
        or not isinstance(value.get("query"), dict)
    ):
        message = "The revision content query returned no complete result."
        raise ValueError(message)
    query = value["query"]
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
            or not isinstance(page.get("revisions"), list)
            or not page["revisions"]
        ):
            message = "The revision content page identity is malformed."
            raise ValueError(message)
        for revision in page["revisions"]:
            if (
                not isinstance(revision, dict)
                or not _positive_identifier(revision.get("revid"))
                or revision["revid"] in result
                or revision["revid"] not in requested
            ):
                message = "Revision results have inconsistent identities."
                raise ValueError(message)
            identifier = revision["revid"]
            content, hidden = _revision_content(page, revision)
            result[identifier] = content
            if hidden:
                unavailable.add(identifier)
    if result.keys() != set(requested):
        message = "The revision content query omitted or added identities."
        raise ValueError(message)
    ordered = {identifier: result[identifier] for identifier in requested}
    return ordered, unavailable


class _RejectRedirects(urllib.request.HTTPRedirectHandler):
    """Keep revision verification on the configured wiki host."""

    def redirect_request(self, *_args: object, **_kwargs: object) -> None:
        """Leave redirects as HTTP errors."""


def _rest_revision_response(site: BaseSite, revision_id: int) -> object:
    """Read one bounded revision source outside Pywikibot's Action API.

    Pywikibot's revision methods use the Action API, which can normalize
    historical content. MediaWiki's REST endpoint exposes the source
    independently of that API's response formatting.

    Returns:
        The decoded REST response for the exact revision.

    Raises:
        ValueError: The origin, status, size, or JSON is invalid.
        HTTPError: The REST endpoint returned a redirect or other error.
    """
    path = f"{site.scriptpath()}/rest.php/v1/revision/{revision_id}"
    url = site.base_url(path, protocol="https")
    origin = urlsplit(url)
    if origin.scheme != "https" or origin.netloc != site.ssl_hostname():
        message = "The revision source must use the configured HTTPS wiki."
        raise ValueError(message)
    request = urllib.request.Request(  # ruff: ignore[suspicious-url-open-usage] - Checked wiki HTTPS origin.
        url,
        headers={"Accept": "application/json", "User-Agent": USER_AGENT},
    )
    opener = urllib.request.build_opener(_RejectRedirects)
    try:
        with opener.open(request, timeout=15) as response:
            if response.status != HTTPStatus.OK:
                message = "The revision source returned an incomplete result."
                raise ValueError(message)
            payload = response.read(_REST_RESPONSE_LIMIT + 1)
    except urllib.error.HTTPError as error:
        error.close()
        raise
    if len(payload) > _REST_RESPONSE_LIMIT:
        message = "The revision source exceeds its size bound."
        raise ValueError(message)
    return json.loads(payload)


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
        or value["id"] != content.revision_id
    ):
        return False
    page = value.get("page")
    return (
        isinstance(page, dict)
        and _positive_identifier(page.get("id"))
        and page["id"] == content.page_id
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


def read_revision_contents(
    site: BaseSite,
    revision_ids: Iterable[int],
    *,
    require_availability: bool = False,
    use_cache: bool = True,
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
    cache = _text_cache(site) if identifiers and use_cache else None
    metadata = (
        _replica_metadata(site, identifiers) if cache is not None else {}
    )
    result = _retained_contents(metadata, cache) if cache is not None else {}
    if isinstance(cache, _ProjectMirror):
        result.update(
            _refresh_mirrored_contents(site, cache, metadata, result)
        )
    pending = [
        identifier for identifier in identifiers if identifier not in result
    ]
    for offset in range(0, len(pending), _REVISION_BATCH_SIZE):
        batch = pending[offset : offset + _REVISION_BATCH_SIZE]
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
            ).submit()
        except APIError as error:
            message = "The revision content query failed."
            raise ValueError(message) from error
        contents, unavailable = _revision_response(response, batch)
        if require_availability and any(
            content is None and identifier not in unavailable
            for identifier, content in contents.items()
        ):
            message = "The API omitted wikitext without confirming absence."
            raise ValueError(message)
        for identifier, content in contents.items():
            selected = content
            if selected is not None:
                selected = verify_revision_content(site, selected)
                selected = replace(selected, read_started_ns=started)
                if cache is not None:
                    selected = _retain_content(cache, selected)
            elif cache is not None and identifier in unavailable:
                cache.unavailable(identifier)
            result[identifier] = selected
    return {identifier: result[identifier] for identifier in identifiers}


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
