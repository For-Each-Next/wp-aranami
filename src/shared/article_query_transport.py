"""Dispatch bounded Article List requests to an isolated worker."""

from __future__ import annotations

import json
import logging
import os
import subprocess  # ruff: ignore[suspicious-subprocess-import] - Fixed worker.
import sys
from base64 import b64decode, b64encode
from collections import OrderedDict
from hashlib import sha256
from time import monotonic
from typing import TYPE_CHECKING

from shared.article_query import (
    MAX_QUERY_TERMS,
    METADATA_PREDICATES,
    PROJECTS,
    Truth,
    predicates,
)
from shared.support.timestamps import parse_utc_timestamp
from shared.toolforge.state import QUERY_SERVICE_PATH

if TYPE_CHECKING:
    from pathlib import Path

    from shared.article_query import Expression

MAX_REQUEST_BYTES = 512 * 1024
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_COHORT = 30_000
COHORT_LIMITS = {"zh": MAX_COHORT, "en": 100_000}
REQUEST_BYTE_LIMITS = {"zh": MAX_REQUEST_BYTES, "en": 3 * 1024 * 1024}
QUERY_TIMEOUT = 30
_MAX_CACHE_AGE = 60
_MAX_CACHE_BYTES = 8 * 1024 * 1024
_MAX_CACHE_ENTRIES = 32
_INVALID_MASKS = "Invalid Article List metadata masks."
_LOGGER = logging.getLogger(__name__)

type _CacheKey = tuple[tuple, bytes]


def live_queries_enabled(runtime: Path) -> bool:
    """Return whether this website has a live Article List worker."""
    return (
        os.environ.get("ARANAMI_LOCAL_ARTICLE_QUERY") == "1"
        or (runtime / QUERY_SERVICE_PATH).is_file()
    )


def run_query_worker(body: bytes) -> bytes:
    """Run one fixed worker with a deadline and return its JSON bytes.

    Returns:
        The worker's bounded response body.

    Raises:
        OSError: The worker failed, timed out, or returned bad output.
    """
    try:
        result = subprocess.run(
            [sys.executable, "-B", "-m", "runtime.services.query_server"],
            input=body,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=QUERY_TIMEOUT,
        )
        peak, _, content = result.stdout.partition(b"\n")
        peak_bytes = int(peak)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        _LOGGER.warning("Article List worker failed or reached a limit.")
        message = "The Article List service could not complete the query."
        raise OSError(message) from error
    _LOGGER.info("Article List worker peak RSS: %s bytes.", peak_bytes)
    return content


