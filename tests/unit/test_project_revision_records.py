"""Check exact public revision acquisition with offline API fixtures."""

# Constants represent actual wire values and requested fixture IDs.
# ruff: file-ignore[magic-value-comparison, pytest-unittest-raises-assertion]

from __future__ import annotations

import gzip
import hashlib
import io
import json
from dataclasses import replace
from http import HTTPStatus
from unittest import TestCase
from unittest.mock import Mock, call, patch
from urllib.parse import parse_qs, urlsplit

from shared.sources import project_revision_records as source

_STAMP = "2026-11-03T08:00:00Z"
_EMPTY_BASE36 = "phoiac9h4m842xq45sp7s6u21eteeq1"
_API = "https://zh.wikipedia.org/w/api.php"


def _slot(
    text: str, model: str = "wikitext", fmt: str = "text/x-wiki"
) -> dict:
    """Build a fixture with independently calculated byte metadata.

    Returns:
        One complete Action API slot.
    """
    payload = text.encode()
    return {
        "contentmodel": model,
        "contentformat": fmt,
        "content": text,
        "sha1": hashlib.sha1(payload, usedforsecurity=False).hexdigest(),
        "size": len(payload),
    }


def _revision(identifier: int, text: str = "遊戲") -> dict:
    """Build one public single-slot revision response.

    Returns:
        Complete raw metadata and the wikitext slot.
    """
    slot = _slot(text)
    return {
        "revid": identifier,
        "parentid": 0,
        "timestamp": _STAMP,
        "minor": False,
        "user": "Editor",
        "userid": 17,
        "comment": "",
        "size": slot["size"],
        "sha1": slot["sha1"],
        "tags": ["mw-new-redirect"],
        "roles": ["main"],
        "slots": {"main": slot},
    }


def _page(page_id: int, *revisions: dict, namespace: int = 1) -> dict:
    """Group related source revisions in their page envelope.

    Returns:
        One found page result at the chosen namespace.
    """
    return {
        "pageid": page_id,
        "ns": namespace,
        "title": "Talk:Game" if namespace else "Game",
        "revisions": list(revisions),
    }


def _response(*pages: dict) -> dict:
    """Wrap exact revision results in the public Action API envelope.

    Returns:
        One completed formatversion 2 query response.
    """
    return {"batchcomplete": True, "query": {"pages": list(pages)}}


