"""Store project revisions and bounded source frames in Toolforge."""

from __future__ import annotations

import datetime as dt
import hashlib
import re
import shutil
from collections import defaultdict
from compression import zstd
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from itertools import batched
from time import time_ns
from typing import TYPE_CHECKING
from uuid import uuid4

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Column,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    String,
    Table,
    and_,
    bindparam,
    case,
    delete,
    false,
    func,
    insert,
    inspect,
    literal,
    or_,
    select,
    true,
    update,
)
from sqlalchemy.dialects.mysql import LONGBLOB
from sqlalchemy.exc import IntegrityError
from sqlalchemy.schema import CreateIndex

from shared.support.files import atomic_writer, read_regular, sync_directory
from shared.support.timestamps import parse_utc_timestamp

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping
    from pathlib import Path

    from sqlalchemy import Connection, Engine, Select
    from sqlalchemy.schema import SchemaItem

    from data.revision_queue import Recorder

_SCHEMA = MetaData()


def _table(name: str, *items: SchemaItem) -> Table:
    return Table(
        name,
        _SCHEMA,
        *items,
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mariadb_engine="InnoDB",
        mariadb_charset="utf8mb4",
    )


_WRITERS = _table(
    "project_revision_writers",
    Column("wiki", String(8), primary_key=True),
)
_FRAMES = _table(
    "project_revision_frames",
    Column(
        "frame_id",
        BigInteger().with_variant(Integer(), "sqlite"),
        primary_key=True,
    ),
    Column("wiki", String(8), nullable=False),
    Column("raw_size", Integer, nullable=False),
    Column("file_key", String(40), unique=True),
    Column("retired", Boolean, nullable=False, default=False),
    Column(
        "payload",
        LargeBinary().with_variant(LONGBLOB(), "mysql", "mariadb"),
    ),
    Index("project_revision_retired_frame", "wiki", "retired", "frame_id"),
)
_REVISIONS = _table(
    "project_revisions",
    Column("wiki", String(8), primary_key=True),
    Column("revision_id", BigInteger, primary_key=True),
    Column("page_id", BigInteger, nullable=False),
    Column("timestamp", String(32)),
    Column("observed_ns", BigInteger, nullable=False),
    Column("status", String(9), nullable=False),
    Column("attributes", JSON, nullable=False),
    Column("slots", JSON, nullable=False),
    Column("frame_id", BigInteger, ForeignKey(_FRAMES.c.frame_id)),
    Index(
        "project_revision_history",
        "wiki",
        "page_id",
        "timestamp",
        "revision_id",
    ),
    Index("project_revision_frame", "frame_id"),
)
_DAY_INDEX = Index(
    "project_revision_day",
    _REVISIONS.c.wiki,
    _REVISIONS.c.timestamp,
    _REVISIONS.c.revision_id,
    _REVISIONS.c.page_id,
    _REVISIONS.c.status,
)
_FRAME_TARGET = 1024 * 1024
_FRAME_RECORDS = 256
_COMPACT_RATIO = 2
_COMPACT_FRAMES = 64
_COMPACT_BYTES = 16 * 1024 * 1024
_COMPACT_UPDATES = 100
_MAX_REVISION_BYTES = 16 * 1024 * 1024
_MAX_COMPRESSED_BYTES = _MAX_REVISION_BYTES + 128 * 1024
_MAX_BATCH_BYTES = 64 * 1024 * 1024
_MAX_BATCH_RECORDS = 2000
_METADATA_BATCH_SIZE = 500
_BODY_BATCH_SIZE = 50
_MAX_LOOKUP_LIMIT = 5000
_DAY_CURSOR_SIZE = 2
_MAX_ID = 2**63 - 1
_MAX_METADATA_VALUES = 1000
_MAX_SLOTS = 32
_STATUSES = {"available", "hidden", "missing"}
_STORED_STATUSES = _STATUSES | {"damaged"}
_HIDDEN_FIELDS = {"text", "sha1", "user", "comment"}
_PRIVATE_SLOT_FIELDS = {"offset", "byte_digest"}
_BOOLEAN_FIELDS = ("minor", "anon", "temp", "suppressed")
_BATCH_KEY = re.compile(r"[0-9a-f]{32}")
_FILE_KEY = re.compile(r"[0-9a-f]{32}-[0-9a-f]{6}")


def _integer(value: object, *, nullable: bool = False) -> int | None:
    """Validate a nonnegative value for a signed database integer.

    Returns:
        The checked value or an allowed null.

    Raises:
        ValueError: The value is out of range or has the wrong type.
    """
    if value is None and nullable:
        return None
    if type(value) is not int or not 0 <= value <= _MAX_ID:
        message = "Archive metadata requires a nonnegative integer."
        raise ValueError(message)
    return value


def _positive(value: object) -> int:
    if not (identifier := _integer(value)):
        message = "Archive identities and observations must be positive."
        raise ValueError(message)
    return identifier


def _string(value: object, limit: int) -> str | None:
    if value is not None and (
        not isinstance(value, str) or len(value.encode()) > limit
    ):
        message = "Archive text metadata exceeds its field contract."
        raise ValueError(message)
    return value


def _hash(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9a-fA-F]{40}", value
    ):
        message = "A source SHA-1 must be hexadecimal."
        raise ValueError(message)
    return value.lower()


def _string_list(value: object) -> list[str]:
    if not isinstance(value, (list, tuple, set, frozenset)) or (
        len(value) > _MAX_METADATA_VALUES
    ):
        message = "Archive values must be a bounded list of strings."
        raise ValueError(message)
    strings = set()
    for item in value:
        if not (part := _string(item, 256)):
            message = "Archive strings must have a nonempty value."
            raise ValueError(message)
        strings.add(part)
    return sorted(strings)


def _timestamp(value: object) -> str | None:
    if isinstance(value, dt.datetime):
        value = value.isoformat()
    if value is None:
        return None
    stamp = parse_utc_timestamp(value)
    if stamp is None:
        message = "An archive timestamp must be ISO 8601 in UTC."
        raise ValueError(message)
    return stamp.isoformat()


def _has_day_index(connection: Connection) -> bool:
    """Check the actual covering index before and after migration.

    Returns:
        Whether the required index is present.

    Raises:
        ValueError: The existing definition has a conflicting shape.
    """
    for index in inspect(connection).get_indexes(_REVISIONS.name):
        if index["name"] != _DAY_INDEX.name:
            continue
        options = index.get("dialect_options", {})
        if (
            index["column_names"] != _DAY_INDEX.columns.keys()
            or index["unique"]
            or index.get("column_sorting")
            or any(key.endswith(("_length", "_where")) for key in options)
        ):
            message = "Conflicting project revision day index."
            raise ValueError(message)
        return True
    return False


