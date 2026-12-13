"""Serialize public revision reads and honor upstream throttling."""

from __future__ import annotations

import gzip
import json
import urllib.error
import urllib.request
from http import HTTPStatus
from threading import Lock
from time import sleep
from typing import TYPE_CHECKING

from shared.support.retries import retry_delay

if TYPE_CHECKING:
    from urllib.request import Request

_PUBLIC_READ = Lock()
_ATTEMPTS = 3
_RETRY_STATUSES = {
    HTTPStatus.TOO_MANY_REQUESTS,
    HTTPStatus.BAD_GATEWAY,
    HTTPStatus.SERVICE_UNAVAILABLE,
    HTTPStatus.GATEWAY_TIMEOUT,
}


class _RejectRedirects(urllib.request.HTTPRedirectHandler):
    """Keep requests on the configured Wikimedia HTTPS origin."""

    def redirect_request(self, *_args: object, **_kwargs: object) -> None:
        """Return the redirect as an HTTP error."""


def _response(
    opener: urllib.request.OpenerDirector,
    request: Request,
    timeout: int,
    limit: int,
) -> tuple[object, str | None]:
    """Decode bounded JSON after decompression.

    Returns:
        Response value and any server-requested delay.

    Raises:
        ValueError: The status or payload size is invalid.
    """
    with opener.open(request, timeout=timeout) as response:
        if response.status != HTTPStatus.OK:
            message = "The public revision request returned an HTTP error."
            raise ValueError(message)
        if response.headers.get("Content-Encoding") == "gzip":
            with gzip.GzipFile(fileobj=response) as decoded:
                payload = decoded.read(limit + 1)
        else:
            payload = response.read(limit + 1)
        retry = response.headers.get("Retry-After")
    if len(payload) > limit:
        message = "The public revision response exceeds its byte limit."
        raise ValueError(message)
    return json.loads(payload), retry


def revision_json(request: Request, *, timeout: int, limit: int) -> object:
    """Fetch one public revision response with bounded retry attempts.

    Both Action API lag errors and HTTP throttles can supply a delay.
    Sleep under the same lock before admitting another public read.

    Returns:
        Decoded response for validation by the calling endpoint.

    Raises:
        HTTPError: HTTP failure or exhausted retries.
        ValueError: MediaWiki keeps asking the client to back off.
    """
    opener = urllib.request.build_opener(_RejectRedirects)
    with _PUBLIC_READ:
        for attempt in range(_ATTEMPTS):
            try:
                value, retry = _response(opener, request, timeout, limit)
            except urllib.error.HTTPError as error:
                error.close()
                if error.code not in _RETRY_STATUSES:
                    raise
                sleep(
                    retry_delay(
                        (error.headers or {}).get("Retry-After"), attempt
                    )
                )
                if attempt == _ATTEMPTS - 1:
                    raise
                continue
            failure = value.get("error") if isinstance(value, dict) else None
            if not isinstance(failure, dict) or failure.get("code") not in {
                "maxlag",
                "ratelimited",
            }:
                return value
            sleep(retry_delay(retry, attempt))
    message = "MediaWiki deferred public revision reads."
    raise ValueError(message)
