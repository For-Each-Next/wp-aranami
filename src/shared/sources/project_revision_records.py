"""Acquire exact public MediaWiki revisions anonymously.

Pywikibot's revision loader operates on a single page. The Action API
can load complete multi-slot records for known IDs across pages and
lets the caller verify each result against the expected page owner.
"""

# Invalid external response contracts consistently use ValueError.
# ruff: file-ignore[type-check-without-type-error]

from __future__ import annotations

import hashlib
import re
import urllib.request
from itertools import batched
from time import time_ns
from typing import TYPE_CHECKING
from urllib.parse import urlencode

from shared.identity import USER_AGENT
from shared.sources.revision_transport import revision_json
from shared.sources.revisions import RevisionContent, verify_revision_content
from shared.support.activity import report_activity
from shared.support.timestamps import parse_utc_timestamp

if TYPE_CHECKING:
    from collections.abc import Mapping
    from typing import TypeGuard

    from pywikibot.site import BaseSite

_ENDPOINTS = {
    "enwiki": "https://en.wikipedia.org/w/api.php",
    "zhwiki": "https://zh.wikipedia.org/w/api.php",
}
_METADATA_PROPERTIES = (
    "ids|timestamp|flags|user|userid|comment|size|slotsize|sha1|slotsha1"
    "|contentmodel|roles|tags"
)
_BATCH_SIZE = 50
_MAX_RESPONSE = 32 * 1024 * 1024
_MAX_SLOT_BYTES = 16 * 1024 * 1024
_MAX_IDENTIFIER = (1 << 63) - 1
_MAX_TITLE = 1000
_FIRST_PRINTABLE = 32
_SHA1_BITS = 160
_SHA1_HEX = re.compile(r"[0-9a-fA-F]{40}")
_SHA1_BASE36 = re.compile(r"[0-9a-zA-Z]{31}")
_SLOT_DESCRIPTOR = re.compile(r"[a-zA-Z0-9_.+-]+")


class ProjectRevisionUnavailableError(ValueError):
    """Identify a revision whose slots MediaWiki could not load."""

    def __init__(self, revision_id: int, detail: str = "") -> None:
        """Retain the affected identity for a later retry."""
        self.revision_id = revision_id
        message = (
            f"MediaWiki could not load source for revision {revision_id}."
        )
        super().__init__(f"{message} {detail}".rstrip())


def _request(
    endpoint: str, identifiers: tuple[int, ...], *, content: bool = True
) -> object:
    """Read one bounded, unauthenticated Action API response.

    Returns:
        The decoded MediaWiki response.
    """
    parameters = urlencode({
        "action": "query",
        "prop": "revisions",
        "revids": "|".join(map(str, identifiers)),
        "rvprop": _METADATA_PROPERTIES + ("|content" if content else ""),
        "rvslots": "*",
        "format": "json",
        "formatversion": "2",
        "assert": "anon",
        "maxlag": "5",
    })
    request = urllib.request.Request(  # ruff: ignore[suspicious-url-open-usage] - Fixed Wikimedia HTTPS endpoint.
        f"{endpoint}?{parameters}",
        headers={
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
            "User-Agent": USER_AGENT,
        },
    )
    return revision_json(request, timeout=30, limit=_MAX_RESPONSE)


def _is_number(value: object, *, minimum: int = 0) -> TypeGuard[int]:
    """Check integral MediaWiki IDs and lengths.

    Returns:
        Whether the value is representable in the local signed index.
    """
    return type(value) is int and minimum <= value <= _MAX_IDENTIFIER


def _digest(value: object) -> str | None:
    """Normalize MediaWiki's API or storage representation of a digest.

    Returns:
        Lowercase hexadecimal SHA-1, or none for an empty value.

    Raises:
        ValueError: The value cannot represent a 160-bit digest.
    """
    if isinstance(value, str):
        if not value:
            return None
        if _SHA1_HEX.fullmatch(value):
            return value.lower()
        if _SHA1_BASE36.fullmatch(value):
            digest = int(value, 36)
            if digest.bit_length() <= _SHA1_BITS:
                return f"{digest:040x}"
    message = "A public revision SHA-1 is malformed."
    raise ValueError(message)


