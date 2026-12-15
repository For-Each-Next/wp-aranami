"""Verify private frames and their catalog with offline SQLite."""

# Tests exercise exact empty strings and inject frame boundary failures.
# ruff: file-ignore[compare-to-empty-string, magic-value-comparison, private-member-access, pytest-unittest-raises-assertion]

from __future__ import annotations

import datetime as dt
import hashlib
import json
from compression import zstd
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, call, patch

from sqlalchemy import Select, create_engine, event
from sqlalchemy.dialects import mysql
from sqlalchemy.dialects.mysql.mariadb import MariaDBDialect
from sqlalchemy.exc import OperationalError

from data import project_revision_archive as archive, revision_invalidations
from data.articles import revision_history
from data.revisions import RevisionStore


def _revision(
    identifier: int,
    body: str,
    *,
    page_id: int = 7,
    observed_ns: int = 1,
) -> dict:
    """Build one verified public source observation.

    Returns:
        Complete metadata and source with a correct slot digest.
    """
    payload = body.encode()
    return {
        "revision_id": identifier,
        "page_id": page_id,
        "namespace": 0,
        "title": "Game",
        "timestamp": "2026-12-10T10:00:00Z",
        "parent_id": 0,
        "user": "Test editor",
        "user_id": 32,
        "comment": "Public edit summary",
        "minor": False,
        "tags": ["test-tag"],
        "observed_ns": observed_ns,
        "status": "available",
        "slots": {
            "main": {
                "status": "available",
                "model": "wikitext",
                "format": "text/x-wiki",
                "sha1": hashlib.sha1(
                    payload, usedforsecurity=False
                ).hexdigest(),
                "size": len(payload),
                "text": body,
            },
        },
    }


def _file_record(source: dict) -> dict:
    """Build the corresponding single-slot archive record.

    Returns:
        Exact identity and main-slot content for the old file layout.
    """
    return {
        "revision_id": source["revision_id"],
        "page_id": source["page_id"],
        "title": source["title"],
        "sha1": source["slots"]["main"]["sha1"],
        "text": source["slots"]["main"]["text"],
    }


class _ArchiveFixture(TestCase):
    """Provide an isolated private catalog and frame directory."""

    def setUp(self) -> None:
        """Use temporary frames and an isolated catalog."""
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.frames = Path(directory.name) / "frames"
        self.engine = create_engine("sqlite://")
        self.addCleanup(self.engine.dispose)
        self.store = archive.ProjectRevisionArchive(
            self.engine,
            "zhwiki",
            frame_directory=self.frames,
        )
        self.store.initialize()

    def _files(self) -> set[Path]:
        return set(self.frames.rglob("*.zst"))


