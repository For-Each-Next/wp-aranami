"""Verify saved quality-author activity and offline source reads."""

# Keep explicit source identities and expected scalar observations.
# ruff: file-ignore[pytest-unittest-raises-assertion, private-member-access]

from __future__ import annotations

import datetime as dt
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import polars as pl
from sqlalchemy import Table
from sqlalchemy.dialects import mysql
from sqlalchemy.sql.visitors import iterate

from data.articles import quality_authors as store
from shared.project_base import ProjectBase
from shared.sources.quarry import users
from tasks.articles import quality_authors as collector

_NOW = dt.datetime(2026, 11, 10, 8, tzinfo=dt.UTC)
_EDIT = dt.datetime(2026, 11, 9, 18, tzinfo=dt.UTC)


def _activity(
    *,
    name: str = "Yumeto",
    last_active: dt.datetime | None = _EDIT,
    observed_at: dt.datetime = _NOW,
) -> pl.DataFrame:
    """Prepare one explicit activity observation.

    Returns:
        Typed rows with independent edit and capture times.
    """
    return pl.DataFrame(
        [
            {
                "name": name,
                "last_active": last_active,
                "observed_at": observed_at,
            },
        ],
        schema=store.ACTIVITY_SCHEMA,
    )


class QualityActivityStorageTests(TestCase):
    """Distinguish known, unknown and failed activity observations."""

    def setUp(self) -> None:
        """Allocate isolated runtime storage."""
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "activity.parquet"

    def test_first_use_and_unknown(self) -> None:
        """Keep missing storage empty and unknown times nullable."""
        assert store.load_activity(self.path).schema == pl.Schema(
            store.ACTIVITY_SCHEMA,
        )
        assert store.load_activity(self.path).is_empty()
        unknown = _activity(last_active=None)
        store.save_activity(self.path, unknown)
        assert store.load_activity(self.path).equals(unknown)

    def test_stale_observation_cannot_replace_newer(self) -> None:
        """Ignore a delayed collector's older observation."""
        current = _activity()
        store.save_activity(self.path, current)
        store.save_activity(
            self.path,
            _activity(
                last_active=None,
                observed_at=_NOW - dt.timedelta(hours=1),
            ),
        )
        assert store.load_activity(self.path).equals(current)

    def test_bad_observation_preserves_existing_file(self) -> None:
        """Reject duplicate identities and impossible edit times."""
        store.save_activity(self.path, _activity())
        previous = self.path.read_bytes()
        for invalid in (
            pl.concat([_activity(), _activity()]),
            _activity(last_active=_NOW + dt.timedelta(seconds=1)),
            _activity(name="<unsafe>"),
        ):
            with self.assertRaises(ValueError):
                store.save_activity(self.path, invalid)
            assert self.path.read_bytes() == previous

    def test_failed_write_preserves_previous(self) -> None:
        """Leave the selected file intact when serialization fails."""
        store.save_activity(self.path, _activity())
        previous = self.path.read_bytes()
        with (
            patch.object(pl.DataFrame, "write_parquet", side_effect=OSError),
            self.assertRaises(OSError),
        ):
            store.save_activity(self.path, _activity(name="Newbamboo"))
        assert self.path.read_bytes() == previous
        assert not list(self.path.parent.glob("tmp*"))

    def test_rotation_eviction_keeps_newest_observations(self) -> None:
        """Retire stale entries when an account cohort changes."""
        store.save_activity(self.path, _activity(), max_rows=1)
        latest = _activity(
            name="Newbamboo", observed_at=_NOW + dt.timedelta(minutes=15)
        )
        store.save_activity(self.path, latest, max_rows=1)
        store.save_activity(self.path, _activity(), max_rows=1)
        assert store.load_activity(self.path, max_rows=1).equals(latest)

    def test_reject_unsafe_and_corrupt_storage(self) -> None:
        """Reject symlinks and malformed saved evidence."""
        actual = self.path.with_name("actual.parquet")
        store.save_activity(actual, _activity())
        self.path.symlink_to(actual)
        with self.assertRaises(OSError):
            store.load_activity(self.path)
        self.path.unlink()
        self.path.write_bytes(b"broken")
        with self.assertRaises(ValueError):
            store.load_activity(self.path)


