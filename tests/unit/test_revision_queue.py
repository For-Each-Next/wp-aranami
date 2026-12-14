"""Verify bounded withdrawal replay before a local page refresh."""

# The product runs these interruption cases under unittest.
# ruff: file-ignore[pytest-unittest-raises-assertion]

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import call, patch

from data import revision_invalidations, revision_queue
from data.articles import (
    attribution_checkpoints,
    current_authorship,
    enwiki_listing_dates,
    revision_history,
)
from data.collection_leases import collection_lease


class PendingWithdrawalTests(TestCase):
    """Keep unavailable results blocked until both wikis are settled."""

    def setUp(self) -> None:
        """Bind the checks to an isolated runtime."""
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.queues = self.root / "data/revisions/invalidations"

    def stage(self, wiki: str) -> None:
        """Save one pending authorship reset."""
        old = {
            "namespace": 0,
            "status": "available",
            "revision_id": 5,
            "page_id": 3,
            "user": "Former editor",
        }
        with revision_queue.capture(self.root, wiki) as record:
            assert record is not None
            record([(old, old | {"user": None})])

    def test_direct_interruption_replays_same_scope_once(self) -> None:
        """Replay an interrupted reset without discarding history."""
        with (
            patch.object(
                current_authorship, "invalidate_history", side_effect=OSError
            ) as reset,
            patch.object(revision_history, "discard") as discard,
        ):
            with self.assertRaises(OSError):
                revision_invalidations.invalidate(
                    self.root, "zhwiki", {3, 4}, reset=True
                )
            (path,) = (self.queues / "zhwiki").glob("*.json")
            with self.assertRaises(OSError):
                revision_queue.drain_pending(self.root)
            assert list(path.parent.glob("*.json")) == [path]
            reset.side_effect = None
            reset.reset_mock()
            epoch = revision_queue.drain_pending(self.root)
            assert epoch
            assert epoch == revision_queue.drain_pending(self.root)
            reset.assert_called_once_with(self.root, {3, 4})
            discard.assert_not_called()
            assert not list(path.parent.iterdir())

    def test_active_withdrawal_defers_publication(self) -> None:
        """Do not wait for or replay a live talk writer."""

        def check(*_args: object) -> None:
            with self.assertRaises(ValueError):
                revision_queue.drain_pending(self.root)

        with patch.object(
            enwiki_listing_dates, "invalidate", side_effect=check
        ):
            revision_invalidations.invalidate_talks(
                self.root, "enwiki", {5: 3}
            )
        assert revision_queue.drain_pending(self.root)
        assert not list((self.queues / "enwiki").iterdir())

    def test_large_history_keeps_bounded_receipts(self) -> None:
        """Recover all 50,000 revisions in bounded chunks."""
        bodies = {2**62 + index: 7 for index in range(50_000)}
        with (
            patch.object(
                attribution_checkpoints, "invalidate", side_effect=OSError
            ),
            self.assertRaises(OSError),
        ):
            revision_invalidations.invalidate(
                self.root, "zhwiki", {7, 8}, restricted=bodies
            )
        receipts = list(self.queues.glob("zhwiki/*.json"))
        assert len(receipts) > 1
        assert all(path.stat().st_size <= 512 * 1024 for path in receipts)
        with patch.object(revision_invalidations, "invalidate") as retry:
            assert revision_queue.drain_pending(self.root)
        assert set().union(*[hit.args[2] for hit in retry.call_args_list]) == {
            7,
            8,
        }
        assert (
            dict(
                pair
                for hit in retry.call_args_list
                for pair in hit.kwargs["restricted"].items()
            )
            == bodies
        )
        assert not list((self.queues / "zhwiki").iterdir())

    def test_backlog_drains_both_wikis_with_a_bounded_retry(self) -> None:
        """Stop publication while either wiki has pending batches."""
        for wiki in ("enwiki", "zhwiki"):
            self.stage(wiki)
            self.stage(wiki)
        with (
            patch.object(revision_queue, "_MAX_BATCHES", 1),
            patch.object(revision_history, "discard") as discard,
            patch.object(revision_invalidations, "invalidate"),
        ):
            with self.assertRaises(ValueError):
                revision_queue.drain_pending(self.root)
            assert discard.call_args_list == [
                call(self.root, "zhwiki", 3),
                call(self.root, "enwiki", 3),
            ]
            discard.reset_mock()
            with (
                collection_lease(self.root, "revision-invalidations-enwiki"),
                self.assertRaises(ValueError),
            ):
                revision_queue.drain_pending(self.root)
            discard.assert_called_once_with(self.root, "zhwiki", 3)
            discard.reset_mock()
            assert revision_queue.drain_pending(self.root)
            discard.assert_called_once_with(self.root, "enwiki", 3)

    def test_unreadable_receipt_and_racing_marker_block_refresh(self) -> None:
        """Require verified receipts and a stable epoch."""
        with (
            patch.object(
                revision_invalidations,
                "restriction_identity",
                side_effect=[(1,), (2,)],
            ),
            self.assertRaises(ValueError),
        ):
            revision_queue.drain_pending(self.root)
        self.stage("enwiki")
        (path,) = self.queues.glob("enwiki/*.json")
        path.write_text("{}")
        with self.assertRaises(ValueError):
            revision_queue.drain_pending(self.root)
        assert path.exists()
