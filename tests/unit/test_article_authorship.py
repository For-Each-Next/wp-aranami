"""Check the public history shared by article metadata consumers."""

from __future__ import annotations

import datetime as dt
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import polars as pl

from data.articles import revision_history
from shared.article_revision import ArticleRevision
from shared.support.parquet import frame_digest, parquet_metadata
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

    def test_saved_blank_actors_keep_the_revision_without_credit(self) -> None:
        """Reuse saved blank actors and append a public IP edit."""
        saved = revision_history.read(self.runtime, "zhwiki", 7).with_columns(
            pl.Series("user", ["", " ", "Third", "Third"])
        )
        for wiki in ("zhwiki", "enwiki"):
            self.site.dbName.return_value = wiki
            path = revision_history.path_for(self.runtime, wiki, 7)
            path.parent.mkdir(parents=True, exist_ok=True)
            revision_history._replace(path, wiki, 7, saved)
            history = source_history.article_history(
                self.site, 7, 4, runtime=self.runtime
            )
            assert [(row.user, row.user_id) for row in history[:2]] == [
                (None, None),
                (None, None),
            ]
            assert source_history.creator_observations(
                self.site, {7: 4}, runtime=self.runtime
            ).rows() == [(7, 4, None)]
            for head, editors, counts in [(2, [], []), (4, ["Third"], [1])]:
                assert source_history.editor_observations(
                    self.site, {7: head}, runtime=self.runtime
                ).rows() == [(7, head, editors)]
                assert source_history.editor_observations(
                    self.site,
                    {7: head},
                    runtime=self.runtime,
                    include_edit_counts=True,
                ).rows() == [(7, head, editors, counts)]
            blank = replace(history[-1], revision_id=5, parent_id=4, user="")
            public = replace(
                blank, revision_id=6, parent_id=5, user="192.0.2.1"
            )
            revision_history.update(
                self.runtime,
                wiki,
                7,
                lambda old, edits=(blank, public): [*old, *edits],
            )
            assert blank.user is None
            assert blank.user_id is None
            assert source_history.editor_observations(
                self.site, {7: 6}, runtime=self.runtime
            ).rows() == [(7, 6, ["192.0.2.1", "Third"])]
            assert source_history.editor_observations(
                self.site,
                {7: 6},
                runtime=self.runtime,
                include_edit_counts=True,
            ).rows() == [(7, 6, ["192.0.2.1", "Third"], [1, 1])]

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

    def test_refresh_legacy_null_actor_only_when_replay_needs_it(self) -> None:
        """Keep public history readable before a suppression recheck."""
        wiki = "zhwiki"
        history = revision_history.read(self.runtime, wiki, 7)
        legacy = (
            history
            .head(2)
            .drop("user_hidden")
            .with_columns(
                pl
                .when(pl.col("revision_id") == 1)
                .then(pl.col(key))
                .alias(key)
                for key in ("user", "user_id")
            )
        )
        legacy.write_parquet(
            revision_history.path_for(self.runtime, wiki, 7),
            metadata=parquet_metadata(
                legacy,
                contract="public-article-history:1",
                metadata={
                    "wiki": wiki,
                    "page_id": "7",
                    "sha256": frame_digest(legacy),
                },
            ),
        )
        observed = revision_history.read(self.runtime, wiki, 7)
        assert observed["user_hidden"].to_list() == [False, None]
        assert source_history.editor_observations(
            self.site, {7: 2}, runtime=self.runtime
        ).rows() == [(7, 2, ["Original"])]
        fresh = [
            ArticleRevision(**row, comment=None)
            for row in observed.iter_rows(named=True)
        ]
        fresh[1] = replace(fresh[1], user_hidden=True)
        with patch.object(
            source_history, "article_replay_history", return_value=fresh
        ) as lookup:
            assert (
                source_history.article_history(
                    self.site, 7, 2, runtime=self.runtime
                )
                == fresh
            )
            assert (
                source_history.article_history(
                    self.site, 7, 2, runtime=self.runtime
                )
                == fresh
            )
            lookup.assert_called_once_with(self.site, 7, 2)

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