def _create_online_index(connection: Connection) -> None:
    """Require concurrent writes and bound waits for metadata locks."""
    ddl = str(CreateIndex(_DAY_INDEX).compile(dialect=connection.dialect))
    timeout = connection.exec_driver_sql(
        "SELECT @@session.lock_wait_timeout"
    ).scalar_one()
    connection.exec_driver_sql("SET SESSION lock_wait_timeout = 5")
    try:
        connection.exec_driver_sql(ddl + " ALGORITHM=INPLACE LOCK=NONE")
    finally:
        if not connection.invalidated:
            connection.exec_driver_sql(
                "SET SESSION lock_wait_timeout = %s", (timeout,)
            )


def _day_window(
    start: dt.date,
    end: dt.date,
    after: tuple[dt.datetime, int] | None,
    limit: int,
) -> Select:
    """Seek by UTC edit time, then revision ID within a shared instant.

    Returns:
        A bounded index-only query for this window.

    Raises:
        ValueError: The day bounds or continuation are invalid.
    """
    if (
        type(start) is not dt.date
        or type(end) is not dt.date
        or start > end
        or _positive(limit) > _MAX_LOOKUP_LIMIT
    ):
        message = "Invalid archived revision day range or limit."
        raise ValueError(message)
    columns = _REVISIONS.c
    stamp, revision = columns.timestamp, columns.revision_id
    statement = select(stamp, revision, columns.page_id, columns.status)
    if end < dt.date.max:
        statement = statement.where(
            stamp < (end + dt.timedelta(days=1)).isoformat()
        )
    if after is None:
        statement = statement.where(stamp >= start.isoformat())
    else:
        if (
            not isinstance(after, tuple)
            or len(after) != _DAY_CURSOR_SIZE
            or not isinstance(after[0], dt.datetime)
            or not start <= after[0].date() <= end
        ):
            message = "Invalid archived revision day cursor."
            raise ValueError(message)
        instant, identifier = _timestamp(after[0]), _positive(after[1])
        statement = statement.where(
            stamp >= instant,
            or_(stamp > instant, revision > identifier),
        )
    return statement.order_by(stamp, revision).limit(limit)


def _attributes(record: dict) -> dict:
    """Select public metadata fields and apply the observed redactions.

    Returns:
        Validated revision metadata separate from source slots.

    Raises:
        ValueError: The attributes have an invalid type or visibility.
    """
    hidden = _string_list(record.get("hidden_fields") or [])
    if not set(hidden) <= _HIDDEN_FIELDS:
        message = "Unknown revision visibility field."
        raise ValueError(message)
    attributes = {
        "namespace": _integer(record.get("namespace"), nullable=True),
        "title": _string(record.get("title"), 4096),
        "parent_id": _integer(record.get("parent_id"), nullable=True),
        "hidden_fields": hidden,
    }
    for key in _BOOLEAN_FIELDS:
        if key in record:
            value = record[key]
            if value is not None and type(value) is not bool:
                message = "A revision flag must be boolean or null."
                raise ValueError(message)
            attributes[key] = value
    fields = {
        "user": _string(record.get("user"), 4096),
        "user_id": _integer(record.get("user_id"), nullable=True),
        "comment": _string(record.get("comment"), 16384),
        "size": _integer(record.get("size"), nullable=True),
        "sha1": _hash(record.get("sha1")),
        "tags": _string_list(record["tags"])
        if record.get("tags") is not None
        else None,
    }
    attributes.update({
        key: value for key, value in fields.items() if key in record
    })
    _redact_attributes(attributes, set(hidden))
    return attributes


def _redact_attributes(attributes: dict, fields: set[str]) -> None:
    for flag in fields & {"user", "comment", "sha1"}:
        attributes[flag] = None
    if "user" in fields:
        attributes.update(user_id=None, anon=None, temp=None)
    if "text" in fields:
        attributes["sha1"] = None


def _slot_fields(source: dict) -> dict:
    """Check public fields shared by incoming and stored slots.

    Returns:
        The canonical fields without any source or private references.
    """
    fields = {
        "status": source["status"],
        "model": _string(source.get("model"), 256),
        "format": _string(source.get("format"), 256),
        "size": _integer(source.get("size"), nullable=True),
        "sha1": _hash(source.get("sha1")),
    }
    if "origin" in source:
        fields["origin"] = _integer(source["origin"], nullable=True)
    if "reported_sha1" in source:
        fields["reported_sha1"] = _hash(source["reported_sha1"])
    return fields


def _slot(source: dict) -> tuple[dict, bytes | None]:
    """Validate one slot and preserve its exact encoded body separately.

    Returns:
        Slot properties, an internal digest and any public UTF-8 bytes.

    Raises:
        ValueError: The slot has an invalid representation or checksum.
    """
    status = source.get("status")
    if not isinstance(status, str) or status not in _STATUSES:
        message = "Unknown archived slot status."
        raise ValueError(message)
    fields = _slot_fields(source)
    if status != "available":
        if source.get("text") is not None:
            message = "Unavailable revision slots cannot contain source text."
            raise ValueError(message)
        fields.update(sha1=None)
        fields.pop("reported_sha1", None)
        return fields, None
    text = source.get("text")
    if not isinstance(text, str) or len(text) > _MAX_REVISION_BYTES:
        message = "Available revision slots require bounded source text."
        raise ValueError(message)
    payload = text.encode()
    sha1 = hashlib.sha1(payload, usedforsecurity=False).hexdigest()
    if (
        len(payload) > _MAX_REVISION_BYTES
        or fields["size"] not in {None, len(payload)}
        or fields["sha1"] not in {None, sha1}
    ):
        message = "Revision body does not match its source size or digest."
        raise ValueError(message)
    fields.update(
        size=len(payload),
        sha1=sha1,
        byte_digest=hashlib.sha256(payload).hexdigest(),
    )
    return fields, payload


@dataclass(slots=True)
class _Revision:
    """Carry a validated row and any bytes still waiting for a frame."""

    row: dict
    bodies: dict[str, bytes]

    @property
    def raw_size(self) -> int:
        """Total length of the revision's pending slot bytes."""
        return sum(map(len, self.bodies.values()))


