"""Retain exact wiki revisions in two levels of hexadecimal directories.

Metadata records the source checksum after the compressed text commits.
Single-level revision files remain readable until verified conversion.
"""

from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import json
import logging
import zlib
from contextlib import contextmanager
from functools import cached_property
from itertools import batched
from pathlib import Path
from time import time_ns
from typing import TYPE_CHECKING
from uuid import uuid4

import polars as pl

from data import revision_queue
from data.paths import storage_path
from data.project_revision_database import (
    for_wiki as project_archive_for_wiki,
    saved_scope,
)
from shared.support.cache import ParquetCache
from shared.support.files import (
    atomic_writer,
    exclusive_file_lock,
    file_identity,
    open_regular,
    read_json_object,
    read_regular,
    sync_directory,
)
from shared.support.timestamps import parse_utc_timestamp

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Mapping
    from typing import ClassVar

    from data.project_revision_archive import ProjectRevisionArchive

_MAX_TEXT = 16 * 1024 * 1024
_MAX_COMPRESSED = _MAX_TEXT + 64 * 1024
_MAX_METADATA = 4 * 1024 * 1024
_BUCKETS = 256
_VERIFY_BATCH = 50
_LOGGER = logging.getLogger(__name__)
REVISION_LAYOUT_RECEIPT = ".revision-layout-v2.json"
REVISION_LAYOUT_RECEIPT_BYTES = 4096
_TALK_INDEX = ParquetCache(
    schema={"page_id": pl.Int64, "talk_page_rev": pl.Int64},
    contract="talk-page-revids",
    max_rows=20_000_000,
    max_bytes=384 * 1024 * 1024,
)
TALK_INVENTORY_SCHEMA = {
    "page_id": pl.Int64,
    "revision_id": pl.Int64,
    "text_visible": pl.Boolean,
    "parent_id": pl.Int64,
    "talk_head": pl.Int64,
}
_TALK_INVENTORY = ParquetCache(
    schema={
        **TALK_INVENTORY_SCHEMA,
        "visibility_version": pl.String,
        "body_retained": pl.Boolean,
    },
    contract="talk-revision-inventory:1",
    max_rows=20_000_000,
    max_bytes=512 * 1024 * 1024,
    reuse=True,
)
_TALK_VERSIONS = ParquetCache(
    schema={"talk_page_id": pl.Int64, "visibility_version": pl.String},
    contract="talk-visibility-versions:1",
    max_rows=1_000_000,
    max_bytes=64 * 1024 * 1024,
    reuse=True,
)
_TALK_HEADS = ParquetCache(
    schema={
        "page_id": pl.Int64,
        "revision_id": pl.Int64,
        "text_visible": pl.Boolean,
    },
    contract="talk-observed-heads:1",
    max_rows=1_000_000,
    max_bytes=32 * 1024 * 1024,
    observe=False,
    reuse=True,
)
_ARTICLE_HEADS = ParquetCache(
    schema={
        "page_id": pl.Int64,
        "revision_id": pl.Int64,
        "body_retained": pl.Boolean,
    },
    contract="current-article-revisions:1",
    max_rows=1_000_000,
    max_bytes=32 * 1024 * 1024,
)
_REVISION_KEYS = ["page_id", "revision_id"]


def read_revision_layout_receipt(root: Path) -> dict | None:
    """Read the verified one-level layout conversion receipt.

    Returns:
        The checked receipt, or none before conversion.

    Raises:
        OSError: The receipt cannot be read safely.
        ValueError: The receipt is malformed or has the wrong identity.
    """  # ruff: ignore[docstring-extraneous-exception]
    try:
        value = read_json_object(
            root / REVISION_LAYOUT_RECEIPT,
            REVISION_LAYOUT_RECEIPT_BYTES,
        )
    except FileNotFoundError:
        return None
    counts = (value.get(key) for key in ("converted", "current", "restricted"))
    stamp = value.get("verified_at")
    utc_time = (
        isinstance(stamp, str)
        and dt.datetime.fromisoformat(stamp).utcoffset() == dt.timedelta()
    )
    schema = value.get("schema")
    if (
        (type(schema), schema, value.get("wiki")) != (int, 1, "zhwiki")
        or any(type(count) is not int or count < 0 for count in counts)
        or not utc_time
    ):
        message = "Invalid revision layout conversion receipt."
        raise ValueError(message)
    return value


