"""Verify restart-safe article metadata and exact historical repairs."""

# ruff: file-ignore[pytest-unittest-raises-assertion]

from __future__ import annotations

import datetime as dt
import hashlib
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import polars as pl
from wiki_fixtures import OfflineSite

from data import project_base, revision_invalidations
from data.articles import revision_history
from data.revisions import RevisionStore
from runtime.fetch.history_reconciliation import reconcile_history
from shared.article_revision import ArticleRevision
from shared.project_base import CATEGORY_SCHEMA, MEMBER_SCHEMA, ProjectBase
from tasks.articles import source_history

_START = dt.datetime(2026, 12, 13, 12, tzinfo=dt.UTC)
_NEXT = _START + dt.timedelta(minutes=15)
_PAGE = 256
_FIRST = ArticleRevision(
    10,
    _START,
    0,
    text_visible=True,
    user_id=1,
    user="Creator",
    comment=None,
    minor=False,
    source_bytes=4,
)
_SECOND = ArticleRevision(
    11,
    _NEXT,
    10,
    text_visible=True,
    user_id=2,
    user="Editor",
    comment=None,
    minor=False,
    source_bytes=8,
)


class ReconciliationTests(TestCase):
    """Repair only affected inputs and cover both independent wikis."""

    def setUp(self) -> None:
        """Use an isolated runtime and disable network lookups."""
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.site = OfflineSite("zh", "wikipedia")
        self.enterContext(
            patch(
                "shared.sources.quarry.revisions._replica",
                side_effect=AssertionError,
            )
        )

    def _observe(
        self, revision: ArticleRevision, *, page: int = _PAGE
    ) -> None:
        """Publish a synthetic single-statement result."""
        raw = pl.DataFrame(
            [
                {
                    "page_id": page,
                    "page_namespace": 0,
                    "page_title": "Article",
                    "page_revision": revision.revision_id,
                    "page_deleted": 0 if revision.text_visible else 1,
                    "page_parent_id": revision.parent_id,
                    "page_is_redirect": 0,
                    "page_rev_timestamp": revision.timestamp,
                    "page_user": revision.user,
                    "page_user_id": revision.user_id,
                    "page_minor": revision.minor,
                    "page_length": revision.source_bytes,
                    "membership_project": "电子游戏",
                }
            ],
            schema=MEMBER_SCHEMA,
        )
        project_base.capture(
            "zhwiki",
            revision.timestamp,
            lambda: ProjectBase(
                revision.timestamp,
                raw,
                pl.DataFrame(schema=CATEGORY_SCHEMA),
            ),
            runtime=self.root,
        )

    def _pass(self, stamp: dt.datetime) -> None:
        """Advance a fixture's current changes and rotating check."""
        members = project_base.members("zhwiki", "电子游戏", runtime=self.root)
        reconcile_history(
            self.root,
            self.site,
            members,
            stamp,
            should_yield=lambda: False,
        )

    def test_contiguous_head_reuses_history_without_a_source_query(
        self,
    ) -> None:
        """Use a fresh parent's verified timestamp, editor and size."""
        page = _PAGE + 1
        revision_history.update(self.root, "zhwiki", page, lambda _: [_FIRST])
        self._observe(_FIRST, page=page)
        self._observe(_SECOND, page=page)
        self._pass(_NEXT)
        path = revision_history.path_for(self.root, "zhwiki", page)
        inode = path.stat().st_ino
        self._pass(_NEXT)
        assert source_history.article_history(
            self.site, page, 11, runtime=self.root
        ) == [_FIRST, _SECOND]
        assert source_history.article_history(
            self.site, page, 10, runtime=self.root
        ) == [_FIRST]
        assert path.stat().st_ino == inode
        assert revision_history.read(self.root, "enwiki", page).is_empty()

    def test_stable_head_reconciles_hidden_text_and_renamed_editors(
        self,
    ) -> None:
        """Withdraw hidden text and invalidate dependent results."""
        revision_history.update(
            self.root, "zhwiki", _PAGE, lambda _: [_FIRST, _SECOND]
        )
        archive = RevisionStore.for_wiki(self.root, "zhwiki")
        archive.put_content({
            "page_id": _PAGE,
            "revision_id": 10,
            "text": "body",
            "sha1": hashlib.sha1(b"body", usedforsecurity=False).hexdigest(),
        })
        self._observe(_SECOND)
        hidden = replace(
            _FIRST,
            text_visible=False,
            source_bytes=None,
            user_id=None,
            user=None,
        )
        with patch.object(
            source_history,
            "article_histories",
            return_value={_PAGE: [hidden, _SECOND]},
        ) as query:
            self._pass(_NEXT)
            self._pass(_NEXT)
            query.assert_called_once_with(self.site, {_PAGE: 11})
        assert archive.verified_text(10) is None
        assert revision_invalidations.restriction_identity(self.root)
        assert source_history.article_history(
            self.site, _PAGE, 11, runtime=self.root
        ) == [hidden, _SECOND]
        assert source_history.editor_observations(
            self.site, {_PAGE: 11}, runtime=self.root
        ).rows() == [(_PAGE, 11, ["Editor"])]

    def test_corrupt_history_rebuilds_after_validated_read(self) -> None:
        """Retain valid history and recover a truncated record."""
        revision_history.update(self.root, "zhwiki", _PAGE, lambda _: [_FIRST])
        path = revision_history.path_for(self.root, "zhwiki", _PAGE)
        original = path.read_bytes()
        with self.assertRaisesRegex(ValueError, "Invalid public"):
            revision_history.update(
                self.root, "zhwiki", _PAGE, lambda _: [_SECOND, _FIRST]
            )
        assert path.read_bytes() == original
        path.write_bytes(original[:8])
        with (
            patch.object(
                source_history, "article_replay_history", return_value=[_FIRST]
            ) as query,
            self.assertLogs(revision_history.__name__, "WARNING"),
        ):
            assert source_history.article_history(
                self.site, _PAGE, 10, runtime=self.root
            ) == [_FIRST]
            query.assert_called_once_with(self.site, _PAGE, 10)
        assert revision_history.read(self.root, "zhwiki", _PAGE)[
            "user"
        ].to_list() == ["Creator"]

    def test_imports_reconcile_only_the_affected_page(self) -> None:
        """Retain a neighboring history across an import."""
        neighbor = _PAGE * 2
        for page in (_PAGE, neighbor):
            revision_history.update(
                self.root, "zhwiki", page, lambda _: [_FIRST, _SECOND]
            )
        self._observe(_SECOND)
        imported = replace(_FIRST, revision_id=15, user="Imported")
        with (
            patch.object(
                source_history,
                "article_histories",
                return_value={
                    _PAGE: [_FIRST, imported, _SECOND],
                    neighbor: [_FIRST, _SECOND],
                },
            ),
            patch.object(revision_invalidations, "invalidate") as invalidate,
        ):
            self._pass(_NEXT)
            invalidate.assert_called_once_with(
                self.root,
                "zhwiki",
                {_PAGE},
                restricted={},
                reset=False,
            )
        assert source_history.article_history(
            self.site, _PAGE, 11, runtime=self.root
        ) == [_FIRST, imported, _SECOND]
