"""Verify scoped current metadata, exact downloads and visibility."""

# The numeric identities and flags represent exact Replica rows.
# ruff: file-ignore[magic-value-comparison, pytest-unittest-raises-assertion]

from __future__ import annotations

import datetime as dt
from contextvars import copy_context
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import polars as pl
from test_revision_contents import (
    _response,  # ruff: ignore[import-private-name] - Exact response fixtures.
)
from wiki_fixtures import OfflineSite

from data.project_base import capture
from data.project_revision_database import saved_scope
from data.revisions import RevisionStore
from shared.project_base import (
    CATEGORY_SCHEMA,
    MEMBER_SCHEMA,
    PAGES_SCHEMA,
    ProjectBase,
)
from shared.sources import revisions, wiki
from shared.sources.quarry import revisions as metadata
from shared.sources.quarry.heads import current_heads, revision_heads

_NOW = dt.datetime(2026, 11, 3, 8, tzinfo=dt.UTC)
_SUBJECT = {
    "page_id": 41,
    "page_namespace": 0,
    "page_title": "Game",
    "page_revision": 10,
    "page_deleted": 1,
    "page_touched": _NOW,
    "page_parent_id": 0,
    "page_rev_timestamp": _NOW,
    "page_length": 12,
    "page_is_redirect": 0,
    "talk_page_id": 42,
    "talk_revision": 11,
    "talk_deleted": 6,
    "talk_touched": _NOW,
    "talk_parent_id": 9,
    "talk_rev_timestamp": _NOW,
    "talk_length": 4,
    "talk_is_redirect": 0,
}
_EXTRA = {
    "page_id": 43,
    "page_namespace": 4,
    "page_title": "Community_board",
    "page_latest": 12,
    "deleted": 0,
    "touched": _NOW,
    "page_rev_timestamp": _NOW,
    "page_parent_id": 2,
    "page_is_redirect": 1,
    "page_length": 42,
}


def _base(**changes: object) -> ProjectBase:
    """Make overlapping project, category and fixed page observations.

    Returns:
        One query completion and its relevant tables.
    """
    return ProjectBase(
        observed_at=_NOW,
        members=pl.DataFrame(
            [{**_SUBJECT, **changes}] * 2,
            schema=MEMBER_SCHEMA,
        ),
        categories=pl.DataFrame([_EXTRA], schema=CATEGORY_SCHEMA),
        pages=pl.DataFrame([_EXTRA], schema=PAGES_SCHEMA),
    )


