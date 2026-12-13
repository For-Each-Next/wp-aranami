"""Check the public history shared by article metadata consumers."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from data.articles import revision_history
from shared.article_revision import ArticleRevision
from tasks.articles import source_history

_LISTED = dt.datetime(2026, 11, 10, 12, tzinfo=dt.UTC)
_LATER = _LISTED + dt.timedelta(hours=1)


class SharedArticleHistoryTests(TestCase):
    """Read exact historical inputs without redundant source queries."""

    def setUp(self) -> None:
        """Place an exact public history in an isolated runtime."""
        self.runtime = Path(self.enterContext(TemporaryDirectory()))
        self.site = Mock()
        self.site.dbName.return_value = "zhwiki"
        revisions = [
            ArticleRevision(
                identifier,
                timestamp,
                identifier - 1,
                text_visible=visible,
                user_id=identifier,
                user=name,
                comment=None,
                minor=False,
            )
            for identifier, timestamp, visible, name in [
                (1, _LISTED, True, "Original"),
                (2, _LISTED, True, "Second"),
                (3, _LISTED, False, "Third"),
                (4, _LATER, True, "After"),
            ]
        ]
        revision_history.update(
            self.runtime, "zhwiki", 7, lambda _old: revisions
        )

    def test_covered_listing_cutoffs_use_visible_revisions(self) -> None:
        """Respect hidden text and same-second order at exact heads."""
        with patch.object(source_history, "listing_revisions") as lookup:
            earlier = _LISTED - dt.timedelta(days=1)
            for head, instant, expected in [
                (4, earlier, None),
                (4, _LISTED, (2, _LISTED, True)),
                (1, _LATER, (1, _LISTED, False)),
                (4, _LATER, (4, _LATER, False)),
            ]:
                assert source_history.listing_observations(
                    self.site,
                    {7: instant},
                    runtime=self.runtime,
                    heads={7: head},
                ) == {7: expected}
            lookup.assert_not_called()

    def test_editor_batches_prime_only_missing_public_histories(self) -> None:
        """Reuse editor batches for attribution and creation."""
        fresh = ArticleRevision(
            12,
            _LATER,
            0,
            text_visible=True,
            user_id=13,
            user="New",
            comment=None,
            minor=False,
        )
        with (
            patch.object(
                source_history, "article_histories", return_value={8: [fresh]}
            ) as fetch,
            patch.object(
                source_history,
                "article_revision_editors",
                side_effect=AssertionError,
            ),
            patch.object(
                source_history,
                "article_revision_creators",
                side_effect=AssertionError,
            ),
        ):
            heads = {7: 4, 8: 12}
            for _ in range(2):
                assert source_history.editor_observations(
                    self.site, heads, runtime=self.runtime
                ).rows() == [
                    (7, 4, ["After", "Original", "Second", "Third"]),
                    (8, 12, ["New"]),
                ]
            assert source_history.creator_observations(
                self.site, heads, runtime=self.runtime
            ).rows() == [(7, 4, "Original"), (8, 12, "New")]
            assert source_history.article_history(
                self.site, 8, 12, runtime=self.runtime
            ) == [fresh]
            fetch.assert_called_once_with(self.site, {8: 12})

    def test_missing_or_different_history_requires_a_fresh_cutoff(
        self,
    ) -> None:
        """Batch uncovered pages and keep observations wiki-scoped."""
        with patch.object(
            source_history,
            "listing_revisions",
            side_effect=lambda _site, cutoffs: dict.fromkeys(cutoffs),
        ) as lookup:
            assert source_history.listing_observations(
                self.site,
                {7: _LISTED, 8: _LATER},
                runtime=self.runtime,
                heads={7: 4, 8: 4},
            ) == {7: (2, _LISTED, True), 8: None}
            lookup.assert_called_once_with(self.site, {8: _LATER})
            for wiki, revision in (("zhwiki", 5), ("enwiki", 4)):
                lookup.reset_mock()
                self.site.dbName.return_value = wiki
                assert source_history.listing_observations(
                    self.site,
                    {7: _LISTED},
                    runtime=self.runtime,
                    heads={7: revision},
                ) == {7: None}
                lookup.assert_called_once_with(self.site, {7: _LISTED})