class ProjectRevisionDayTests(_ArchiveFixture):
    """Check calendar access across both branches of a wiki."""

    def test_explicit_online_index_migration(self) -> None:
        """Accept exactly one complete covering index across retries."""
        self.store.put_batch([_revision(1, "existing")])
        assert not self.store.ensure_day_index()
        archive._DAY_INDEX.drop(self.engine)
        assert self.store.ensure_day_index()
        assert not self.store.ensure_day_index()
        assert self.store.read(1)["slots"]["main"]["text"] == "existing"
        with self.engine.begin() as connection:
            statement = archive._day_window(
                dt.date(2026, 12, 10), dt.date(2026, 12, 11), None, 10
            ).where(archive._REVISIONS.c.wiki == "zhwiki")
            query = statement.compile(
                self.engine, compile_kwargs={"literal_binds": True}
            )
            plan = connection.exec_driver_sql(
                "EXPLAIN QUERY PLAN " + str(query)
            ).all()
            assert "COVERING INDEX project_revision_day" in plan[0][-1]
            archive._DAY_INDEX.drop(connection)
            connection.exec_driver_sql(
                "CREATE INDEX project_revision_day "
                "ON project_revisions (wiki, page_id)"
            )
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            self.store.ensure_day_index()

    def test_online_build_never_falls_back_to_blocking_writes(self) -> None:
        """Restore the session limit after a rejected online DDL."""
        connection = Mock(dialect=mysql.dialect(), invalidated=False)
        connection.exec_driver_sql.side_effect = [
            Mock(scalar_one=lambda: 100),
            None,
            RuntimeError("busy"),
            None,
        ]
        with self.assertRaisesRegex(RuntimeError, "busy"):
            archive._create_online_index(connection)
        assert connection.exec_driver_sql.call_args_list == [
            call("SELECT @@session.lock_wait_timeout"),
            call("SET SESSION lock_wait_timeout = 5"),
            call(
                "CREATE INDEX project_revision_day ON project_revisions "
                "(wiki, timestamp, revision_id, page_id, status) "
                "ALGORITHM=INPLACE LOCK=NONE"
            ),
            call("SET SESSION lock_wait_timeout = %s", (100,)),
        ]

    def test_seek_by_calendar_day_and_revision_id(self) -> None:
        """Cover UTC edges, ties, withdrawals and undated records."""
        day = dt.date(2024, 2, 29)
        midnight = dt.datetime.combine(day, dt.time(), dt.UTC)
        next_day = midnight + dt.timedelta(days=1)
        tick = dt.timedelta(microseconds=1)
        self.store.put_batch([
            _revision(6, "previous") | {"timestamp": midnight - tick},
            _revision(5, "talk", page_id=9)
            | {"timestamp": midnight, "namespace": 1},
            _revision(3, "start") | {"timestamp": midnight},
            _revision(1, "fraction") | {"timestamp": midnight + tick},
            _revision(2, "end") | {"timestamp": next_day - tick},
            _revision(4, "next") | {"timestamp": next_day},
            {
                "revision_id": 7,
                "page_id": 7,
                "observed_ns": 2,
                "status": "missing",
                "slots": {},
            },
        ])
        self.store.restrict(1, observed_ns=2, fields=("text",))
        english = archive.ProjectRevisionArchive(self.engine, "enwiki")
        english.initialize()
        english.put_batch([
            _revision(1, "different") | {"timestamp": midnight}
        ])
        with patch.object(
            archive._FrameFiles, "load", side_effect=AssertionError
        ):
            assert self.store.day_index_stats() == {
                "total": 7,
                "dated": 6,
                "first": (midnight - tick).isoformat(),
                "last": next_day.isoformat(),
            }
            first = self.store.revisions_by_day(day, day, limit=1)
            assert first == [(midnight, 3, 7, "available")]
            assert self.store.revisions_by_day(
                day, day, after=first[-1][:2]
            ) == [
                (midnight, 5, 9, "available"),
                (midnight + tick, 1, 7, "hidden"),
                (next_day - tick, 2, 7, "available"),
            ]
            assert self.store.revisions_by_day(
                day, dt.date.max, after=(next_day - tick, 2)
            ) == [(next_day, 4, 7, "available")]
            assert english.revisions_by_day(day, day) == [
                (midnight, 1, 7, "available")
            ]

    def test_invalid_day_queries_fail_before_sql(self) -> None:
        """Refuse ambiguous instants or invalid continuation bounds."""
        day = dt.date(2026, 12, 15)
        start = dt.datetime.combine(day, dt.time(), dt.UTC)
        with patch.object(self.engine, "connect", side_effect=AssertionError):
            for options in [
                {"limit": 5001},
                {"limit": True},
                {"limit": 0},
                {"after": (start,)},
                {"after": (start, False)},
                {"after": (start + dt.timedelta(days=1), 1)},
                {"after": (start.replace(tzinfo=None), 1)},
            ]:
                with (
                    self.subTest(options=options),
                    self.assertRaises(ValueError),
                ):
                    self.store.revisions_by_day(day, day, **options)
            with self.assertRaises(ValueError):
                self.store.revisions_by_day(day, day - dt.timedelta(days=1))
            with self.assertRaises(ValueError):
                self.store.revisions_by_day(start, day)