def _prepare(record: dict, wiki: str) -> _Revision:
    """Validate a source observation before opening a write transaction.

    Returns:
        The pending revision and its verified source bytes.

    Raises:
        ValueError: The revision identity or contents are invalid.
    """
    if not isinstance(record, dict) or record.get("wiki", wiki) != wiki:
        message = "Archive observations must belong to the configured wiki."
        raise ValueError(message)
    status = record.get("status")
    stamp = _timestamp(record.get("timestamp"))
    attributes = _attributes(record)
    public_identity = (
        stamp is not None
        and attributes["namespace"] is not None
        and bool(attributes["title"])
    )
    if (
        not isinstance(status, str)
        or status not in _STATUSES
        or (status != "missing" and not public_identity)
    ):
        message = "Revision observations require a complete public identity."
        raise ValueError(message)
    source_slots = record.get("slots")
    if not isinstance(source_slots, dict) or len(source_slots) > _MAX_SLOTS:
        message = "A revision requires a bounded slot mapping."
        raise ValueError(message)
    slots, bodies = {}, {}
    for role, source in source_slots.items():
        if not _string(role, 64) or not isinstance(source, dict):
            message = "An archive slot requires a role and structured data."
            raise ValueError(message)
        slots[role], payload = _slot(source)
        if payload is not None:
            bodies[role] = payload
    hidden = set(attributes["hidden_fields"])
    if status == "missing":
        hidden.update(_HIDDEN_FIELDS)
        attributes["hidden_fields"] = sorted(hidden)
        _redact_attributes(attributes, hidden)
    if (status == "available") != ("main" in bodies) or (
        bodies and "text" in hidden
    ):
        message = "Revision status disagrees with the available source slots."
        raise ValueError(message)
    if "sha1" in hidden:
        _redact_slot_hashes(slots)
    return _Revision(
        {
            "wiki": wiki,
            "revision_id": _positive(record.get("revision_id")),
            "page_id": _positive(record.get("page_id")),
            "observed_ns": _positive(record.get("observed_ns")),
            "timestamp": stamp,
            "status": status,
            "attributes": attributes,
            "slots": slots,
            "frame_id": None,
        },
        bodies,
    )


def _stored_slot(slot: dict, hidden: set[str]) -> int | None:
    """Reject inconsistent visibility or incomplete byte references.

    Returns:
        Public byte length, including zero, or no available body.

    Raises:
        ValueError: The catalog slot violates the storage contract.
    """
    if (
        not isinstance(slot, dict)
        or not isinstance(status := slot.get("status"), str)
        or status not in _STORED_STATUSES
    ):
        message = "Invalid stored revision slot."
        raise ValueError(message)
    fields = _slot_fields(slot)
    if status in {"hidden", "missing"} or "sha1" in hidden:
        fields["sha1"] = None
        fields.pop("reported_sha1", None)
    if status in {"available", "damaged"}:
        digest = slot.get("byte_digest")
        if (
            "text" in hidden
            or not isinstance(digest, str)
            or not re.fullmatch(r"[0-9a-f]{64}", digest)
        ):
            message = "Invalid stored revision source visibility or digest."
            raise ValueError(message)
        fields["byte_digest"] = digest
        fields["size"] = _integer(slot.get("size"))
        if status == "available":
            fields["offset"] = _integer(slot.get("offset"))
    if fields != slot:
        message = "Inconsistent stored revision slot metadata."
        raise ValueError(message)
    return fields["size"] if status == "available" else None


def _stored_size(row: Mapping) -> int:
    """Enforce redactions before any public read or frame migration.

    Returns:
        Logical bytes of all individually readable slots.

    Raises:
        ValueError: Catalog metadata or visibility is inconsistent.
    """
    attributes, slots = row["attributes"], row["slots"]
    status = row["status"]
    if (
        not isinstance(attributes, dict)
        or _attributes(attributes) != attributes
        or not isinstance(slots, dict)
        or len(slots) > _MAX_SLOTS
        or status not in _STORED_STATUSES
    ):
        message = "Invalid stored revision metadata or visibility."
        raise ValueError(message)
    hidden = set(attributes["hidden_fields"])
    if status == "missing" and hidden != _HIDDEN_FIELDS:
        message = "Missing revisions must hide all restricted fields."
        raise ValueError(message)
    available = {}
    for role, slot in slots.items():
        if not _string(role, 64):
            message = "A stored revision slot requires a role."
            raise ValueError(message)
        if (size := _stored_slot(slot, hidden)) is not None:
            available[role] = size
    length = sum(available.values())
    if (
        ("main" in available) != (status == "available")
        or bool(available) != (row["frame_id"] is not None)
        or (status == "damaged" and available)
        or length > _MAX_REVISION_BYTES
    ):
        message = "Stored revision status and slot visibility disagree."
        raise ValueError(message)
    return length


def _public(row: Mapping) -> dict:
    _stored_size(row)
    return {
        "wiki": row["wiki"],
        "revision_id": row["revision_id"],
        "page_id": row["page_id"],
        "timestamp": row["timestamp"],
        "observed_ns": row["observed_ns"],
        "status": row["status"],
        **row["attributes"],
        "slots": {
            role: {
                key: value
                for key, value in slot.items()
                if key not in _PRIVATE_SLOT_FIELDS
            }
            for role, slot in row["slots"].items()
        },
    }


def _redact_slot_hashes(slots: dict) -> None:
    for slot in slots.values():
        slot["sha1"] = None
        slot.pop("reported_sha1", None)


def _decompress(payload: bytes, raw_size: int) -> bytes:
    """Decode exactly one size-bounded frame.

    Returns:
        The frame's uncompressed bytes.

    Raises:
        ValueError: The frame is missing or invalid.
    """
    if (
        not isinstance(payload, bytes)
        or len(payload) > _MAX_COMPRESSED_BYTES
        or type(raw_size) is not int
        or not 0 <= raw_size <= _MAX_REVISION_BYTES
    ):
        message = "Archived source frame has invalid size or storage."
        raise ValueError(message)
    decoder = zstd.ZstdDecompressor(
        options={zstd.DecompressionParameter.window_log_max: 25},
    )
    try:
        raw = decoder.decompress(payload, max_length=raw_size + 1)
    except zstd.ZstdError as error:
        message = "Archived source cannot be decompressed."
        raise ValueError(message) from error
    if len(raw) != raw_size or not decoder.eof or decoder.unused_data:
        message = "Archived source frame does not match its recorded size."
        raise ValueError(message)
    return raw


def _slot_bytes(slot: dict, raw: bytes | None) -> bytes:
    """Read and check the exact bytes selected by an available slot.

    Returns:
        Validated bytes without content model or newline conversion.

    Raises:
        ValueError: The slot span or digest is invalid.
    """
    offset, length = slot.get("offset"), slot.get("size")
    if (
        raw is None
        or type(offset) is not int
        or type(length) is not int
        or min(offset, length) < 0
        or offset + length > len(raw)
    ):
        message = "Archived source slot has no valid frame span."
        raise ValueError(message)
    payload = raw[offset : offset + length]
    if hashlib.sha256(payload).hexdigest() != slot.get("byte_digest"):
        message = "Archived source slot failed its byte digest."
        raise ValueError(message)
    return payload


def _salvage(row: Mapping, raw: bytes | None) -> _Revision:
    """Separate recoverable sibling records from damaged source bytes.

    Returns:
        The verified source spans or an explicit local repair request.
        Public metadata and visibility remain as observed upstream.
    """
    record = dict(row)
    slots = record["slots"]
    try:
        bodies = {
            role: _slot_bytes(slot, raw)
            for role, slot in slots.items()
            if slot["status"] == "available"
        }
    except ValueError:
        record.update(frame_id=None, status="damaged")
        for slot in slots.values():
            if slot["status"] == "available":
                slot["status"] = "damaged"
                slot.pop("offset", None)
        bodies = {}
    return _Revision(record, bodies)


