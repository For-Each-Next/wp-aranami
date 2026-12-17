"""Verify reversible token ownership and warm exact history reuse."""

# Fixture counts and explicit failure boundaries.
# ruff: file-ignore[pytest-unittest-raises-assertion]

from __future__ import annotations

import datetime as dt
import hashlib
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time_ns
from unittest import TestCase
from unittest.mock import Mock, patch

from data.articles import attribution_checkpoints as store
from data.articles.authorship_store import HIDDEN_EDITOR
from data.revisions import RevisionStore
from shared.sources.assessment_history import HistoryBudget
from shared.sources.quarry.revisions import ArticleRevision
from shared.sources.revisions import RevisionContent
from tasks.articles import local_authorship as local, source_history
from tasks.articles.token_attribution import Attribution, tokens_at_head

_START = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)


def _source(number: int) -> store.Source:
    return number, _START.isoformat(), number - 1, True


class TokenTests(TestCase):
    """Check token identities separately from editor names."""

    @staticmethod
    def test_move_edit_removal_restoration_copy_and_revert() -> None:
        """Restore older IDs and keep new occurrences distinct."""
        state = store.Checkpoint()
        engine = Attribution(state)
        bodies = [
            "甲乙 Alpha beta",
            "甲乙 Alpha beta ++",
            "Alpha beta ++ 甲乙",
            "Alpha replacement ++",
            "Alpha replacement ++ 新 甲乙",
            "Alpha replacement ++ 新 甲乙 甲乙",
            "甲乙 Alpha beta ++",
        ]
        expected = [
            [1, 1, 1, 1],
            [1, 1, 1, 1, 2, 2],
            [1, 1, 2, 2, 1, 1],
            [1, 4, 2, 2],
            [1, 4, 2, 2, 5, 1, 1],
            [1, 4, 2, 2, 5, 1, 1, 6, 6],
            [1, 1, 1, 1, 2, 2],
        ]
        sequences = [[]]
        for index, body in enumerate(bodies, 1):
            engine.advance(_source(index), body)
            assert [
                origin for origin, _ in tokens_at_head(engine.state)
            ] == expected[index - 1]
            assert "".join(
                word for _, word in tokens_at_head(engine.state)
            ) == body.replace(" ", "")
            assert len(set(state.live)) == len(state.live)
            sequences.append(state.live.copy())
        assert sequences[-1] == sequences[2]
        for index, earlier in enumerate(sequences):
            assert state.sequence(index) == earlier

    @staticmethod
    def test_exact_unicode_and_ambiguous_tokens() -> None:
        """Preserve case and decline short-word restorations."""
        engine = Attribution(store.Checkpoint())
        for index, text in enumerate(
            ["a İstanbul 漢語", "", "a İstanbul 漢語𠀀"], 1
        ):
            engine.advance(_source(index), text)
        assert list(tokens_at_head(engine.state)) == [
            (1, "a"),
            (1, "İstanbul"),
            (1, "漢"),
            (1, "語"),
            (3, "𠀀"),
        ]
        engine.advance(_source(4), "New")
        engine.advance(_source(5), "New a")
        assert list(tokens_at_head(engine.state)) == [(4, "New"), (5, "a")]


