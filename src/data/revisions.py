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
from pathlib import Path
from time import time_ns
from typing import TYPE_CHECKING
from uuid import uuid4

import polars as pl

from data.paths import storage_path
from shared.support.cache import ParquetCache
from shared.support.files import (
    atomic_writer,
    exclusive_file_lock,
    file_identity,
    open_regular,
    read_json_object,
    read_regular,
)

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping
    from typing import ClassVar

_MAX_TEXT = 16 * 1024 * 1024
_MAX_COMPRESSED = _MAX_TEXT + 64 * 1024
_MAX_METADATA = 4 * 1024 * 1024
_BUCKETS = 256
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
    ) -> None:
        """Select an isolated runtime root without opening any files."""
        self.root = root
        self.wiki = wiki
        self.article_cache = article_cache

    @classmethod
    def for_wiki(cls, runtime: Path, wiki: str) -> RevisionStore:
        """Select the archive for a supported wiki in this runtime.

        Returns:
            The wiki's independent revision store.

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
            article_cache=cls(
                runtime / "cache/current-article-revisions" / wiki,
                wiki=wiki,
            ),
        )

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
        try:
            return self._read_metadata(self._metadata_path(revision), revision)
        except OSError:
            return None

    def metadata_identity(self, revision: int) -> tuple[int, ...] | None:
        """Observe the exact metadata selected by this revision store.

        Returns:
            The file identity, or None if metadata has never been saved.
        """
        return file_identity(self._metadata_path(revision))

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
        text = self._verified_text(revision, page_id=page_id)
        if (
            text is None
            and self.article_cache is not None
            and (self.metadata(revision) or {}).get("status") != "unavailable"
        ):
            return self.article_cache.verified_text(revision, page_id=page_id)
        return text

    def _verified_text(
        self,
        revision: int,
        *,
        page_id: int | None = None,
    ) -> str | None:
        """Verify only the revision files owned directly by this store.

        Returns:
            The immutable source body or none if this store lacks it.
        """
        try:
            path = self._metadata_path(revision)
            metadata = self._read_metadata(path, revision, page_id=page_id)
            if metadata is None or metadata["status"] != "available":
                return None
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
            Verified wikitext read back from the local file.

        Raises:
            ValueError: Text is oversized or disagrees with its source
                hash.
            PermissionError: Visibility changed after the source read.
            OSError: The committed revision cannot be read back.
        """  # ruff: ignore[docstring-extraneous-exception] - Visibility check can reject a write.
        revision = content["revision_id"]
        payload = content["text"].encode()
        if (
            len(payload) > _MAX_TEXT
            or hashlib.sha1(payload, usedforsecurity=False).hexdigest()
            != content["sha1"]
        ):
            message = "Revision text violates its source hash or size bound."
            raise ValueError(message)
        with self._locked(revision):
            previous = self.metadata(revision)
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

    def reuse_article_body(self, revision: int, page_id: int) -> bool:
        """Reuse archived or legacy text for a verified public revision.

        The caller verifies the exact source page and revision.
        Promotion commits the durable body and sidecar before removing
        its disposable copy.

        Returns:
            Whether a verified, durable body is ready for this head.
        """
        if self._verified_text(revision, page_id=page_id) is not None:
            return True
        cache = self.article_cache
        if (
            cache is None
            or (self.metadata(revision) or {}).get(
                "status",
            )
            == "unavailable"
        ):
            return False
        try:
            path = cache._metadata_path(revision)  # ruff: ignore[private-member-access] - Same managed store family.
            row = cache._read_metadata(path, revision, page_id=page_id)  # ruff: ignore[private-member-access] - Same managed store family.
            if row is None or row["status"] != "available":
                return False
            text = self._verified_payload(path, row).decode()
        except OSError, ValueError, EOFError, zlib.error:
            return False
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
        return True

    def unavailable(self, revision: int) -> None:
        """Record a restriction and clear every managed body copy."""
        with self._locked(revision):
            previous = self.metadata(revision) or {}
            if self.article_cache is not None:
                self.article_cache._discard_cached_revision(revision)  # ruff: ignore[private-member-access] - Same managed store family.
            self._clear_text(revision)
            self._write(
                self.path(revision, "json"),
                json.dumps({
                    "schema": 1,
                    "wiki": self.wiki,
                    "revision_id": revision,
                    "status": "unavailable",
                    "restricted_at_ns": time_ns(),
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
                }).encode(),
            )

    def _clear_text(self, revision: int) -> None:
        """Remove known source copies under the owning shard lock."""
        self.path(revision, "wikitext.gz").unlink(missing_ok=True)
        self.path(revision, "wikitext").unlink(missing_ok=True)
        if self.wiki == "zhwiki":
            self.path(revision, "wikitext", legacy=True).unlink(
                missing_ok=True,
            )
            self.path(revision, "wikitext.gz", legacy=True).unlink(
                missing_ok=True,
            )

    def _discard_cached_revision(self, revision: int) -> None:
        """Retire a body and sidecar in the owned article cache."""
        metadata = self.path(revision, "json")
        if not metadata.parent.exists():
            return
        with self._locked(revision):
            self._clear_text(revision)
            metadata.unlink(missing_ok=True)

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
        legacy = (
            self
            .talk_revisions()
            .filter(pl.col("page_id").is_in(pages))
            .join(checked, on="page_id", how="anti")
            .rename({"talk_page_rev": "revision_id"})
        )
        known = pl.concat([
            previous.filter(pl.col("revision_id") > 0).select(_REVISION_KEYS),
            legacy.select(_REVISION_KEYS),
        ])
        return known.join(observed, on=_REVISION_KEYS, how="anti")

    def record_talk_inventory(  # ruff: ignore[too-many-locals] - Compare and commit one page range.
        self,
        pages: list[int],
        observed: pl.DataFrame,
    ) -> None:
        """Replace complete talk inventories under the archive lease.

        Revision removals, changes to visibility and additions at older
        IDs invalidate past metadata for their owning talk page.

        Args:
            pages: Exact talk IDs with complete authoritative scans.
            observed: Fresh exact IDs and visibility within those pages.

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
            or observed.select(_REVISION_KEYS).is_duplicated().any()
        ):
            message = "Talk inventory has inconsistent revision identities."
            raise ValueError(message)
        saved = self._talk_inventory()
        previous = saved.filter(pl.col("page_id").is_in(pages))
        current = previous.filter(pl.col("revision_id") > 0)
        markers = previous.filter(pl.col("revision_id") == 0)
        keys = [*_REVISION_KEYS, "text_visible", "parent_id"]
        removed = current.join(observed, on=keys, how="anti").select("page_id")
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
        changed = pl.concat([removed, historical])["page_id"].unique()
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