class RevisionStore:  # ruff: ignore[too-many-public-methods] - Own bodies and their coverage together.
    """Store verified raw revisions and their source metadata.

    Attributes:
        text_byte_limit: Maximum UTF-8 body size retained by the store.
    """

    text_byte_limit: ClassVar[int] = _MAX_TEXT

    def __init__(
        self,
        root: Path = Path("data/revisions"),
        *,
        wiki: str = "zhwiki",
        article_cache: RevisionStore | None = None,
        project_archive: ProjectRevisionArchive | None = None,
        runtime: Path | None = None,
    ) -> None:
        """Select an isolated runtime root without opening any files.

        Raises:
            ValueError: The companion archive belongs to another wiki.
        """
        if any(
            store is not None and store.wiki != wiki
            for store in (article_cache, project_archive)
        ):
            message = "Revision stores must belong to the same wiki."
            raise ValueError(message)
        self.root = root
        self.wiki = wiki
        self.article_cache = article_cache
        self.project_archive = project_archive
        self.runtime = runtime

    @classmethod
    def local(cls, runtime: Path, wiki: str) -> RevisionStore:
        """Select the local observation indexes without a database.

        Returns:
            File-only access to the wiki's article and talk indexes.
            Exact body consumers require the full archive selection.

        Raises:
            ValueError: The wiki has no configured revision archive.
        """
        if wiki not in {"zhwiki", "enwiki"}:
            message = "Unsupported wiki for revision archives."
            raise ValueError(message)
        root = runtime / "data/revisions"
        return cls(
            root if wiki == "zhwiki" else root / wiki,
            wiki=wiki,
            runtime=runtime,
        )

    @classmethod
    def for_wiki(cls, runtime: Path, wiki: str) -> RevisionStore:
        """Select the complete revision store for a wiki.

        Returns:
            The wiki's local indexes, archive and optional prior copies.
        """
        store = cls.local(runtime, wiki)
        store.project_archive = project_archive_for_wiki(runtime, wiki)
        store.article_cache = cls(
            runtime / "cache/current-article-revisions" / wiki,
            wiki=wiki,
        )
        return store

    def path(
        self,
        revision: int,
        suffix: str,
        *,
        legacy: bool = False,
    ) -> Path:
        """Derive the hexadecimal shard and exact revision filename.

        Returns:
            A source text or metadata path beneath this store.

        Raises:
            ValueError: The revision or suffix is invalid.
            OSError: The managed directory is linked elsewhere.
        """
        if (
            type(revision) is not int
            or revision <= 0
            or suffix not in {"wikitext", "wikitext.gz", "json"}
        ):
            message = (
                "Revision paths require a positive ID and supported suffix."
            )
            raise ValueError(message)
        high, low = divmod(revision % (_BUCKETS**2), _BUCKETS)
        prefix = self.root if legacy else self.root / f"{high:02X}"
        bucket = prefix / f"{low:02X}"
        if any(
            directory.is_symlink()
            for directory in (self.root.parent, self.root, prefix, bucket)
        ):
            message = "Revision directories must not be symbolic links."
            raise OSError(message)
        return storage_path(
            self.root.parent,
            str(bucket.relative_to(self.root.parent) / f"{revision}.{suffix}"),
        )

    @contextmanager
    def _locked(self, revision: int) -> Iterator[None]:
        """Serialize updates within one shard.

        Yields:
            Control while holding the regular shard lock.
        """
        bucket = self.path(revision, "json").parent
        bucket.mkdir(parents=True, exist_ok=True)
        with exclusive_file_lock(bucket / ".lock"):
            yield

    @staticmethod
    def _write(path: Path, payload: bytes) -> None:
        """Atomically install a file within its already locked shard."""
        with atomic_writer(path) as stream:
            stream.write(payload)

    @cached_property
    def _use_legacy_shards(self) -> bool:
        """Select legacy lookup once for this store's lifetime.

        Returns:
            Whether one-level Chinese metadata may still be needed.
        """
        if self.wiki != "zhwiki":
            return False
        try:
            return read_revision_layout_receipt(self.root) is None
        except OSError, ValueError, RecursionError:
            _LOGGER.warning(
                "Cannot verify the revision layout receipt in %s.",
                self.root,
                exc_info=True,
            )
            return True

    def _metadata_path(self, revision: int) -> Path:
        """Locate metadata for an exact revision.

        Returns:
            Its canonical file or the earlier single-level file.
        """
        path = self.path(revision, "json")
        if self._use_legacy_shards and not path.exists():
            return self.path(revision, "json", legacy=True)
        return path

    def _stored_metadata(
        self,
        path: Path,
        revision: int,
        *,
        page_id: int | None = None,
    ) -> dict:
        """Validate metadata at one physical location.

        Returns:
            Saved fields with verified wiki, revision and known owner.

        Raises:
            ValueError: The saved metadata has an invalid identity.
        """
        row = read_json_object(path, _MAX_METADATA)
        owner = row.get("page_id")
        valid_owner = owner is None or (
            type(owner) is int
            and owner > 0
            and (page_id is None or page_id == owner)
        )
        schema, saved_id = row.get("schema"), row.get("revision_id")
        status = row.get("status")
        valid_status = isinstance(status, str) and status in {
            "available",
            "unavailable",
        }
        if (
            (schema, row.get("wiki"), saved_id) != (1, self.wiki, revision)
            or type(schema) is not int
            or type(saved_id) is not int
            or not valid_status
            or not valid_owner
        ):
            message = f"Invalid metadata identity for revision {revision}."
            raise ValueError(message)
        return row

    def _read_metadata(
        self,
        path: Path,
        revision: int,
        *,
        page_id: int | None = None,
    ) -> dict | None:
        """Read bounded metadata while preserving unknown values.

        Returns:
            Valid identity metadata, or none for missing/damaged
            records.
        """
        try:
            return self._stored_metadata(path, revision, page_id=page_id)
        except OSError, ValueError, TypeError, RecursionError:
            return None

    def metadata(self, revision: int) -> dict | None:
        """Read metadata for a stored revision.

        Returns:
            Verified fields, or none for an unavailable record.
        """
        return self.metadata_many([revision]).get(revision)

    def metadata_many(self, revisions: Iterable[int]) -> dict[int, dict]:
        """Read packed and legacy metadata without opening frames.

        Returns:
            Known revisions with verified owners and availability.
        """
        keys = list(revisions)
        packed = (
            self.project_archive.metadata_many(keys)
            if self.project_archive is not None
            else {}
        )
        result = {}
        for revision in keys:
            if revision in packed:
                row = packed[revision]
                result[revision] = {
                    **row,
                    "schema": 1,
                    "wiki": self.wiki,
                    "sha1": row["slots"].get("main", {}).get("sha1"),
                    "status": "unavailable"
                    if row["status"] in {"hidden", "missing"}
                    else row["status"],
                }
            elif (metadata := self._legacy_metadata(revision)) is not None:
                result[revision] = metadata
        return result

    def _legacy_metadata(self, revision: int) -> dict | None:
        """Read the legacy file sidecar.

        Returns:
            Valid legacy metadata, or none when unavailable.
        """
        try:
            return self._read_metadata(self._metadata_path(revision), revision)
        except OSError:
            return None

    def metadata_identity(self, revision: int) -> tuple[int, ...] | None:
        """Observe the exact metadata selected by this revision store.

        Returns:
            The file identity, or None if metadata has never been saved.
        """
        if (
            self.project_archive is not None
            and (archived := self.project_archive.metadata(revision))
            is not None
        ):
            return (archived["observed_ns"],)
        return file_identity(self._metadata_path(revision))

    @cached_property
    def _project_scope(self) -> frozenset[int]:
        """Saved membership for this source pass."""
        return (
            saved_scope(self.runtime, self.wiki)
            if self.runtime is not None and self.project_archive is not None
            else frozenset()
        )

    def mirror_targets(self, owners: Mapping[int, int]) -> dict[int, int]:
        """Select known project pages from exact revision owners.

        Returns:
            Requested revision and owner pairs covered by the mirror.
        """
        return {
            revision: page
            for revision, page in owners.items()
            if page in self._project_scope
        }

    def public_file_texts(
        self, owners: Mapping[int, int], *, durable: bool = False
    ) -> dict[int, str]:
        """Read files selected for promotion into the packed archive.

        The caller confirms public visibility, ownership and the absence
        of a catalog record for each requested revision.

        Args:
            owners: Exact revision IDs and their confirmed owners.
            durable: Promote disposable article copies before returning
                them. The default lookup reads files only.

        Returns:
            Checked bodies, including public empty text. Missing or
            unverifiable file pairs remain due for acquisition.
        """
        roots = [
            (store.root, store._use_legacy_shards)  # ruff: ignore[private-member-access] - Same managed store family.
            for store in (self, self.article_cache)
            if store is not None and store.root.is_dir()
        ]
        result = {}
        for revision, page in owners.items():
            # Most historical IDs have no loose files. Probe only the
            # sidecars and validate all paths on a potential hit.
            high, low = divmod(revision % (_BUCKETS**2), _BUCKETS)
            key = f"{low:02X}/{revision}.json"
            if not any(
                (root / f"{high:02X}" / key).exists()
                or (legacy and (root / key).exists())
                for root, legacy in roots
            ):
                continue
            text = (
                self._promote_file_text(revision, page)
                if durable
                else self._verified_text(revision, page_id=page, fallback=True)
            )
            if text is not None:
                result[revision] = text
        return result

    def mirrored_texts(
        self, owners: Mapping[int, int], *, durable: bool = False
    ) -> dict[int, str | None]:
        """Read packed main slots or verified file bodies in one pass.

        Args:
            owners: Exact revision IDs and their confirmed owners.
            durable: Require durable file coverage for unpacked copies.

        Returns:
            Checked text or an explicit miss. A catalog record always
            governs visibility and ownership, including damaged rows.
        """
        if not owners:
            return {}
        packed = (
            self._checked_records(owners)
            if self.project_archive is not None
            else {}
        )
        result = {
            revision: row["slots"].get("main", {}).get("text")
            if row["page_id"] == owners[revision]
            else None
            for revision, row in packed.items()
        }
        if len(result) < len(owners):
            missing = {
                key: owners[key] for key in owners.keys() - result.keys()
            }
            result.update(dict.fromkeys(missing))
            result.update(self.public_file_texts(missing, durable=durable))
        return result

    def reconcile_mirrored(
        self, identifiers: Iterable[int]
    ) -> dict[int, dict]:
        """Audit a rotating range and release verified duplicate files.

        Returns:
            Checked catalog metadata without retaining source bodies in
            memory across batches. A damaged frame remains eligible for
            exact reacquisition.
        """
        result = {}
        for keys in batched(identifiers, _VERIFY_BATCH, strict=False):
            result.update(self._verified_mirror(keys, include_text=False))
        return result

    def drain_invalidations(self) -> int:
        """Apply deferred changes outside acquisition locks.

        Returns:
            Number of completed work receipts for this wiki.
        """
        if self.runtime is None:
            return 0
        return revision_queue.drain(self.runtime, self.wiki)

    def _verified_mirror(
        self, identifiers: Iterable[int], *, include_text: bool = True
    ) -> dict[int, dict]:
        """Read through the catalog and retire superseded copies.

        Returns:
            Checked public records with optional source text.
        """
        saved = self._checked_records(identifiers, include_text=include_text)
        files = self.root.is_dir()
        cache = self.article_cache
        cached = cache is not None and cache.root.is_dir()
        for identifier, row in saved.items():
            if files and row["status"] == "available":
                self._release_duplicates(row)
            if cached and row["status"] == "available":
                cache._release_duplicates(row)  # ruff: ignore[private-member-access] - Same managed store family.
            if row["status"] in {"missing", "hidden"}:
                self.discard_restricted_legacy(
                    identifier, observed_ns=row["observed_ns"]
                )
        return saved

    def _checked_records(
        self, identifiers: Iterable[int], *, include_text: bool = True
    ) -> dict[int, dict]:
        """Check frames and recover complete slots from matching files.

        Returns:
            Checked catalog rows with the newest accepted visibility.

        Raises:
            RuntimeError: This runtime has no project archive.
        """
        archive = self.project_archive
        if archive is None:
            message = "The project revision mirror is unavailable."
            raise RuntimeError(message)
        saved = archive.recheck_bodies(identifiers, include_text=include_text)
        repairs = {}
        for identifier, row in saved.items():
            if row["status"] != "damaged" or row["slots"].keys() != {"main"}:
                continue
            slot = row["slots"]["main"]
            text = self._verified_text(
                identifier, page_id=row["page_id"], fallback=True
            )
            if (
                text is None
                or hashlib.sha1(
                    text.encode(), usedforsecurity=False
                ).hexdigest()
                != slot["sha1"]
            ):
                continue
            repairs[identifier] = {
                **row,
                "status": "available",
                "slots": {
                    "main": {**slot, "status": "available", "text": text}
                },
            }
        if repairs:
            archive.put_batch(repairs.values())
            saved.update(archive.read_many(repairs, include_text=include_text))
        return saved

    def retain_mirrored(self, records: Iterable[dict]) -> dict[int, dict]:
        """Commit verified records and reopen them in the archive.

        Returns:
            Exact committed revisions and confirmed unavailable rows.

        Raises:
            RuntimeError: The project archive has no configuration.
        """
        if self.project_archive is None:
            message = "The project revision mirror is unavailable."
            raise RuntimeError(message)
        batch = list(records)
        with revision_queue.capture(self.runtime, self.wiki) as record:
            if record is not None:
                record(
                    (previous, row)
                    for row in batch
                    if row["status"] != "available"
                    and (previous := self._legacy_metadata(row["revision_id"]))
                )
            self.project_archive.put_batch(batch, before_publish=record)
        saved = self._verified_mirror(row["revision_id"] for row in batch)
        damaged = {
            row["revision_id"]: row
            for row in batch
            if saved[row["revision_id"]]["status"] == "damaged"
        }
        if damaged:
            self.project_archive.put_batch(damaged.values())
            saved.update(self._verified_mirror(damaged))
        return saved

    @staticmethod
    def _read_text(path: Path, *, compressed: bool) -> bytes:
        """Read revision bytes within the decompression limit.

        Returns:
            The decoded payload, with one extra byte to detect overflow.
        """
        if not compressed:
            return read_regular(path.with_suffix(".wikitext"), _MAX_TEXT)
        with (
            open_regular(
                path.with_suffix(".wikitext.gz"),
                _MAX_COMPRESSED,
            ) as stream,
            gzip.GzipFile(fileobj=stream) as body,
        ):
            return body.read(_MAX_TEXT + 1)

    @classmethod
    def _verified_payload(cls, path: Path, metadata: dict) -> bytes:
        """Read the exact saved bytes declared by a public sidecar.

        Returns:
            A bounded body matching the stored source digest.

        Raises:
            ValueError: The body and its sidecar disagree.
        """
        payload = cls._read_text(
            path,
            compressed=metadata.get("compression") == "gzip",
        )
        if len(payload) > _MAX_TEXT or hashlib.sha1(
            payload, usedforsecurity=False
        ).hexdigest() != metadata.get("sha1"):
            message = f"Saved text does not match its revision digest: {path}"
            raise ValueError(message)
        return payload

    def verified_text(
        self,
        revision: int,
        *,
        page_id: int | None = None,
    ) -> str | None:
        """Read text whose immutable digest matches its metadata.

        Args:
            revision: Exact source revision ID.
            page_id: Verified page ID to compare with a stored owner.

        Returns:
            Exact source text, or none for an absent or invalid pair.
            Callers must independently validate source visibility.
        """
        if (
            self.project_archive is not None
            and (archived := self.project_archive.read(revision)) is not None
        ):
            return (
                archived["slots"].get("main", {}).get("text")
                if page_id is None or archived["page_id"] == page_id
                else None
            )
        return self._verified_text(revision, page_id=page_id, fallback=True)

    def _verified_text(
        self,
        revision: int,
        *,
        page_id: int | None = None,
        fallback: bool = False,
    ) -> str | None:
        """Use an article cache only for genuinely absent file pairs.

        Returns:
            The immutable source body or none if this store lacks it.
        """
        try:
            path = self._metadata_path(revision)
            metadata = self._stored_metadata(path, revision, page_id=page_id)
        except FileNotFoundError:
            if fallback and self.article_cache is not None:
                return self.article_cache.verified_text(
                    revision, page_id=page_id
                )
            return None
        except OSError, ValueError, RecursionError:
            return None
        if metadata["status"] != "available":
            return None
        try:
            return self._verified_payload(path, metadata).decode()
        except OSError, ValueError, EOFError, zlib.error:
            return None

    def put_content(self, content: Mapping[str, object]) -> str:
        """Commit source identity and text before retaining metadata.

        Args:
            content: Revision ID, owning page, title, timestamp, parent,
                SHA-1 and complete wikitext from a verified source
                batch.

        Returns:
            Verified wikitext. A complete catalog observation takes
            precedence over new main-slot-only file writes.

        Raises:
            ValueError: Text is oversized or disagrees with its source
                hash.
            PermissionError: Visibility changed after the source read.
            OSError: The committed revision cannot be read back.
        """  # ruff: ignore[docstring-extraneous-exception] - Visibility check can reject a write.
        revision, text = content["revision_id"], content["text"]
        if (
            type(revision) is not int
            or revision <= 0
            or not isinstance(text, str)
        ):
            message = "Expected a positive revision ID and source text."
            raise ValueError(message)
        payload = text.encode()
        if (
            len(payload) > _MAX_TEXT
            or hashlib.sha1(payload, usedforsecurity=False).hexdigest()
            != content["sha1"]
        ):
            message = "Revision text violates its source hash or size bound."
            raise ValueError(message)
        if self.project_archive is not None and (
            archived := self.project_archive.metadata(revision)
        ):
            if archived["status"] in {"missing", "hidden"}:
                self._check_body_visibility(
                    {"restricted_at_ns": archived["observed_ns"]}, content
                )
                # The full public slots must be acquired to lift a
                # catalog restriction. Never create a shadow file.
                return text
            if archived["status"] == "available":
                if archived["slots"]["main"]["sha1"] != content["sha1"]:
                    message = "Conflicting archived source digest."
                    raise ValueError(message)
                return text
        with self._locked(revision):
            previous = self._legacy_metadata(revision)
            self._check_body_visibility(previous, content)
            row = {
                "schema": 1,
                "wiki": self.wiki,
                "status": "available",
                **{
                    key: value
                    for key, value in content.items()
                    if key not in {"text", "read_started_ns"}
                },
                "source_bytes": len(payload),
                "compression": "gzip",
                "analyses": previous.get("analyses", {})
                if previous and previous.get("sha1") == content["sha1"]
                else {},
            }
            if (
                previous
                and previous.get("compression") == "gzip"
                and self.path(revision, "json").exists()
                and self._verified_text(revision) == text
            ):
                if row == previous:
                    return text
            else:
                self._write(
                    self.path(revision, "wikitext.gz"),
                    gzip.compress(payload, compresslevel=3, mtime=0),
                )
            self._write(
                self.path(revision, "json"),
                json.dumps(row, ensure_ascii=False).encode(),
            )
            retained = self._verified_text(revision)
            if retained is None:
                message = "Committed revision text cannot be verified."
                raise OSError(message)
            return retained

    @staticmethod
    def _check_body_visibility(
        previous: dict | None,
        content: Mapping[str, object],
    ) -> None:
        """Reject a body obtained before the last known restriction.

        Raises:
            PermissionError: No newer observation verifies the body.
        """
        hidden = previous.get("restricted_at_ns") if previous else None
        started = content.get("read_started_ns")
        if type(hidden) is int and (
            type(started) is not int or started <= hidden
        ):
            message = "Revision visibility changed during source acquisition."
            raise PermissionError(message)

    def _promote_file_text(self, revision: int, page_id: int) -> str | None:
        """Promote verified cached text after a catalog miss.

        Returns:
            The retained body, or none without confirmed coverage.
        """
        local = self._verified_text(revision, page_id=page_id)
        if local is not None:
            return local
        cache = self.article_cache
        try:
            if cache is None or self._metadata_path(revision).exists():
                return None
            path = cache._metadata_path(revision)  # ruff: ignore[private-member-access] - Same managed store family.
            row = cache._read_metadata(path, revision, page_id=page_id)  # ruff: ignore[private-member-access] - Same managed store family.
            if row is None or row["status"] != "available":
                return None
            text = self._verified_payload(path, row).decode()
        except OSError, ValueError, EOFError, zlib.error:
            return None
        self.put_content({
            **{
                key: row[key]
                for key in (
                    "sha1",
                    "title",
                    "timestamp",
                    "parent_id",
                    "reported_sha1",
                )
                if key in row
            },
            "revision_id": revision,
            "page_id": page_id,
            "text": text,
        })
        cache._discard_cached_revision(revision)  # ruff: ignore[private-member-access] - Same managed store family.
        return text

    def unavailable(self, revision: int, *, queue: bool = True) -> None:
        """Record a restriction and clear every managed body copy.

        Args:
            revision: Exact source identifier in this wiki.
            queue: Defer invalidation unless already performed by the
                current reconciliation.
        """
        runtime = self.runtime if queue else None
        with revision_queue.capture(runtime, self.wiki) as record:
            if record is not None and (previous := self.metadata(revision)):
                record([(previous, {"status": "hidden"})])
            self.discard_legacy_text(revision)
            if self.project_archive is not None:
                self.project_archive.unavailable(revision)

    def _copies(self, revision: int) -> Iterator[Path]:
        """Find candidate file pairs without creating empty shards.

        Yields:
            Validated sidecar paths for this wiki and revision, also
            covering orphaned body files from interrupted writes.
        """
        high, low = divmod(revision % (_BUCKETS**2), _BUCKETS)
        for legacy in (False, True) if self.wiki == "zhwiki" else (False,):
            parent = self.root if legacy else self.root / f"{high:02X}"
            directory = parent / f"{low:02X}"
            if directory.exists() and any(
                (directory / f"{revision}.{suffix}").exists()
                for suffix in ("json", "wikitext.gz", "wikitext")
            ):
                yield self.path(revision, "json", legacy=legacy)

    def _release_duplicates(self, row: dict) -> None:
        """Release file pairs superseded by a checked packed main slot.

        Keep conflicting metadata and independent analyses for review.
        A restriction observed during the transfer takes precedence.

        Raises:
            OSError: The selected revision disappeared after redaction.
        """
        revision = row["revision_id"]
        paths = list(self._copies(revision))
        if not paths:
            return
        with self._locked(revision):
            for path in paths:
                metadata = self._read_metadata(path, revision)
                if metadata is None:
                    if not path.exists():
                        self._unlink_pair(path)
                    continue
                if metadata["status"] == "unavailable":
                    hidden = metadata.get("restricted_at_ns")
                    if (
                        self.project_archive is not None
                        and type(hidden) is int
                        and hidden >= row["observed_ns"]
                    ):
                        self.project_archive.restrict(
                            revision, observed_ns=hidden
                        )
                        current = self.project_archive.read(revision)
                        if current is None:
                            message = "A restricted revision disappeared."
                            raise OSError(message)
                        row.update(current)
                        return
                    if type(hidden) is int and hidden < row["observed_ns"]:
                        self._unlink_pair(path)
                    continue
                if (
                    not metadata.get("analyses")
                    and metadata.get("sha1") == row["slots"]["main"]["sha1"]
                ):
                    self._unlink_pair(path)

    @staticmethod
    def _unlink_pair(path: Path) -> None:
        """Release a verified file pair under its shard lock."""
        path.with_suffix(".wikitext.gz").unlink(missing_ok=True)
        path.with_suffix(".wikitext").unlink(missing_ok=True)
        path.unlink(missing_ok=True)
        sync_directory(path.parent)

    def discard_restricted_legacy(
        self, revision: int, *, observed_ns: int | None = None
    ) -> None:
        """Remove file-backed copies of a restricted revision."""
        if any(self._copies(revision)) or (
            self.article_cache is not None
            and any(self.article_cache._copies(revision))  # ruff: ignore[private-member-access] - Same managed store family.
        ):
            self.discard_legacy_text(revision, observed_ns=observed_ns)

    def discard_legacy_text(
        self, revision: int, *, observed_ns: int | None = None
    ) -> None:
        """Record a restriction in the legacy file store and cache."""
        with self._locked(revision):
            previous = self._legacy_metadata(revision) or {}
            target = self.path(revision, "json")
            hidden = previous.get("restricted_at_ns")
            if (
                previous.get("status") != "unavailable"
                or type(hidden) is not int
                or not target.exists()
                or observed_ns is None
                or observed_ns > hidden
            ):
                tombstone = {
                    "schema": 1,
                    "wiki": self.wiki,
                    "revision_id": revision,
                    "status": "unavailable",
                    "restricted_at_ns": observed_ns or time_ns(),
                    **{
                        key: previous[key]
                        for key in (
                            "page_id",
                            "title",
                            "timestamp",
                            "parent_id",
                        )
                        if key in previous
                    },
                    "analyses": {},
                }
                self._write(target, json.dumps(tombstone).encode())
            self._clear_text(revision)
            if self.article_cache is not None:
                self.article_cache._discard_cached_revision(revision)  # ruff: ignore[private-member-access] - Same managed store family.

    def _clear_text(self, revision: int) -> None:
        """Remove known source copies under the owning shard lock."""
        path = self.path(revision, "json")
        path.with_suffix(".wikitext.gz").unlink(missing_ok=True)
        path.with_suffix(".wikitext").unlink(missing_ok=True)
        sync_directory(path.parent)
        if self.wiki == "zhwiki":
            legacy = self.path(revision, "json", legacy=True)
            if legacy.parent.exists():
                self._unlink_pair(legacy)

    def _discard_cached_revision(self, revision: int) -> None:
        """Retire a body and sidecar in the owned article cache."""
        paths = list(self._copies(revision))
        if paths:
            with self._locked(revision):
                for path in paths:
                    self._unlink_pair(path)

    def article_head_revisions(self) -> pl.DataFrame:
        """Read the previously selected article heads.

        Returns:
            Article page/revision pairs with their saved body coverage.
        """
        try:
            return _ARTICLE_HEADS.read_required(self._article_heads_path)
        except FileNotFoundError:
            pass
        return _ARTICLE_HEADS.read(
            self.article_cache.root / "heads.parquet"
            if self.article_cache is not None
            else None,
        ).with_columns(body_retained=pl.lit(value=False))

    @property
    def _article_heads_path(self) -> Path:
        """Locate the wiki's durable current article coverage index."""
        return storage_path(self.root, "article-heads.parquet")

    def select_article_revisions(
        self,
        articles: pl.DataFrame,
        public: pl.Series,
    ) -> pl.DataFrame:
        """Checkpoint the current membership and exact body coverage.

        Args:
            articles: Complete current subject IDs and article heads.
            public: Exact IDs with currently verified text visibility.

        Returns:
            Selected heads and their committed body coverage.

        Raises:
            ValueError: The selected article identities are malformed.
        """
        if articles.filter(
            pl.any_horizontal(pl.all().is_null() | (pl.all() <= 0)),
        ).height:
            message = "Current article text requires valid head identities."
            raise ValueError(message)
        path = self._article_heads_path
        previous = self.article_head_revisions()
        selected = articles.join(
            previous,
            on=_REVISION_KEYS,
            how="left",
        ).with_columns(
            pl.col("body_retained").fill_null(value=False)
            & pl.col("revision_id").is_in(public.implode()),
        )
        if path.exists() and previous.equals(selected):
            return selected
        _ARTICLE_HEADS.write(path, selected)
        return selected

    def record_article_bodies(self, identifiers: list[int]) -> None:
        """Checkpoint verified bodies for selected article heads."""
        if identifiers:
            path = self._article_heads_path
            previous = _ARTICLE_HEADS.read_required(path)
            _ARTICLE_HEADS.write(
                path,
                previous.with_columns(
                    pl.col("body_retained")
                    | pl.col("revision_id").is_in(identifiers),
                ),
            )

    def talk_revisions(self) -> pl.DataFrame:
        """Read the talk page revision index.

        Returns:
            Talk page IDs and the revision IDs discovered for each.

        Raises:
            OSError: The index cannot be read safely.
            ValueError: The existing index is invalid.
        """  # ruff: ignore[docstring-extraneous-exception]
        try:
            return _TALK_INDEX.read_required(
                self.root / "talk-page-revids.parquet",
            )
        except FileNotFoundError:
            return pl.DataFrame(schema=_TALK_INDEX.schema)

    def record_talk_revisions(self, rows: list[tuple[int, int]]) -> None:
        """Commit page/revision pairs without losing other writes."""
        if not rows:
            return
        path = self.root / "talk-page-revids.parquet"
        observed = pl.DataFrame(rows, schema=_TALK_INDEX.schema, orient="row")
        lock = storage_path(
            self.root.parent,
            self.root.name + "/.talk-index.lock",
        )
        lock.parent.mkdir(parents=True, exist_ok=True)
        with exclusive_file_lock(lock):
            saved = self.talk_revisions()
            if not observed.join(
                saved,
                on=["page_id", "talk_page_rev"],
                how="anti",
            ).is_empty():
                combined = pl.concat([saved, observed]).unique(
                    subset="talk_page_rev",
                    keep="last",
                )
                _TALK_INDEX.write(
                    path,
                    combined.sort("page_id", "talk_page_rev"),
                )

    def _talk_inventory(self) -> pl.DataFrame:
        """Read checked page markers and exact revision observations.

        Returns:
            Completed page inventories including zero-revision markers.
        """
        try:
            return _TALK_INVENTORY.read_required(
                self.root / "talk-revision-inventory.parquet",
            )
        except FileNotFoundError:
            return pl.DataFrame(schema=_TALK_INVENTORY.schema)

    def talk_inventory(self) -> pl.DataFrame:
        """Read exact IDs and visibility from completed talk-page scans.

        Returns:
            The latest positive inventory rows, excluding page markers.
        """
        return self._talk_inventory().filter(pl.col("revision_id") > 0)

    def talk_history_rows(
        self,
        starts: Mapping[int, int],
        *,
        stops: Mapping[int, int | None] | None,
        limit: int,
    ) -> pl.DataFrame:
        """Resolve bounded assessment histories locally.

        Returns:
            Complete requested page ranges with verified local source
            headers. A missing, restricted or inconsistent header defers
            that page to the historical source adapter.
        """
        # The inventory is ordered by page, then revision ID. Slice only
        # requested pages before filtering revision bounds.
        inventory = self._talk_inventory()
        pages = pl.Series(list(starts), dtype=pl.Int64)
        owners = inventory["page_id"]
        sections = [inventory.clear()]
        for page, left, right in zip(
            starts,
            owners.search_sorted(pages, side="left"),
            owners.search_sorted(pages, side="right"),
            strict=True,
        ):
            if left == right or not inventory["talk_head"][left]:
                continue
            selected = inventory.slice(left + 1, right - left - 1)
            end = selected["revision_id"].search_sorted(
                starts[page], side="right"
            )
            section = selected.slice(max(0, end - limit), min(end, limit))
            if section["revision_id"].last() != starts[page]:
                continue
            section = section.filter(
                pl.col("revision_id") > ((stops or {}).get(page) or 0),
            )
            if section["text_visible"].all():
                sections.append(section.reverse())
        rows = pl.concat(sections).select(
            *_REVISION_KEYS, "parent_id", "text_visible"
        )
        metadata = self.metadata_many(rows["revision_id"])
        matched = []
        deferred = set()
        for page, revision in rows.select(_REVISION_KEYS).iter_rows():
            header = metadata.get(revision, {})
            stamp = parse_utc_timestamp(header.get("timestamp"))
            title = header.get("title")
            if (
                header.get("status") != "available"
                or header.get("page_id") != page
                or stamp is None
                or not isinstance(title, str)
                or not title
            ):
                deferred.add(page)
            matched.append((stamp, title if isinstance(title, str) else None))
        coordinates = pl.DataFrame(
            matched,
            schema={"timestamp": pl.Datetime("us", "UTC"), "title": pl.String},
            orient="row",
        )
        return rows.hstack(coordinates).filter(
            ~pl.col("page_id").is_in(deferred)
        )

    def talk_visibility_path(self) -> Path:
        """Locate the compact historical-availability projection.

        Returns:
            Path of the validated per-page version table.
        """
        return self.root / "talk-visibility-versions.parquet"

    def talk_visibility_versions(self) -> pl.DataFrame:
        """Read per-talk tokens for changes in historical availability.

        Returns:
            One token per checked talk page, including empty histories.
            Ordinary revision appends preserve the existing token.
        """
        return _TALK_VERSIONS.read(self.talk_visibility_path())

    def observed_talk_heads(self) -> pl.DataFrame:
        """Read the exact heads confirmed by completed inventories.

        Returns:
            Talk page IDs, positive heads or zero for empty pages, and
            confirmed text visibility where the head was present.
        """
        return _TALK_HEADS.read(self.observed_talk_heads_path())

    def observed_talk_heads_path(self) -> Path:
        """Locate the compact saved talk-head table.

        Returns:
            Path of the validated head and visibility observations.
        """
        return self.root / "observed-talk-heads.parquet"

    def missing_talk_revisions(
        self,
        pages: list[int],
        observed: pl.DataFrame,
    ) -> pl.DataFrame:
        """Select known IDs absent from fully rescanned talk pages.

        Args:
            pages: Exact talk IDs with complete authoritative scans.
            observed: The positively returned IDs within those pages.

        Returns:
            Missing prior pairs, which may have been moved or deleted.
            For previously unchecked pages, consult the older index.
        """
        previous = self._talk_inventory().filter(
            pl.col("page_id").is_in(pages),
        )
        checked = previous.filter(pl.col("revision_id") == 0).select("page_id")
        known = previous.filter(pl.col("revision_id") > 0).select(
            _REVISION_KEYS
        )
        if checked.height < len(pages):
            legacy = (
                self
                .talk_revisions()
                .filter(pl.col("page_id").is_in(pages))
                .join(checked, on="page_id", how="anti")
                .rename({"talk_page_rev": "revision_id"})
            )
            known = pl.concat([known, legacy.select(_REVISION_KEYS)])
        return known.join(observed, on=_REVISION_KEYS, how="anti")

    def record_talk_inventory(  # ruff: ignore[too-many-locals] - Compare and commit one page range.
        self,
        pages: list[int],
        observed: pl.DataFrame,
        *,
        invalidate: Callable[[pl.DataFrame], None] | None = None,
    ) -> None:
        """Replace complete talk inventories under the archive lease.

        Revision removals, changes to visibility and additions at older
        IDs invalidate past metadata for their owning talk page.

        Args:
            pages: Exact talk IDs with complete authoritative scans.
            observed: Fresh exact IDs and visibility within those pages.
            invalidate: Retire affected observations before new heads
                become visible, under the same archive writer lease.

        Raises:
            ValueError: Some inventory rows do not match the selection.
        """
        if (
            observed.filter(
                pl.any_horizontal(
                    pl.all().is_null(),
                    ~pl.col("page_id").is_in(pages),
                    pl.col("revision_id", "talk_head") <= 0,
                    pl.col("parent_id") < 0,
                ),
            ).height
            or observed["revision_id"].is_duplicated().any()
            or observed
            .group_by("page_id")
            .agg(pl.col("talk_head").n_unique())
            .filter(pl.col("talk_head") != 1)
            .height
        ):
            message = "Talk inventory has inconsistent revision identities."
            raise ValueError(message)
        saved = self._talk_inventory()
        # A merge or split can transfer an ID from a talk outside this
        # slice. Withdraw that former owner's claim and force a rescan.
        transferred = saved.filter(
            ~pl.col("page_id").is_in(pages),
            pl.col("revision_id").is_in(observed["revision_id"].implode()),
        )
        if not transferred.is_empty():
            owners = transferred["page_id"].unique().to_list()
            pages = [*pages, *owners]
            unconfirmed = (
                saved
                .filter(
                    pl.col("page_id").is_in(owners),
                    pl.col("revision_id") > 0,
                )
                .join(transferred, on=_REVISION_KEYS, how="anti")
                .with_columns(pl.lit(0, dtype=pl.Int64).alias("talk_head"))
                .select(list(TALK_INVENTORY_SCHEMA))
            )
            observed = pl.concat([observed, unconfirmed])
        previous = saved.filter(pl.col("page_id").is_in(pages))
        current = previous.filter(pl.col("revision_id") > 0)
        markers = previous.filter(pl.col("revision_id") == 0)
        keys = [*_REVISION_KEYS, "text_visible", "parent_id"]
        removed = current.join(observed, on=keys, how="anti").select(
            _REVISION_KEYS
        )
        hidden = (
            observed
            .filter(~pl.col("text_visible"))
            .join(current, on=keys, how="anti")
            .select(_REVISION_KEYS)
        )
        if invalidate is not None and (removed.height or hidden.height):
            invalidate(pl.concat([removed, hidden]).unique())
        heads = observed.group_by("page_id").agg(
            pl.col("talk_head").sort_by("revision_id").last(),
        )
        historical = (
            observed
            .join(current, on=_REVISION_KEYS, how="anti")
            .drop("talk_head")
            .join(heads, on="page_id")
            .join(
                markers.select(
                    "page_id",
                    pl.col("talk_head").alias("prior_head"),
                ),
                on="page_id",
            )
            .sort(_REVISION_KEYS)
            .filter(
                (pl.col("prior_head") == 0)
                | (pl.col("revision_id") <= pl.col("prior_head"))
                | (
                    pl.col("parent_id")
                    != pl
                    .col("revision_id")
                    .shift(1)
                    .over("page_id")
                    .fill_null(pl.col("prior_head"))
                )
                | (
                    pl.col("revision_id").last().over("page_id")
                    != pl.col("talk_head")
                ),
            )
            .select("page_id")
        )
        changed = pl.concat([
            removed["page_id"],
            historical["page_id"],
        ]).unique()
        selection = pl.DataFrame(
            {"page_id": pages},
            schema={"page_id": pl.Int64},
        )
        markers = (
            selection
            .join(
                markers.select("page_id", "visibility_version"),
                on="page_id",
                how="left",
            )
            .join(heads, on="page_id", how="left")
            .with_columns(
                pl.lit(0, dtype=pl.Int64).alias("revision_id"),
                pl.lit(None, dtype=pl.Boolean).alias("text_visible"),
                pl.lit(None, dtype=pl.Int64).alias("parent_id"),
                pl.col("talk_head").fill_null(0),
                pl.lit(value=False).alias("body_retained"),
                pl
                .when(
                    pl.col("visibility_version").is_null()
                    | pl.col("page_id").is_in(changed.implode()),
                )
                .then(pl.lit(uuid4().hex))
                .otherwise(pl.col("visibility_version"))
                .alias("visibility_version"),
            )
        )
        rows = observed.join(
            current.select(*keys, "body_retained"),
            on=keys,
            how="left",
        ).with_columns(
            pl.col("body_retained").fill_null(value=False),
            pl.lit(None, dtype=pl.String).alias("visibility_version"),
            pl.lit(None, dtype=pl.Int64).alias("talk_head"),
        )
        next_inventory = pl.concat([
            rows.select(list(_TALK_INVENTORY.schema)),
            markers.select(list(_TALK_INVENTORY.schema)),
        ]).sort(_REVISION_KEYS)
        if not next_inventory.equals(previous):
            untouched = saved.filter(~pl.col("page_id").is_in(pages))
            saved = pl.concat([untouched, next_inventory]).sort(_REVISION_KEYS)
            _TALK_INVENTORY.write(
                self.root / "talk-revision-inventory.parquet",
                saved,
            )
        checked = saved.filter(pl.col("revision_id") == 0)
        versions = checked.select(
            pl.col("page_id").alias("talk_page_id"),
            "visibility_version",
        )
        if not versions.equals(self.talk_visibility_versions()):
            _TALK_VERSIONS.write(self.talk_visibility_path(), versions)
        confirmed = checked.select(
            "page_id",
            pl.col("talk_head").alias("revision_id"),
        ).join(
            saved.filter(pl.col("revision_id") > 0).select(
                *_REVISION_KEYS,
                "text_visible",
            ),
            on=_REVISION_KEYS,
            how="left",
        )
        if not confirmed.equals(self.observed_talk_heads()):
            _TALK_HEADS.write(
                self.observed_talk_heads_path(),
                confirmed,
            )

    def record_talk_bodies(self, identifiers: list[int]) -> None:
        """Checkpoint verified bodies after writing their shards."""
        if identifiers:
            saved = self._talk_inventory()
            _TALK_INVENTORY.write(
                self.root / "talk-revision-inventory.parquet",
                saved.with_columns(
                    pl.col("body_retained")
                    | pl.col("revision_id").is_in(identifiers),
                ),
            )

    def save(self) -> None:
        """Keep the shared cache protocol; records already commit."""
