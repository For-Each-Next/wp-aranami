"""Verify the reader for retained anniversary evidence."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

import polars as pl
from polars.testing import assert_frame_equal

from shared.support.cache import ParquetCache
from tasks.articles.history_archive import SCHEMA, retained_sources

_CACHE = ParquetCache(
    schema=SCHEMA,
    contract="today-in-history:1",
    max_rows=10,
    max_bytes=64 * 1024,
    observe=False,
)


def _saved_evidence() -> pl.DataFrame:
    """Return a retained source with redirect and article identities."""
    display_day = dt.date(2026, 10, 30)
    observed_at = dt.datetime(2026, 10, 31, 12, tzinfo=dt.UTC)
    title = "Wikipedia:历史上的今天/10月30日"
    target = "Wikipedia:历史上的今天/10月30日/桌面版"
    return pl.DataFrame(
        [
            {
                "date": display_day,
                "source_title": title,
                "source_page_id": 80,
                "revision_id": 123,
                "target_title": target,
                "target_page_id": 81,
                "target_revision_id": 124,
                "text": "[[Game]]",
                "redirects": [
                    {
                        "title": title,
                        "page_id": 80,
                        "revision_id": 123,
                        "text": f"#REDIRECT [[{target}]]",
                    },
                ],
                "observed_at": observed_at,
                "subjects": [
                    {
                        "linked_title": "Game",
                        "target_title": "Canonical game",
                        "target_page_id": 1,
                    },
                ],
                "subjects_observed_at": observed_at,
            },
        ],
        schema=SCHEMA,
    )


class AnniversaryArchiveTests(TestCase):
    """Keep saved evidence readable without a source client."""

    @staticmethod
    def test_retained_evidence_reads_both_cache_layouts() -> None:
        """Preserve raw revisions and observed subject identities."""
        evidence = _saved_evidence()
        with TemporaryDirectory() as directory:
            for name in ("today-in-history", "history.parquet"):
                path = Path(directory) / name
                _CACHE.write(path, evidence)
                assert_frame_equal(retained_sources(path), evidence)

    def test_missing_or_invalid_evidence_leaves_coverage_unknown(self) -> None:
        """Treat invalid historical claims as typed cache misses."""
        expected = pl.DataFrame(schema=SCHEMA)
        evidence = _saved_evidence()
        with TemporaryDirectory() as directory:
            path = Path(directory) / "history.parquet"
            assert_frame_equal(retained_sources(path), expected)
            assert_frame_equal(retained_sources(None), expected)
            wrong_revision = pl.lit(125, dtype=pl.Int64).alias("revision_id")
            incomplete_day = pl.col("observed_at").dt.date().alias("date")
            for invalid in (wrong_revision, incomplete_day):
                _CACHE.write(path, evidence.with_columns(invalid))
                with self.assertLogs(
                    "tasks.articles.history_archive",
                    "WARNING",
                ):
                    assert_frame_equal(retained_sources(path), expected)
            path.write_bytes(b"unreadable")
            assert_frame_equal(retained_sources(path), expected)