class TestProjectRevisionRecords(TestCase):
    """Preserve public source and independently redacted fields."""

    def setUp(self) -> None:
        """Bind public API fixtures without calling Wiki Replicas."""
        self.site = Mock()
        self.site.dbName.return_value = "zhwiki"
        request = patch.object(source, "_request")
        self.request = request.start()
        self.addCleanup(request.stop)

    def test_public_multi_slot_metadata_and_exact_bytes(self) -> None:
        """Preserve non-wikitext, empty source, flags, and lengths."""
        first = _revision(2)
        primary = first["slots"]["main"]
        secondary = _slot('{"遊戲": "Game"}\n', "json", "application/json")
        secondary["origin"] = 1
        first["roles"].append("auxiliary")
        first["slots"]["auxiliary"] = secondary
        first["size"] += secondary["size"]
        first["temp"] = True
        first["minor"] = True
        second = _revision(1, "")
        second["user"] = "192.0.2.1"
        second["userid"] = 0
        second["anon"] = True
        second["sha1"] = _EMPTY_BASE36
        second["slots"]["main"]["sha1"] = _EMPTY_BASE36
        self.request.return_value = _response(
            _page(42, first),
            _page(11, second, namespace=0),
        )

        with patch.object(source, "time_ns", return_value=12345):
            records = source.read_project_revision_records(
                self.site, {1: 11, 2: 42}
            )

        assert list(records) == [1, 2]
        assert records[1]["sha1"] == _slot("")["sha1"]
        assert (
            records[1]["slots"]["main"]["text"]
            == second["slots"]["main"]["content"]
        )
        assert records[1]["status"] == "available"
        assert records[1]["user_id"] == 0
        assert records[1]["anon"] is True
        assert records[1]["namespace"] == 0
        assert records[1]["observed_ns"] == 12345
        assert records[2]["page_id"] == 42
        assert records[2]["title"] == "Talk:Game"
        assert records[2]["timestamp"] == "2026-11-03T08:00:00+00:00"
        assert records[2]["parent_id"] == 0
        assert records[2]["minor"]
        assert records[2]["temp"]
        assert records[2]["comment"] == first["comment"]
        assert records[2]["tags"] == ["mw-new-redirect"]
        assert records[2]["size"] == primary["size"] + secondary["size"]
        assert records[2]["slots"]["auxiliary"] == {
            "text": secondary["content"],
            "model": "json",
            "format": "application/json",
            "size": secondary["size"],
            "sha1": secondary["sha1"],
            "origin": 1,
            "status": "available",
        }

    def test_hidden_fields_ignore_even_supplied_private_values(self) -> None:
        """Remove restricted fields even when the API sends them."""
        hidden = _revision(1)
        hidden["texthidden"] = True
        hidden["userhidden"] = True
        hidden["commenthidden"] = True
        hidden["suppressed"] = True
        hidden["anon"] = True
        hidden["temp"] = True
        visible = _revision(2)
        visible["commenthidden"] = True
        role_only = _revision(3)
        role_only["slots"]["main"]["sha1hidden"] = True
        self.request.return_value = _response(
            _page(42, hidden, visible, role_only)
        )

        records = source.read_project_revision_records(
            self.site, {1: 42, 2: 42, 3: 42}
        )

        assert records[1]["status"] == "hidden"
        assert records[1]["user"] is None
        assert records[1]["user_id"] is None
        assert records[1]["comment"] is None
        assert not records[1]["anon"]
        assert not records[1]["temp"]
        assert records[1]["suppressed"]
        assert set(records[1]["hidden_fields"]) == {
            "text",
            "sha1",
            "user",
            "comment",
        }
        assert records[1]["sha1"] is None
        assert records[1]["slots"]["main"] == {
            "model": "wikitext",
            "format": None,
            "size": hidden["size"],
            "sha1": None,
            "status": "hidden",
        }
        assert records[2]["status"] == "available"
        assert records[2]["slots"]["main"]["text"] == "遊戲"
        assert records[2]["user"] == "Editor"
        assert records[2]["comment"] is None
        assert records[2]["hidden_fields"] == ["comment"]
        assert records[3]["status"] == "hidden"
        assert records[3]["sha1"] is None

    def test_secondary_restriction_preserves_public_main_slot(self) -> None:
        """Keep public source when a separate slot is hidden."""
        revision = _revision(1)
        revision["roles"].append("auxiliary")
        revision["slots"]["auxiliary"] = {
            **_slot("secret"),
            "texthidden": True,
        }
        self.request.return_value = _response(_page(42, revision))

        record = source.read_project_revision_records(self.site, {1: 42})[1]

        assert record["status"] == "available"
        assert record["slots"]["main"]["text"] == "遊戲"
        assert record["slots"]["auxiliary"]["status"] == "hidden"
        assert "text" not in record["slots"]["auxiliary"]
        assert record["slots"]["auxiliary"]["sha1"] is None

    def test_main_slot_restriction_keeps_a_public_secondary_slot(self) -> None:
        """Distinguish slot hiding from revision-wide hiding."""
        revision = _revision(1)
        revision["slots"]["main"]["texthidden"] = True
        revision["roles"].append("auxiliary")
        revision["slots"]["auxiliary"] = _slot("public")
        self.request.return_value = _response(_page(42, revision))

        record = source.read_project_revision_records(self.site, {1: 42})[1]

        assert record["status"] == "hidden"
        assert record["hidden_fields"] == []
        assert record["slots"]["main"]["status"] == "hidden"
        assert record["slots"]["auxiliary"]["text"] == "public"

    def test_explicit_absence_differs_from_omitted_ids(self) -> None:
        """Return a tombstone for explicitly missing revisions."""
        self.request.return_value = {
            "query": {"badrevids": {"1": {"revid": 1, "missing": True}}},
        }
        record = source.read_project_revision_records(self.site, {1: 42})[1]

        assert record["status"] == "missing"
        assert record["page_id"] == 42
        assert record["timestamp"] is None
        assert record["slots"] == {}

        with self.assertRaisesRegex(ValueError, "omitted"):
            source.read_project_revision_records(self.site, {1: 42, 2: 42})

    def test_explicit_slot_load_error_is_retryable(self) -> None:
        """Identify the pending source instead of recording deletion."""
        revision = _revision(1)
        revision["slots"]["main"] = {"missing": True}
        self.request.return_value = _response(_page(42, revision))

        with self.assertRaises(
            source.ProjectRevisionUnavailableError
        ) as error:
            source.read_project_revision_records(self.site, {1: 42})

        assert error.exception.revision_id == 1

    def test_partial_responses_retry_only_remaining_ids(self) -> None:
        """Continue a response limited by the API size bound."""
        partial = _response(_page(42, _revision(2)), _page(23))
        partial["continue"] = {"continue": "||", "rvcontinue": "3"}
        self.request.side_effect = [
            partial,
            _response(_page(23, _revision(3))),
        ]

        with patch.object(source, "time_ns", side_effect=[5, 9]):
            records = source.read_project_revision_records(
                self.site, {2: 42, 3: 23}
            )

        assert self.request.call_args_list == [
            call(_API, (2, 3)),
            call(_API, (3,)),
        ]
        assert records[2]["observed_ns"] == 5
        assert records[3]["observed_ns"] == 9

    def test_requests_have_bounded_size_and_record_preflight_time(
        self,
    ) -> None:
        """Limit requests to fifty IDs and get the clock before each."""
        observed = []

        def clock() -> int:
            observed.append("time")
            return 100 + len(observed)

        def answer(_endpoint: str, batch: tuple[int, ...]) -> dict:
            observed.append("request")
            return _response(_page(42, *map(_revision, batch)))

        self.request.side_effect = answer
        requested = dict.fromkeys(range(1, 52), 42)
        with patch.object(source, "time_ns", side_effect=clock):
            records = source.read_project_revision_records(
                self.site, requested
            )

        assert observed == ["time", "request", "time", "request"]
        assert list(records) == list(requested)
        assert self.request.call_args_list == [
            call(_API, tuple(range(1, 51))),
            call(_API, (51,)),
        ]
        assert records[50]["observed_ns"] == 101
        assert records[51]["observed_ns"] == 103

    def test_invalid_owner_identity_and_request_flags(self) -> None:
        """Reject moved, duplicate, and unrequested revisions."""
        for response in (
            _response(_page(43, _revision(1))),
            _response(_page(42, _revision(1), _revision(1))),
            _response(_page(42, _revision(2))),
            {"error": {"code": "maxlag"}},
        ):
            with (
                self.subTest(response=response),
                self.assertRaises(ValueError),
            ):
                self.request.return_value = response
                source.read_project_revision_records(self.site, {1: 42})

        self.request.reset_mock()
        with self.assertRaisesRegex(ValueError, "positive"):
            source.read_project_revision_records(self.site, {True: 42})
        self.request.assert_not_called()

    def test_incomplete_roles_sizes_or_digest_are_rejected(self) -> None:
        """Require announced roles and verifiable source bytes."""
        missing = _revision(1)
        missing["roles"].append("auxiliary")
        nonpublic = _revision(1)
        del nonpublic["user"]
        bad_size = _revision(1)
        bad_size["slots"]["main"]["size"] = len("遊戲")
        bad_hash = _revision(1)
        bad_hash["slots"]["main"]["sha1"] = "z" * 31
        false_content = _revision(1)
        del false_content["slots"]["main"]["content"]
        for revision in (
            missing,
            nonpublic,
            bad_size,
            bad_hash,
            false_content,
        ):
            with (
                self.subTest(revision=revision),
                self.assertRaises(ValueError),
            ):
                self.request.return_value = _response(_page(42, revision))
                source.read_project_revision_records(self.site, {1: 42})

    def test_historical_wikitext_digest_drift_requires_rest_confirmation(
        self,
    ) -> None:
        """Preserve digest drift after independent confirmation."""
        revision = _revision(1)
        original = revision["slots"]["main"]["sha1"]
        reported = "a" * 40
        revision["slots"]["main"]["sha1"] = reported
        self.request.return_value = _response(_page(42, revision))
        with patch.object(source, "verify_revision_content") as verify:
            verify.side_effect = lambda _site, content: replace(
                content, sha1=original, reported_sha1=reported
            )
            record = source.read_project_revision_records(self.site, {1: 42})[
                1
            ]
            assert verify.call_args.args[1].sha1 == reported
            assert verify.call_args.args[1].revision_id == 1
            verify.side_effect = ValueError("Unconfirmed source.")
            with self.assertRaisesRegex(ValueError, "Unconfirmed"):
                source.read_project_revision_records(self.site, {1: 42})

        assert record["slots"]["main"]["sha1"] == original
        assert record["slots"]["main"]["reported_sha1"] == reported
        assert record["sha1"] == original