def _slot_record(
    site: BaseSite,
    record: dict,
    role: str,
    slot: object,
) -> dict:
    """Verify or redact the source and metadata of one slot.

    Returns:
        Public slot metadata with exact text for a readable slot.

    Raises:
        ValueError: Slot metadata is malformed or the source cannot be
            verified.
        ProjectRevisionUnavailableError: MediaWiki could not load bytes.
    """
    if not isinstance(slot, dict):
        message = "The public revision slot is malformed."
        raise ValueError(message)
    hidden = (
        "text" in record["hidden_fields"]
        or "sha1" in record["hidden_fields"]
        or "texthidden" in slot
        or "sha1hidden" in slot
    )
    if not hidden and ("missing" in slot or "textmissing" in slot):
        raise ProjectRevisionUnavailableError(record["revision_id"])
    model = slot.get("contentmodel")
    content_format = None if hidden else slot.get("contentformat")
    size = slot.get("size")
    origin = slot.get("origin")
    if (
        not _valid_text(model)
        or not _is_number(size)
        or (not hidden and not _valid_text(content_format))
    ):
        message = "The public revision slot metadata is malformed."
        raise ValueError(message)
    if origin is not None and not _is_number(origin, minimum=1):
        message = "The public revision slot origin is invalid."
        raise ValueError(message)
    retained = {
        "model": model,
        "format": content_format,
        "size": size,
        "sha1": None,
        "status": "hidden" if hidden else "available",
    }
    if origin is not None:
        retained["origin"] = origin
    if hidden:
        return retained

    try:
        return retained | _slot_source(site, record, role, slot)
    except ValueError as error:
        raise ProjectRevisionUnavailableError(
            record["revision_id"], str(error)
        ) from error


def _slot_source(site: BaseSite, record: dict, role: str, slot: dict) -> dict:
    """Confirm serialized source against its digest or exact REST body.

    MediaWiki reports the stored slot length and serializes the content
    separately. A historical serialization can differ in length and
    digest. Keep the reported size and index verified bytes.

    Returns:
        Exact source text with its local hash and any reported hash.

    Raises:
        ValueError: The source is incomplete or cannot be verified.
    """
    text = slot.get("content")
    if not isinstance(text, str):
        message = "The API omitted public revision slot content."
        raise ValueError(message)
    payload = text.encode()
    if len(payload) > _MAX_SLOT_BYTES:
        message = "Public revision source is too large."
        raise ValueError(message)
    sha1 = _digest(slot.get("sha1"))
    computed = hashlib.sha1(payload, usedforsecurity=False).hexdigest()
    verified_source = {"text": text, "sha1": computed, "size": len(payload)}
    if sha1 == computed and slot["size"] == len(payload):
        return verified_source
    if role != "main" or slot["contentmodel"] != "wikitext" or sha1 is None:
        message = "Public revision source disagrees with its SHA-1 or size."
        raise ValueError(message)
    if sha1 == computed:
        if slot["size"] != record["size"]:
            message = "The public slot and revision sizes disagree."
            raise ValueError(message)
        return verified_source
    verified = verify_revision_content(
        site,
        RevisionContent(
            record["page_id"],
            record["title"],
            record["revision_id"],
            record["stamp"],
            sha1,
            text,
            record["parent_id"],
        ),
    )
    return {**verified_source, "reported_sha1": verified.reported_sha1}


def _with_retained_text(revision: dict, text: str) -> dict:
    """Supply local bytes only for an exact public wikitext slot.

    Returns:
        A complete source record or the original restricted metadata.

    Raises:
        ValueError: Content retrieval is needed for this revision.
    """
    slots = _source_slots(revision)
    main = slots["main"]
    if len(slots) != 1 or not isinstance(main, dict):
        message = "The slot inventory requires a full source request."
        raise ValueError(message)
    if any(
        flag in revision or flag in main
        for flag in ("texthidden", "sha1hidden")
    ):
        return revision
    if (
        main.get("contentmodel") != "wikitext"
        or main.get("contentformat", "text/x-wiki") != "text/x-wiki"
    ):
        message = "Only wikitext can reuse stored text."
        raise ValueError(message)
    payload = text.encode()
    sha1 = _digest(main.get("sha1"))
    if (
        len(payload) > _MAX_SLOT_BYTES
        or len(payload) != main.get("size")
        or len(payload) != revision.get("size")
        or sha1 != _digest(revision.get("sha1"))
        or sha1 != hashlib.sha1(payload, usedforsecurity=False).hexdigest()
    ):
        message = "Retained bytes do not match the public revision."
        raise ValueError(message)
    slot = {**main, "content": text, "contentformat": "text/x-wiki"}
    return {**revision, "slots": {"main": slot}}