def _private_directory(path: Path) -> None:
    """Create and sync an owned directory.

    Raises:
        OSError: A required directory is unsafe or cannot be created.
    """
    if path.is_symlink() or (path.exists() and not path.is_dir()):
        message = "Archive frame paths must use regular directories."
        raise OSError(message)
    if not path.exists():
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        sync_directory(path.parent)


class _FrameFiles:
    """Install mutable batches as immutable, recoverable frame files."""

    def __init__(self, directory: Path | None) -> None:
        self.directory = directory
        self.staging = None
        self.count = 0
        self.retired: list[int] = []

    def path(self, key: str) -> Path:
        """Resolve a frame key inside the wiki directory.

        Returns:
            The private sharded source frame path.

        Raises:
            ValueError: The frame key or owning directory is invalid.
            OSError: An archive directory points elsewhere.
        """
        root = self.directory
        if root is None or _FILE_KEY.fullmatch(key) is None:
            message = "Invalid archived frame file key."
            raise ValueError(message)
        if root.is_symlink() or root.parent.is_symlink():
            message = "Archive frame directories cannot be symlinks."
            raise OSError(message)
        return root / key[:2] / (key + ".zst")

    def save(self, payload: bytes) -> dict:
        """Sync a frame before inserting its catalog reference.

        Returns:
            Frame storage columns for the transaction.
        """
        root = self.directory
        if root is None:
            return {"payload": payload}
        if self.staging is None:
            _private_directory(root.parent)
            _private_directory(root)
            _private_directory(root / ".pending")
            self.staging = root / ".pending" / uuid4().hex
            _private_directory(self.staging)
        key = f"{self.staging.name}-{self.count:06x}"
        self.count += 1
        path = self.path(key)
        _private_directory(path.parent)
        with atomic_writer(path, staging=self.staging) as stream:
            stream.write(payload)
        return {"file_key": key}

    def load(self, row: Mapping) -> bytes:
        """Load and validate a frame's exact decoded bytes.

        Returns:
            Uncompressed bytes within the declared size limit.
        """
        token = row["file_key"]
        payload = (
            read_regular(self.path(token), _MAX_COMPRESSED_BYTES)
            if token is not None
            else row["payload"]
        )
        return _decompress(payload, row["raw_size"])

    def finish(self) -> None:
        """Remove the staging receipt after a confirmed commit."""
        if self.staging is not None:
            try:
                self.staging.rmdir()
            except FileNotFoundError:
                pass
            else:
                sync_directory(self.staging.parent)

    def recover(self, connection: Connection, wiki: str) -> None:
        """Reclaim files from interrupted transactions.

        Raises:
            OSError: A managed directory is unsafe or unavailable.
        """
        if self.directory is None:
            return
        pending = self.directory / ".pending"
        if self.directory.is_symlink() or pending.is_symlink():
            message = "Archive staging paths cannot be symlinks."
            raise OSError(message)
        if not pending.exists():
            return
        reclaimed = False
        for stage in pending.iterdir():
            if not _BATCH_KEY.fullmatch(stage.name) or stage.is_symlink():
                continue
            stem = stage.name
            higher = self.directory / stem[:2]
            if higher.is_symlink():
                message = "Archive frame shards cannot be symlinks."
                raise OSError(message)
            committed = set(
                connection.scalars(
                    select(_FRAMES.c.file_key).where(
                        _FRAMES.c.wiki == wiki,
                        _FRAMES.c.file_key.like(stem + "-%"),
                    ),
                )
            )
            orphans = [
                path
                for path in higher.glob(stem + "-*.zst")
                if _FILE_KEY.fullmatch(path.stem)
                and path.stem not in committed
            ]
            if orphans:
                for path in orphans:
                    path.unlink(missing_ok=True)
                sync_directory(higher)
            with suppress(FileNotFoundError):
                shutil.rmtree(stage)
            reclaimed = True
        if reclaimed:
            sync_directory(pending)


def _pack(
    connection: Connection,
    wiki: str,
    files: _FrameFiles,
    group: list[_Revision],
    *,
    verify: bool = False,
) -> None:
    """Append one frame, sharing identical bytes only inside the frame.

    Raises:
        ValueError: Persisted replacement bytes differ from the source.
    """
    raw = bytearray()
    offsets = {}
    for revision in group:
        for role, payload in sorted(revision.bodies.items()):
            if payload not in offsets:
                offsets[payload] = len(raw)
                raw.extend(payload)
            revision.row["slots"][role]["offset"] = offsets[payload]
    encoded = zstd.compress(
        raw,
        options={zstd.CompressionParameter.checksum_flag: 1},
    )
    location = {"raw_size": len(raw), **files.save(encoded)}
    if verify and files.load({"file_key": None, **location}) != raw:
        message = "Compacted source frame failed verification."
        raise ValueError(message)
    frame_id = connection.execute(
        insert(_FRAMES).values(wiki=wiki, **location),
    ).inserted_primary_key[0]
    for revision in group:
        revision.row["frame_id"] = frame_id


def _frame_groups(pending: list[_Revision]) -> Iterator[list[_Revision]]:
    """Plan groups by logical size before deduplicating slot text.

    Yields:
        Whole revisions in deterministic page and history order.
    """
    revisions = sorted(
        (revision for revision in pending if revision.bodies),
        key=lambda revision: (
            revision.row["page_id"],
            revision.row["timestamp"] or "",
            revision.row["revision_id"],
        ),
    )
    group, size = [], 0
    for revision in revisions:
        length = revision.raw_size
        if group and (
            size + length > _FRAME_TARGET or len(group) == _FRAME_RECORDS
        ):
            yield group
            group, size = [], 0
        group.append(revision)
        size += length
    if group:
        yield group


def _pack_pending(
    connection: Connection,
    wiki: str,
    files: _FrameFiles,
    pending: list[_Revision],
) -> None:
    """Group adjacent revisions into independent frames."""
    for group in _frame_groups(pending):
        _pack(connection, wiki, files, group)


def _compact_candidates(
    connection: Connection,
    wiki: str,
    after: int,
    through: int,
    limit: int,
) -> tuple[int, dict[int, list[Mapping]]]:
    """Select complete frames without expanding large payloads.

    Returns:
        Last examined ID and the bounded set of slot descriptors.

    Raises:
        ValueError: A selected frame is unreferenced or over budget.
    """
    frames = connection.execute(
        select(_FRAMES.c.frame_id, _FRAMES.c.raw_size)
        .where(
            _FRAMES.c.wiki == wiki,
            _FRAMES.c.retired == false(),
            _FRAMES.c.frame_id > after,
            _FRAMES.c.frame_id <= through,
        )
        .order_by(_FRAMES.c.frame_id)
        .limit(limit)
    ).all()
    cursor = through if len(frames) < limit else frames[-1].frame_id
    ids = [
        key for key, size in frames if size < _FRAME_TARGET // _COMPACT_RATIO
    ]
    if len(ids) < _COMPACT_RATIO:
        return cursor, {}
    columns = _REVISIONS.c
    statement = (
        select(
            columns.revision_id,
            columns.page_id,
            columns.timestamp,
            columns.frame_id,
            columns.attributes,
            columns.slots,
            columns.status,
        )
        .where(columns.wiki == wiki, columns.frame_id.in_(ids))
        .order_by(columns.frame_id)
        .limit(_MAX_BATCH_RECORDS + 1)
    )
    selected = defaultdict(list)
    size = 0
    for index, row in enumerate(connection.execute(statement).mappings()):
        key = row["frame_id"]
        size += _stored_size(row)
        if index == _MAX_BATCH_RECORDS or size > _COMPACT_BYTES:
            selected.pop(key, None)
            cursor = key - 1
            break
        selected[key].append(row)
    if not selected or any(
        key not in selected for key in ids if key <= cursor
    ):
        message = "Invalid source frame membership during compaction."
        raise ValueError(message)
    return cursor, selected


