"""Read revision-verified Chinese Wikipedia Page Previews.

Pywikibot has no Page Content Service summary reader. This adapter
requests one script variant and checks the served page and revision.
Only the plain-text lead can leave the adapter.
"""

from __future__ import annotations

import gzip
import json
import re
import urllib.error
import urllib.request
from http import HTTPStatus
from urllib.parse import quote

from shared.identity import USER_AGENT
from shared.support.retries import RetryLaterError

_API_ROOT = "https://zh.wikipedia.org/api/rest_v1/page/summary/"
_RESPONSE_LIMIT = 128 * 1024


def _read(title: str, variant: str) -> dict[str, object]:
    """Read one bounded response without sleeping inside the worker.

    Returns:
        A decoded JSON value for identity and text validation.

    Raises:
        RetryLaterError: The service requested a delay.
        HTTPError: The service returned another HTTP failure.
        ValueError: The response is oversized or malformed.
        TypeError: The payload lacks the required JSON object.
    """
    request = urllib.request.Request(  # ruff: ignore[suspicious-url-open-usage] - Fixed HTTPS origin and encoded title.
        _API_ROOT + quote(title, safe=""),
        headers={
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
            "Accept-Language": variant,
            "User-Agent": USER_AGENT,
        },
    )
    try:
        stream = urllib.request.urlopen(request, timeout=5)  # ruff: ignore[suspicious-url-open-usage] - Fixed HTTPS origin.
    except urllib.error.HTTPError as error:
        error.close()
        if error.code in {
            HTTPStatus.TOO_MANY_REQUESTS,
            HTTPStatus.SERVICE_UNAVAILABLE,
        }:
            raise RetryLaterError(
                (error.headers or {}).get("Retry-After")
            ) from error
        raise
    with stream as response:
        if response.headers.get("Content-Encoding") == "gzip":
            with gzip.GzipFile(fileobj=response) as decoded:
                content = decoded.read(_RESPONSE_LIMIT + 1)
        else:
            content = response.read(_RESPONSE_LIMIT + 1)
    if len(content) > _RESPONSE_LIMIT:
        message = "The summary response exceeds its size limit."
        raise ValueError(message)
    result = json.loads(content)
    if not isinstance(result, dict):
        message = "The summary response requires a JSON object."
        raise TypeError(message)
    return result


def fetch_summary(
    title: str, *, page_id: int, revision_id: int, variant: str = "zh"
) -> str | None:
    """Fetch one selected article's plain-text introductory paragraph.

    Args:
        title: Canonical Chinese Wikipedia title.
        page_id: Replica page identity.
        revision_id: Required public revision.
        variant: Original, script-specific, or regional Chinese.

    Returns:
        Plain text or none for a verified empty lead.

    Raises:
        ValueError: The title or response identity is invalid.
        TypeError: A response extract is not plain text.
    """
    if not title.strip() or re.search(r"[\x00-\x1f\x7f]", title):
        message = "A summary requires a nonempty article title."
        raise ValueError(message)
    if variant not in {"zh", "zh-hans", "zh-hant", "zh-tw", "zh-hk"}:
        message = "A summary requires a supported Chinese script variant."
        raise ValueError(message)
    if any(
        type(value) is not int or value <= 0
        for value in (page_id, revision_id)
    ):
        message = "A summary requires a selected page and revision."
        raise ValueError(message)
    result = _read(title, variant)
    namespace = result.get("namespace")
    namespace_id = namespace.get("id") if isinstance(namespace, dict) else None
    if (
        result.get("type")  # ruff: ignore[too-many-boolean-expressions]
        not in {"standard", "disambiguation", "no-extract"}
        or type(result.get("pageid")) is not int
        or result["pageid"] != page_id
        or str(result.get("revision")) != str(revision_id)
        or type(namespace_id) is not int
        or namespace_id != 0
    ):
        message = "The summary does not match the selected article revision."
        raise ValueError(message)
    extract = result.get("extract")
    if extract is None and result["type"] == "no-extract":
        return None
    if not isinstance(extract, str):
        message = "The summary response has no plain-text extract."
        raise TypeError(message)
    return extract.strip() or None