class ProjectRevisionArchiveTests(_ArchiveFixture):
    """Exercise exact reads, retry and visibility retirement."""

    def test_batch_frames_preserve_exact_text_and_wiki_identity(self) -> None:
        """Pack in page order and keep exact per-slot metadata."""
        source = _revision(3, "主插槽\n")
        source["slots"]["data"] = {
            "status": "available",
            "model": "json",
            "format": "application/json",
            "origin": 1,
            "text": '{"x":1}\r\n',
        }
        self.store.put_batch([
            _revision(9, "Other page", page_id=8),
            source,
            _revision(1, "", page_id=7),
        ])
        (frame,) = self._files()
        assert zstd.decompress(frame.read_bytes()) == (
            '{"x":1}\r\n主插槽\nOther page'.encode()
        )
        assert not list(self.frames.rglob(".replace-*"))
        assert self.store.known_revisions(7) == {
            1: "available",
            3: "available",
        }
        assert self.store.known_revisions(after=1, limit=1) == {3: "available"}
        rows = self.store.read_many((3, 9, 1, 35))
        assert list(rows) == [3, 9, 1]
        assert rows[1]["slots"]["main"]["text"] == ""
        assert rows[3]["slots"]["main"]["text"] == "主插槽\n"
        assert rows[3]["slots"]["data"]["text"] == '{"x":1}\r\n'
        assert rows[3]["slots"]["data"]["origin"] == 1
        assert self.store.read(3, page_id=8) is None
        with patch.object(
            archive._FrameFiles, "load", side_effect=AssertionError
        ):
            meta = self.store.metadata_many((3,))[3]
        assert meta["tags"] == ["test-tag"]
        assert "text" not in meta["slots"]["main"]
        assert "offset" not in meta["slots"]["main"]
        assert meta["timestamp"] == "2026-12-10T10:00:00+00:00"

        en = archive.ProjectRevisionArchive(
            self.engine,
            "enwiki",
            frame_directory=self.frames,
        )
        en.initialize()
        assert en.metadata(3) is None
        en.put_batch([_revision(3, "English counterpart")])
        assert en.read(3)["slots"]["main"]["text"] == "English counterpart"
        assert self.store.read(3)["slots"]["main"]["text"] == "主插槽\n"

    def test_large_sources_do_not_expand_normal_frames(self) -> None:
        """Give a revision above the frame target a dedicated frame."""
        large = "x" * (archive._FRAME_TARGET + 1)
        self.store.put_batch([
            _revision(1, "prefix"),
            _revision(3, "suffix"),
            _revision(2, large),
        ])
        frames = {zstd.decompress(path.read_bytes()) for path in self._files()}
        assert frames == {b"prefix", b"suffix", large.encode()}

    def test_replays_keep_frames_and_conflicts_abort_every_record(
        self,
    ) -> None:
        """Reuse verified bytes when ownership and metadata change."""
        self.store.put_batch([
            _revision(3, "original"),
            _revision(6, "sibling"),
        ])
        frames = self._files()
        self.store.put_batch([
            _revision(3, "original", page_id=8, observed_ns=5)
        ])
        self.store.put_batch([
            _revision(3, "original", page_id=8, observed_ns=5)
        ])
        assert self._files() == frames
        assert self.store.read(3, page_id=7) is None
        assert (
            self.store.read(3, page_id=8)["slots"]["main"]["text"]
            == "original"
        )
        with self.assertRaisesRegex(ValueError, "Conflicting source bytes"):
            self.store.put_batch([
                _revision(9, "new"),
                _revision(6, "unexpected", observed_ns=6),
            ])
        assert self.store.read(9) is None
        assert self._files() == frames

    def test_restrictions_repack_only_shared_survivors(self) -> None:
        """Hide fields independently and purge the old frame."""
        first = _revision(3, "retire this")
        self.store.put_batch([first, _revision(6, "keep this")])
        (previous,) = self._files()
        self.store.restrict(3, observed_ns=2, fields=("user",))
        assert self._files() == {previous}
        edited = self.store.read(3)
        assert edited["comment"] == "Public edit summary"
        assert edited["user"] is None
        assert edited["user_id"] is None
        assert edited["slots"]["main"]["text"] == "retire this"

        self.store.restrict(3, observed_ns=3, fields=("text",))
        (current,) = self._files()
        assert current != previous
        assert not previous.exists()
        assert zstd.decompress(current.read_bytes()) == b"keep this"
        assert self.store.read(6)["slots"]["main"]["text"] == "keep this"
        self.store.put_batch([first, first | {"revision_id": 4}])
        self.store.put_batch([first | {"observed_ns": 3}])
        assert self.store.read(3)["status"] == "hidden"
        assert self.store.read(3)["user"] is None
        assert "text" not in self.store.read(3)["slots"]["main"]

        self.store.unavailable(3)
        assert self.store.metadata(3)["observed_ns"] == 3
        self.store.put_batch([first | {"observed_ns": 4}])
        assert self.store.read(3)["slots"]["main"]["text"] == "retire this"

    def test_confirmed_absence_preserves_identity_and_hides_public_fields(
        self,
    ) -> None:
        """Keep the identity of a confirmed absent revision."""
        self.store.put_batch([_revision(3, "body")])
        self.store.put_batch([
            {
                "revision_id": 3,
                "page_id": 7,
                "observed_ns": 2,
                "status": "missing",
                "slots": {},
            }
        ])
        row = self.store.read(3)
        assert row["status"] == "missing"
        assert row["title"] == "Game"
        assert row["user"] is None
        assert row["comment"] is None
        assert self.store.known_revisions() == {3: "missing"}
        assert self._files() == set()
        self.store.unavailable(9)
        assert self.store.read(9) is None

    def test_failed_publish_leaves_retryable_orphan_frames(self) -> None:
        """Recover files after the original SQL write rolls back."""

        def fail_inserting_rows(
            _conn: object,
            _cursor: object,
            statement: str,
            *_args: object,
        ) -> None:
            if statement.startswith("INSERT INTO project_revisions "):
                message = "fixture lost catalog connection"
                raise RuntimeError(message)

        event.listen(self.engine, "before_cursor_execute", fail_inserting_rows)
        try:
            with self.assertRaisesRegex(
                RuntimeError, "lost catalog connection"
            ):
                self.store.put_batch([_revision(3, "first attempt")])
        finally:
            event.remove(
                self.engine, "before_cursor_execute", fail_inserting_rows
            )

        (orphan,) = self._files()
        assert self.store.metadata(3) is None
        self.store.put_batch([_revision(3, "second attempt")])
        assert not orphan.exists()
        assert self.store.read(3)["slots"]["main"]["text"] == "second attempt"
        assert len(self._files()) == 1

    def test_recovery_preserves_committed_references(self) -> None:
        """Recover receipts left behind by a committed write."""
        with (
            patch.object(archive._FrameFiles, "finish", side_effect=OSError),
            self.assertRaises(OSError),
        ):
            self.store.put_batch([_revision(3, "committed")])
        (previous,) = self._files()
        self.store.put_batch([_revision(3, "committed")])
        assert self._files() == {previous}
        assert self.store.read(3)["slots"]["main"]["text"] == "committed"
        assert not list((self.frames / "zhwiki" / ".pending").iterdir())

    def test_corruption_and_missing_files_fail_exact_reads(self) -> None:
        """Reject damaged or physically missing source bytes."""
        source = _revision(3, "proof")
        wrong = source | {
            "slots": {"main": source["slots"]["main"] | {"text": "other"}}
        }
        with self.assertRaisesRegex(ValueError, "size or digest"):
            self.store.put_batch([wrong])
        self.store.put_batch([source])
        (previous,) = self._files()
        previous.write_bytes(zstd.compress(b"other"))
        with self.assertRaisesRegex(ValueError, "byte digest"):
            self.store.read(3)
        previous.unlink()
        with self.assertRaises(FileNotFoundError):
            self.store.read(3)
        assert self.store.metadata(3)["status"] == "available"

    def test_rotating_audit_salvages_only_verified_siblings(self) -> None:
        """Repair a damaged span without dropping other revisions."""
        first, sibling = _revision(3, "first"), _revision(6, "other")
        self.store.put_batch([first, sibling])
        (frame,) = self._files()
        frame.write_bytes(zstd.compress(b"wrongother"))
        rows = self.store.recheck_bodies([3], include_text=False)
        assert rows[3]["status"] == "damaged"
        assert rows[3]["user"] == first["user"]
        assert rows[3]["hidden_fields"] == []
        assert "text" not in rows[3]["slots"]["main"]
        assert not frame.exists()
        (survivor,) = self._files()
        assert self.store.read(6)["slots"]["main"]["text"] == "other"
        self.store.put_batch([first])
        assert survivor.exists()
        assert self.store.read(3)["slots"]["main"]["text"] == "first"
        before = self._files()
        with patch.object(self.store, "_write", side_effect=AssertionError):
            rows = self.store.recheck_bodies([6, 3], include_text=False)
            assert rows == self.store.metadata_many([6, 3])
        assert before == self._files()

    def test_restriction_wins_when_shared_frame_is_missing(self) -> None:
        """A missing sibling cannot block a confirmed restriction."""
        first, sibling = _revision(3, "first"), _revision(6, "other")
        self.store.put_batch([first, sibling])
        (frame,) = self._files()
        frame.unlink()
        self.store.restrict(3, observed_ns=2)
        assert self.store.known_revisions() == {3: "hidden", 6: "damaged"}
        self.store.put_batch([first, sibling])
        assert self.store.known_revisions() == {3: "hidden", 6: "available"}

    def test_access_errors_preserve_the_existing_selection(self) -> None:
        """A temporary read failure must leave all references intact."""
        self.store.put_batch([_revision(3, "public")])
        before = self._files()
        with (
            patch.object(
                archive._FrameFiles, "load", side_effect=PermissionError
            ),
            self.assertRaises(PermissionError),
        ):
            self.store.recheck_bodies([3])
        assert before == self._files()
        assert self.store.read(3)["slots"]["main"]["text"] == "public"


