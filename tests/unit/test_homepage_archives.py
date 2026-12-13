"""Verify complete FA/GA inventories and durable daily refreshes."""

# Exercise the source and storage boundaries without live wiki requests.
# ruff: file-ignore[private-member-access, pytest-unittest-raises-assertion]

import datetime as dt
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import polars as pl
from wiki_fixtures import OfflineSite

from data.articles import homepage_archive
from data.runtime.progress import progress_updates, progress_work
from shared.sources.quarry import revisions
from tasks.zhwiki import homepage_archives

_NOW = dt.datetime(2026, 11, 9, 12, tzinfo=dt.UTC)


def _appearance(day: dt.date) -> pl.DataFrame:
    """Build one complete archive observation for storage checks.

    Returns:
        Typed historical source evidence with a stable subject ID.
    """
    return pl.DataFrame(
        [
            {
                "page_id": 123,
                "title": "Game",
                "field": "maindateFA",
                "date": day,
                "source_title": (
                    f"Wikipedia:典范条目/{day.year}年{day.month}月{day.day}日"
                ),
                "source_revision": 456,
                "source_timestamp": _NOW - dt.timedelta(days=3),
                "observed_at": _NOW,
            },
        ],
        schema=homepage_archive.SCHEMA,
    )


class HomepageArchiveStorageTests(TestCase):
    """Keep complete inventories separate from disposable results."""

    def setUp(self) -> None:
        """Create an isolated durable runtime destination."""
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / "data/parsed/homepage-archives.parquet"

    def test_initial_inventory_and_daily_append_reuse_previous_coverage(
        self,
    ) -> None:
        """Inventory once and preserve dates during daily append."""
        first = dt.date(2010, 1, 2)
        second = dt.date(2026, 11, 8)
        initial = Mock(return_value=_appearance(first))
        homepage_archive.refresh(self.path, second, initial)
        initial.assert_called_once_with(None)
        homepage_archive.refresh(self.path, second, initial)
        assert initial.call_count == 1
        later = Mock(return_value=_appearance(second))
        result = homepage_archive.refresh(
            self.path,
            second + dt.timedelta(days=1),
            later,
        )
        later.assert_called_once_with(second)
        assert result["date"].to_list() == [first, second]
        assert homepage_archive.read(self.path)[0].equals(result)

    def test_failed_source_or_replace_keeps_previous_inventory(self) -> None:
        """Retain coverage and evidence after a failed pass."""
        through = dt.date(2026, 11, 7)
        homepage_archive.refresh(
            self.path,
            through,
            lambda _day: _appearance(through),
        )
        before = self.path.read_bytes()
        with self.assertRaises(OSError):
            homepage_archive.refresh(
                self.path,
                through + dt.timedelta(days=1),
                Mock(side_effect=OSError("source failed")),
            )
        assert self.path.read_bytes() == before
        with (
            patch.object(Path, "replace", side_effect=OSError("disk failed")),
            self.assertRaises(OSError),
        ):
            homepage_archive.refresh(
                self.path,
                through + dt.timedelta(days=1),
                lambda _day: _appearance(through + dt.timedelta(days=1)),
            )
        assert self.path.read_bytes() == before

    def test_future_evidence_and_corrupt_file_are_rejected(self) -> None:
        """Exclude future schedules from durable display history."""
        with self.assertRaises(ValueError):
            homepage_archive.refresh(
                self.path,
                _NOW.date() - dt.timedelta(days=1),
                lambda _day: _appearance(_NOW.date()),
            )
        self.path.write_bytes(b"damaged file")
        with self.assertRaises(ValueError):
            homepage_archive.read(self.path)