class CheckpointTests(TestCase):
    """Check durable dependency identities and bounded recovery."""

    def setUp(self) -> None:
        """Prepare an isolated wiki history."""
        self.runtime = Path(self.enterContext(TemporaryDirectory()))
        self.sources = [_source(index) for index in range(1, 4)]
        with store.checkpoint(
            self.runtime, "zhwiki", 4, self.sources
        ) as state:
            engine = Attribution(state)
            for source, text in zip(
                self.sources, ("first", "second", "third"), strict=True
            ):
                engine.advance(source, text)
        self.path = next(self.runtime.rglob("*.zst"))

    def test_earlier_target_and_invalidated_suffix(self) -> None:
        """Keep a newer checkpoint across historical reads."""
        original = self.path.read_bytes()
        with store.checkpoint(
            self.runtime, "zhwiki", 4, self.sources[:1]
        ) as state:
            assert list(tokens_at_head(state)) == [(1, "first")]
        assert self.path.read_bytes() == original
        inserted = [self.sources[0], _source(8), *self.sources[1:]]
        with store.checkpoint(self.runtime, "zhwiki", 4, inserted) as state:
            assert state.words == ["first"]
        with store.checkpoint(
            self.runtime, "zhwiki", 4, self.sources
        ) as state:
            assert len(state.edits) == 1
        store.invalidate(self.runtime, "zhwiki", 4)
        assert not self.path.exists()

    def test_page_wiki_and_versions_are_independent(self) -> None:
        """Reject previously valid state under a changed dependency."""
        identities = [(4, "enwiki"), (5, "zhwiki")]
        for page, wiki in identities:
            with store.checkpoint(
                self.runtime, wiki, page, self.sources
            ) as state:
                assert not state.edits
        for dependency in ("SCHEMA_VERSION", "ALGORITHM_VERSION"):
            with (
                patch.object(store, dependency, -1),
                self.assertLogs(store.__name__, "WARNING"),
                store.checkpoint(
                    self.runtime, "zhwiki", 4, self.sources
                ) as state,
            ):
                assert not state.edits

    def test_restriction_discards_exact_suffix(self) -> None:
        """Keep only attributable material before the hidden edit."""
        store.invalidate(self.runtime, "zhwiki", 4, restricted={2})
        with store.checkpoint(
            self.runtime, "zhwiki", 4, self.sources
        ) as state:
            assert state.words == ["first"]
            assert [edit.source[0] for edit in state.edits] == [1]
        store.invalidate(self.runtime, "zhwiki", 4, restricted={1})
        assert not self.path.exists()

    def test_corrupt_and_interrupted_writes(self) -> None:
        """Preserve the previous file and reject truncated contents."""
        original = self.path.read_bytes()
        with (
            patch.object(store, "atomic_writer", side_effect=OSError),
            self.assertRaises(OSError),
            store.checkpoint(
                self.runtime, "zhwiki", 4, [*self.sources, _source(4)]
            ) as state,
        ):
            Attribution(state).advance(_source(4), "new")
        assert self.path.read_bytes() == original
        self.path.write_bytes(original[:-1])
        with (
            self.assertLogs(store.__name__, "WARNING"),
            store.checkpoint(self.runtime, "zhwiki", 4, self.sources) as state,
        ):
            assert not state.edits
            Attribution(state).advance(_source(1), "public")
        with store.checkpoint(
            self.runtime, "zhwiki", 4, self.sources
        ) as state:
            assert state.words == ["public"]


def _revision(number: int) -> ArticleRevision:
    return ArticleRevision(
        number,
        _START + dt.timedelta(minutes=number),
        number - 1,
        text_visible=True,
        user=f"Writer {number}",
        user_id=number,
        minor=False,
        comment=None,
    )