class TestProjectRevisionTransport(TestCase):
    """Exercise the fixed anonymous HTTP transport."""

    @staticmethod
    def test_public_api_transport_uses_maxlag_and_all_slots() -> None:
        """Use anonymous assertions and the project user agent."""
        site = Mock()
        site.dbName.return_value = "zhwiki"
        payload = json.dumps(_response(_page(42, _revision(1)))).encode()
        response = io.BytesIO(gzip.compress(payload, mtime=0))
        response.status = HTTPStatus.OK
        response.headers = {"Content-Encoding": "gzip"}

        with patch.object(source.urllib.request, "build_opener") as opener:
            open_url = opener.return_value.open
            open_url.return_value = response
            record = source.read_project_revision_records(site, {1: 42})[1]

        assert record["slots"]["main"]["text"] == "遊戲"
        request = open_url.call_args.args[0]
        url = urlsplit(request.full_url)
        assert (url.scheme, url.netloc, url.path) == (
            "https",
            "zh.wikipedia.org",
            "/w/api.php",
        )
        options = parse_qs(url.query)
        assert options["assert"] == ["anon"]
        assert options["revids"] == ["1"]
        assert options["rvslots"] == ["*"]
        assert options["maxlag"] == ["5"]
        assert set(options["rvprop"][0].split("|")) == {
            "ids",
            "timestamp",
            "flags",
            "user",
            "userid",
            "comment",
            "size",
            "slotsize",
            "sha1",
            "slotsha1",
            "contentmodel",
            "roles",
            "content",
            "tags",
        }
        headers = {key.lower(): value for key, value in request.header_items()}
        assert headers["user-agent"].startswith("Aranami/")
        assert "cookie" not in headers
        assert "authorization" not in headers
        site.simple_request.assert_not_called()