class FrameCompactionTests(_ArchiveFixture):
    """Exercise compaction, restart and private byte retirement."""

    def test_busy_writer_defers_selection_and_post_commit_cleanup(
        self,
    ) -> None:
        """Check both MariaDB lock points and recover retired files."""
        locks = []

        def busy_writer(
            _connection: object, query: object, *_args: object
        ) -> None:
            if not isinstance(query, Select):
                return
            sql = str(query.compile(dialect=MariaDBDialect()))
            if "FROM project_revision_writers" not in sql:
                return
            assert sql.endswith((" FOR UPDATE", " FOR UPDATE NOWAIT"))
            locks.append(sql.endswith(" NOWAIT"))
            if locks[-1] and locks.count(True) in {1, 3}:
                raise OperationalError(sql, {}, RuntimeError("locked"))

        event.listen(self.engine, "before_execute", busy_writer)
        self.addCleanup(
            event.remove, self.engine, "before_execute", busy_writer
        )
        self.store.put_batch([_revision(1, "one")])
        self.store.put_batch([_revision(2, "two")])
        assert locks == [False, False]
        original = self._files()
        high = self.store.frame_high_watermark()
        before = self.store.read_many([1, 2])
        with self.assertRaises(OperationalError):
            self.store.compact_frames(after=0, through=high)
        assert self._files() == original
        assert self.store.frame_high_watermark() == high
        with self.assertRaises(OperationalError):
            self.store.compact_frames(after=0, through=high)
        assert original < self._files()
        assert self.store.frame_high_watermark() > high
        assert self.store.read_many([1, 2]) == before
        assert self.store.compact_frames(after=0, through=high) == (high, 0, 0)
        assert locks == [False, False, True, True, True, True]
        assert len(self._files()) == 1
        assert self._files().isdisjoint(original)
        assert self.store.read_many([1, 2]) == before

    def test_inconsistent_catalog_cannot_expose_or_repack_content(
        self,
    ) -> None:
        """Reject stale public fields and malformed slot descriptors."""
        self.store.put_batch([_revision(1, "one")])
        self.store.put_batch([_revision(2, "two")])
        original = self._files()
        table = archive._REVISIONS
        match = table.c.revision_id == 1
        with self.engine.connect() as connection:
            row = (
                connection
                .execute(table.select().where(match))
                .mappings()
                .one()
            )
        attributes, slots = row["attributes"], row["slots"]
        partial = slots["main"].copy()
        del partial["size"]
        hidden = slots["main"] | {"status": "hidden"}
        for name, changes in {
            "hidden text": {
                "attributes": attributes
                | {"hidden_fields": ["text"], "sha1": None},
            },
            "hidden editor": {
                "attributes": attributes | {"hidden_fields": ["user"]},
            },
            "hidden hash": {
                "attributes": attributes
                | {"hidden_fields": ["sha1"], "sha1": None},
            },
            "hidden slot": {"slots": slots | {"aux": hidden}},
            "missing length": {"slots": {"main": partial}},
            "invalid slot": {"slots": {"main": None}},
            "invalid slot map": {"slots": []},
        }.items():
            with self.subTest(name=name):
                values = {"attributes": attributes, "slots": slots} | changes
                with self.engine.begin() as connection:
                    connection.execute(
                        table.update().where(match).values(values)
                    )
                with self.assertRaises(ValueError):
                    self.store.metadata(1)
                with self.assertRaises(ValueError):
                    self.store.read(1)
                with self.assertRaises(ValueError):
                    self.store.compact_frames(after=0, through=2)
                assert self.store.frame_high_watermark() == 2
                assert self._files() == original
                assert self.store.read(2)["slots"]["main"]["text"] == "two"

    def test_hidden_main_preserves_independently_public_auxiliary(
        self,
    ) -> None:
        """Allow a public slot alongside a withdrawn main slot."""
        record = _revision(1, "other role")
        record["status"] = "hidden"
        record["slots"] = {
            "main": {"status": "hidden"},
            "aux": record["slots"]["main"],
        }
        self.store.put_batch([record])
        self.store.put_batch([_revision(2, "ordinary")])
        self.store.restrict(2, observed_ns=2, fields=("sha1",))
        before = self.store.read_many([1, 2])
        assert "text" not in before[1]["slots"]["main"]
        assert before[1]["slots"]["aux"]["text"] == "other role"
        assert before[2]["slots"]["main"]["sha1"] is None
        assert self.store.compact_frames(after=0, through=2) == (2, 2, 1)
        assert self.store.read_many([1, 2]) == before

    def test_deduplicate_reverts_and_slots_within_bounded_frames(
        self,
    ) -> None:
        """Preserve each revision's visibility across shared spans."""
        restored = _revision(3, "最初")
        restored["slots"]["data"] = {
            "status": "available",
            "origin": 1,
            "text": "最初",
        }
        self.store.put_batch([
            _revision(1, "最初"),
            _revision(2, "changed"),
            restored,
        ])
        (frame,) = self._files()
        assert zstd.decompress(frame.read_bytes()) == "最初changed".encode()
        self.store.restrict(1, observed_ns=2, fields=("text",))
        assert self.store.read(1)["status"] == "hidden"
        assert self.store.read(3)["slots"]["data"]["text"] == "最初"
        assert self.store.read(3)["slots"]["data"]["origin"] == 1
        self.store.restrict(3, observed_ns=2, fields=("text",))
        (frame,) = self._files()
        assert zstd.decompress(frame.read_bytes()) == b"changed"

    def test_compact_only_complete_original_frames(self) -> None:
        """Stop before a partial frame and keep the upper bound."""
        for index in (1, 2):
            self.store.put_batch([_revision(index, "same")])
        self.store.put_batch([_revision(3, ""), _revision(4, "end")])
        self.store.put_batch([_revision(5, "later")])
        self.store.restrict(3, observed_ns=2, fields=("user",))
        high = self.store.frame_high_watermark()
        self.store.put_batch([_revision(6, "added during compaction")])
        before = self.store.read_many(range(1, 7))
        with patch.object(archive, "_MAX_BATCH_RECORDS", 3):
            assert self.store.compact_frames(after=0, through=high) == (
                2,
                2,
                1,
            )
        assert self.store.compact_frames(after=2, through=high) == (high, 2, 1)
        assert self.store.compact_frames(after=0, through=high) == (high, 0, 0)
        assert self.store.read_many(range(1, 7)) == before
        assert len(self._files()) == 3
        assert self.store.frame_high_watermark() > high
        self.store.restrict(5, observed_ns=2, fields=("text",))
        assert self.store.read(4) == before[4]
        assert all(
            b"later" not in zstd.decompress(f.read_bytes())
            for f in self._files()
        )

    def test_logical_bytes_and_wiki_limits_precede_payload_reads(self) -> None:
        """Retain bounded reads across reverts and wiki boundaries."""
        other = archive.ProjectRevisionArchive(self.engine, "enwiki")
        other.initialize()
        assert other.frame_high_watermark() == 0
        for index in range(1, 5):
            other.put_batch([_revision(index, "duplicate")])
        high = other.frame_high_watermark()
        with patch.object(archive, "_COMPACT_BYTES", 18):
            assert other.compact_frames(after=0, through=high) == (2, 2, 1)
        assert self.store.compact_frames(after=0, through=high) == (high, 0, 0)
        assert other.compact_frames(after=2, through=high) == (high, 2, 1)
        assert other.read(1)["slots"]["main"]["text"] == "duplicate"
        with self.assertRaises(ValueError):
            other.compact_frames(after=0, through=high, limit=65)
        with self.assertRaises(ValueError):
            other.compact_frames(after=high + 1, through=high)

    def test_compaction_skips_large_frames_and_bad_digests_abort(
        self,
    ) -> None:
        """Do not change the only retained copy of damaged content."""
        self.store.put_batch([
            _revision(1, "x" * (archive._FRAME_TARGET // 2))
        ])
        self.store.put_batch([_revision(2, "keep")])
        original = self._files()
        with patch.object(
            archive._FrameFiles, "load", side_effect=AssertionError
        ):
            assert self.store.compact_frames(after=0, through=2) == (2, 0, 0)
        self.store.put_batch([_revision(3, "body")])
        (bad,) = self._files() - original
        bad.write_bytes(zstd.compress(b"gone"))
        with self.assertRaisesRegex(ValueError, "unverified"):
            self.store.compact_frames(after=0, through=3)
        assert self._files() == original | {bad}
        assert self.store.read(2)["slots"]["main"]["text"] == "keep"
        assert self.store.metadata(3)["status"] == "available"

    def test_interrupted_compaction_leaves_one_verified_selection(
        self,
    ) -> None:
        """Recover interruptions before and after SQL commit."""
        self.store.put_batch([_revision(1, "one")])
        self.store.put_batch([_revision(2, "two")])
        original = self._files()
        high = self.store.frame_high_watermark()
        before = self.store.read_many([1, 2])
        with (
            patch.object(self.store, "_retire_storage", side_effect=OSError),
            self.assertRaises(OSError),
        ):
            self.store.compact_frames(after=0, through=high)
        assert self.store.read_many([1, 2]) == before
        assert self.store.frame_high_watermark() == high
        assert original < self._files()
        with (
            patch.object(archive._FrameFiles, "finish", side_effect=OSError),
            self.assertRaises(OSError),
        ):
            self.store.compact_frames(after=0, through=high)
        assert self.store.frame_high_watermark() > high
        assert self.store.read_many([1, 2]) == before
        assert self.store.compact_frames(after=0, through=high) == (high, 0, 0)
        assert len(self._files()) == 1
        assert self._files().isdisjoint(original)
        assert self.store.read_many([1, 2]) == before

    def test_wrong_replacement_cannot_retire_verified_sources(self) -> None:
        """Check written bytes before moving any catalog references."""
        self.store.put_batch([_revision(1, "one")])
        self.store.put_batch([_revision(2, "two")])
        high = self.store.frame_high_watermark()
        before = self.store.read_many([1, 2])
        with (
            patch.object(
                zstd, "compress", return_value=zstd.compress(b"wrong!")
            ),
            self.assertRaisesRegex(ValueError, "failed verification"),
        ):
            self.store.compact_frames(after=0, through=high)
        assert self.store.frame_high_watermark() == high
        assert self.store.read_many([1, 2]) == before
        assert self.store.compact_frames(after=0, through=high) == (high, 2, 1)
        assert self.store.read_many([1, 2]) == before


class RevisionMaintenanceTests(_ArchiveFixture):
    """Verify deferred invalidation and file promotion."""

    def test_duplicate_gc_preserves_unstored_facts_and_other_wikis(
        self,
    ) -> None:
        """Prune duplicate bytes only after verifying packed content."""
        runtime = self.frames.parent
        current = RevisionStore.for_wiki(runtime, "zhwiki")
        other = RevisionStore.for_wiki(runtime, "enwiki")
        first, second = _revision(3, "first"), _revision(6, "other")
        cache = current.article_cache
        assert cache is not None
        for store in (current, cache, other):
            store.put_content(_file_record(first))
        with patch.object(current, "_write", side_effect=AssertionError):
            current.put_content(_file_record(first))
        current.put_content(_file_record(second))
        sidecar = current.path(6, "json")
        facts = {"analyses": {"words": 1}}
        sidecar.write_text(json.dumps(current.metadata(6) | facts))

        current.project_archive = self.store
        self.store.put_batch([first, second])
        (frame,) = self._files()
        frame.unlink()
        assert current.reconcile_mirrored([3]) == self.store.metadata_many([3])
        assert current.verified_text(3) == "first"
        assert self.store.read(3)["slots"]["main"]["text"] == "first"
        assert not current.path(3, "json").exists()
        assert not current.path(3, "wikitext.gz").exists()
        assert not cache.path(3, "wikitext.gz").exists()
        assert other.verified_text(3) == "first"
        current.reconcile_mirrored([6])
        assert current.verified_text(6) == "other"
        assert json.loads(sidecar.read_text())["analyses"] == facts["analyses"]

    def test_staged_mirror_body_cannot_undo_a_restriction(self) -> None:
        """Honor a newer file tombstone before exposing source."""
        runtime = self.frames.parent
        store = RevisionStore.for_wiki(runtime, "zhwiki")
        source = _revision(3, "public")
        store.put_content(_file_record(source))
        store.unavailable(3)
        hidden = store.metadata(3)["restricted_at_ns"]
        store.project_archive = self.store
        saved = store.retain_mirrored([source])
        assert saved[3]["status"] == "hidden"
        assert store.verified_text(3) is None
        with self.assertRaises(PermissionError):
            store.put_content(_file_record(source))
        restored = source | {"observed_ns": hidden + 1}
        store.retain_mirrored([restored])
        assert store.verified_text(3) == "public"

    def test_restriction_clears_orphan_bodies_and_invalidates_views(
        self,
    ) -> None:
        """Honor restrictions even when a file pair is incomplete."""
        runtime = self.frames.parent
        store = RevisionStore.for_wiki(runtime, "zhwiki")
        store.project_archive = self.store
        store.retain_mirrored([_revision(3, "public")])
        orphan = store.path(3, "wikitext.gz", legacy=True)
        orphan.parent.mkdir(parents=True)
        orphan.write_bytes(b"orphan")
        assert not (runtime / "data/revisions/restricted-epoch").exists()
        missing = {
            "revision_id": 3,
            "page_id": 7,
            "observed_ns": 2,
            "status": "missing",
            "slots": {},
        }
        store.retain_mirrored([missing])
        assert not orphan.exists()
        assert store.mirrored_texts({3: 7}) == {3: None}
        marker = runtime / "data/revisions/restricted-epoch"
        before = marker.read_bytes()
        store.retain_mirrored([missing])
        assert before == marker.read_bytes()

    def test_reconciliation_survives_restart_and_invalidation_failure(
        self,
    ) -> None:
        """Process ownership and attribution outside source locks."""
        runtime = self.frames.parent
        store = RevisionStore.for_wiki(runtime, "zhwiki")
        store.project_archive = self.store
        first = _revision(3, "first")
        talk = _revision(4, "talk", page_id=9) | {"namespace": 1}
        second = _revision(6, "other", page_id=10)
        store.retain_mirrored([first, talk, second])
        assert store.drain_invalidations() == 0
        store.retain_mirrored([first | {"observed_ns": 2}])
        assert store.drain_invalidations() == 0
        redacted = {
            "status": "hidden",
            "slots": {},
            "observed_ns": 3,
            "hidden_fields": ["text"],
        }
        store.retain_mirrored([
            first | {"page_id": 8, "observed_ns": 3},
            talk | redacted,
            second | {"hidden_fields": ["user"], "observed_ns": 3},
        ])
        queue = runtime / "data/revisions/invalidations/zhwiki"
        (pending,) = queue.glob("*.json")
        assert "Test editor" not in pending.read_text()
        assert "first" not in pending.read_text()
        restarted = RevisionStore.for_wiki(runtime, "zhwiki")
        other = RevisionStore.for_wiki(runtime, "enwiki")
        with (
            patch.object(revision_history, "discard") as discard,
            patch.object(revision_invalidations, "invalidate") as reset,
            patch.object(
                revision_invalidations, "invalidate_talks", side_effect=OSError
            ) as retire,
        ):
            assert other.drain_invalidations() == 0
            with self.assertRaises(OSError):
                restarted.drain_invalidations()
            assert pending.is_file()
            assert {call.args[2] for call in discard.call_args_list} == {
                7,
                8,
                10,
            }
            reset.assert_called_once_with(
                runtime, "zhwiki", {7, 8, 10}, restricted={3: 7}, reset=True
            )
            retire.assert_called_once_with(runtime, "zhwiki", {4: 9})
            retire.side_effect = None
            assert restarted.drain_invalidations() == 1
            assert restarted.drain_invalidations() == 0
        assert not list(queue.iterdir())

    def test_rejected_journal_preserves_catalog_and_healthy_frame(
        self,
    ) -> None:
        """An unrecorded owner transfer cannot become authoritative."""
        runtime = self.frames.parent
        store = RevisionStore.for_wiki(runtime, "zhwiki")
        store.project_archive = self.store
        store.retain_mirrored([_revision(3, "public")])
        frames = self._files()
        with (
            patch("data.revision_queue.atomic_json", side_effect=OSError),
            self.assertRaises(OSError),
        ):
            store.retain_mirrored([
                _revision(3, "public", page_id=9, observed_ns=2)
            ])
        assert self.store.metadata(3)["page_id"] == 7
        assert self._files() == frames
        assert not list(
            (runtime / "data/revisions/invalidations/zhwiki").iterdir()
        )

    def test_direct_restriction_keeps_valid_checkpoint_prefix(self) -> None:
        """Withdraw only the affected suffix after hidden bodies."""
        runtime = self.frames.parent
        store = RevisionStore.for_wiki(runtime, "zhwiki")
        store.project_archive = self.store
        store.retain_mirrored([_revision(3, "first"), _revision(6, "other")])
        store.unavailable(6)
        store.unavailable(3, queue=False)
        with (
            patch.object(revision_history, "discard") as discard,
            patch.object(revision_invalidations, "invalidate") as reset,
            patch.object(revision_invalidations, "invalidate_talks") as talks,
        ):
            assert store.drain_invalidations() == 1
            discard.assert_called_once_with(runtime, "zhwiki", 7)
            reset.assert_called_once_with(
                runtime, "zhwiki", {7}, restricted={6: 7}, reset=False
            )
            talks.assert_not_called()

    def test_bad_sidecars_cannot_authorize_stale_cached_bodies(self) -> None:
        """Block damaged or untrusted visibility evidence."""
        runtime = self.frames.parent
        store = RevisionStore.for_wiki(runtime, "enwiki")
        assert store.article_cache is not None
        source = _file_record(_revision(3, "first"))
        store.article_cache.put_content(source)
        assert store.verified_text(3) == "first"
        path = store.path(3, "json")
        path.parent.mkdir(parents=True)
        path.write_text("invalid")
        assert store.verified_text(3) is None
        assert store.mirrored_texts({3: 7}, durable=True) == {3: None}

    def test_file_only_indexes_skip_database_configuration(self) -> None:
        """Resolve both wiki paths without initializing any clients."""
        runtime = self.frames.parent
        for wiki in ("zhwiki", "enwiki"):
            full = RevisionStore.for_wiki(runtime, wiki)
            with patch(
                "data.revisions.project_archive_for_wiki",
                side_effect=AssertionError,
            ):
                local = RevisionStore.local(runtime, wiki)
            assert local.talk_visibility_path() == full.talk_visibility_path()
            assert local.project_archive is local.article_cache is None

    def test_file_promotion_reads_only_verified_public_inputs(self) -> None:
        """Reuse precise public content without reloading other IDs."""
        runtime = self.frames.parent
        store = RevisionStore.for_wiki(runtime, "zhwiki")
        assert store.article_cache is not None
        store.article_cache.put_content(_file_record(_revision(3, "")))
        store.put_content(_file_record(_revision(4, "corrupted")))
        store.path(4, "wikitext.gz").write_bytes(b"not gzip")
        store.put_content(_file_record(_revision(5, "public")))
        store.put_content(_file_record(_revision(6, "transferred")))
        owners = {3: 7, 4: 7, 5: 7, 6: 8, 7: 7}
        with patch.object(store, "_write", side_effect=AssertionError):
            assert store.public_file_texts(owners) == {3: "", 5: "public"}
        assert not store.path(3, "json").exists()
        assert store.mirrored_texts(owners, durable=True) == {
            3: "",
            4: None,
            5: "public",
            6: None,
            7: None,
        }
        assert store.path(3, "json").exists()
        assert not store.article_cache.path(3, "json").exists()