class IncrementalReplayTests(TestCase):
    """Exercise the collection path with actual local body storage."""

    def setUp(self) -> None:
        """Replace the Wikimedia adapters for an isolated archive."""
        self.runtime = Path(self.enterContext(TemporaryDirectory()))
        self.texts = ["one 原文", "one 二", "one 三 原文", "one 原文"]
        self.history = [_revision(number) for number in range(1, 5)]
        self.source = self.enterContext(patch.object(local, "article_history"))
        self.download = self.enterContext(
            patch.object(
                local, "read_revision_contents", side_effect=self._download
            )
        )
        self.enterContext(
            patch("shared.sources.assessment_history.time.sleep")
        )

    def _download(
        self,
        _site: object,
        keys: list[int],
        *,
        metadata: dict,
        **_options: object,
    ) -> dict:
        assert list(metadata) == keys
        return {
            key: RevisionContent(
                10,
                "Article",
                key,
                self.history[key - 1].timestamp,
                hashlib.sha1(
                    self.texts[key - 1].encode(), usedforsecurity=False
                ).hexdigest(),
                self.texts[key - 1],
                self.history[key - 1].parent_id,
                read_started_ns=time_ns(),
            )
            for key in keys
        }

    def _read(self, count: int) -> local.LocalAuthorship:
        self.source.return_value = self.history[:count]
        return local.replay(
            Mock(**{"dbName.return_value": "zhwiki"}),
            RevisionStore.for_wiki(self.runtime, "zhwiki"),
            {"page_id": 10, "revision_id": count, "title": "Article"},
            HistoryBudget(),
        )

    def test_history_and_body_reuse_across_archive_reopens(self) -> None:
        """Fetch only a new tail and avoid all earlier body reads."""
        self.source.side_effect = source_history.article_history
        with (
            patch(
                "shared.sources.quarry.revisions._replica",
                side_effect=AssertionError,
            ),
            patch.object(
                source_history,
                "article_replay_history",
                return_value=self.history[:2],
            ) as full,
            patch.object(
                source_history,
                "article_histories",
                return_value={10: self.history[1:]},
            ) as tail,
        ):
            self._read(2)
            self._read(2)
            full.assert_called_once()
            tail.assert_not_called()
            self.download.assert_called_once()
            with patch.object(
                RevisionStore,
                "mirrored_texts",
                autospec=True,
                side_effect=RevisionStore.mirrored_texts,
            ) as lookup:
                result = self._read(4)
            lookup.assert_called_once()
            assert lookup.call_args.args[1] == {3: 10, 4: 10}
            assert result.tokens["origin"].to_list() == [1, 1, 1]
            full.assert_called_once()
            tail.assert_called_once()
            assert tail.call_args.args[1] == {10: 4}
            assert tail.call_args.kwargs["anchor"] == self.history[1]
            assert [call.args[1] for call in self.download.call_args_list] == [
                [1, 2],
                [3, 4],
            ]

    def test_different_wiki_cannot_select_a_checkpoint(self) -> None:
        """Reject mismatched site and archive before history lookup."""
        with self.assertRaisesRegex(ValueError, "wikis differ"):
            local.replay(
                Mock(**{"dbName.return_value": "enwiki"}),
                RevisionStore.for_wiki(self.runtime, "zhwiki"),
                {"page_id": 10, "revision_id": 1, "title": "Article"},
                HistoryBudget(),
            )
        self.source.assert_not_called()

    def test_conflicting_projection_reuses_previous_boundary(self) -> None:
        """Repair an inconsistent target from verified local text."""
        actual = self._read(2)
        sources = [
            (row.revision_id, row.timestamp.isoformat(), row.parent_id, True)
            for row in self.history[:2]
        ]
        with store.checkpoint(self.runtime, "zhwiki", 10, sources) as state:
            state.truncate(1)
            Attribution(state).advance(sources[1], "conflicting")
        assert self._read(2).tokens.equals(actual.tokens)
        with patch.object(Attribution, "advance", side_effect=AssertionError):
            assert self._read(2).tokens.equals(actual.tokens)
        self.download.assert_called_once()

    def test_warm_restart_and_visibility_changes(self) -> None:
        """Avoid replay, parsing and download on unchanged history."""
        self._read(2)
        self.history[0] = replace(self.history[0], user="Renamed")
        with patch.object(Attribution, "advance", side_effect=AssertionError):
            warm = self._read(2)
        assert warm.editors["1"] == "Renamed"
        self.history[0] = replace(self.history[0], user_id=None, user=None)
        again = self._read(2)
        assert again.tokens["editor"].to_list() == [None, "2"]
        assert "1" not in again.editors
        observed = self._read(3)
        assert observed.tokens["origin"].to_list() == [1, 3, 1, 1]
        assert [call.args[1] for call in self.download.call_args_list] == [
            [1, 2],
            [3],
        ]
        self.history[1] = replace(self.history[1], text_visible=False)
        hidden = self._read(3)
        assert hidden.tokens["editor"].to_list() == [None, "3", None, None]
        archive = RevisionStore.for_wiki(self.runtime, "zhwiki")
        assert archive.verified_text(2) is None
        self.history[1] = _revision(2)
        assert self._read(3).tokens.equals(observed.tokens)
        assert self.download.call_args.args[1] == [2]
        assert self._read(4).tokens["origin"].to_list() == [1, 1, 1]

    def test_omit_only_confirmed_hidden_text_from_an_exact_chain(self) -> None:
        """Verify excluded bodies against the original parent chain."""
        self.history[1] = replace(self.history[1], text_visible=False)
        self.history[2] = replace(
            self.history[2], text_visible=False, user_hidden=True
        )
        self.texts[-1] = "one 續寫 原文"
        replay = self._read(4)
        assert replay.tokens["editor"].to_list() == ["1", "4", "4", "1", "1"]
        self.download.assert_called_once()
        assert self.download.call_args.args[1] == [1, 4]
        hidden_parent = self.history[2].revision_id
        assert (
            self.download.call_args.kwargs["metadata"][4]["parent_id"]
            == hidden_parent
        )
        assert replay.target.parent_id == hidden_parent
        assert replay.creation.revision_id == 1

        with self.assertRaisesRegex(ValueError, "exact saved target"):
            self._read(3)
        self.download.assert_called_once()

        self.history[1] = replace(self.history[1], parent_id=70)
        replay = self._read(4)
        assert replay.tokens["editor"].to_list() == ["1", None, None, "1", "1"]

    def test_confirmed_hidden_editors_share_one_owner(self) -> None:
        """Keep public IPs separate from suppressed actors."""
        self.texts = ["one", "one 二", "one 二 三", "one 二 三 四"]
        self.history[1] = replace(self.history[1], user_hidden=True)
        self.history[2] = replace(self.history[2], user_hidden=True)
        self.history[3] = replace(
            self.history[3], user_id=None, user="192.0.2.1"
        )
        replay = self._read(4)
        assert replay.tokens["editor"].to_list() == [
            "1",
            HIDDEN_EDITOR,
            HIDDEN_EDITOR,
            "0|192.0.2.1",
        ]
        assert replay.editors == {"1": "Writer 1", "0|192.0.2.1": "192.0.2.1"}

    def test_confirmed_hidden_creation_uses_first_public_body(self) -> None:
        """Start the replay at a verified public baseline."""
        self.history[0] = replace(self.history[0], text_visible=False)
        self.history[1] = replace(self.history[1], text_visible=False)
        replay = self._read(3)
        assert replay.tokens["editor"].to_list() == ["3"] * 4
        assert replay.creation == self.history[0]
        assert replay.target == self.history[2]
        self.download.assert_called_once()
        assert self.download.call_args.args[1] == [3]

        self.history[0] = replace(self.history[0], parent_id=70)
        assert self._read(3).tokens["editor"].to_list() == [None] * 4

    def test_hidden_head_withdraws_retained_tokens_and_text(self) -> None:
        """Remove the public suffix at the newly hidden revision."""
        self._read(2)
        self.history[1] = replace(self.history[1], text_visible=False)
        with self.assertRaisesRegex(ValueError, "exact saved target"):
            self._read(2)
        archive = RevisionStore.for_wiki(self.runtime, "zhwiki")
        assert archive.verified_text(2) is None
        sources = [
            (row.revision_id, row.timestamp.isoformat(), row.parent_id, True)
            for row in self.history[:2]
        ]
        with store.checkpoint(self.runtime, "zhwiki", 10, sources) as state:
            assert [edit.source[0] for edit in state.edits] == [1]

    def test_unverified_public_body_blocks_replay(self) -> None:
        """Leave the revision pending after an unconfirmed gap."""
        self.download.side_effect = lambda site, keys, **options: (
            self._download(site, keys, **options) | dict.fromkeys({2})
        )
        with self.assertRaisesRegex(ValueError, "selected history"):
            self._read(4)

    def test_deleted_parent_leaves_uncertain_tokens_uncredited(self) -> None:
        """Preserve only known text ownership across a missing edit."""
        self._read(3)
        self.history = [self.history[0], self.history[2]]
        self.source.return_value = self.history
        result = local.replay(
            Mock(**{"dbName.return_value": "zhwiki"}),
            RevisionStore.for_wiki(self.runtime, "zhwiki"),
            {"page_id": 10, "revision_id": 3, "title": "Article"},
            HistoryBudget(),
        )
        assert result.tokens["editor"].to_list() == ["1", None, "1", "1"]

    def test_partial_acquisition_commits_completed_edits(self) -> None:
        """Resume a yielded history from the first unprocessed body."""
        with (
            patch.object(local, "_BATCH_SIZE", 1),
            self.assertRaises(local.ReplayDeferredError),
        ):
            self._read(4)
        with patch.object(Attribution, "advance", side_effect=AssertionError):
            assert self._read(2).text == "one 二"
        self._read(4)
        assert [call.args[1] for call in self.download.call_args_list] == [
            [1],
            [2],
            [3, 4],
        ]
