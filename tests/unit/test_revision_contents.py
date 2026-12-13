"""Verify exact revision content batches without network requests."""

# Fixture counts and unittest exception assertions express API bounds.
# ruff: file-ignore[pytest-unittest-raises-assertion, magic-value-comparison]

from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
from http import HTTPStatus
from unittest import TestCase
from unittest.mock import Mock, patch

from pywikibot.exceptions import APIError

from shared.sources.revisions import (
    RevisionContent,
    read_revision_contents,
    revision_text_cache,
)
from shared.support.activity import activity_observer

_STAMP = "2026-11-03T08:00:00Z"
_WIKI_HOST = "zh.wikipedia.org"


def _revision(identifier: int, text: str = "body") -> dict:
    """Build one complete exact-revision response record.

    Returns:
        Identified main-slot content with its real fixture digest.
    """
    return {
        "revid": identifier,
        "timestamp": _STAMP,
        "sha1": hashlib.sha1(text.encode(), usedforsecurity=False).hexdigest(),
        "slots": {"main": {"content": text}},
    }


def _response(identifiers: list[int]) -> dict:
    """Group selected fixture revisions beneath one owning page.

    Returns:
        A format-version-two query response.
    """
    return {
        "query": {
            "pages": [
                {
                    "pageid": 42,
                    "title": "Talk:Game",
                    "revisions": [_revision(value) for value in identifiers],
                },
            ],
        },
    }


def _rest_source() -> dict:
    """Build the independently visible REST source for revision one.

    Returns:
        The exact REST identity, timestamp, model, and body.
    """
    return {
        "id": 1,
        "page": {"id": 42},
        "timestamp": _STAMP,
        "content_model": "wikitext",
        "source": "body",
    }