def _compact_sources(
    connection: Connection,
    wiki: str,
    files: _FrameFiles,
    selected: dict[int, list[Mapping]],
) -> list[_Revision]:
    """Verify each saved slot before preparing replacement frames.

    Returns:
        Checked original payloads with their private slot descriptors.

    Raises:
        ValueError: An archived frame or revision is inconsistent.
    """
    statement = select(_FRAMES).where(
        _FRAMES.c.wiki == wiki,
        _FRAMES.c.retired == false(),
        _FRAMES.c.frame_id.in_(selected.keys()),
    )
    pending = []
    for frame in connection.execute(statement).mappings():
        raw = files.load(frame)
        for row in selected[frame["frame_id"]]:
            revision = _salvage(row, raw)
            if not revision.bodies or (
                ("main" in revision.bodies) != (row["status"] == "available")
            ):
                message = "Cannot compact unverified archive source."
                raise ValueError(message)
            pending.append(revision)
    if len(pending) != sum(map(len, selected.values())):
        message = "Incomplete archive compaction batch."
        raise ValueError(message)
    return pending


def _move_sources(
    connection: Connection, wiki: str, pending: list[_Revision]
) -> None:
    """Move only frame references and offsets in bounded statements.

    Each revision retains its canonical owner, time and visibility.
    Limit round trips to the private database while holding its lock.

    Raises:
        ValueError: The database did not move all selected references.
    """
    columns = _REVISIONS.c
    for batch in batched(pending, _COMPACT_UPDATES, strict=False):
        rows = {item.row["revision_id"]: item.row for item in batch}
        result = connection.execute(
            update(_REVISIONS)
            .where(columns.wiki == wiki, columns.revision_id.in_(rows.keys()))
            .values({
                field: case(
                    {
                        key: literal(row[field.name], type_=field.type)
                        for key, row in rows.items()
                    },
                    value=columns.revision_id,
                )
                for field in (columns.frame_id, columns.slots)
            })
        )
        if result.rowcount != len(rows):
            message = "Incomplete move of archived source references."
            raise ValueError(message)


def _reuse_frame(revision: _Revision, previous: Mapping) -> int | None:
    """Check immutable bytes and keep matching existing frame locations.

    Returns:
        An old frame needing cleanup, or none if it remains referenced.

    Raises:
        ValueError: Verified bytes differ for the same exact revision.
    """
    old_slots = {
        role: slot
        for role, slot in previous["slots"].items()
        if slot["status"] == "available"
    }
    slots = revision.row["slots"]
    if any(
        slots[role]["byte_digest"] != old_slots[role]["byte_digest"]
        for role in revision.bodies.keys() & old_slots.keys()
    ):
        message = "Conflicting source bytes for the same archived revision."
        raise ValueError(message)
    if revision.bodies.keys() == old_slots.keys():
        for role, slot in old_slots.items():
            slots[role]["offset"] = slot["offset"]
        revision.row["frame_id"] = previous["frame_id"]
        revision.bodies.clear()
        return None
    return previous["frame_id"]


def _redact_slots(slots: dict) -> dict:
    return {
        role: {
            **{
                key: value
                for key, value in slot.items()
                if key not in _PRIVATE_SLOT_FIELDS | {"reported_sha1"}
            },
            "status": "hidden",
            "sha1": None,
        }
        for role, slot in slots.items()
    }


def _restrictions(row: Mapping) -> set[str]:
    attributes = row["attributes"]
    restrictions = set(attributes["hidden_fields"])
    restrictions.update(
        "slot:" + role
        for role, slot in row["slots"].items()
        if slot["status"] in {"hidden", "missing"}
    )
    if row["status"] in {"hidden", "missing"}:
        restrictions.add(row["status"])
    return restrictions


def _merge_pending(revision: _Revision, previous: Mapping) -> bool:
    """Select current data and preserve equal-time restrictions.

    Returns:
        Whether this row may replace the saved observation.
    """
    row = revision.row
    absent = row["status"] == "missing" and row["timestamp"] is None
    if row["observed_ns"] < previous["observed_ns"]:
        return False
    if row["observed_ns"] == previous["observed_ns"] and not (
        absent or _restrictions(previous) <= _restrictions(row)
    ):
        return False
    if absent:
        row["page_id"] = previous["page_id"]
        row["timestamp"] = previous["timestamp"]
        for key in ("namespace", "title", "parent_id"):
            row["attributes"][key] = previous["attributes"][key]
    return True


