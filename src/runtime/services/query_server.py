"""Evaluate Article List joins and support the preceding query job."""

from __future__ import annotations

import hmac
import json
import os
import resource
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import override

from data.articles.article_query import ArticleQuery, QueryOptions
from data.runtime.logs import open_run_log
from shared.article_query import parse
from shared.article_query_transport import (
    COHORT_LIMITS,
    MAX_REQUEST_BYTES,
    MAX_RESPONSE_BYTES,
    REQUEST_BYTE_LIMITS,
    decode_metadata,
    run_query_worker,
)
from tasks.articles.article_query import live_index

_FIELDS = {"expression", "ids", "redirects", "variants"}
_MAX_WORKER_REQUEST_BYTES = max(REQUEST_BYTE_LIMITS.values())
_MAX_ID = 2**63 - 1
_READ_TIMEOUT = 4
_QUERY_PATH = "/query"
_QUERY_PORT = 8081
_SECRET_BYTES = 32


def _query_token() -> str:
    """Derive the token used by the former query job.

    Returns:
        The token derived from the deployment's shared secret.

    Raises:
        ValueError: The secret is missing or invalid.
    """
    secret = bytes.fromhex(os.environ.get("ARANAMI_REDIS_SECRET", ""))
    if len(secret) != _SECRET_BYTES:
        message = "The legacy query job requires the tool secret."
        raise ValueError(message)
    return hmac.digest(secret, b"aranami/article-query/v1", "sha256").hex()


def evaluate(value: dict) -> dict:
    """Resolve one request and return its bounded result in memory.

    Returns:
        Advisory checks or matching article IDs and cross-wiki titles.

    Raises:
        ValueError: The request is invalid or exceeds a limit.
    """
    if (
        not isinstance(value, dict)
        or value.keys() - {"metadata", "subject_site"} != _FIELDS
    ):
        message = "Invalid Article List request."
        raise ValueError(message)
    ids = value["ids"]
    subject_site = value.get("subject_site", "zh")
    if not isinstance(subject_site, str) or subject_site not in COHORT_LIMITS:
        message = "Invalid Article List subject site."
        raise ValueError(message)
    valid_ids = ids is None or (
        isinstance(ids, list)
        and len(ids) <= COHORT_LIMITS[subject_site]
        and all(type(page) is int and 0 < page <= _MAX_ID for page in ids)
        and len(set(ids)) == len(ids)
    )
    if not (
        valid_ids
        and isinstance(value["expression"], str)
        and type(value["redirects"]) is bool
        and type(value["variants"]) is bool
        and ("metadata" not in value or ids is not None)
    ):
        message = "Invalid Article List request."
        raise ValueError(message)
    tree = parse(value["expression"], subject_site=subject_site)
    metadata = (
        decode_metadata(tree, ids, value.get("metadata", {}))
        if ids is not None
        else None
    )
    index = live_index(tree, ids, subject_site=subject_site)
    query = ArticleQuery(
        tree,
        index,
        QueryOptions(redirects=value["redirects"], variants=value["variants"]),
        metadata=metadata,
        subject_site=subject_site,
    )
    details = {"generation": None, "observed_at": index.observed_at}
    if ids is None:
        return {**details, "checks": query.preview()}
    selected, unknown = query.select(ids)
    return {
        **details,
        "matches": sorted(selected),
        "unknown": unknown,
        "counterparts": query.counterparts(sorted(selected)),
    }


def _child() -> None:
    """Read one bounded request and exit after emitting its response.

    Raises:
        ValueError: The request or response exceeds its byte limit.
    """
    payload = sys.stdin.buffer.read(_MAX_WORKER_REQUEST_BYTES + 1)
    if len(payload) > _MAX_WORKER_REQUEST_BYTES:
        message = "The Article List request exceeds its byte limit."
        raise ValueError(message)
    value = json.loads(payload)
    if len(payload) > MAX_REQUEST_BYTES and (
        not isinstance(value, dict) or value.get("subject_site") != "en"
    ):
        message = "The Article List request exceeds its byte limit."
        raise ValueError(message)
    result = evaluate(value)
    body = json.dumps(
        result,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode()
    if len(body) > MAX_RESPONSE_BYTES:
        message = "The Article List response exceeds its byte limit."
        raise ValueError(message)
    observed = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    peak = observed * 1024 if sys.platform == "linux" else observed
    sys.stdout.buffer.write(f"{peak}\n".encode() + body)


class _Handler(BaseHTTPRequestHandler):
    """Accept one authenticated local request at a time."""

    @override
    def setup(self) -> None:
        """Bound the time spent reading from the internal caller."""
        self.request.settimeout(_READ_TIMEOUT)
        super().setup()

    @override
    def log_message(self, _format: str, *_args: object) -> None:
        """Suppress per-request access logs."""

    def _reply(self, status: HTTPStatus, body: bytes = b"") -> None:
        """Send a transient JSON response with a bounded byte count."""
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        """Expose only the internal listener readiness check."""
        self._reply(
            HTTPStatus.OK if self.path == "/healthz" else HTTPStatus.NOT_FOUND,
        )

    def do_POST(self) -> None:
        """Authenticate and run one query under its worker deadline."""
        if self.path != _QUERY_PATH:
            self._reply(HTTPStatus.NOT_FOUND)
            return
        proof = self.headers.get("Authorization", "").encode()
        expected = f"Bearer {_query_token()}".encode()
        if not hmac.compare_digest(proof, expected):
            self._reply(HTTPStatus.FORBIDDEN)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            size = 0
        if not 0 < size <= MAX_REQUEST_BYTES:
            self._reply(HTTPStatus.BAD_REQUEST)
            return
        try:
            body = run_query_worker(self.rfile.read(size))
        except OSError:
            self._reply(HTTPStatus.SERVICE_UNAVAILABLE)
            return
        self._reply(HTTPStatus.OK, body)


def run() -> None:
    """Keep the previous query job available during the cutover."""
    _query_token()
    runtime = Path.cwd()
    selected = runtime / "app"
    source = Path(__file__).resolve().parents[3]
    with open_run_log(), HTTPServer(("", _QUERY_PORT), _Handler) as server:
        server.timeout = 1
        while not selected.is_symlink() or selected.resolve() == source:
            server.handle_request()


if __name__ == "__main__":
    _child()
