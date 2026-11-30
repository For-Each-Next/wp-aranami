"""Verify conversion from retained one-level Chinese revision files."""

# ruff: file-ignore[pytest-unittest-raises-assertion]

import gzip
from hashlib import sha1
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from data.revision_layout import migrate_revision_layout
from data.revisions import (
    REVISION_LAYOUT_RECEIPT,
    RevisionStore,
    read_revision_layout_receipt,
)
from shared.support.files import atomic_json, file_identity

_JSON_BYTES = 4096


def _digest(value: bytes) -> str:
    """Return the source's exact revision digest."""
    return sha1(value, usedforsecurity=False).hexdigest()


class RevisionLayoutTests(TestCase):
    """Exercise the operation and normal reads against saved data."""

    def setUp(self) -> None:
        """Use an isolated runtime directory."""
        self.runtime = Path(self.enterContext(TemporaryDirectory()))
        self.store = RevisionStore.for_wiki(self.runtime, "zhwiki")
        self.receipt = self.store.root / REVISION_LAYOUT_RECEIPT

    def _legacy(
        self,
        revision: int,
        body: bytes | None,
        *,
        compressed: bool = False,
        facts: dict | None = None,
    ) -> tuple[Path, dict]:
        """Save original-format metadata and the exact body, if public.

        Returns:
            The legacy sidecar and its original fields.
        """
        path = self.store.path(revision, "json", legacy=True)
        path.parent.mkdir(parents=True, exist_ok=True)
        row = {
            "schema": 1,
            "wiki": "zhwiki",
            "revision_id": revision,
            "status": "available" if body is not None else "unavailable",
            **(facts or {}),
        }
        if body is not None:
            row["sha1"] = _digest(body)
            if compressed:
                row["compression"] = "gzip"
                path.with_suffix(".wikitext.gz").write_bytes(
                    gzip.compress(body)
                )
            else:
                path.with_suffix(".wikitext").write_bytes(body)
        atomic_json(path, row, max_bytes=_JSON_BYTES)
        return path, row

    def test_plan_and_apply_preserve_public_facts_and_bypass_old_paths(
        self,
    ) -> None:
        """Keep exact saved text, provenance and empty observations."""
        plain_id, empty_id, missing_id = 258, 515, 999
        body = "编辑记录和讨论。\n".encode() * 1024
        original, metadata = self._legacy(
            plain_id,
            body,
            facts={
                "page_id": 7,
                "parent_id": 0,
                "title": "讨论:示例",
                "timestamp": "2024-11-07T00:00:00Z",
                "analyses": {"observed": {"count": 0, "other": None}},
            },
        )
        _, empty_metadata = self._legacy(
            empty_id,
            b"",
            compressed=True,
            facts={"source_bytes": 0},
        )
        originals = {
            path: path.read_bytes() for path in self.store.root.glob("*/*")
        }
        with patch.object(self.store, "path", wraps=self.store.path) as paths:
            assert self.store.metadata(missing_id) is None
            assert (
                sum(
                    call.kwargs.get("legacy", False)
                    for call in paths.call_args_list
                )
                == 1
            )

        plan = migrate_revision_layout(self.runtime, plan_only=True)
        assert plan == {
            "schema": 1,
            "wiki": "zhwiki",
            "converted": 2,
            "current": 0,
            "restricted": 0,
        }
        assert {
            path: path.read_bytes() for path in self.store.root.glob("*/*")
        } == originals
        assert not self.receipt.exists()
        assert not (self.store.root / ".revision-layout-v2.lock").exists()

        result = migrate_revision_layout(self.runtime)
        assert result["converted"] == plan["converted"]
        assert read_revision_layout_receipt(self.store.root) == result
        reader = RevisionStore(self.store.root)
        with (
            patch.object(reader, "path", wraps=reader.path) as paths,
            patch(
                "data.revisions.read_revision_layout_receipt",
                wraps=read_revision_layout_receipt,
            ) as receipt,
        ):
            assert reader.verified_text(plain_id, page_id=7) == body.decode()
            assert reader.verified_text(plain_id, page_id=8) is None
            assert reader.metadata(plain_id) == metadata | {
                "compression": "gzip"
            }
            empty_text = ""
            assert reader.verified_text(empty_id) == empty_text
            assert reader.metadata(empty_id) == empty_metadata
            assert reader.verified_text(missing_id) is None
            assert reader.metadata(missing_id) is None
            assert not any(
                call.kwargs.get("legacy") for call in paths.call_args_list
            )
            receipt.assert_called_once_with(self.store.root)
        assert all(
            path.read_bytes() == value for path, value in originals.items()
        )
        packed = reader.path(plain_id, "wikitext.gz").read_bytes()
        assert gzip.decompress(packed) == body
        assert len(packed) < len(
            original.with_suffix(".wikitext").read_bytes()
        )

    def test_restrictions_survive_overlap_and_future_writes(self) -> None:
        """Retain tombstones and remove stale public archive copies."""
        hidden_id, legacy_hidden_id, later_hidden_id = 265, 522, 779
        expected_restrictions = 2
        old_path, _ = self._legacy(hidden_id, b"Previously public")
        self.store.unavailable(hidden_id)
        current_tombstone = self.store.metadata(hidden_id)
        old_path.with_suffix(".wikitext").write_bytes(b"Stale restored copy")
        hidden_path, legacy_tombstone = self._legacy(
            legacy_hidden_id,
            None,
            facts={"page_id": 7, "restricted_at_ns": 123, "parent_id": 0},
        )
        hidden_path.with_suffix(".wikitext.gz").write_bytes(
            b"Must never be decoded"
        )
        later, _ = self._legacy(later_hidden_id, b"Public at conversion")

        plan = migrate_revision_layout(self.runtime, plan_only=True)
        assert plan["restricted"] == expected_restrictions
        assert old_path.with_suffix(".wikitext").exists()
        assert hidden_path.with_suffix(".wikitext.gz").exists()
        result = migrate_revision_layout(self.runtime)
        assert result["restricted"] == plan["restricted"]
        reader = RevisionStore.for_wiki(self.runtime, "zhwiki")
        assert reader.metadata(hidden_id) == current_tombstone
        assert reader.metadata(legacy_hidden_id) == legacy_tombstone
        assert reader.verified_text(hidden_id) is None
        assert reader.verified_text(legacy_hidden_id) is None
        assert not old_path.with_suffix(".wikitext").exists()
        assert not hidden_path.with_suffix(".wikitext.gz").exists()
        with self.assertRaises(PermissionError):
            reader.put_content({
                "revision_id": legacy_hidden_id,
                "text": "Stale",
                "sha1": _digest(b"Stale"),
                "read_started_ns": 122,
            })
        reader.unavailable(later_hidden_id)
        assert not later.with_suffix(".wikitext").exists()
        assert reader.verified_text(later_hidden_id) is None
        assert migrate_revision_layout(self.runtime) == result

    def test_same_public_revision_keeps_selected_metadata_on_overlap(
        self,
    ) -> None:
        """Keep the newer provenance for a verified overlap."""
        revision, page_id, text = 277, 7, "Public again"
        original, _ = self._legacy(
            revision,
            text.encode(),
            facts={"page_id": page_id, "title": "Historical title"},
        )
        self.store.put_content({
            "revision_id": revision,
            "text": text,
            "sha1": _digest(text.encode()),
            "page_id": page_id,
            "title": "Verified title",
        })
        # A visibility change can clear the original body before a fresh
        # source read restores the selected copy.
        original.with_suffix(".wikitext").unlink()
        canonical = self.store.path(revision, "json")
        before = canonical.read_bytes(), file_identity(canonical)
        report = migrate_revision_layout(self.runtime)
        assert report["current"] == 1
        assert (canonical.read_bytes(), file_identity(canonical)) == before
        assert original.exists()
        reader = RevisionStore.for_wiki(self.runtime, "zhwiki")
        assert reader.verified_text(revision, page_id=page_id) == text
        assert reader.metadata(revision)["title"] == "Verified title"

    def test_apply_resumes_after_body_commit(self) -> None:
        """Reuse a verified staged gzip and select the receipt last."""
        revision = 301
        self._legacy(revision, b"Original exact revision")
        write = RevisionStore._write  # ruff: ignore[private-member-access]

        def interrupt_sidecar(path: Path, payload: bytes) -> None:
            if path.suffix == ".json":
                message = "interrupted sidecar commit"
                raise OSError(message)
            write(path, payload)

        with (
            patch.object(
                RevisionStore, "_write", side_effect=interrupt_sidecar
            ),
            self.assertRaisesRegex(OSError, "interrupted sidecar commit"),
        ):
            migrate_revision_layout(self.runtime)
        staged = self.store.path(revision, "wikitext.gz")
        inode = file_identity(staged)
        assert inode is not None
        assert not self.store.path(revision, "json").exists()
        assert not self.receipt.exists()
        assert self.store.verified_text(revision) == "Original exact revision"

        verified = migrate_revision_layout(self.runtime)
        assert verified["converted"] == 1
        assert file_identity(staged) == inode
        with patch("data.revision_layout._scan", side_effect=AssertionError):
            assert migrate_revision_layout(self.runtime) == verified
            assert (
                migrate_revision_layout(self.runtime, plan_only=True)
                == verified
            )

    def test_conflicting_public_records_block_cutover(self) -> None:
        """Preserve both originals after an ownership conflict."""
        revision, body = 303, b"Same public text"
        original, _ = self._legacy(revision, body, facts={"page_id": 7})
        self.store.put_content({
            "revision_id": revision,
            "page_id": 8,
            "text": body.decode(),
            "sha1": _digest(body),
        })
        before = original.read_bytes()
        for plan in (True, False):
            with (
                self.subTest(plan=plan),
                self.assertRaisesRegex(
                    ValueError, "Conflicting public records"
                ),
            ):
                migrate_revision_layout(self.runtime, plan_only=plan)
        assert not self.receipt.exists()
        assert original.read_bytes() == before
        assert self.store.verified_text(revision, page_id=8) == body.decode()

    def test_unverified_legacy_body_and_invalid_receipt_fail_safely(
        self,
    ) -> None:
        """Keep legacy lookup if the receipt is invalid."""
        revision = 305
        original, _ = self._legacy(revision, b"Verified source")
        body = original.with_suffix(".wikitext")
        body.write_bytes(b"Broken original")
        with self.assertRaisesRegex(
            ValueError, "does not match its revision digest"
        ):
            migrate_revision_layout(self.runtime, plan_only=True)
        assert not self.receipt.exists()
        assert not self.store.path(revision, "json").exists()
        body.write_bytes(b"Verified source")
        self.receipt.write_text("{}", encoding="utf-8")
        with self.assertLogs("data.revisions", level="WARNING"):
            assert self.store.verified_text(revision) == "Verified source"
        with self.assertRaisesRegex(
            ValueError, "Invalid revision layout conversion receipt"
        ):
            migrate_revision_layout(self.runtime)

    def test_english_and_unrelated_records_are_left_alone(self) -> None:
        """Scan one-level records only in the Chinese archive."""
        revision, body = 306, "English exact revision"
        english = RevisionStore.for_wiki(self.runtime, "enwiki")
        english.put_content({
            "revision_id": revision,
            "text": body,
            "sha1": _digest(body.encode()),
        })
        self._legacy(307, b"Chinese exact revision")
        english_sidecar = english.path(revision, "json")
        before = file_identity(english_sidecar)
        report = migrate_revision_layout(self.runtime)
        assert report["converted"] == 1
        assert file_identity(english_sidecar) == before
        assert english.verified_text(revision) == body
        assert not (english.root / REVISION_LAYOUT_RECEIPT).exists()
