"""Verify saved quality-author activity and offline source reads."""

# Keep explicit source identities and expected scalar observations.
# ruff: file-ignore[pytest-unittest-raises-assertion, private-member-access]

from __future__ import annotations

import datetime as dt
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import polars as pl
from sqlalchemy import Table
from sqlalchemy.dialects import mysql
from sqlalchemy.sql.visitors import iterate

from data.articles import quality_authors as store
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
        source = pl.DataFrame({
            "name": ["Yumeto", "Newbamboo"],
            "last_active": ["20261109180000", None],
        })
        replica = Mock()
        replica.query.return_value.collect.return_value = source
        site = Mock()
        with patch.object(users.Replica, "from_site", return_value=replica):
            observed = users.fetch_user_activity(site, ["Yumeto", "Newbamboo"])
        assert observed.schema == pl.Schema(users.SCHEMA)
        assert observed["last_active"].to_list() == [_EDIT, None]
        statement = replica.query.call_args.args[0]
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

    @staticmethod
    def test_empty_names_do_not_connect() -> None:
        """Keep an empty inference set inert."""
        with patch.object(users.Replica, "from_site") as connect:
            assert users.fetch_user_activity(Mock(), []).is_empty()
        connect.assert_not_called()

    @staticmethod
    def test_collection_retains_unknown_activity_for_missing_accounts() -> (
        None
    ):
        """Record activity independently from listing dates."""
        names = pl.DataFrame({"name": ["Yumeto", "Newbamboo"]})
        observed = pl.DataFrame(
            [{"name": "Yumeto", "last_active": _EDIT}],
            schema=users.SCHEMA,
        )
        with (
            patch.object(
                collector.current_quality,
                "author_activity_names",
                return_value=names,
            ),
            patch.object(
                store,
                "load_activity",
                return_value=pl.DataFrame(schema=store.ACTIVITY_SCHEMA),
            ),
            patch.object(
                collector,
                "fetch_user_activity",
                return_value=observed,
            ),
            patch.object(store, "save_activity") as save,
        ):
            collector.refresh_quality_author_activity(Mock())
        result = save.call_args.args[1].sort("name")
        assert result["last_active"].to_list() == [None, _EDIT]
        assert result["observed_at"].null_count() == 0

    @staticmethod
    def test_source_failure_preserves_previous_saved_activity() -> None:
        """Preserve saved activity after a replica failure."""
        with (
            patch.object(
                collector.current_quality,
                "author_activity_names",
                return_value=pl.DataFrame({"name": ["Yumeto"]}),
            ),
            patch.object(
                store,
                "load_activity",
                return_value=pl.DataFrame(schema=store.ACTIVITY_SCHEMA),
            ),
            patch.object(
                collector,
                "fetch_user_activity",
                side_effect=OSError,
            ),
            patch.object(store, "save_activity") as save,
            patch.object(collector._LOGGER, "warning") as warning,
        ):
            collector.refresh_quality_author_activity(Mock())
        save.assert_not_called()
        warning.assert_called_once()
