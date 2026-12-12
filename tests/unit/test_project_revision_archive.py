"""Verify private frames and their catalog with offline SQLite."""

# Tests exercise exact empty strings and inject frame boundary failures.
# ruff: file-ignore[compare-to-empty-string, magic-value-comparison, private-member-access, pytest-unittest-raises-assertion]

from __future__ import annotations

import hashlib
from compression import zstd
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from sqlalchemy import create_engine, event

from data import project_revision_archive as archive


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


class ProjectRevisionArchiveTests(TestCase):
    """Exercise exact reads, retry and visibility retirement."""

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
        large = "x" * (256 * 1024 + 1)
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