def _valid_text(value: object) -> TypeGuard[str]:
    """Return whether a value is a nonempty source string."""
    return isinstance(value, str) and bool(value)


def _public_attribution(revision: dict, fields: list[str]) -> dict:
    """Decode only attribution fields visible to the public.

    Returns:
        Editor, edit summary, and account type where publicly visible.

    Raises:
        ValueError: Public attribution data is malformed.
    """
    user_visible = "user" not in fields
    comment_visible = "comment" not in fields
    user = revision.get("user") if user_visible else None
    user_id = revision.get("userid") if user_visible else None
    comment = revision.get("comment") if comment_visible else None
    if (
        user_visible and (not isinstance(user, str) or not _is_number(user_id))
    ) or (comment_visible and not isinstance(comment, str)):
        message = "The public revision attribution is malformed."
        raise ValueError(message)
    return {
        "user": user,
        "user_id": user_id,
        "comment": comment,
        "anon": "anon" in revision and user_visible,
        "temp": "temp" in revision and user_visible,
    }


def _source_slots(revision: dict) -> dict:
    """Require the complete inventory advertised by MediaWiki.

    Returns:
        Raw slot records keyed by their public roles.

    Raises:
        ValueError: The announced and returned slots disagree.
        ProjectRevisionUnavailableError: MediaWiki could not load slots.
    """
    if "slotsmissing" in revision:
        raise ProjectRevisionUnavailableError(revision["revid"])
    roles, slots = revision.get("roles"), revision.get("slots")
    if (
        not isinstance(slots, dict)
        or "main" not in slots
        or not isinstance(roles, list)
        or not all(
            isinstance(role, str) and _SLOT_DESCRIPTOR.fullmatch(role)
            for role in roles
        )
    ):
        message = "The source returned malformed revision slots."
        raise ValueError(message)
    if len(roles) != len(slots) or set(roles) != slots.keys():
        message = "The response slots disagree with their advertised roles."
        raise ValueError(message)
    return slots


def _revision_record(
    site: BaseSite,
    page: dict,
    revision: dict,
    observed_ns: int,
) -> dict:
    """Decode one revision and its full slot inventory.

    Returns:
        Public metadata and verified source with independent visibility.

    Raises:
        ValueError: The returned revision metadata is incomplete.
    """
    identifier, parent = revision["revid"], revision.get("parentid")
    size, minor = revision.get("size"), revision.get("minor", False)
    tags = revision.get("tags")
    stamp = parse_utc_timestamp(revision.get("timestamp"))
    if (
        stamp is None
        or parent == identifier
        or (parent is not None and not _is_number(parent))
        or not _is_number(size)
    ):
        message = "The API returned invalid revision metadata."
        raise ValueError(message)
    if (
        type(minor) is not bool
        or not isinstance(tags, list)
        or not all(_valid_text(tag) for tag in tags)
    ):
        message = "The API omitted or returned invalid revision flags."
        raise ValueError(message)
    hidden = [
        field
        for flag, field in (
            ("texthidden", "text"),
            ("sha1hidden", "sha1"),
            ("userhidden", "user"),
            ("commenthidden", "comment"),
        )
        if flag in revision
    ]
    if {"text", "sha1"}.intersection(hidden):
        hidden.extend(
            field for field in ("text", "sha1") if field not in hidden
        )
    retained = {
        "revision_id": identifier,
        "page_id": page["pageid"],
        "namespace": page["ns"],
        "title": page["title"],
        "parent_id": parent,
        "observed_ns": observed_ns,
        **_public_attribution(revision, hidden),
        "size": size,
        "minor": minor,
        "suppressed": "suppressed" in revision,
        "tags": tags,
        "hidden_fields": hidden,
    }
    content = {**retained, "stamp": stamp}
    slots = {
        role: _slot_record(site, content, role, slot)
        for role, slot in _source_slots(revision).items()
    }
    status = slots["main"]["status"]
    sha1 = _digest(revision.get("sha1")) if status == "available" else None
    return {
        **retained,
        "timestamp": stamp.isoformat(),
        "slots": slots,
        "status": status,
        "sha1": sha1,
    }