class TestRevisionContents(TestCase):  # ruff: ignore[too-many-public-methods]
    """Keep exact contents and unavailable API outcomes explicit."""

    def setUp(self) -> None:
        """Configure a source client without starting requests."""
        self.site = Mock()
        self.site.dbName.return_value = "zhwiki"
        self.site.scriptpath.return_value = "/w"
        self.site.ssl_hostname.return_value = _WIKI_HOST
        self.site.base_url.side_effect = lambda path, **_: (
            f"https://{_WIKI_HOST}{path}"
        )
        opener = patch("shared.sources.revisions.urllib.request.build_opener")
        self.rest_opener = opener.start()
        self.addCleanup(opener.stop)
        self.rest_open = self.rest_opener.return_value.open
        self.rest_response = self.rest_open.return_value.__enter__.return_value
        self.rest_response.status = HTTPStatus.OK

    def test_order_deduplication_and_multiple_pages(self) -> None:
        """Join API page groups by revision ID rather than row order."""
        response = _response([1, 2])
        response["query"]["pages"].append({
            "pageid": 43,
            "title": "Other page",
            "revisions": [_revision(3, "")],
        })
        self.site.simple_request.return_value.submit.return_value = response
        contents = read_revision_contents(self.site, [3, 1, 3, 2])
        assert list(contents) == [3, 1, 2]
        assert contents[3] == RevisionContent(
            43,
            "Other page",
            3,
            dt.datetime(2026, 11, 3, 8, tzinfo=dt.UTC),
            hashlib.sha1(b"", usedforsecurity=False).hexdigest(),
            "",
        )
        assert contents[1].page_id == 42
        assert contents[2].text == "body"
        self.site.simple_request.assert_called_once_with(
            action="query",
            prop="revisions",
            revids=[3, 1, 2],
            rvprop="ids|timestamp|sha1|slotsha1|content",
            rvslots="main",
            formatversion=2,
            maxlag=5,
        )

    def test_main_slot_hash_takes_precedence(self) -> None:
        """Keep the downloaded main slot's digest for verification."""
        response = _response([1, 2])
        revisions = response["query"]["pages"][0]["revisions"]
        expected = revisions[0]["sha1"]
        for revision in revisions:
            revision["slots"]["main"]["sha1"] = expected.upper()
        revisions[0]["sha1"] = "a" * 40
        del revisions[1]["sha1"]
        self.site.simple_request.return_value.submit.return_value = response
        contents = read_revision_contents(self.site, [1, 2])
        assert contents[1].sha1 == expected
        assert contents[2].sha1 == expected
        self.rest_opener.assert_not_called()

    def test_mismatched_hash_requires_independent_exact_source(self) -> None:
        """Keep both digests when the two source bodies agree."""
        response = _response([1])
        revision = response["query"]["pages"][0]["revisions"][0]
        expected = revision["sha1"]
        reported = "a" * 40
        revision["slots"]["main"]["sha1"] = reported
        self.site.simple_request.return_value.submit.return_value = response
        self.rest_response.read.return_value = json.dumps(
            _rest_source(),
        ).encode()

        content = read_revision_contents(self.site, [1])[1]

        assert content.text == "body"
        assert content.sha1 == expected
        assert content.store_fields()["reported_sha1"] == reported
        request = self.rest_open.call_args.args[0]
        assert request.get_method() == "GET"
        assert (
            request.full_url
            == f"https://{_WIKI_HOST}/w/rest.php/v1/revision/1"
        )
        self.rest_open.assert_called_once_with(request, timeout=15)
        self.rest_response.read.assert_called_once_with(16 * 1024 * 1024 + 1)

    def test_deferred_digest_mismatch_is_distinct_from_hidden(self) -> None:
        """Keep verified and hidden neighbors distinct from failures."""
        response = _response([1, 2, 3])
        rows = response["query"]["pages"][0]["revisions"]
        rows[0]["sha1"] = "a" * 40
        rows[2]["texthidden"] = True
        self.site.simple_request.return_value.submit.return_value = response
        self.rest_response.read.return_value = b"{}"
        contents = read_revision_contents(
            self.site,
            [1, 2, 3],
            require_availability=True,
            defer_unverified=True,
        )
        assert list(contents) == [2, 3]
        assert contents[2].text == "body"
        assert contents[3] is None
        self.site.simple_request.assert_called_once()
        self.rest_open.assert_called_once()

    def test_mismatched_hash_rejects_inconsistent_rest_source(self) -> None:
        """Require an identical public wikitext revision from REST."""
        response = _response([1])
        response["query"]["pages"][0]["revisions"][0]["sha1"] = "a" * 40
        self.site.simple_request.return_value.submit.return_value = response
        for change in (
            {"id": 2},
            {"id": True},
            {"page": {"id": 43}},
            {"timestamp": "2026-11-03T08:00:01Z"},
            {"timestamp": "2026-11-03T08:00:00"},
            {"content_model": "text"},
            {"source": "body\n"},
            {"source": None},
            {"suppressed": True},
        ):
            self.rest_response.read.return_value = json.dumps(
                {**_rest_source(), **change},
            ).encode()
            with (
                self.subTest(change=change),
                self.assertRaisesRegex(
                    ValueError,
                    "Unconfirmed source SHA-1 mismatch for revision 1",
                ),
            ):
                read_revision_contents(self.site, [1])

    def test_mismatched_hash_rejects_foreign_origin(self) -> None:
        """Keep the independent request on the selected wiki."""
        response = _response([1])
        response["query"]["pages"][0]["revisions"][0]["sha1"] = "a" * 40
        self.site.simple_request.return_value.submit.return_value = response
        self.site.base_url.side_effect = None
        self.site.base_url.return_value = "https://example.org/revision/1"
        with self.assertRaisesRegex(ValueError, "Unconfirmed source SHA-1"):
            read_revision_contents(self.site, [1])
        self.rest_opener.assert_not_called()

    def test_batches_fifty_and_reports_before_each_request(self) -> None:
        """Bound content queries and observe their real identities."""
        order = []

        def request(**parameters: object) -> Mock:
            """Prepare a deterministic response for the selected IDs.

            Returns:
                A request whose submit records the actual network point.
            """

            def submit() -> dict:
                """Record the request boundary and return its contents.

                Returns:
                    Complete fixture contents for this batch.
                """
                order.append("request")
                return _response(parameters["revids"])

            return Mock(submit=submit)

        self.site.simple_request.side_effect = request
        observer = Mock(side_effect=lambda *_: order.append("activity"))
        with activity_observer(observer):
            contents = read_revision_contents(self.site, range(1, 106))
        assert list(contents) == list(range(1, 106))
        assert [
            len(call.kwargs["revids"])
            for call in self.site.simple_request.call_args_list
        ] == [50, 50, 5]
        assert order == ["activity", "request"] * 3
        first = observer.call_args_list[0].args
        assert first[0] == "source_read"
        assert first[1]["dataset"] == "revision_text"
        assert first[1]["reference_count"] == 50
        assert first[1]["references"] == [
            {"kind": "revision", "value": str(value)} for value in range(1, 17)
        ]

    def test_empty_input_does_not_report_or_request(self) -> None:
        """Keep an empty selection entirely local."""
        observer = Mock()
        with activity_observer(observer):
            assert read_revision_contents(self.site, []) == {}
        observer.assert_not_called()
        self.site.simple_request.assert_not_called()

    def test_invalid_ids_fail_before_any_request(self) -> None:
        """Reject noninteger and nonpositive source identities."""
        for value in (0, -1, True, "1", 1.0, None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                read_revision_contents(self.site, [1, value])
        self.site.simple_request.assert_not_called()

    def test_unavailable_content_never_uses_cached_text(self) -> None:
        """Distinguish hidden and missing content from empty text."""
        response = _response([1, 2, 3, 4])
        revisions = response["query"]["pages"][0]["revisions"]
        revisions[0]["texthidden"] = True
        revisions[1]["slots"]["main"].update(
            sha1=revisions[1]["sha1"],
            sha1hidden=True,
        )
        del revisions[2]["slots"]["main"]["content"]
        del revisions[3]["slots"]["main"]
        response["query"]["badrevids"] = {
            "5": {"revid": 5, "missing": True},
        }
        self.site.simple_request.return_value.submit.return_value = response
        with patch("shared.sources.revisions.RevisionTextCache.get") as cached:
            assert read_revision_contents(self.site, [1, 2, 3, 4, 5]) == {
                1: None,
                2: None,
                3: None,
                4: None,
                5: None,
            }
        cached.assert_not_called()
        self.rest_opener.assert_not_called()

    def test_all_missing_ids_need_no_pages(self) -> None:
        """Accept an explicit unavailable-only API result."""
        self.site.simple_request.return_value.submit.return_value = {
            "query": {"badrevids": {"1": {"revid": 1, "missing": True}}},
        }
        assert read_revision_contents(self.site, [1]) == {1: None}

    def test_strict_read_requires_evidence_for_unavailable_text(self) -> None:
        """An omitted body alone cannot retire saved text."""
        response = _response([1])
        revision = response["query"]["pages"][0]["revisions"][0]
        del revision["slots"]
        self.site.simple_request.return_value.submit.return_value = response
        with self.assertRaisesRegex(ValueError, "without confirming absence"):
            read_revision_contents(self.site, [1], require_availability=True)
        revision["texthidden"] = True
        contents = read_revision_contents(
            self.site,
            [1],
            require_availability=True,
        )
        assert contents == {1: None}

    def test_current_body_reads_can_bypass_parent_archive(self) -> None:
        """A disposable article download must bypass a parent cache."""
        factory = Mock()
        response = _response([1])
        self.site.simple_request.return_value.submit.return_value = response
        with revision_text_cache(None, factory=factory):
            contents = read_revision_contents(self.site, [1], use_cache=False)
        assert contents[1].text == "body"
        factory.assert_not_called()

    def test_timestamp_offsets_keep_the_source_instant(self) -> None:
        """Normalize an explicit offset while retaining the instant."""
        response = _response([1])
        response["query"]["pages"][0]["revisions"][0]["timestamp"] = (
            "2026-11-03T16:00:00+08:00"
        )
        self.site.simple_request.return_value.submit.return_value = response
        assert read_revision_contents(self.site, [1])[1].timestamp == (
            dt.datetime(2026, 11, 3, 8, tzinfo=dt.UTC)
        )

    def test_api_errors_are_explicit_failures(self) -> None:
        """Report API errors without claiming missing content."""
        self.site.simple_request.return_value.submit.side_effect = APIError(
            "badrevids",
            "invalid selection",
        )
        with self.assertRaises(ValueError):
            read_revision_contents(self.site, [1])

    def test_malformed_query_and_identity_results_fail(self) -> None:
        """Reject incomplete or inconsistent revision responses."""
        complete = _response([1])
        malformed = [
            {"error": {"code": "badrevids"}},
            {"query": []},
            {"query": {"pages": []}},
            {"query": {"pages": {}}},
            {**complete, "continue": {"rvcontinue": "more"}},
            _response([1, 1]),
            _response([2]),
            {"query": {"badrevids": {"2": {"revid": 2, "missing": True}}}},
        ]
        for change in (
            {"pageid": True},
            {"title": "line\nbreak"},
            {"revisions": []},
        ):
            response = copy.deepcopy(complete)
            response["query"]["pages"][0].update(change)
            malformed.append(response)
        for change in (
            {"revid": True},
            {"timestamp": "2026-11-03T08:00:00"},
            {"sha1": "not-a-hash"},
            {"slots": []},
            {"slots": {"main": []}},
            {"slots": {"main": {"content": 5}}},
            {"slots": {"main": {"content": "body", "sha1": None}}},
        ):
            response = copy.deepcopy(complete)
            response["query"]["pages"][0]["revisions"][0].update(change)
            malformed.append(response)
        for response in malformed:
            with (
                self.subTest(response=response),
                self.assertRaises(ValueError),
            ):
                self.site.simple_request.return_value.submit.return_value = (
                    response
                )
                read_revision_contents(self.site, [1])

    def test_continuation_retries_only_unreturned_ids(self) -> None:
        """Keep validated results when the body limit splits pages."""
        first = _response([2])
        first["continue"] = {"continue": "||", "rvcontinue": "3"}
        self.site.simple_request.return_value.submit.side_effect = [
            first,
            _response([1, 3]),
        ]
        result = read_revision_contents(self.site, [1, 2, 3])
        assert list(result) == [1, 2, 3]
        assert [
            item.kwargs["revids"]
            for item in self.site.simple_request.call_args_list
        ] == [[1, 2, 3], [1, 3]]

    def test_supplied_inventory_checks_owner_and_visibility(self) -> None:
        """Honor a verified inventory even when text caching is off."""
        missing = {
            1: {"page_id": 42, "text_visible": True},
            2: {"page_id": 42, "text_visible": False},
        }
        self.site.simple_request.return_value.submit.return_value = _response([
            1
        ])
        with patch("shared.sources.revisions.revision_metadata") as replica:
            result = read_revision_contents(
                self.site,
                [1, 2],
                use_cache=False,
                metadata=missing,
            )
            assert result[1].page_id == 42
            assert result[2] is None
        assert self.site.simple_request.call_args.kwargs["revids"] == [1]
        replica.assert_not_called()

    def test_conflicting_ownership_blocks_batch_retention(self) -> None:
        """Verify every downloaded record before retaining new text."""
        response = _response([1, 2])
        response["query"]["pages"][0]["revisions"][1]["parentid"] = 1
        self.site.simple_request.return_value.submit.return_value = response
        current = {
            "page_id": 42,
            "text_visible": True,
            "title": "Talk:Game",
            "timestamp": dt.datetime.fromisoformat(_STAMP),
            "parent_id": 1,
        }
        with (
            revision_text_cache(None),
            patch("shared.sources.revisions.revision_metadata") as replica,
            patch("shared.sources.revisions.RevisionTextCache.put") as store,
        ):
            for changed in (
                {"page_id": 91},
                {"timestamp": dt.datetime(2026, 11, 4, tzinfo=dt.UTC)},
                {"parent_id": 12},
            ):
                with (
                    self.subTest(changed=changed),
                    self.assertRaisesRegex(
                        ValueError, "differs from the Replica"
                    ),
                ):
                    read_revision_contents(
                        self.site,
                        [1, 2],
                        metadata={
                            1: {**current, "parent_id": 0},
                            2: {**current, **changed},
                        },
                    )
            replica.assert_not_called()
            store.assert_not_called()

    def test_partial_metadata_does_not_authorize_other_revisions(self) -> None:
        """Reject missing, unscoped and malformed source input."""
        for row in (
            {},
            {"page_id": 42, "text_visible": 1},
            {"page_id": 42, "text_visible": True, "revision_id": 2},
            {"page_id": True, "text_visible": True},
            {"page_id": 42, "text_visible": True, "timestamp": "unavailable"},
        ):
            with self.subTest(row=row), self.assertRaises(ValueError):
                read_revision_contents(self.site, [1], metadata={1: row})
        self.site.simple_request.assert_not_called()