class RevisionHeadTests(TestCase):
    """Pin title parsing and local storage to a single selection."""

    def setUp(self) -> None:
        """Fail immediately on an extra Replica request."""
        self.site = OfflineSite("zh", "wikipedia")
        self.lookup = self.enterContext(
            patch.object(metadata, "_replica", side_effect=AssertionError)
        )

    def test_selectors_share_identity_and_restrictions(self) -> None:
        """Reuse both sides of a membership row and extra page heads."""
        reader = Mock(return_value=_base())
        with revision_heads(reader):
            by_id = metadata.current_page_revisions(self.site, [41, 42, 43])
            assert by_id[41]["text_visible"] is False
            assert by_id[42]["title"] == "Talk:Game"
            assert by_id[42]["parent_id"] == 9
            assert by_id[43]["redirect"] == 1
            titles = ["Talk:Game#Other", "WP:Community board"]
            assert metadata.current_title_revisions(self.site, titles) == {
                titles[0]: by_id[42],
                titles[1]: by_id[43],
            }
            rows = metadata.revision_metadata(self.site, [10, 11])
            assert rows[11] == metadata.source_revision(self.site, "Talk:Game")
            assert rows[10]["text_visible"] is False
            assert metadata.page_info(self.site, titles)[0] == {
                "title": titles[0],
                "pageid": 42,
                "lastrevid": 11,
                "redirect": 0,
                "touched": _NOW.isoformat(),
            }
            assert metadata.latest_talk_revision_ids(self.site, [41, 42]) == [
                (42, 11)
            ]
            visible = metadata.revision_text_visibility(self.site, [11, 10])
            assert visible.rows() == [(42, 11, True), (41, 10, False)]
            current = metadata.project_revision_observations(self.site, [11])
            assert current[11].hidden_fields == {"comment", "user"}
            assert current[11].timestamp == "20261103080000"
            assert current[11].source_bytes == 4
        reader.assert_called_once_with("zhwiki")
        self.lookup.assert_not_called()

    def test_pinned_module_keeps_project_alias_in_its_title(self) -> None:
        """Keep module titles starting with PJ in namespace 828."""
        title = "Module:PJ:VG/NL/data"
        row = dict(
            _EXTRA,
            page_id=44,
            page_namespace=828,
            page_title="PJ:VG/NL/data",
            page_latest=13,
            page_is_redirect=0,
        )
        base = replace(_base(), pages=pl.DataFrame([row], schema=PAGES_SCHEMA))
        with revision_heads(lambda _wiki: base):
            head = metadata.current_page_revisions(self.site, [44])[44]
            assert head["namespace"] == 828
            assert head["title"] == title
            assert metadata.current_title_revisions(self.site, [title]) == {
                title: head,
            }
            assert (
                metadata.revision_metadata(self.site, [13])[13]["title"]
                == title
            )
        self.lookup.assert_not_called()

    def test_hidden_and_absent_are_never_refetched(self) -> None:
        """Download only the selected public talk revision."""
        runtime = Path(self.enterContext(TemporaryDirectory()))
        store = RevisionStore.for_wiki(runtime, "zhwiki")
        absent = "Wikipedia:合并请求"
        self.site.simple_request = Mock()
        self.site.simple_request.return_value.submit.return_value = _response([
            11
        ])
        with patch.object(wiki, "read_pages") as live:
            for _ in range(2):
                with (
                    revision_heads(lambda _wiki: _base()),
                    revisions.revision_text_cache(
                        None, factory=lambda _wiki: store
                    ),
                ):
                    hidden, talk, missing = wiki.read_current_pages(
                        self.site, ["Game", "Talk:Game", absent]
                    )
                    assert hidden.revision is None
                    assert missing.revision is None
                    assert talk.revision.revision_id == 11
                    assert talk.revision.parent_id == 9
                    assert talk.revision.text == "body"
                    assert wiki.read_current_page_ids(self.site, [41, 42]) == [
                        talk
                    ]
                    assert metadata.page_info(self.site, [absent]) == [
                        {"title": absent, "missing": True}
                    ]
            with (
                revision_heads(lambda _wiki: _base(talk_deleted=1)),
                revisions.revision_text_cache(
                    None, factory=lambda _wiki: store
                ),
            ):
                assert revisions.read_revision_contents(self.site, [11]) == {
                    11: None
                }
                assert store.verified_text(11) is None
        live.assert_not_called()
        self.site.simple_request.assert_called_once()
        assert self.site.simple_request.call_args.kwargs["revids"] == [11]

    def test_explicit_selections_respect_a_new_restriction(self) -> None:
        """Give a current hidden flag priority over frozen inputs."""
        self.site.simple_request = Mock()
        with revision_heads(lambda _wiki: _base(page_deleted=0)):
            earlier = metadata.revision_metadata(self.site, [10])
        with revision_heads(lambda _wiki: _base()):
            for selected in (earlier, None):
                result = revisions.read_revision_contents(
                    self.site, [10], use_cache=False, metadata=selected
                )
                assert result == {10: None}
            with revisions.revision_text_cache(None):
                assert revisions.read_retained_revision_contents(
                    self.site, earlier
                ) == {10: None}
        assert earlier[10]["text_visible"]
        self.site.simple_request.assert_not_called()

    def test_nested_passes_and_wiki_scoping(self) -> None:
        """Isolate revision IDs across wikis and nested passes."""
        english = OfflineSite("en", "wikipedia")
        scopes = {"zhwiki": _base(), "enwiki": _base(page_deleted=0)}
        with revision_heads(scopes.get):
            assert not metadata.revision_metadata(self.site, [10])[10][
                "text_visible"
            ]
            with revision_heads(lambda _wiki: scopes["enwiki"].members):
                assert metadata.revision_metadata(self.site, [10])[10][
                    "text_visible"
                ]
            assert metadata.revision_metadata(english, [10])[10][
                "text_visible"
            ]
            assert not metadata.revision_metadata(self.site, [10])[10][
                "text_visible"
            ]
            saved = copy_context()
        assert saved.run(current_heads, self.site) is None

    def test_conflicting_visibility_fails_before_any_request(self) -> None:
        """Reject contradictory rows across observed source tables."""
        base = _base()
        changed = replace(
            base,
            pages=base.pages.with_columns(
                pl.lit(1, dtype=pl.Int64).alias("deleted")
            ),
        )
        with (
            revision_heads(lambda _wiki: changed),
            self.assertRaisesRegex(ValueError, "Conflicting"),
        ):
            metadata.revision_metadata(self.site, [12])

    def test_mirror_scope_follows_quarter_not_midnight(self) -> None:
        """Follow changes during the day and retain the daily input."""
        runtime = Path(self.enterContext(TemporaryDirectory()))
        assert not saved_scope(runtime, "zhwiki")
        first = _base(membership_project="电子游戏")
        first = replace(first, members=first.members.head(1))
        capture("zhwiki", _NOW, lambda: first, runtime=runtime)
        assert saved_scope(runtime, "zhwiki") == {41, 42}
        next_time = _NOW + dt.timedelta(minutes=15)
        second = replace(
            first,
            observed_at=next_time,
            members=first.members.with_columns(pl.col("page_id") + 100),
        )
        capture("zhwiki", next_time, lambda: second, runtime=runtime)
        assert saved_scope(runtime, "zhwiki") == {141, 42}
