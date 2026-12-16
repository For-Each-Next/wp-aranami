"""Verify revision text reuse with fresh historical evidence."""

# ruff: file-ignore[pytest-unittest-raises-assertion, magic-value-comparison]

from __future__ import annotations

import datetime as dt
import hashlib
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

import polars as pl
from pywikibot.exceptions import NoPageError
from wiki_fixtures import offline_site

from shared.sources.revisions import RevisionTextCache, revision_text_cache
from shared.sources.wiki import WikiReader
from shared.support.activity import activity_observer
from shared.support.cache import ParquetCache
from shared.support.dataset_activity import dataset_observer

_NOW = dt.datetime(2026, 10, 31, tzinfo=dt.UTC)


def _sha(text: str) -> str:
    """Return the MediaWiki content digest for a fixture.

    Returns:
        Hexadecimal SHA-1 digest.
    """
    return hashlib.sha1(text.encode(), usedforsecurity=False).hexdigest()


def _write(path: Path, frame: pl.DataFrame, contract: str) -> None:
    """Retain a fixture with its own revision-text contract.

    Args:
        path: Disposable test cache destination.
        frame: Exact typed fixture observations.
        contract: Revision-text format identity written in metadata.
    """
    ParquetCache(
        schema=frame.schema,
        contract=contract,
        max_rows=5000,
        max_bytes=16 * 1024 * 1024,
    ).write(path, frame)