class QualityActivitySourceTests(TestCase):
    """Query indexed public metadata without touching live sources."""

    @staticmethod
    def test_source_query_uses_registered_actors_and_latest_revision() -> None:
        """Read edit times while excluding concealed identities."""
        statement = users.activity_statement(("Yumeto", "Newbamboo"))
        sql = str(
            statement.compile(
                dialect=mysql.dialect(),
                compile_kwargs={"literal_binds": True},
            ),
        )
        assert "actor.actor_name IN" in sql
        assert "actor.actor_user IS NOT NULL" in sql
        assert "FROM revision_userindex" in sql
        assert "FROM revision \n" not in sql
        assert "revision_userindex.rev_actor = actor.actor_id" in sql
        assert "revision_userindex.rev_deleted & 4 = 0" in sql
        assert (
            "ORDER BY revision_userindex.rev_timestamp DESC, "
            "revision_userindex.rev_id DESC" in sql
        )
        assert "LIMIT 1" in sql
        assert {
            node.name for node in iterate(statement) if isinstance(node, Table)
        } == {"actor", "revision_userindex"}

    def test_empty_and_oversized_activity_branches_are_rejected(self) -> None:
        """Keep activity reads inside the bounded statement."""
        with self.assertRaises(ValueError):
            users.activity_statement(())
        with self.assertRaises(ValueError):
            users.activity_statement(
                ("Author",) * (users.MAX_ACTIVITY_NAMES + 1)
            )

    def test_rebuild_invalid_activity_with_fresh_capture(self) -> None:
        """Rebuild a damaged rotation only after a fresh observation."""
        base = ProjectBase(
            _NOW,
            pl.DataFrame(),
            pl.DataFrame(),
            activity=_activity().drop("observed_at"),
        )
        with (
            TemporaryDirectory() as temporary,
            patch.object(
                collector.current_quality,
                "author_activity_names",
                return_value=_activity().select("name"),
            ),
        ):
            runtime = Path(temporary)
            path = runtime / store.ACTIVITY_PATH
            path.parent.mkdir(parents=True)
            path.write_bytes(b"truncated")
            with self.assertLogs(collector.__name__, "WARNING"):
                names = collector.activity_names(runtime, "zhwiki")
            assert names == ("Yumeto",)
            assert path.read_bytes() == b"truncated"
            with self.assertLogs(store.__name__, "WARNING"):
                collector.record_activity(runtime, "zhwiki", base)
            assert store.load_activity(path).equals(_activity())
            assert collector.activity_names(runtime, "anotherwiki") == ()

    @staticmethod
    def test_both_wikis_record_one_query_time_and_rotate_accounts() -> None:
        """Rotate accounts using the shared SQL timestamp."""
        names = pl.DataFrame({
            "name": ["Yumeto", "Newbamboo", "Gap", "<unsafe>"]
        })
        base = ProjectBase(
            _NOW,
            pl.DataFrame(),
            pl.DataFrame(),
            activity=_activity().drop("observed_at"),
        )
        with TemporaryDirectory() as temporary:
            runtime = Path(temporary)
            for wiki, source in (
                ("zhwiki", collector.current_quality),
                ("enwiki", collector.enwiki_directory),
            ):
                with (
                    patch.object(collector, "MAX_ACTIVITY_NAMES", 2),
                    patch.object(
                        source, "author_activity_names", return_value=names
                    ),
                ):
                    collector.record_activity(runtime, wiki, base)
                    with patch.object(
                        store, "stage_table", side_effect=AssertionError
                    ):
                        collector.record_activity(runtime, wiki, base)
                    assert collector.activity_names(runtime, wiki) == (
                        "Gap",
                        "Newbamboo",
                    )
                    other = ProjectBase(
                        _NOW + dt.timedelta(minutes=15),
                        pl.DataFrame(),
                        pl.DataFrame(),
                        activity=pl.concat([
                            _activity(name="Gap", last_active=None),
                            _activity(name="Newbamboo"),
                        ]).drop("observed_at"),
                    )
                    collector.record_activity(runtime, wiki, other)
                    assert collector.activity_names(runtime, wiki) == (
                        "Yumeto",
                        "Gap",
                    )
                    saved = (
                        store.load_activity(runtime / store.ACTIVITY_PATH)
                        if wiki == "zhwiki"
                        else collector.enwiki_directory.read_author_activity(
                            runtime
                        )
                    )
                    assert saved.sort("name").rows() == [
                        ("Gap", None, other.observed_at),
                        ("Newbamboo", _EDIT, other.observed_at),
                        ("Yumeto", _EDIT, base.observed_at),
                    ]

    @staticmethod
    def test_bad_activity_does_not_block_the_base_capture() -> None:
        """Defer activity when the prior observations are damaged."""
        with (
            TemporaryDirectory() as temporary,
            patch.object(
                collector.current_quality,
                "author_activity_names",
                side_effect=ValueError,
            ),
            patch.object(collector._LOGGER, "warning") as warning,
        ):
            assert collector.activity_names(Path(temporary), "zhwiki") == ()
            warning.assert_called_once()
