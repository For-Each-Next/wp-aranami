"""Exercise one-statement project generations without a network."""

# Use the suite's unittest exception assertions for persisted contracts.
# ruff: file-ignore[pytest-unittest-raises-assertion]

import datetime as dt
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import override
from unittest import TestCase
from unittest.mock import Mock, patch

import polars as pl
from polars.testing import assert_frame_equal

from data import project_base as base
from shared.project_base import MEMBER_SCHEMA, TABLE_SCHEMAS, ProjectBase

_CYCLE = dt.datetime(2026, 12, 1, 10, 30, tzinfo=dt.UTC)
_QUARTER = dt.timedelta(minutes=15)
_LATENCY = dt.timedelta(seconds=1, microseconds=234567)
_WIKI = "enwiki"
_PROJECT = "Video games"


def _observed(
    cycle: dt.datetime = _CYCLE,
    **fields: object,
) -> ProjectBase:
    row = {
        "membership_project": _PROJECT,
        "page_id": 1,
        "page_namespace": 0,
        "page_title": "A",
        "page_length": 80,
        "page_revision": 11,
        "page_rev_timestamp": _CYCLE - dt.timedelta(days=1),
        "page_is_redirect": 0,
        "page_deleted": 0,
        "page_user": "Editor",
        "page_user_id": 8,
        **fields,
    }
    return ProjectBase(
        observed_at=cycle + _LATENCY,
        members=pl.DataFrame([row], schema=MEMBER_SCHEMA),
        **{
            name: pl.DataFrame(schema=schema)
            for name, schema in TABLE_SCHEMAS.items()
            if name != "members"
        },
    )


