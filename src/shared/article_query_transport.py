"""Dispatch bounded Article List requests to an isolated worker."""

from __future__ import annotations

import json
import logging
import os
import subprocess  # ruff: ignore[suspicious-subprocess-import] - Fixed worker.
import sys
from collections import OrderedDict
from hashlib import sha256
from time import monotonic
from typing import TYPE_CHECKING

from shared.support.timestamps import parse_utc_timestamp
from shared.toolforge.state import QUERY_SERVICE_PATH

if TYPE_CHECKING:
    from pathlib import Path

MAX_REQUEST_BYTES = 512 * 1024
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_COHORT = 30_000
QUERY_TIMEOUT = 30
_MAX_CACHE_AGE = 60
_MAX_CACHE_BYTES = 8 * 1024 * 1024
_MAX_CACHE_ENTRIES = 32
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


class ArticleQueryResults:
    """Reuse worker responses under the caller's admission lock."""

    def __init__(self) -> None:
        """Start an empty cache for one web backend."""
        self._entries: OrderedDict[_CacheKey, tuple[float, bytes]] = (
            OrderedDict()
        )
        self._bytes = 0

    def read(
        self,
        expression: str,
        ids: list[int] | None,
        *,
        redirects: bool,
        variants: bool,
        directory: tuple = (),
    ) -> dict:
        """Resolve one preview or candidate cohort within its freshness.

        Args:
            expression: Exact expression, including preview offsets.
            ids: Filtered candidate IDs or none for advisory checks.
            redirects: Follow redirects when resolving references.
            variants: Resolve verified Chinese script alternatives.
            directory: The saved preset and directory resource identity.

        Returns:
            Title checks or matching IDs and coverage for this read.

        Raises:
            OSError: The request, worker or response failed.
        """
        body = json.dumps({
            "expression": expression,
            "ids": ids,
            "redirects": redirects,
            "variants": variants,
        }).encode()
        if len(body) > MAX_REQUEST_BYTES:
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