class HomepageArchiveCollectionTests(TestCase):
    """Exclude future and introduction pages from source selection."""

    @staticmethod
    def test_replica_inventory_retains_namespace_aware_titles() -> None:
        """Build canonical source titles from a typed Replica result."""
        replica = Mock()
        replica.query.return_value.collect.return_value = pl.DataFrame({
            "page_id": [789],
            "namespace": [4],
            "title": ["典范条目/2020年1月2日"],
            "revision_id": [456],
            "parent_id": [321],
            "timestamp": ["20200101230000"],
            "hidden": [0],
            "redirect": [0],
        })
        with patch.object(revisions, "_replica", return_value=replica):
            rows = revisions.dated_archive_revisions(
                OfflineSite("zh", "wikipedia"),
                homepage_archives._ROOTS,
            )
        replica.query.assert_called_once()
        statement = replica.query.call_args.args[0].compile()
        assert "revision.rev_id = page.page_latest" in str(statement)
        assert "典范条目/0" in statement.params.values()
        assert "优良条目/0" in statement.params.values()
        assert rows["Wikipedia:典范条目/2020年1月2日"] == {
            "title": "Wikipedia:典范条目/2020年1月2日",
            "namespace": 4,
            "redirect": 0,
            "page_id": 789,
            "revision_id": 456,
            "parent_id": 321,
            "timestamp": dt.datetime(2020, 1, 1, 23, tzinfo=dt.UTC),
            "text_visible": True,
        }

    @staticmethod
    def _heads(titles: list[str]) -> dict[str, dict]:
        """Create an identity and visibility record per dated title.

        Returns:
            Exact, independently changeable archive heads.
        """
        return {
            title: {
                "page_id": offset + 1,
                "title": title,
                "revision_id": offset + 456,
                "timestamp": _NOW - dt.timedelta(days=3),
                "text_visible": True,
            }
            for offset, title in enumerate(titles)
        }

    @staticmethod
    def _contents(
        _site: object,
        identifiers: dict[int, dict],
        **_kwargs: object,
    ) -> dict[int, Mock | None]:
        """Read visible archive sources by exact revision identity.

        Returns:
            Fixture transclusions and explicit hidden results.
        """
        return {
            key: Mock(text="{{Wikipedia:典范条目/Game}}")
            if row["text_visible"]
            else None
            for key, row in identifiers.items()
        }

    def setUp(self) -> None:
        """Resolve fixture archive subjects without network access."""
        self.read = Mock()
        self.read.site = OfflineSite("zh", "wikipedia")
        self.read.resolve.return_value = "Game"
        self.read.resolve_page_id.return_value = 123
        self.read.should_yield.return_value = False
        self.sources = self.enterContext(
            patch.object(homepage_archives, "dated_archive_revisions")
        )
        self.preload = self.enterContext(
            patch.object(
                homepage_archives,
                "read_revision_contents",
                side_effect=self._contents,
            )
        )

    def test_first_scan_batches_all_historical_daily_sources(self) -> None:
        """Capture repeated displays with stable IDs and revisions."""
        titles = [
            "Wikipedia:典范条目/2010年1月2日",
            "Wikipedia:典范条目/2020年3月4日",
            "Wikipedia:典范条目/2026年11月10日",
            "Wikipedia:典范条目/Game",
        ]
        self.sources.return_value = self._heads(titles)
        updates = []
        with (
            progress_updates(updates.append),
            progress_work("homepage-archives"),
        ):
            observed = homepage_archives._acquire(
                self.read,
                _NOW.date() - dt.timedelta(days=1),
                None,
                _NOW,
            )
        assert observed["date"].to_list() == [
            dt.date(2010, 1, 2),
            dt.date(2020, 3, 4),
        ]
        assert observed["page_id"].to_list() == [123, 123]
        self.sources.assert_called_once()
        self.preload.assert_called_once()
        assert list(self.preload.call_args.args[1]) == [456, 457]
        measured = [row for row in updates if row["current"] is not None]
        assert [(row["current"], row["total"]) for row in measured] == [
            (0, 2),
            (2, 2),
            (0, 0),
        ]
        assert all(row["work"] == "homepage-archives" for row in measured)

    def test_interrupted_inventory_reuses_verified_direct_pages(self) -> None:
        """Resume after a batch and recheck visibility and ownership."""
        path = Path(self.enterContext(TemporaryDirectory())) / "daily.parquet"
        titles = [
            f"Wikipedia:典范条目/{year}年1月1日" for year in range(1960, 2011)
        ]
        rows = self._heads(titles)
        self.sources.return_value = rows
        self.read.should_yield.side_effect = [False, False, True]
        with self.assertRaises(TimeoutError):
            homepage_archives.collect(self.read, path, now=_NOW)
        assert not path.exists()
        self.preload.assert_called_once()
        assert list(self.preload.call_args.args[1]) == list(range(456, 506))
        rows[titles[0]]["page_id"] = 101
        rows[titles[1]]["text_visible"] = False
        rows[titles[2]]["revision_id"] = 1000
        self.read.should_yield.side_effect = None
        self.preload.reset_mock()
        with patch.object(
            homepage_archives, "_subject", wraps=homepage_archives._subject
        ) as parse:
            result = homepage_archives.collect(self.read, path, now=_NOW)
        self.preload.assert_called_once()
        assert list(self.preload.call_args.args[1]) == [456, 457, 1000, 506]
        assert parse.call_count == len([456, 1000, 506])
        assert result.height == len(titles) - 1
        assert titles[1] not in result["source_title"]
        assert not list(path.parent.glob("*progress.parquet"))
        self.preload.reset_mock()
        homepage_archives.collect(self.read, path, now=_NOW)
        self.preload.assert_not_called()

    def test_daily_reconciliation_excludes_hidden_and_restores(self) -> None:
        """Recheck visibility without reading unchanged text."""
        through = _NOW.date() - dt.timedelta(days=1)
        day = through - dt.timedelta(days=homepage_archives._RECONCILE_DAYS)
        old = _appearance(day)
        title = old["source_title"][0]
        heads = self._heads([title])
        with patch.object(
            homepage_archives, "current_title_revisions", return_value=heads
        ):
            matched = homepage_archives._reconcile(
                self.read, through, _NOW, old, through
            )
            assert matched.equals(old)
            self.preload.assert_not_called()
            heads[title]["text_visible"] = False
            hidden = homepage_archives._reconcile(
                self.read, through, _NOW, old, through
            )
            assert hidden.is_empty()
            heads[title]["text_visible"] = True
            restored = homepage_archives._reconcile(
                self.read, through, _NOW, hidden, through
            )
            assert title in restored["source_title"]
