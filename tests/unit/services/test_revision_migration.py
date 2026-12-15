"""Exercise revision migration with a local catalog and frames."""

# ruff: file-ignore[pytest-unittest-raises-assertion]

import datetime as dt
import json
from contextlib import chdir, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError

from data import project_revision_database as database
from data.collection_leases import collection_lease
from data.project_revision_archive import ProjectRevisionArchive
from runtime.backfills import revision_migration as migration
from runtime.services.__main__ import main as launch
from shared.support.files import atomic_json
from shared.toolforge.state import STATE_DIRECTORY

_NOW = dt.datetime(2026, 12, 11, 11, 15, tzinfo=dt.UTC)
_DATABASE = "s12345__aranami_project_revisions"


class TestRevisionMigration(TestCase):
    """Cover activation, interruptions and per-wiki worker bounds."""

    def setUp(self) -> None:
        """Create a selected private database with no external calls."""
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(chdir(self.root))
        self.path = (
            self.root / STATE_DIRECTORY / "project-revision-migration.json"
        )
        self.clock = self.enterContext(mock.patch.object(migration, "dt"))
        self.clock.time = dt.time
        self.clock.datetime.now.return_value = _NOW
        self.engine = create_engine("sqlite://")
        self.addCleanup(self.engine.dispose)
        self.enterContext(
            mock.patch.object(database, "_engine", return_value=self.engine)
        )
        (self.root / "state").mkdir()
        database.activate(self.root, _DATABASE)
        self.digest, self.archives = database.migration_archives(self.root)

    def _write(self, wiki: str, identifier: int) -> None:
        """Write one revision per frame to simulate old batches."""
        self.archives[wiki].put_batch([
            {
                "revision_id": identifier,
                "page_id": 1,
                "namespace": 0,
                "title": "Test",
                "timestamp": _NOW,
                "observed_ns": 1,
                "status": "available",
                "slots": {
                    "main": {"status": "available", "text": str(identifier)}
                },
            }
        ])

    def _advance(self) -> None:
        migration.advance(self.root, should_yield=lambda: False)

    def test_cli_pins_existing_frames_and_resumes(self) -> None:
        """Index once and leave subsequent writes out of the pass."""
        with self.engine.begin() as connection:
            connection.exec_driver_sql("DROP INDEX project_revision_day")
        self._write("zhwiki", 1)
        self._write("zhwiki", 2)
        self._advance()
        assert not self.path.exists()
        output = StringIO()
        with redirect_stdout(output):
            launch(["--migrate-project-revisions"])
        assert _DATABASE not in output.getvalue()
        report = json.loads(output.getvalue())
        assert report["index_created"]
        assert report["coverage"]["zhwiki"] == {
            "total": 2,
            "dated": 2,
            "first": _NOW.isoformat(),
            "last": _NOW.isoformat(),
        }
        assert not report["wikis"]["enwiki"]["through"]
        self._write("zhwiki", 3)
        assert migration.pending(self.root)
        self._advance()
        assert not migration.pending(self.root)
        second = migration.start(self.root)
        assert not second["index_created"]
        ceiling = report["wikis"]["zhwiki"]["through"]
        assert second["wikis"]["zhwiki"] == {
            "through": ceiling,
            "after": ceiling,
            "inputs": 2,
            "outputs": 1,
        }
        for identifier in range(1, 4):
            row = self.archives["zhwiki"].read(identifier)
            assert row["slots"]["main"]["text"] == str(identifier)
        with mock.patch.object(migration, "migration_archives") as opened:
            self._advance()
            opened.assert_not_called()

    def test_failed_setup_and_midnight_never_start_work(self) -> None:
        """Leave a failed or inadmissible setup inactive."""
        with (
            mock.patch.object(
                ProjectRevisionArchive,
                "ensure_day_index",
                side_effect=ValueError("wrong shape"),
            ),
            self.assertRaisesRegex(ValueError, "wrong shape"),
        ):
            migration.start(self.root)
        for hour, minute in ((23, 52), (0, 1)):
            self.clock.datetime.now.return_value = _NOW.replace(
                hour=hour, minute=minute
            )
            with self.assertRaisesRegex(RuntimeError, "midnight"):
                migration.start(self.root)
        self.clock.datetime.now.return_value = _NOW
        (self.root / database.CONFIG_PATH).unlink()
        with self.assertRaisesRegex(ValueError, "configured database"):
            migration.start(self.root)
        assert not self.path.exists()

    def test_post_commit_failure_resumes_at_saved_checkpoint(self) -> None:
        """Revisit an interrupted range without moving new frames."""
        self._write("enwiki", 1)
        self._write("enwiki", 2)
        migration.start(self.root)
        before = self.path.read_bytes()
        with (
            mock.patch.object(migration, "atomic_json", side_effect=OSError),
            self.assertLogs(migration.__name__, level="WARNING"),
        ):
            self._advance()
        assert before == self.path.read_bytes()
        ceiling = self.archives["enwiki"].frame_high_watermark()
        self._advance()
        assert not migration.pending(self.root)
        assert self.archives["enwiki"].frame_high_watermark() == ceiling
        assert self.archives["enwiki"].read(2)["slots"]["main"]["text"] == "2"

    def test_busy_writers_and_yields(self) -> None:
        """Skip rivals and yield between transactions without loss."""
        for wiki in self.archives:
            self._write(wiki, 1)
        windows = migration.start(self.root)["wikis"]
        with collection_lease(self.root, "project-revision-migration"):
            with self.assertRaisesRegex(RuntimeError, "already active"):
                migration.start(self.root)
            self._advance()
        migration.advance(self.root, should_yield=lambda: True)
        self.clock.datetime.now.return_value = _NOW.replace(hour=0, minute=0)
        self._advance()
        self.clock.datetime.now.return_value = _NOW
        assert migration.start(self.root)["wikis"] == windows
        with collection_lease(self.root, "project-revisions-enwiki"):
            self._advance()
        state = migration.start(self.root)["wikis"]
        assert state["enwiki"] == windows["enwiki"]
        assert state["zhwiki"]["after"] == windows["zhwiki"]["through"]
        self._advance()
        assert not migration.pending(self.root)

    def test_wrong_or_damaged_checkpoint_is_never_reset(self) -> None:
        """Reject impossible positions and a different database."""
        self._write("zhwiki", 1)
        migration.start(self.root)
        saved = json.loads(self.path.read_bytes())
        saved["archive"] = "0" * 64
        atomic_json(self.path, saved, max_bytes=2048)
        with self.assertRaisesRegex(ValueError, "migration archive"):
            migration.start(self.root)
        saved["archive"] = self.digest
        saved["wikis"]["zhwiki"]["after"] = 100
        atomic_json(self.path, saved, max_bytes=2048)
        with self.assertRaisesRegex(ValueError, "checkpoint"):
            migration.start(self.root)
        with self.assertLogs(migration.__name__, level="WARNING"):
            self._advance()
        assert json.loads(self.path.read_bytes()) == saved

    def test_compaction_failures_preserve_the_other_wiki(self) -> None:
        """Retry only the blocked or damaged wiki on a later pass."""
        for wiki in self.archives:
            self._write(wiki, 1)
        report = migration.start(self.root)
        with (
            mock.patch.object(
                migration,
                "migration_archives",
                return_value=(self.digest, self.archives),
            ),
            mock.patch.object(
                self.archives["enwiki"],
                "compact_frames",
                side_effect=[
                    OperationalError("query", {}, RuntimeError()),
                    KeyError("size"),
                ],
            ) as compact,
            self.assertLogs(migration.__name__, level="WARNING"),
        ):
            self._advance()
            compact.assert_called_once()
            self._advance()
        state = migration.start(self.root)["wikis"]
        assert state["enwiki"] == report["wikis"]["enwiki"]
        assert state["zhwiki"]["after"] == state["zhwiki"]["through"]
        self._advance()
        assert not migration.pending(self.root)

    def test_slow_failure_cannot_starve_another_wiki(self) -> None:
        """Alternate turns when the first attempt consumes a slice."""
        for wiki in self.archives:
            self._write(wiki, 1)
        before = migration.start(self.root)["wikis"]
        first = json.loads(self.path.read_bytes())["next_wiki"]
        second = next(wiki for wiki in self.archives if wiki != first)
        with (
            mock.patch.object(
                migration,
                "migration_archives",
                return_value=(self.digest, self.archives),
            ),
            mock.patch.object(
                self.archives[first],
                "compact_frames",
                side_effect=OperationalError("query", {}, RuntimeError()),
            ) as slow,
            mock.patch.object(
                migration, "monotonic", side_effect=[1, 1, 5, 61, 61, 65]
            ),
        ):
            with self.assertLogs(migration.__name__, level="WARNING"):
                self._advance()
            assert migration.start(self.root)["wikis"] == before
            assert json.loads(self.path.read_bytes())["next_wiki"] == second
            self._advance()
            slow.assert_called_once()
        progress = migration.start(self.root)["wikis"]
        assert progress[first] == before[first]
        assert progress[second]["after"] == before[second]["through"]
        assert migration.pending(self.root)
        self._advance()
        assert not migration.pending(self.root)

    def test_time_and_batch_limits(self) -> None:
        """Stop admission on elapsed time or the transaction cap."""
        with (
            mock.patch.object(
                ProjectRevisionArchive, "frame_high_watermark", return_value=99
            ),
            mock.patch.object(
                ProjectRevisionArchive,
                "compact_frames",
                side_effect=lambda *, after, through: (
                    min(through, after + 1),
                    0,
                    0,
                ),
            ) as compact,
        ):
            migration.start(self.root)
            with mock.patch.object(
                migration, "monotonic", side_effect=[1, 1, 5]
            ):
                self._advance()
            compact.assert_called_once_with(after=0, through=99)
            compact.reset_mock()
            with mock.patch.object(migration, "monotonic", return_value=1):
                self._advance()
            expected_calls = 8
            assert compact.call_count == expected_calls
        assert migration.pending(self.root)


class TestMigrationConnections(TestCase):
    """Keep migration session settings off the normal source path."""

    def test_connection_budgets_are_isolated(self) -> None:
        """Create one distinct pool for each operation."""
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        (root / "state").mkdir()
        atomic_json(
            root / database.CONFIG_PATH,
            {"schema": 1, "database": _DATABASE},
            max_bytes=1024,
        )
        with mock.patch.object(database, "create_engine") as create:
            database.for_wiki(root, "zhwiki")
            database.migration_archives(root, build_index=True)
            database.migration_archives(root)
            database.for_wiki(root, "enwiki")
        normal, ddl, compact = [
            call.kwargs["connect_args"] for call in create.call_args_list
        ]
        assert normal == {"connect_timeout": 5, "read_timeout": 15}
        assert ddl == {
            "connect_timeout": 5,
            "read_timeout": 300,
            "init_command": "SET SESSION max_statement_time=240",
        }
        assert "lock_wait_timeout=2" in compact["init_command"]
        assert compact["read_timeout"] < normal["read_timeout"]
