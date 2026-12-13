"""Verify revision-scoped prose reuse, withdrawal and repair."""

# Test cases need precise counts and targeted algorithm changes.
# ruff: file-ignore[magic-value-comparison,private-member-access,pytest-unittest-raises-assertion]

import datetime as dt
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import polars as pl
from wiki_fixtures import OfflineSite

from data.articles import prose_measurements as store
from shared.sources import revisions
from shared.sources.revisions import RevisionContent
from shared.support.cache import FileReadCache
from tasks import prose

_STAMP = dt.datetime(2026, 12, 12, tzinfo=dt.UTC)
_SAMPLES = pl.DataFrame({
    "page_id": [1, 2],
    "revision_id": [101, 200002],
    "list_prose": [False, False],
    "at": [_STAMP, _STAMP],
})


def _revision(page: int, revision: int, text: str) -> RevisionContent:
    """Return an exact body with the digest checked by storage."""
    digest = hashlib.sha1(text.encode(), usedforsecurity=False).hexdigest()
    return RevisionContent(
        page, f"Page {page}", revision, _STAMP, digest, text
    )


def _collect(site: OfflineSite, runtime: Path, samples: pl.DataFrame) -> list:
    """Collect one previously verified batch without a deadline.

    Returns:
        Prose counts in the requested order.
    """
    return prose.measure_batch(site, runtime, samples, stopped=lambda: False)[
        "count"
    ].to_list()


class ProseMeasurementTests(TestCase):
    """Exercise the durable layer independently from web projections."""

    def setUp(self) -> None:
        """Keep archives and measurements in temporary data."""
        self.runtime = Path(self.enterContext(TemporaryDirectory()))
        self.zh = OfflineSite("zh", "wikipedia")
        self.en = OfflineSite("en", "wikipedia")
        self.source = self.enterContext(
            patch.object(
                revisions,
                "_download",
                return_value=(
                    {
                        101: _revision(1, 101, "正文文字"),
                        200002: _revision(2, 200002, ""),
                    },
                    set(),
                ),
            )
        )

    def test_unchanged_after_restart_skips_all_body_work(self) -> None:
        """A fresh process reads facts without opening bodies."""
        assert _collect(self.zh, self.runtime, _SAMPLES) == [4, 0]
        self.source.assert_called_once_with(
            self.zh,
            [101, 200002],
            {
                101: {"page_id": 1, "text_visible": True, "timestamp": _STAMP},
                200002: {
                    "page_id": 2,
                    "text_visible": True,
                    "timestamp": _STAMP,
                },
            },
            require_availability=True,
            deferred=None,
        )
        self.source.reset_mock()
        empty = FileReadCache(
            max_bytes=2**20, size=pl.DataFrame.estimated_size
        )
        with (
            patch.object(store, "_READS", empty),
            patch.object(prose, "_public_bodies", side_effect=AssertionError),
            patch.object(prose, "measure", side_effect=AssertionError),
            patch.object(store, "retain", side_effect=AssertionError),
        ):
            assert _collect(self.zh, self.runtime, _SAMPLES) == [4, 0]
        self.source.assert_not_called()

    def test_projects_policies_and_algorithm_are_independent(self) -> None:
        """Scope IDs to wikis and reparse only the affected policy."""
        samples = _SAMPLES.head(1)
        self.source.return_value = (
            {101: _revision(1, 101, "正文文字")},
            set(),
        )
        assert _collect(self.zh, self.runtime, samples) == [4]
        self.source.return_value = (
            {101: _revision(1, 101, "Two words")},
            set(),
        )
        assert _collect(self.en, self.runtime, samples) == [2]
        self.source.reset_mock()
        changed = samples.with_columns(pl.lit(value=True).alias("list_prose"))
        with patch.object(prose, "measure", wraps=prose.measure) as measure:
            assert _collect(self.zh, self.runtime, changed) == [4]
            assert _collect(self.zh, self.runtime, samples) == [4]
            assert _collect(self.en, self.runtime, samples) == [2]
            measure.assert_called_once()
            with patch.object(store, "VERSION", "v5"):
                assert _collect(self.zh, self.runtime, samples) == [4]
                assert _collect(self.zh, self.runtime, samples) == [4]
            assert measure.call_count == 2
        self.source.assert_not_called()

    def test_withdrawal_and_corruption_are_selective(self) -> None:
        """Rebuild a withdrawn or corrupt shard from verified bodies."""
        assert _collect(self.zh, self.runtime, _SAMPLES) == [4, 0]
        self.source.reset_mock()
        store.invalidate(self.runtime, "zhwiki", _SAMPLES.head(1))
        with patch.object(prose, "measure", wraps=prose.measure) as measure:
            assert _collect(self.zh, self.runtime, _SAMPLES) == [4, 0]
            measure.assert_called_once_with(
                self.zh, "正文文字", include_template_values=False
            )
            measure.reset_mock()
            path = store._path(self.runtime, "zhwiki", 2)
            path.write_bytes(b"broken parquet")
            with self.assertLogs(store.__name__, level="WARNING"):
                assert _collect(self.zh, self.runtime, _SAMPLES) == [4, 0]
            measure.assert_called_once_with(
                self.zh, "", include_template_values=False
            )
            assert _collect(self.zh, self.runtime, _SAMPLES) == [4, 0]
            measure.assert_called_once()
        self.source.assert_not_called()

    def test_conflicting_ownership_rejects_entire_batch(self) -> None:
        """Avoid assigning one body's prose to a different page."""
        samples = _SAMPLES.with_columns(
            pl.lit(101, dtype=pl.Int64).alias("revision_id")
        )
        with self.assertRaisesRegex(ValueError, "Invalid public revision"):
            _collect(self.zh, self.runtime, samples)
        self.source.assert_not_called()

    def test_moved_or_unavailable_revisions_are_not_credited(self) -> None:
        """Reject other pages' text and record no derived values."""
        with (
            patch.object(
                prose,
                "read_revision_contents",
                return_value={
                    101: _revision(42, 101, "Hidden"),
                    200002: None,
                },
            ),
            patch.object(prose, "measure", side_effect=AssertionError),
        ):
            assert _collect(self.zh, self.runtime, _SAMPLES) == [None, None]
        assert not list((self.runtime / "data/parsed").glob("*prose*"))