def _missing_record(identifier: int, page_id: int, observed_ns: int) -> dict:
    """Record the Action API's explicit absence of one revision ID.

    Returns:
        A missing outcome with its requested ID and observation epoch.
    """
    return {
        "revision_id": identifier,
        "page_id": page_id,
        "namespace": None,
        "title": None,
        "timestamp": None,
        "parent_id": None,
        "observed_ns": observed_ns,
        "status": "missing",
        "user": None,
        "user_id": None,
        "comment": None,
        "size": None,
        "minor": None,
        "sha1": None,
        "tags": [],
        "hidden_fields": [],
        "slots": {},
    }


def _missing_records(
    value: object,
    requested: dict[int, int],
    observed_ns: int,
) -> dict[int, dict]:
    """Validate explicit absence reports for the requested revisions.

    Returns:
        Missing outcomes by revision ID.

    Raises:
        ValueError: A missing revision ID is malformed or unexpected.
    """
    if not isinstance(value, dict):
        message = "The API returned a malformed missing revision map."
        raise ValueError(message)
    result = {}
    for key, row in value.items():
        if (
            not isinstance(row, dict)
            or not _is_number(identifier := row.get("revid"), minimum=1)
            or key != str(identifier)
            or identifier not in requested
            or row.get("missing") is not True
        ):
            message = "The API returned an invalid missing revision ID."
            raise ValueError(message)
        result[identifier] = _missing_record(
            identifier, requested[identifier], observed_ns
        )
    return result


def _page_revisions(
    page: dict,
    expected_pages: set[int],
    *,
    partial: bool,
) -> list[dict]:
    """Validate an API page group before inspecting its revisions.

    Returns:
        Raw revision records. Continued pages may have no records yet.

    Raises:
        ValueError: The page or its revision inventory is invalid.
    """
    if "missing" in page or "invalid" in page:
        message = "The public revision query returned an invalid page."
        raise ValueError(message)
    title, page_id = page.get("title"), page.get("pageid")
    if (
        not _is_number(page_id, minimum=1)
        or page_id not in expected_pages
        or not _is_number(page.get("ns"))
        or not _valid_text(title)
    ):
        message = "The public revision response has invalid page metadata."
        raise ValueError(message)
    if len(title) > _MAX_TITLE or any(
        ord(character) < _FIRST_PRINTABLE for character in title
    ):
        message = "The public revision response has an invalid page title."
        raise ValueError(message)
    revisions = page.get("revisions", [])
    if not isinstance(revisions, list) or (not revisions and not partial):
        message = "The API omitted revisions for a selected page."
        raise ValueError(message)
    return revisions


def _response_records(
    response: object,
    requested: dict[int, int],
    observed_ns: int,
) -> tuple[dict[int, dict], dict[int, tuple[dict, dict]]]:
    """Validate one exact Action API response.

    Returns:
        Observations. A continuation may leave IDs pending.

    Raises:
        ValueError: Ownership or coverage differs from the request.
    """
    if not isinstance(response, dict) or "error" in response:
        message = "The public revision query failed."
        raise ValueError(message)
    query = response.get("query")
    if not isinstance(query, dict):
        message = "The API omitted the public revision query result."
        raise ValueError(message)
    continuation = response.get("continue")
    partial = isinstance(continuation, dict) and "rvcontinue" in continuation
    pages = query.get("pages", [])
    if not isinstance(pages, list):
        message = "The public revision query envelope is malformed."
        raise ValueError(message)
    missing = _missing_records(
        query.get("badrevids", {}), requested, observed_ns
    )
    result = {}
    expected_pages = set(requested.values())
    for page in pages:
        if not isinstance(page, dict):
            message = "The public revision page must be a record."
            raise ValueError(message)
        for revision in _page_revisions(page, expected_pages, partial=partial):
            identifier = (
                revision.get("revid") if isinstance(revision, dict) else None
            )
            if (
                not _is_number(identifier, minimum=1)
                or identifier in missing
                or identifier in result
                or requested.get(identifier) != page.get("pageid")
            ):
                message = "The API returned an unexpected revision or owner."
                raise ValueError(message)
            result[identifier] = (page, revision)
    if len(missing) + len(result) != len(requested) and (
        not partial or not (missing or result)
    ):
        message = "The API omitted requested public revision IDs."
        raise ValueError(message)
    return missing, result