def _pack_mask(ids: list[int], selected: set[int]) -> str:
    """Return a Base64 mask with one bit per submitted article."""
    bits = bytearray((len(ids) + 7) // 8)
    for index, page_id in enumerate(ids):
        if page_id in selected:
            bits[index // 8] |= 1 << (index % 8)
    return b64encode(bits).decode("ascii")


def _unpack_mask(value: object, ids: list[int]) -> set[int]:
    """Read one cohort mask with the exact size and zero padding.

    Returns:
        The article IDs selected by the mask.

    Raises:
        ValueError: The mask is malformed or exceeds the cohort.
    """
    size = (len(ids) + 7) // 8
    if not isinstance(value, str) or len(value) != 4 * ((size + 2) // 3):
        raise ValueError(_INVALID_MASKS)
    bits = b64decode(value, validate=True, canonical=True)
    remaining = len(ids) % 8
    if len(bits) != size or (remaining and bits[-1] >> remaining):
        raise ValueError(_INVALID_MASKS)
    return {
        page_id
        for index, page_id in enumerate(ids)
        if bits[index // 8] & (1 << (index % 8))
    }


def decode_metadata(
    tree: Expression | None,
    ids: list[int],
    value: object,
) -> dict[int, Truth]:
    """Validate the saved observations for this expression and cohort.

    Each offset maps to a positive mask followed by a negative mask.
    Bit zero of the first byte corresponds to the first submitted ID.

    Returns:
        Disjoint truth sets keyed by each metadata term's start.

    Raises:
        ValueError: The term keys or their paired masks are invalid.
    """
    offsets = {
        str(term["start"]): term["start"]
        for term in predicates(tree)
        if term["name"] in METADATA_PREDICATES
    }
    if not isinstance(value, dict) or offsets.keys() != value.keys():
        raise ValueError(_INVALID_MASKS)
    metadata = {}
    for key, offset in offsets.items():
        match value[key]:
            case [positive, negative]:
                yes = _unpack_mask(positive, ids)
                no = _unpack_mask(negative, ids)
                if not yes.isdisjoint(no):
                    raise ValueError(_INVALID_MASKS)
                metadata[offset] = Truth(yes, no)
            case _:
                raise ValueError(_INVALID_MASKS)
    return metadata


class ArticleQueryResults:
    """Reuse worker responses under the caller's admission lock."""

    def __init__(self) -> None:
        """Start an empty cache for one web backend."""
        self._entries: OrderedDict[_CacheKey, tuple[float, bytes]] = (
            OrderedDict()
        )
        self._bytes = 0

    def read(  # ruff: ignore[too-many-arguments] - Preview and directory inputs.
        self,
        expression: str,
        ids: list[int] | None,
        *,
        redirects: bool,
        variants: bool,
        directory: tuple = (),
        metadata: dict[int, Truth] | None = None,
        subject_site: str = "zh",
    ) -> dict:
        """Resolve one preview or candidate cohort within its freshness.

        Args:
            expression: Exact expression, including preview offsets.
            ids: Filtered candidate IDs or none for advisory checks.
            redirects: Follow redirects when resolving references.
            variants: Resolve verified Chinese script alternatives.
            directory: The saved preset and directory resource identity.
            metadata: Directory evidence by metadata predicate start.
            subject_site: The wiki that owns the selected page IDs.

        Returns:
            Title checks or matching IDs and coverage for this read.

        Raises:
            OSError: The request, worker or response failed.
            ValueError: The subject site is unsupported.
        """
        if subject_site not in PROJECTS:
            message = "Invalid Article List subject site."
            raise ValueError(message)
        request = {
            "expression": expression,
            "ids": ids,
            "redirects": redirects,
            "variants": variants,
        }
        if subject_site != "zh":
            request["subject_site"] = subject_site
        if ids is not None and len(ids) > COHORT_LIMITS[subject_site]:
            message = "The Article List request exceeds its cohort limit."
            raise OSError(message)
        if metadata:
            if ids is None or len(metadata) > MAX_QUERY_TERMS:
                raise OSError(_INVALID_MASKS)
            request["metadata"] = {
                str(offset): [
                    _pack_mask(ids, truth.yes),
                    _pack_mask(ids, truth.no),
                ]
                for offset, truth in sorted(metadata.items())
            }
        body = json.dumps(request, separators=(",", ":")).encode()
        if len(body) > REQUEST_BYTE_LIMITS[subject_site]:
            message = "The Article List request exceeds its byte limit."
            raise OSError(message)
        started = monotonic()
        self._expire(started)
        key = (directory, sha256(body).digest())
        if entry := self._entries.get(key):
            self._entries.move_to_end(key)
            return json.loads(entry[1])
        content = run_query_worker(body)
        result = _decode_result(content, expression, ids)
        self._remember(key, started + _MAX_CACHE_AGE, content)
        return result

    def _expire(self, now: float) -> None:
        """Release all results beyond their original deadlines."""
        expired = [
            key
            for key, (deadline, _) in self._entries.items()
            if deadline <= now
        ]
        for key in expired:
            self._bytes -= len(self._entries.pop(key)[1])

    def _remember(
        self,
        key: _CacheKey,
        deadline: float,
        content: bytes,
    ) -> None:
        """Evict least recently used results until the response fits."""
        now = monotonic()
        self._expire(now)
        size = len(content)
        if size > _MAX_CACHE_BYTES or deadline <= now:
            return
        while self._entries and (
            len(self._entries) >= _MAX_CACHE_ENTRIES
            or self._bytes + size > _MAX_CACHE_BYTES
        ):
            self._bytes -= len(self._entries.popitem(last=False)[1][1])
        self._entries[key] = (deadline, content)
        self._bytes += size


def _decode_result(
    content: bytes,
    expression: str,
    ids: list[int] | None,
) -> dict:
    """Validate the response against the worker's exact input scope.

    Returns:
        The observation and the validated read-specific result.

    Raises:
        OSError: The worker response exceeds its bound or is malformed.
    """
    message = "The Article List response is invalid."
    if len(content) > MAX_RESPONSE_BYTES:
        raise OSError(message)
    try:
        result = json.loads(content)
    except (ValueError, RecursionError) as error:
        raise OSError(message) from error
    fields = {"observed_at", "generation"} | (
        {"checks"} if ids is None else {"matches", "unknown", "counterparts"}
    )
    if (
        not isinstance(result, dict)
        or set(result) != fields
        or result["generation"] is not None
        or parse_utc_timestamp(result["observed_at"]) is None
    ):
        raise OSError(message)
    if ids is None:
        checks = result["checks"]
        valid = isinstance(checks, list) and all(
            _valid_check(check, len(expression)) for check in checks
        )
    else:
        valid = _valid_selection(result, ids)
    if not valid:
        raise OSError(message)
    return result


def _valid_check(check: object, length: int) -> bool:
    """Validate one preview status and its source span.

    Returns:
        Whether the check fits the submitted expression.
    """
    match check:
        case {
            "site": "zh" | "en",
            "kind": "cat" | "tl" | "link" | "backlink" | "wp",
            "entered": str(),
            "status": (
                "exists"
                | "missing"
                | "ambiguous"
                | "variant"
                | "redirect"
                | "unverified"
            ),
            "start": int() as start,
            "end": int() as end,
        }:
            suggestions = check.get("suggestions", [])
            return (
                type(start) is type(end) is int
                and 0 <= start < end <= length
                and isinstance(check.get("resolved"), str | None)
                and isinstance(suggestions, list)
                and all(isinstance(value, str) for value in suggestions)
            )
        case _:
            return False


def _valid_selection(result: dict, ids: list[int]) -> bool:
    """Validate the matches, reported coverage and titles.

    Returns:
        Whether the response fits the submitted cohort.
    """
    matches = result["matches"]
    cohort = set(ids)
    if not isinstance(matches, list) or any(
        type(page_id) is not int or page_id not in cohort
        for page_id in matches
    ):
        return False
    selected = {str(page_id) for page_id in matches}
    titles = result["counterparts"]
    unknown = result["unknown"]
    return (
        len(selected) == len(matches)
        and type(unknown) is int
        and 0 <= unknown <= len(cohort) - len(selected)
        and isinstance(titles, dict)
        and all(
            key in selected and isinstance(title, str)
            for key, title in titles.items()
        )
    )