class ProjectBaseTests(TestCase):
    """Check clocks, recovery and table reuse."""

    @override
    def setUp(self) -> None:
        """Use an isolated durable store for each test."""
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.selector = base.selector_path(_WIKI, runtime=self.root)

    def _save(self, slot: dt.datetime, **fields: object) -> ProjectBase:
        return base.capture(
            _WIKI,
            slot,
            lambda: _observed(slot, **fields),
            runtime=self.root,
        )

    def test_quarter_clock_and_content_reuse(self) -> None:
        """Reuse tables and advance only the query clock."""
        source = Mock(return_value=_observed())
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = [
                pool.submit(
                    base.capture,
                    _WIKI,
                    _CYCLE,
                    source,
                    runtime=self.root,
                )
                for _ in range(4)
            ]
            for job in futures:
                assert job.result().observed_at == _CYCLE + _LATENCY
        source.assert_called_once()
        within = _CYCLE + dt.timedelta(minutes=14)
        selected = base.read(_WIKI, cycle=within, runtime=self.root)
        assert selected is not None
        for name in TABLE_SCHEMAS:
            assert_frame_equal(
                getattr(selected, name),
                getattr(source.return_value, name),
            )
        with patch.object(base, "stage_table") as write:
            self._save(_CYCLE + _QUARTER)
            write.assert_not_called()
        with patch.object(base, "read_table", side_effect=AssertionError):
            assert base.observed_at(_WIKI, runtime=self.root) == (
                _CYCLE + _QUARTER + _LATENCY
            )
        assert base.read(_WIKI, runtime=self.root).observed_at == (
            _CYCLE + _QUARTER + _LATENCY
        )
        assert base.observed_at(_WIKI, cycle=within, runtime=self.root) == (
            _CYCLE + _LATENCY
        )
        assert len(list(self.selector.parent.glob("*.parquet"))) == len(
            TABLE_SCHEMAS
        )

    def test_query_crossing_midnight_is_rejected(self) -> None:
        """Reject a completion on the following UTC date."""
        self._save(_CYCLE)
        tomorrow = _CYCLE + dt.timedelta(days=1)
        with self.assertRaisesRegex(ValueError, "completion timestamp"):
            base.capture(
                _WIKI,
                _CYCLE + _QUARTER,
                lambda: _observed(tomorrow),
                runtime=self.root,
            )
        assert base.observed_at(_WIKI, runtime=self.root) == _CYCLE + _LATENCY

    def test_rotate_previous_and_keep_first_of_day(self) -> None:
        """Daily readers keep the same rows throughout the UTC day."""
        assert base.needs_daily(_WIKI, _CYCLE, runtime=self.root)
        for index in range(5):
            self._save(_CYCLE + _QUARTER * index, page_title=str(index))
        latest = _CYCLE + _QUARTER * 4
        assert not base.needs_daily(_WIKI, latest, runtime=self.root)
        assert base.members(
            _WIKI,
            _PROJECT,
            cycle=latest,
            runtime=self.root,
            daily=True,
        )["page_title"].to_list() == ["0"]
        assert base.members(
            _WIKI,
            _PROJECT,
            runtime=self.root,
        )["page_title"].to_list() == ["4"]
        assert (
            base.read(
                _WIKI,
                cycle=latest - _QUARTER * 2,
                runtime=self.root,
            )
            is None
        )
        retained = list(self.selector.parent.glob("members-*.parquet"))
        assert len(retained) == len({"latest", "previous", "daily"})
        tomorrow = _CYCLE + dt.timedelta(days=1)
        assert base.needs_daily(_WIKI, tomorrow, runtime=self.root)
        self._save(tomorrow, page_title="new day")
        assert (
            base.observed_at(
                _WIKI,
                runtime=self.root,
                daily=True,
            )
            == tomorrow + _LATENCY
        )

    def test_failed_publication_keeps_selected_rows(self) -> None:
        """A failed write preserves the accepted selection."""
        saved = self._save(_CYCLE)
        before = self.selector.read_bytes()
        with (
            patch.object(base, "atomic_writer", side_effect=OSError),
            self.assertRaises(OSError),
        ):
            self._save(_CYCLE + _QUARTER, page_revision=12)
        assert self.selector.read_bytes() == before
        current = base.read(_WIKI, runtime=self.root)
        assert_frame_equal(current.members, saved.members)
        self._save(_CYCLE + _QUARTER, page_revision=12)
        stale = Mock()
        with self.assertRaises(ValueError):
            base.capture(_WIKI, _CYCLE, stale, runtime=self.root)
        stale.assert_not_called()

    def test_corrupt_table_and_selector_repair(self) -> None:
        """Invalidate incomplete evidence before asking for a repair."""
        self._save(_CYCLE)
        table = next(self.selector.parent.glob("members-*.parquet"))
        for broken in (table, self.selector):
            broken.write_bytes(b"damaged")
            with self.assertRaises(ValueError):
                base.read(_WIKI, runtime=self.root)
            with self.assertLogs("data.project_base", level="WARNING"):
                expected = self._save(_CYCLE)
            assert_frame_equal(
                base.table(_WIKI, "members", runtime=self.root),
                expected.members,
            )

    def test_unsafe_or_incomplete_observations_cannot_publish(self) -> None:
        """Exclude malformed IDs, mixed projects and hidden authors."""
        for invalid in (
            {"page_id": 0},
            {"talk_revision": 12},
            {"membership_project": "Unrelated"},
            {"page_deleted": None},
            {"page_deleted": 4},
        ):
            with self.subTest(invalid), self.assertRaises(ValueError):
                self._save(_CYCLE, **invalid)
        with self.assertRaises(ValueError):
            base.capture(
                _WIKI, _CYCLE + _QUARTER, _observed, runtime=self.root
            )
        assert not self.selector.exists()
        self._save(_CYCLE, page_deleted=4, page_user=None, page_user_id=None)
        assert base.observed_at(_WIKI, runtime=self.root) == _CYCLE + _LATENCY

    def test_suppressed_or_lost_editors_are_erased(self) -> None:
        """Redact retained editor evidence and preserve daily rows."""
        original = self._save(
            _CYCLE,
            talk_page_id=3,
            talk_revision=12,
            talk_user="Writer",
            talk_user_id=9,
            talk_deleted=0,
        )
        source = next(self.selector.parent.glob("members-*.parquet"))
        self._save(
            _CYCLE + _QUARTER,
            page_deleted=4,
            page_user=None,
            page_user_id=None,
        )
        assert not source.exists()
        observed, daily = base.project_members(
            _WIKI,
            _PROJECT,
            runtime=self.root,
            daily=True,
        )
        assert observed == original.observed_at
        for prefix in ("page", "talk"):
            assert daily[f"{prefix}_user"].item() is None
            assert daily[f"{prefix}_user_id"].item() is None
            assert daily[f"{prefix}_deleted"].item() == 0
        assert daily["talk_revision"].equals(original.members["talk_revision"])
        self._save(_CYCLE + _QUARTER * 2)
        assert (
            base.members(
                _WIKI,
                _PROJECT,
                runtime=self.root,
            )["page_user"].item()
            == "Editor"
        )
        assert (
            base.members(
                _WIKI,
                _PROJECT,
                runtime=self.root,
                cycle=_CYCLE,
            )["page_user"].item()
            is None
        )

    def test_damaged_daily_input_is_recovered_on_rotation(self) -> None:
        """Reacquire daily-only tables if the source copy disappears."""
        self._save(_CYCLE)
        self._save(_CYCLE + _QUARTER)
        next(self.selector.parent.glob("discovery-*.parquet")).unlink()
        slot = _CYCLE + _QUARTER * 2
        assert base.needs_daily(_WIKI, slot, runtime=self.root)
        with self.assertLogs("data.project_base", level="WARNING"):
            selected = self._save(slot)
        assert base.read(_WIKI, runtime=self.root, daily=True).observed_at == (
            selected.observed_at
        )

    def test_wiki_and_preview_isolation(self) -> None:
        """Scope revision IDs by database and preview mode."""
        base.capture(_WIKI, _CYCLE, _observed, runtime=self.root, dry=True)
        assert not self.selector.exists()
        with self.assertRaises(FileNotFoundError):
            base.members(_WIKI, _PROJECT, runtime=self.root)
        base.capture(
            "zhwiki",
            _CYCLE,
            lambda: _observed(membership_project="电子游戏"),
            runtime=self.root,
        )
        assert base.read(_WIKI, runtime=self.root) is None
        assert base.read("zhwiki", runtime=self.root) is not None
        with self.assertRaises(ValueError):
            base.selector_path("../elsewhere", runtime=self.root)
        (self.root / "data/project-base/enwiki").symlink_to(self.root)
        with self.assertRaises(OSError):
            self._save(_CYCLE)