def _collect(
    site: BaseSite,
    requested: dict[int, int],
    retained: Mapping[int, str] | None,
    deferred: set[int] | None,
) -> dict[int, dict]:
    """Resolve exact observations while retaining partial successes.

    Returns:
        Verified records and explicit hidden or missing outcomes.

    Raises:
        ValueError: The API returned invalid or unverifiable data.
    """
    wiki = site.dbName()
    result = {}
    for chunk in batched(requested, _BATCH_SIZE, strict=False):
        pending = {identifier: requested[identifier] for identifier in chunk}
        while pending:
            identifiers = tuple(pending)
            report_activity(
                "mediawiki",
                "revision_text",
                wiki=wiki,
                references=[
                    ("revision", identifier) for identifier in identifiers
                ],
            )
            observed_ns = time_ns()
            endpoint = _ENDPOINTS[wiki]
            response = (
                _request(endpoint, identifiers)
                if retained is None
                else _request(endpoint, identifiers, content=False)
            )
            missing, records = _response_records(
                response, pending, observed_ns
            )
            result.update(missing)
            for identifier in missing:
                del pending[identifier]
            for identifier, (page, revision) in records.items():
                del pending[identifier]
                try:
                    raw = (
                        _with_retained_text(revision, retained[identifier])
                        if retained is not None
                        else revision
                    )
                    result[identifier] = _revision_record(
                        site, page, raw, observed_ns
                    )
                except ValueError as error:
                    if retained is not None:
                        continue
                    if deferred is None or not isinstance(
                        error, ProjectRevisionUnavailableError
                    ):
                        raise
                    deferred.add(identifier)
    return result


def read_project_revision_records(
    site: BaseSite,
    requested: Mapping[int, int],
    *,
    retained: Mapping[int, str] | None = None,
    deferred: set[int] | None = None,
) -> dict[int, dict]:
    """Read exact public revisions by ID and expected page owner.

    Args:
        site: Wiki identity for the anonymous read.
        requested: Exact revision IDs mapped to their expected page IDs.
        retained: Candidate local text to check against slot metadata.
        deferred: Optional destination for unverified IDs to retry.

    Returns:
        Records in request order, with explicit unavailable states.
        Empty public slot text is retained.

    Raises:
        ValueError: IDs, ownership, or content is invalid or incomplete.
            A ProjectRevisionUnavailableError identifies a load failure.
    """
    if not all(
        _is_number(identifier, minimum=1) and _is_number(page_id, minimum=1)
        for identifier, page_id in requested.items()
    ):
        message = "Project revisions require positive revision and page IDs."
        raise ValueError(message)
    if not requested:
        return {}
    wiki = site.dbName()
    if wiki not in _ENDPOINTS:
        message = "This wiki has no public project revision endpoint."
        raise ValueError(message)
    candidates = {
        identifier: page_id
        for identifier, page_id in requested.items()
        if retained is not None and isinstance(retained.get(identifier), str)
    }
    result = (
        _collect(site, candidates, retained, deferred) if candidates else {}
    )
    remaining = {
        identifier: page_id
        for identifier, page_id in requested.items()
        if identifier not in result
    }
    if remaining:
        result.update(_collect(site, remaining, None, deferred))
    return {
        identifier: result[identifier]
        for identifier in requested
        if identifier in result
    }