class ProjectRevisionArchive:
    """Retain verified public wiki revisions in a private archive."""

    def __init__(
        self,
        engine: Engine,
        wiki: str,
        *,
        frame_directory: Path | None = None,
    ) -> None:
        """Select an archive without opening a connection.

        Args:
            engine: Private catalog connection factory.
            wiki: Wiki identity for catalog and frame isolation.
            frame_directory: Private shared location for source frames.
                Fixture frames stay in SQL when this path is omitted.

        Raises:
            ValueError: The wiki does not belong to the archive.
        """
        if wiki not in {"zhwiki", "enwiki"}:
            message = "Unsupported project revision archive wiki."
            raise ValueError(message)
        self.engine = engine
        self.wiki = wiki
        self.frame_directory = (
            frame_directory / wiki if frame_directory is not None else None
        )

    def initialize(self) -> None:
        """Create the archive tables and the wiki's writer lock.

        Raises:
            IntegrityError: The writer row cannot be created or reused.
        """
        _SCHEMA.create_all(self.engine)
        with self.engine.begin() as connection:
            try:
                connection.execute(insert(_WRITERS).values(wiki=self.wiki))
            except IntegrityError:
                if connection.scalar(self._writer()) is None:
                    raise

    def ensure_day_index(self) -> bool:
        """Migrate a provisioned catalog in an explicit operator pass.

        Returns:
            True when this pass installed the shared index.

        Raises:
            ValueError: The catalog dialect or index shape is invalid.
        """
        with self.engine.begin() as connection:
            if _has_day_index(connection):
                return False
            if connection.dialect.name == "sqlite":
                _DAY_INDEX.create(connection)
            elif connection.dialect.name in {"mysql", "mariadb"}:
                _create_online_index(connection)
            else:
                message = "Unsupported revision archive dialect."
                raise ValueError(message)
            if not _has_day_index(connection):
                message = "Project revision day index was not installed."
                raise ValueError(message)
        return True

    def day_index_stats(self) -> dict:
        """Summarize the private catalog for the migration receipt.

        Returns:
            Total and dated counts, plus both nullable UTC boundaries.
        """
        stamp = _REVISIONS.c.timestamp
        statement = select(
            func.count().label("total"),
            func.count(stamp).label("dated"),
            func.min(stamp).label("first"),
            func.max(stamp).label("last"),
        ).where(_REVISIONS.c.wiki == self.wiki)
        with self.engine.connect() as connection:
            return dict(connection.execute(statement).mappings().one())

    def revisions_by_day(
        self,
        start: dt.date,
        end: dt.date,
        *,
        after: tuple[dt.datetime, int] | None = None,
        limit: int = 1000,
    ) -> list[tuple[dt.datetime, int, int, str]]:
        """Read one page of article and talk edits by UTC calendar day.

        Args:
            start: First edit date, inclusive.
            end: Last edit date, inclusive.
            after: Last UTC instant and revision ID already read.
            limit: Maximum rows to read, up to 5,000.

        Returns:
            UTC time, revision, page and status, without slot contents.

        Raises:
            ValueError: An indexed entry violates its stored contract.
        """
        statement = _day_window(start, end, after, limit).where(
            _REVISIONS.c.wiki == self.wiki
        )
        rows = []
        with self.engine.connect() as connection:
            for value, revision, page, status in connection.execute(statement):
                stamp = parse_utc_timestamp(value)
                if (
                    stamp is None
                    or stamp.isoformat() != value
                    or not start <= stamp.date() <= end
                    or status not in _STORED_STATUSES
                ):
                    message = "Invalid indexed project revision."
                    raise ValueError(message)
                rows.append((
                    stamp,
                    _positive(revision),
                    _positive(page),
                    status,
                ))
        return rows

    def frame_high_watermark(self) -> int:
        """Return the last active frame ID for a bounded migration."""
        with self.engine.connect() as connection:
            return (
                connection.scalar(
                    select(func.max(_FRAMES.c.frame_id)).where(
                        _FRAMES.c.wiki == self.wiki,
                        _FRAMES.c.retired == false(),
                    )
                )
                or 0
            )

    def revision_high_watermark(self) -> int:
        """Find the last saved revision ID, including unavailable rows.

        Returns:
            The inclusive upper bound or zero for an empty archive.
        """
        with self.engine.connect() as connection:
            result = connection.scalar(
                select(func.max(_REVISIONS.c.revision_id)).where(
                    _REVISIONS.c.wiki == self.wiki
                )
            )
        return _positive(result) if result is not None else 0

    def revision_metadata_window(
        self, *, after: int, through: int, limit: int
    ) -> list[dict]:
        """Seek within a fixed revision range without reading bodies.

        Returns:
            Validated records in increasing ID order.

        Raises:
            ValueError: A query bound or stored revision is invalid.
        """
        if _integer(through) < _integer(after) or not (
            1 <= _positive(limit) <= _METADATA_BATCH_SIZE
        ):
            message = "The archived revision metadata range is invalid."
            raise ValueError(message)
        statement = (
            select(_REVISIONS)
            .where(
                _REVISIONS.c.wiki == self.wiki,
                _REVISIONS.c.revision_id > after,
                _REVISIONS.c.revision_id <= through,
            )
            .order_by(_REVISIONS.c.revision_id)
            .limit(limit)
        )
        with self.engine.connect() as connection:
            return [
                _public(row)
                for row in connection.execute(statement).mappings()
            ]

    def compact_frames(
        self, *, after: int, through: int, limit: int = _COMPACT_FRAMES
    ) -> tuple[int, int, int]:
        """Repack a bounded range without changing any public facts.

        Args:
            after: Last successfully examined frame, or zero to start.
            through: Original high watermark for this wiki's pass.
            limit: Maximum active frames to examine in one transaction.

        Returns:
            Last examined frame, input frames merged and outputs made.

        Raises:
            ValueError: A bound or source frame is invalid.
        """
        if (
            _integer(after) > _integer(through)
            or _positive(limit) > _COMPACT_FRAMES
        ):
            message = "Invalid archive compaction bounds."
            raise ValueError(message)
        if after == through:
            return through, 0, 0
        with self._write(recover=True, nowait=True) as (connection, files):
            cursor, selected = _compact_candidates(
                connection, self.wiki, after, through, limit
            )
            if len(selected) < _COMPACT_RATIO:
                return cursor, 0, 0
            pending = _compact_sources(connection, self.wiki, files, selected)
            groups = list(_frame_groups(pending))
            if _COMPACT_RATIO * len(groups) > len(selected):
                return cursor, 0, 0
            for group in groups:
                _pack(connection, self.wiki, files, group, verify=True)
            _move_sources(connection, self.wiki, pending)
            self._retire_storage(connection, files, list(selected))
        return cursor, len(selected), len(groups)

    def _writer(self) -> Select:
        return select(_WRITERS.c.wiki).where(_WRITERS.c.wiki == self.wiki)

    def _lock(self, connection: Connection, *, nowait: bool) -> None:
        """Serialize all revision and frame mutations within one wiki.

        Raises:
            RuntimeError: The writer row has not been initialized.
        """
        writer = self._writer()
        if connection.dialect.name == "sqlite":
            # Acquire a real writer lock in SQLite fixtures.
            connection.execute(
                update(_WRITERS)
                .where(_WRITERS.c.wiki == self.wiki)
                .values(wiki=self.wiki),
            )
        if connection.scalar(writer.with_for_update(nowait=nowait)) is None:
            message = "Initialize the project revision archive before writing."
            raise RuntimeError(message)

    @contextmanager
    def _write(
        self,
        *,
        recover: bool = False,
        nowait: bool = False,
    ) -> Iterator[tuple[Connection, _FrameFiles]]:
        """Open a transaction and persist any files before its commit.

        Yields:
            A locked catalog connection and frame staging state.
        """
        files = _FrameFiles(self.frame_directory)
        with self.engine.begin() as connection:
            self._lock(connection, nowait=nowait)
            if recover and self.frame_directory is not None:
                files.recover(connection, self.wiki)
                self._purge_retired(connection, files)
            yield connection, files
        files.finish()
        if files.retired:
            with self.engine.begin() as connection:
                self._lock(connection, nowait=nowait)
                self._purge_retired(
                    connection, files, identifiers=files.retired
                )

    def _purge_retired(
        self,
        connection: Connection,
        files: _FrameFiles,
        *,
        identifiers: list[int] | None = None,
    ) -> None:
        """Complete committed frame retirements.

        Raises:
            OSError: A source location is unsafe or unavailable.
        """
        retired = and_(
            _FRAMES.c.wiki == self.wiki, _FRAMES.c.retired == true()
        )
        query = select(_FRAMES.c.frame_id, _FRAMES.c.file_key).where(retired)
        if identifiers is not None:
            query = query.where(_FRAMES.c.frame_id.in_(identifiers))
        rows = connection.execute(
            query.order_by(_FRAMES.c.frame_id).limit(_MAX_BATCH_RECORDS),
        ).all()
        if rows:
            parents = set()
            for frame in rows:
                path = files.path(frame.file_key)
                if path.parent.is_symlink():
                    message = "Archive frame shards cannot be symlinks."
                    raise OSError(message)
                path.unlink(missing_ok=True)
                if path.parent.exists():
                    parents.add(path.parent)
            for parent in parents:
                sync_directory(parent)
            connection.execute(
                delete(_FRAMES).where(
                    retired,
                    _FRAMES.c.frame_id.in_([frame.frame_id for frame in rows]),
                )
            )

    def _select(self, identifiers: Iterable[int]) -> Select:
        return select(_REVISIONS).where(
            _REVISIONS.c.wiki == self.wiki,
            _REVISIONS.c.revision_id.in_(identifiers),
        )

    def _update_rows(self, connection: Connection, rows: list[dict]) -> None:
        if rows:
            fields = {
                name: bindparam(name)
                for name in rows[0]
                if name not in {"wiki", "revision_id"}
            }
            connection.execute(
                update(_REVISIONS)
                .where(
                    _REVISIONS.c.wiki == self.wiki,
                    _REVISIONS.c.revision_id
                    == bindparam("target_revision_id"),
                )
                .values(fields),
                [
                    {
                        "target_revision_id": row["revision_id"],
                        **{name: row[name] for name in fields},
                    }
                    for row in rows
                ],
            )

    def _retire_frame(
        self,
        connection: Connection,
        files: _FrameFiles,
        frame_id: int,
        *,
        repair_only: bool = False,
    ) -> None:
        """Repack intact siblings and release the old frame.

        Recheck under the wiki writer lock. A concurrent writer may have
        already replaced a missing frame. Permission and transient I/O
        failures propagate without changing stored observations.
        """
        remaining = (
            connection
            .execute(
                select(_REVISIONS).where(
                    _REVISIONS.c.wiki == self.wiki,
                    _REVISIONS.c.frame_id == frame_id,
                ),
            )
            .mappings()
            .all()
        )
        match = and_(
            _FRAMES.c.wiki == self.wiki, _FRAMES.c.frame_id == frame_id
        )
        if remaining:
            frame = (
                connection
                .execute(select(_FRAMES).where(match))
                .mappings()
                .one()
            )
            try:
                raw = files.load(frame)
            except FileNotFoundError, ValueError:
                raw = None
            pending = [_salvage(row, raw) for row in remaining]
            if repair_only and all(revision.bodies for revision in pending):
                return
            _pack_pending(connection, self.wiki, files, pending)
            self._update_rows(
                connection, [revision.row for revision in pending]
            )
        self._retire_storage(connection, files, [frame_id])

    def _retire_storage(
        self, connection: Connection, files: _FrameFiles, ids: list[int]
    ) -> None:
        """Retire storage only after all its references have moved."""
        match = and_(_FRAMES.c.wiki == self.wiki, _FRAMES.c.frame_id.in_(ids))
        if self.frame_directory is None:
            connection.execute(delete(_FRAMES).where(match))
        else:
            connection.execute(
                update(_FRAMES).where(match).values(retired=True)
            )
            files.retired.extend(ids)

    def _prepare_batch(self, records: Iterable[dict]) -> dict[int, _Revision]:
        prepared, size = {}, 0
        for record in records:
            revision = _prepare(record, self.wiki)
            identifier = revision.row["revision_id"]
            length = revision.raw_size
            size += length
            if (
                identifier in prepared
                or len(prepared) >= _MAX_BATCH_RECORDS
                or length > _MAX_REVISION_BYTES
                or size > _MAX_BATCH_BYTES
            ):
                message = "Archive batch exceeds its bounds or repeats an ID."
                raise ValueError(message)
            prepared[identifier] = revision
        return prepared

    def put_batch(
        self,
        records: Iterable[dict],
        *,
        before_publish: Recorder | None = None,
    ) -> None:
        """Commit a bounded batch of distinct observations.

        Args:
            records: Verified exact revision records.
            before_publish: A hook for journaling earlier observations
                and their accepted replacements before the transaction
                commits. New records need no invalidation.

        Raises:
            ValueError: Observations exceed a bound or conflict.
        """  # ruff: ignore[docstring-extraneous-exception]
        prepared = self._prepare_batch(records)
        if not prepared:
            return
        with self._write(recover=True) as (connection, files):
            previous = {
                row["revision_id"]: row
                for chunk in batched(
                    sorted(prepared), _METADATA_BATCH_SIZE, strict=False
                )
                for row in connection.execute(self._select(chunk)).mappings()
            }
            pending, updated, added, retired = [], [], [], set()
            for identifier, revision in prepared.items():
                old = previous.get(identifier)
                if old is not None:
                    if not _merge_pending(revision, old):
                        continue
                    stale_frame = _reuse_frame(revision, old)
                    if stale_frame is not None:
                        retired.add(stale_frame)
                    if revision.row != dict(old):
                        updated.append(revision.row)
                else:
                    added.append(revision.row)
                pending.append(revision)
            _pack_pending(connection, self.wiki, files, pending)
            if added:
                connection.execute(insert(_REVISIONS), added)
            self._update_rows(connection, updated)
            for frame_id in sorted(retired):
                self._retire_frame(connection, files, frame_id)
            if before_publish is not None and updated:
                before_publish(
                    (_public(previous[row["revision_id"]]), _public(row))
                    for row in updated
                )

    def metadata_many(self, revision_ids: Iterable[int]) -> dict[int, dict]:
        """Read known revision headers without fetching any frames.

        Returns:
            Public metadata and slot visibility by revision ID.
        """
        identifiers = list(dict.fromkeys(map(_positive, revision_ids)))
        result = {}
        if identifiers:
            with self.engine.connect() as connection:
                for chunk in batched(
                    identifiers, _METADATA_BATCH_SIZE, strict=False
                ):
                    for row in connection.execute(
                        self._select(chunk)
                    ).mappings():
                        result[row["revision_id"]] = _public(row)
        return {key: result[key] for key in identifiers if key in result}

    def metadata(self, revision_id: int) -> dict | None:
        """Read one exact revision's saved public metadata.

        Returns:
            The saved observation, or none for an unknown revision.
        """
        return self.metadata_many((revision_id,)).get(revision_id)

    def _read_frames(
        self,
        connection: Connection,
        identifiers: tuple[int, ...],
        *,
        include_text: bool,
    ) -> Iterable[dict]:
        """Select requested records and each of their frames once.

        Yields:
            Saved metadata with each public slot checked, and optionally
            its decoded source.
        """
        selected = (
            self
            ._select(identifiers)
            .add_columns(
                func
                .row_number()
                .over(
                    partition_by=_REVISIONS.c.frame_id,
                    order_by=_REVISIONS.c.revision_id,
                )
                .label("frame_position"),
            )
            .subquery()
        )
        statement = (
            select(
                selected,
                _FRAMES.c.raw_size,
                _FRAMES.c.payload,
                _FRAMES.c.file_key,
            )
            .outerjoin(
                _FRAMES,
                and_(
                    selected.c.frame_id == _FRAMES.c.frame_id,
                    selected.c.wiki == _FRAMES.c.wiki,
                    selected.c.frame_position == 1,
                    _FRAMES.c.retired.is_(False),
                ),
            )
            .order_by(selected.c.frame_id, selected.c.frame_position)
        )
        files = _FrameFiles(self.frame_directory)
        raw = None
        for row in connection.execute(statement).mappings():
            result = _public(row)
            if row["frame_position"] == 1:
                raw = files.load(row) if row["frame_id"] is not None else None
            for role, slot in row["slots"].items():
                if slot["status"] == "available":
                    payload = _slot_bytes(slot, raw)
                    if include_text:
                        result["slots"][role]["text"] = payload.decode()
            yield result

    def read_many(
        self, revision_ids: Iterable[int], *, include_text: bool = True
    ) -> dict[int, dict]:
        """Read known exact public revisions with bounded group lookups.

        Returns:
            Checked records by ID, with observed availability.
        """
        identifiers = list(dict.fromkeys(map(_positive, revision_ids)))
        result = {}
        for chunk in batched(identifiers, _BODY_BATCH_SIZE, strict=False):
            try:
                with self.engine.connect() as connection:
                    rows = list(
                        self._read_frames(
                            connection, chunk, include_text=include_text
                        )
                    )
            except FileNotFoundError:
                # A retired path can disappear after row selection.
                with self.engine.connect() as connection:
                    rows = list(
                        self._read_frames(
                            connection, chunk, include_text=include_text
                        )
                    )
            result.update({row["revision_id"]: row for row in rows})
        return {key: result[key] for key in identifiers if key in result}

    def recheck_bodies(
        self, revision_ids: Iterable[int], *, include_text: bool = True
    ) -> dict[int, dict]:
        """Verify local sources for a bounded acquisition or audit pass.

        Repair broken references only after rechecking their current
        frames with the writer lock. Keep valid siblings, including
        those outside this slice. The next acquisition replaces damaged
        observations from an authoritative source.

        Returns:
            Public records, with a distinct damaged state for local
            failures. Read-only clients use read_many instead.
        """
        identifiers = dict.fromkeys(map(_positive, revision_ids))
        result = {}
        for chunk in batched(identifiers, _BODY_BATCH_SIZE, strict=False):
            try:
                rows = self.read_many(chunk, include_text=include_text)
            except FileNotFoundError, ValueError:
                with self._write(recover=True) as (connection, files):
                    query = self._select(chunk).with_only_columns(
                        _REVISIONS.c.frame_id
                    )
                    frames = set(connection.scalars(query))
                    frames.discard(None)
                    for frame_id in sorted(frames):
                        self._retire_frame(
                            connection, files, frame_id, repair_only=True
                        )
                rows = self.read_many(chunk, include_text=include_text)
            result.update(rows)
        return result

    def read(
        self, revision_id: int, *, page_id: int | None = None
    ) -> dict | None:
        """Read a revision and optionally verify its page ID.

        Returns:
            A saved revision or none if unknown or assigned elsewhere.
        """
        result = self.read_many((revision_id,)).get(revision_id)
        if result is not None and (
            page_id is None or result["page_id"] == page_id
        ):
            return result
        return None

    def known_revisions(
        self,
        page_id: int | None = None,
        *,
        after: int = 0,
        limit: int = 1000,
    ) -> dict[int, str]:
        """Page through saved revision IDs and statuses.

        Returns:
            Increasing revision IDs and their observed status.

        Raises:
            ValueError: An identity or query bound is invalid.
        """
        _integer(after)
        if not 1 <= _positive(limit) <= _MAX_LOOKUP_LIMIT:
            message = "The archive lookup limit is out of bounds."
            raise ValueError(message)
        statement = select(
            _REVISIONS.c.revision_id, _REVISIONS.c.status
        ).where(
            _REVISIONS.c.wiki == self.wiki,
            _REVISIONS.c.revision_id > after,
        )
        if page_id is not None:
            statement = statement.where(
                _REVISIONS.c.page_id == _positive(page_id)
            )
        with self.engine.connect() as connection:
            return dict(
                connection.execute(
                    statement.order_by(_REVISIONS.c.revision_id).limit(limit),
                ).all()
            )

    def restrict(
        self,
        revision_id: int,
        *,
        observed_ns: int,
        fields: Iterable[str] = ("text",),
        missing: bool = False,
    ) -> None:
        """Apply confirmed restrictions to an existing revision.

        Args:
            revision_id: Exact archived revision to restrict.
            observed_ns: Start time of the authoritative observation.
            fields: Public visibility fields to retire.
            missing: The public source reports the revision absent.

        Raises:
            ValueError: The source identity or restriction is invalid.
        """
        hidden = set(fields)
        if not hidden <= _HIDDEN_FIELDS:
            message = "Unknown revision visibility field."
            raise ValueError(message)
        if missing:
            hidden = set(_HIDDEN_FIELDS)
        self._restrict(
            _positive(revision_id),
            _positive(observed_ns),
            hidden,
            missing=missing,
            legacy=False,
        )

    def unavailable(self, revision_id: int) -> None:
        """Hide an existing body on a legacy visibility signal."""
        self._restrict(
            _positive(revision_id),
            time_ns(),
            {"text"},
            missing=False,
            legacy=True,
        )

    def _restrict(
        self,
        revision_id: int,
        observed_ns: int,
        fields: set[str],
        *,
        missing: bool,
        legacy: bool,
    ) -> None:
        """Redact fields and retire their old source frame."""
        with self._write(recover=not legacy) as (connection, files):
            stored = (
                connection
                .execute(self._select((revision_id,)))
                .mappings()
                .first()
            )
            if stored is None or observed_ns < stored["observed_ns"]:
                return
            row = dict(stored)
            attributes = row["attributes"]
            previous = set(attributes["hidden_fields"])
            if legacy and (fields <= previous or row["status"] == "missing"):
                return
            attributes["hidden_fields"] = sorted(previous | fields)
            _redact_attributes(attributes, fields)
            row["observed_ns"] = observed_ns
            frame_id = None
            if "text" in fields:
                frame_id, row["frame_id"] = row["frame_id"], None
                row["slots"] = _redact_slots(row["slots"])
                row["status"] = (
                    "missing"
                    if missing or row["status"] == "missing"
                    else "hidden"
                )
            elif "sha1" in fields:
                _redact_slot_hashes(row["slots"])
            self._update_rows(connection, [row])
            if frame_id is not None:
                self._retire_frame(connection, files, frame_id)
