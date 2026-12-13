"""Verify the read-only Page Previews summary adapter offline."""

# Protocol constants are literal regression assertions.
# ruff: file-ignore[pytest-unittest-raises-assertion, magic-value-comparison]

from __future__ import annotations

import gzip
import json
from email.message import Message
from functools import partial
from http import HTTPStatus
from io import BytesIO
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from urllib.parse import unquote

from shared.sources.summaries import fetch_summary
from shared.support.retries import RetryLaterError, retry_delay

_fetch = partial(fetch_summary, page_id=123, revision_id=456)


class TestArticleSummarySource(TestCase):
    """Distinguish text, absent leads, and failed observations."""

    def setUp(self) -> None:
        """Supply detached JSON without making network requests."""
        self.payload: dict[str, object] = {
            "type": "standard",
            "title": "麻枝准",
            "pageid": 123,
            "revision": "456",
            "namespace": {"id": 0},
            "extract": "麻枝准是一名创作者。第二句。",
            "extract_html": "<p>Never render downloaded HTML.</p>",
        }
        self.response = Mock(headers={})
        self.response.read.side_effect = lambda _limit: json.dumps(
            self.payload,
        ).encode()
        request = patch("shared.sources.summaries.urllib.request.urlopen")
        self.open = request.start()
        self.addCleanup(request.stop)
        self.open.return_value.__enter__.return_value = self.response

    def test_reads_plain_text_with_encoded_title_and_timeout(self) -> None:
        """Use bounded bytes, a fixed HTTPS origin, and one attempt."""
        assert _fetch("麻枝准 / A?#") == self.payload["extract"]
        request = self.open.call_args.args[0]
        assert unquote(request.full_url).endswith("/麻枝准 / A?#")
        assert "%20" in request.full_url
        assert "%2F" in request.full_url
        assert "%3F%23" in request.full_url
        assert request.headers["Accept"] == "application/json"
        assert request.headers["Accept-language"] == "zh"
        assert request.headers["User-agent"].startswith("Aranami/")
        self.open.assert_called_once()
        assert self.open.call_args.kwargs == {"timeout": 5}
        self.response.read.assert_called_once_with(131073)

    def test_distinguishes_missing_pages_from_empty_extracts(self) -> None:
        """Keep missing selected pages eligible for a later retry."""
        self.open.side_effect = HTTPError(
            "https://example.invalid",
            404,
            "Missing",
            Message(),
            None,
        )
        with self.assertRaises(HTTPError):
            _fetch("Missing")
        self.open.side_effect = None
        for changes in (
            {"extract": " "},
            {"type": "no-extract", "extract": None},
        ):
            with self.subTest(changes=changes):
                self.payload.update(changes)
                assert _fetch("Game") is None

    def test_generic_chinese_preserves_original_mixed_script_text(
        self,
    ) -> None:
        """Request original text without converting either script."""
        self.payload["extract"] = "原文游戏與音樂。保持原样。"
        assert _fetch("Game") == "原文游戏與音樂。保持原样。"
        assert self.open.call_args.args[0].headers["Accept-language"] == "zh"

    def test_transport_errors_propagate_without_retries(self) -> None:
        """Let the runtime retain old text on transient errors."""
        for error in (
            HTTPError(
                "https://example.invalid",
                HTTPStatus.BAD_GATEWAY,
                "Unavailable",
                Message(),
                None,
            ),
            URLError("offline"),
        ):
            with self.subTest(error=error):
                self.open.reset_mock()
                self.open.side_effect = error
                with self.assertRaises(URLError):
                    _fetch("Game")
                self.open.assert_called_once()

    def test_rejects_oversized_or_malformed_responses(self) -> None:
        """Reject incomplete metadata and invalid extracts."""
        payload = self.payload.copy()
        for changes in (
            {"pageid": True},
            {"pageid": 0},
            {"namespace": None},
            {"type": "error"},
            {"extract": []},
            {"pageid": 124},
            {"namespace": {"id": 14}},
            {"revision": "457"},
            {"revision": None},
            {"revision": True},
        ):
            with self.subTest(changes=changes):
                self.payload = {**payload, **changes}
                with self.assertRaises((ValueError, TypeError)):
                    _fetch("Game")
        self.response.read.side_effect = None
        self.response.read.return_value = b"x" * 131073
        with self.assertRaises(ValueError):
            _fetch("Game")

    def test_invalid_titles_make_no_request(self) -> None:
        """Reject empty titles and controls before transport."""
        for title in ("", " ", "Bad\nTitle"):
            with self.assertRaises(ValueError):
                _fetch(title)
        self.open.assert_not_called()

    def test_apostrophes_spaces_and_requested_script_are_preserved(
        self,
    ) -> None:
        """Preserve literal spaces and request traditional text."""
        _fetch("Let's Go!陰陽師", variant="zh-hant")
        request = self.open.call_args.args[0]
        assert "Let%27s%20Go%21" in request.full_url
        assert request.headers["Accept-language"] == "zh-hant"
        self.open.reset_mock()
        with self.assertRaises(ValueError):
            _fetch("Game", variant="en")
        self.open.assert_not_called()

    def test_gzip_identity_and_control_limits(self) -> None:
        """Check the revision before exposing a compressed extract."""
        self.response.headers = {"Content-Encoding": "gzip"}
        self.open.return_value.__enter__.return_value = self.response
        content = gzip.compress(json.dumps(self.payload).encode())
        self.response.read.side_effect = BytesIO(content).read
        assert _fetch("Game") == self.payload["extract"]
        self.response.read.side_effect = BytesIO(
            gzip.compress(b"z" * 131073)
        ).read
        with self.assertRaises(ValueError):
            _fetch("Game")

    def test_throttle_defers_without_more_transport(self) -> None:
        """Honor Retry-After and the default backoff on overload."""
        for status in (
            HTTPStatus.TOO_MANY_REQUESTS,
            HTTPStatus.SERVICE_UNAVAILABLE,
        ):
            self.open.reset_mock()
            headers = Message()
            headers["Retry-After"] = "1800"
            self.open.side_effect = HTTPError(
                "https://example.invalid",
                status,
                "Retry later",
                headers,
                None,
            )
            with self.assertRaises(RetryLaterError) as result:
                _fetch("Game")
            assert result.exception.retry_at > 0
            self.open.assert_called_once()
        assert retry_delay("1800", 0) == 1800
        assert retry_delay("invalid", 1) == 10
        assert retry_delay("Sun, 06 Nov 1994 08:49:37 GMT", 0) == 5

    def test_invalid_identities_never_make_requests(self) -> None:
        """Require integer page and revision identities."""
        for page, revision in ((0, 10), (1, -7), (1, True), (False, 10)):
            with self.assertRaises(ValueError):
                fetch_summary("Game", page_id=page, revision_id=revision)
        self.open.assert_not_called()