class TestRevisionTextCache(TestCase):
    """Exercise storage and freshly selected revision identities."""

    @staticmethod
    def test_revision_cache_is_private_during_collection() -> None:
        """Keep reused revision text out of public dataset copies."""
        sources, updates = Mock(), Mock()
        with (
            tempfile.TemporaryDirectory() as directory,
            activity_observer(sources),
            dataset_observer(updates),
        ):
            path = Path(directory) / "cache" / "revision-contents"
            cache = RevisionTextCache(path, _NOW)
            cache.put(1, "body")
            cache.save()
            loaded = RevisionTextCache(path, _NOW)
            assert loaded.get(1, _sha("body")) == "body"
            loaded.save()
        sources.assert_not_called()
        updates.assert_not_called()

    @staticmethod
    def test_round_trip_expiry_corruption_and_hidden_hash() -> None:
        """Reuse exact text and reject expired or corrupt entries."""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "revisions.parquet"
            cache = RevisionTextCache(path, _NOW)
            cache.put(1, "old")
            cache.put(2, "")
            cache.save()
            loaded = RevisionTextCache(path, _NOW)
            assert loaded.get(1, _sha("old")) == "old"
            assert loaded.get(2, _sha("")) == ""  # ruff: ignore[compare-to-empty-string]
            assert loaded.get(1, None) is None
            assert loaded.get(1, _sha("changed")) is None
            expired = RevisionTextCache(path, _NOW + dt.timedelta(days=31))
            assert expired.get(1, _sha("old")) is None
            frame = pl.read_parquet(path).with_columns(
                pl.lit("bad").alias("text"),
            )
            _write(path, frame, "newsletter-revision-text:1")
            assert RevisionTextCache(path, _NOW).get(1, _sha("old")) is None
            path.write_bytes(b"corrupt")
            assert RevisionTextCache(path, _NOW).get(1, _sha("old")) is None

    @staticmethod
    def test_failed_write_preserves_previous_cache() -> None:
        """Preserve valid text after a failed write."""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "revisions.parquet"
            cache = RevisionTextCache(path, _NOW)
            cache.put(1, "old")
            cache.save()
            original = path.read_bytes()
            cache.put(2, "new")
            with patch(
                "shared.sources.revisions.ParquetCache.write",
                side_effect=OSError("unavailable"),
            ):
                cache.save()
            assert path.read_bytes() == original

    @staticmethod
    def test_changed_or_absent_contract_rebuilds_matching_schema() -> None:
        """Reject obsolete text contracts even with current columns."""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "revisions.parquet"
            current = RevisionTextCache(path, _NOW)
            current.put(1, "old")
            current.save()
            frame = pl.read_parquet(path)
            _write(path, frame, "newsletter-revision-text:0")
            assert RevisionTextCache(path, _NOW).get(1, _sha("old")) is None
            frame.write_parquet(path)
            assert RevisionTextCache(path, _NOW).get(1, _sha("old")) is None
            rebuilt = RevisionTextCache(path, _NOW)
            rebuilt.put(1, "fresh")
            rebuilt.save()
            assert (
                RevisionTextCache(path, _NOW).get(1, _sha("fresh")) == "fresh"
            )

    def test_reader_reuses_verified_pinned_bodies_and_cutoffs(self) -> None:
        """Read one batch and reject missing and hidden heads."""
        cache = RevisionTextCache(None, _NOW)
        cache.put(1, "old")
        cache.put(2, "new")
        cache.put(3, "restricted")
        reader = WikiReader(offline_site())
        reader.now = _NOW
        earlier = _NOW - dt.timedelta(days=1)
        windows = [("Game", earlier), ("Game", _NOW), ("Hidden", _NOW)]
        metadata = {
            window: {
                "page_id": 42,
                "title": window[0],
                "timestamp": window[1] - dt.timedelta(hours=1),
                "revision_id": index,
                "parent_id": index - 1,
                "text_visible": window[0] != "Hidden",
            }
            for index, window in enumerate(windows, start=1)
        }
        windows.append(("Missing", _NOW))
        with (
            revision_text_cache(None, factory=lambda _wiki: cache),
            patch(
                "shared.sources.wiki.source_revisions_at",
                return_value=metadata,
            ) as query,
            patch(
                "shared.sources.wiki.current_title_revisions",
                return_value={"Game": metadata["Game", _NOW]},
            ) as current,
            patch("shared.sources.wiki.source_revision") as single,
            patch("shared.sources.revisions._download") as download,
        ):
            reader.prime_history(windows)
            reader.prime_history(windows)
            reader.prime(["Game"])
            assert reader("Game") == "new"
            assert reader.source_timestamps["Game"] == _NOW - dt.timedelta(
                hours=1
            )
            assert reader.at("Game", earlier) == "old"
            assert reader.revision_id("Game") == 1
            assert reader.source_timestamps["Game"] == earlier - dt.timedelta(
                hours=1
            )
            assert reader.at("Game", _NOW) == "new"
            assert reader.revision_id("Game") == 2
            assert reader.source_timestamps["Game"] == _NOW - dt.timedelta(
                hours=1
            )
            for title in ("Missing", "Hidden"):
                with self.assertRaises(NoPageError):
                    reader.at(title, _NOW)
                assert title not in reader.source_timestamps
        assert cache.get(3, _sha("restricted")) is None
        query.assert_called_once()
        current.assert_called_once()
        single.assert_not_called()
        download.assert_not_called()
        assert reader.sources["Game"]["url"].endswith("oldid=2")

    def test_failed_metadata_recheck_never_uses_cached_text(self) -> None:
        """Propagate a failed historical source selection."""
        cache = RevisionTextCache(None, _NOW)
        cache.put(1, "old")
        reader = WikiReader(offline_site())
        with (
            revision_text_cache(None, factory=lambda _wiki: cache),
            patch("shared.sources.wiki.source_revision", side_effect=OSError),
            self.assertRaises(OSError),
        ):
            reader.at("Game", _NOW)

    @staticmethod
    def test_retention_bounds_and_preview_isolation() -> None:
        """Bound files and separate preview source observations."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            live = root / "cache" / "newsletter-revisions.parquet"
            preview = root / "dry-run" / "newsletter-revisions.parquet"
            cache = RevisionTextCache(live, _NOW)
            cache.put(1, "live")
            cache.put(2, "second")
            cache.put(3, "third")
            with patch("shared.sources.revisions._MAX_ROWS", 2):
                cache.save()
            assert pl.read_parquet(live).height == 2
            original = live.read_bytes()
            dry = RevisionTextCache(preview, _NOW)
            assert dry.get(3, _sha("third")) is None
            dry.put(3, "preview")
            dry.save()
            assert live.read_bytes() == original
