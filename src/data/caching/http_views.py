"""Publish a bounded generation of compressed public HTTP documents."""

from __future__ import annotations

import datetime as dt
import gzip
import logging
import re
import zlib
from contextlib import suppress
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from time import monotonic
from typing import TYPE_CHECKING

from data import project_base
from data.collection_leases import collection_lease
from data.revision_invalidations import restriction_identity
from data.revision_queue import settled_epoch
from shared.config import PROJECT_DATA_SCOPES
from shared.deployment import project_revision, project_version
from shared.support.files import (
    atomic_writer,
    encode_json,
    file_identity,
    read_json_object,
    read_regular,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


_SCHEMA = 1
_DIRECTORY = "cache/http-views"
_MAX_INDEX = 128 * 1024
_MAX_DOCUMENT = 32 * 1024 * 1024
_MAX_ENCODED = 8 * 1024 * 1024
_MAX_GENERATION = 128 * 1024 * 1024
_DIGEST = re.compile(r"[a-f0-9]{64}")
_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Document:
    """Represent a full document or a conditional reader fragment."""

    body: bytes
    validator: str | None = None


class RestrictedGenerationError(ValueError):
    """Mark an invalidated visibility generation."""


def _sources(runtime: Path) -> dict[str, str]:
    """Track the Replica observations selected for this generation.

    Returns:
        Latest available SQL completion stamp per configured wiki.
    """
    projects = {f"{language}wiki" for language, _ in PROJECT_DATA_SCOPES}
    return {
        wiki: stamp.isoformat()
        for wiki in sorted(projects)
        if (stamp := project_base.observed_at(wiki, runtime=runtime))
    }


def _valid_document(document: object) -> bool:
    """Check content, input and validator formats.

    Returns:
        Whether the document carries valid, bounded identities.
    """
    if not isinstance(document, dict) or not all(
        isinstance(value := document.get(field), str)
        and _DIGEST.fullmatch(value)
        for field in ("sha256", "input")
    ):
        return False
    tag = document.get("validator")
    return tag is None or (
        isinstance(tag, str) and bool(re.fullmatch(r'W/"[a-f0-9]{64}"', tag))
    )


@lru_cache(maxsize=4)
def _manifest(path: Path, _identity: tuple) -> dict:
    """Check a selector once for its atomic file generation.

    Returns:
        A checksummed manifest of bounded document identities.

    Raises:
        ValueError: The manifest is damaged or inconsistent.
    """
    record = read_json_object(path, _MAX_INDEX)
    index = record.get("index")
    if (
        not isinstance(index, dict)
        or sha256(encode_json(index)).hexdigest() != record.get("sha256")
        or index.get("schema") != _SCHEMA
        or not isinstance(index.get("sources"), dict)
        or not isinstance(documents := index.get("documents"), dict)
    ):
        message = "Invalid prepared HTTP manifest."
        raise ValueError(message)
    if (
        not isinstance(cycle := index.get("cycle"), str)
        or dt.datetime.fromisoformat(cycle).tzinfo is None
        or not all(map(_valid_document, documents.values()))
    ):
        message = "Invalid prepared HTTP generation."
        raise ValueError(message)
    return index


def _select(path: Path) -> dict | None:
    """Read a published selector, treating corruption as a cache miss.

    Returns:
        A valid index, or none for unavailable or invalid selectors.
    """
    with suppress(OSError, ValueError, RecursionError):
        if identity := file_identity(path):
            return _manifest(path, identity)
    return None


def _read(directory: Path, digest: str, *, compressed: bool) -> bytes:
    """Verify a content-addressed body before delivery.

    Returns:
        The original UTF-8 document or its negotiated gzip bytes.

    Raises:
        ValueError: The document has changed or exceeds its read bound.
    """
    encoded = read_regular(directory / f"{digest}.gz", _MAX_ENCODED)
    if sha256(encoded).hexdigest() != digest:
        message = "Damaged HTTP document."
        raise ValueError(message)
    if compressed:
        return encoded
    decoder = zlib.decompressobj(wbits=zlib.MAX_WBITS | 16)
    body = decoder.decompress(encoded, _MAX_DOCUMENT + 1)
    if (
        not decoder.eof
        or decoder.unused_data
        or not 0 < len(body) <= _MAX_DOCUMENT
    ):
        message = "Invalid compressed HTTP document."
        raise ValueError(message)
    return body


def _save(directory: Path, document: Document) -> tuple[str, int]:
    """Install immutable compressed bytes before selecting them.

    Returns:
        Content digest and stored size.

    Raises:
        ValueError: The document is empty or exceeds its size budget.
    """
    if not 0 < len(document.body) <= _MAX_DOCUMENT:
        message = "Invalid prepared HTTP document size."
        raise ValueError(message)
    encoded = gzip.compress(document.body, compresslevel=3, mtime=0)
    if len(encoded) > _MAX_ENCODED:
        message = "Compressed HTTP document is too large."
        raise ValueError(message)
    digest = sha256(encoded).hexdigest()
    with suppress(OSError, ValueError):
        _read(directory, digest, compressed=True)
        return digest, len(encoded)
    with atomic_writer(directory / f"{digest}.gz") as stream:
        stream.write(encoded)
    return digest, len(encoded)


def _install(path: Path, index: dict) -> None:
    """Select a complete manifest with one atomic replacement.

    Raises:
        ValueError: The complete manifest exceeds the read limit.
    """
    payload = encode_json({
        "index": index,
        "sha256": sha256(encode_json(index)).hexdigest(),
    })
    if len(payload) > _MAX_INDEX:
        message = "Prepared HTTP manifest exceeds its bound."
        raise ValueError(message)
    with atomic_writer(path) as stream:
        stream.write(payload)


def _prune(directory: Path, *indexes: dict) -> None:
    """Keep current and recoverable predecessor bodies."""
    keep = {
        document["sha256"]
        for index in indexes
        for document in index.get("documents", {}).values()
    }
    for path in directory.glob("*.gz"):
        if _DIGEST.fullmatch(path.stem) and path.stem not in keep:
            path.unlink(missing_ok=True)


class PreparedViews:
    """Share a complete set of read-only pages between pods."""

    def __init__(self, runtime: Path) -> None:
        """Bind the runtime and browser asset generation."""
        self.runtime = runtime
        self.directory = runtime / _DIRECTORY
        self.current = self.directory / "current.json"
        self.previous = self.directory / "previous.json"
        self.build = project_revision() or project_version()

    def check_visibility(self) -> tuple[int, ...]:
        """Guard custom requests across build changes and missing keys.

        Returns:
            The current restriction identity, including at cold start.

        Raises:
            RestrictedGenerationError: Visibility has changed.
        """
        if self.directory.parent.is_symlink() or self.directory.is_symlink():
            raise RestrictedGenerationError
        index = _select(self.current) or _select(self.previous)
        epoch = restriction_identity(self.runtime)
        if index is not None and index.get("epoch") != str(epoch):
            raise RestrictedGenerationError
        return epoch

    def read(
        self,
        key: str,
        *,
        compressed: bool,
        if_none_match: str | None = None,
    ) -> Document | None:
        """Read one immutable page without touching any source datasets.

        Returns:
            Verified bytes or none before the first successful build.

        Raises:
            RestrictedGenerationError: Cached visibility has changed.
        """
        if self.directory.parent.is_symlink() or self.directory.is_symlink():
            return None
        for path in (self.current, self.previous):
            index = _select(path)
            if index is None or index.get("build") != self.build:
                continue
            record = index["documents"].get(key)
            if record is None:
                return None
            if index.get("epoch") != str(restriction_identity(self.runtime)):
                raise RestrictedGenerationError
            tag = record.get("validator")
            if tag and if_none_match in {tag, tag[2:]}:
                return Document(b"", tag)
            try:
                body = _read(
                    self.directory, record["sha256"], compressed=compressed
                )
            except OSError, ValueError, zlib.error:
                continue
            if index["epoch"] != str(restriction_identity(self.runtime)):
                raise RestrictedGenerationError
            return Document(body, tag)
        return None

    def publish(
        self,
        cycle: dt.datetime,
        inputs: Callable[[], dict[str, tuple]],
        build: Callable[[str], Document],
        *,
        expected_epoch: tuple[int, ...] | None = None,
    ) -> None:
        """Prepare changed inputs and select all variants together.

        Args:
            cycle: Aware UTC schedule boundary used for writer ordering.
            inputs: Saved input identities by public representation.
            build: Render a complete validated document for one key.
            expected_epoch: Visibility pinned before projection.

        Raises:
            ValueError: Unsafe storage or invalid cycle.
            RuntimeError: Another writer owns the refresh.
        """
        if cycle.tzinfo is None:
            message = "HTTP preparation requires an aware UTC cycle."
            raise ValueError(message)
        with collection_lease(self.runtime, "http-views") as acquired:
            if not acquired:
                message = "HTTP preparation is already in progress."
                raise RuntimeError(message)
            for directory in (self.directory.parent, self.directory):
                if directory.is_symlink():
                    message = "Unsafe HTTP cache location."
                    raise ValueError(message)
                directory.mkdir(exist_ok=True)
            previous = _select(self.current) or _select(self.previous) or {}
            if previous and cycle < dt.datetime.fromisoformat(
                previous["cycle"]
            ):
                message = "A newer HTTP generation is already selected."
                raise ValueError(message)
            try:
                self._publish(cycle, previous, inputs, build, expected_epoch)
            finally:
                with suppress(OSError):
                    self._cleanup()

    def _cleanup(self) -> None:
        """Discard staged, superseded and invalidated documents."""
        epoch = str(restriction_identity(self.runtime))
        retained = []
        for path in (self.current, self.previous):
            index = _select(path)
            if index is not None and index.get("epoch") == epoch:
                retained.append(index)
        _prune(self.directory, *retained)

    def _publish(
        self,
        cycle: dt.datetime,
        previous: dict,
        inputs: Callable[[], dict[str, tuple]],
        build: Callable[[str], Document],
        expected_epoch: tuple[int, ...] | None,
    ) -> None:
        """Recheck dependencies and advance the generation.

        Raises:
            ValueError: The storage limit or input checks failed.
            RestrictedGenerationError: Visibility has changed.
        """
        start = monotonic()
        epoch = str(settled_epoch(self.runtime))
        if expected_epoch is not None and epoch != str(expected_epoch):
            raise RestrictedGenerationError
        if previous.get("epoch") != epoch:
            previous = {}
        sources = _sources(self.runtime)
        selected = inputs()
        documents = {}
        size = reused = 0
        for key, identity in selected.items():
            source = sha256(repr(identity).encode()).hexdigest()
            saved = previous.get("documents", {}).get(key)
            if (
                previous.get("build") == self.build
                and saved is not None
                and saved["input"] == source
            ):
                with suppress(ValueError, OSError):
                    size += len(
                        _read(self.directory, saved["sha256"], compressed=True)
                    )
                    documents[key] = saved
                    reused += 1
                    continue
            document = build(key)
            digest, length = _save(self.directory, document)
            size += length
            documents[key] = {
                "input": source,
                "sha256": digest,
                "validator": document.validator,
            }
            if not _valid_document(documents[key]) or size > _MAX_GENERATION:
                message = "Invalid or oversized HTTP document generation."
                raise ValueError(message)
        if (
            not documents
            or size > _MAX_GENERATION
            or inputs() != selected
            or _sources(self.runtime) != sources
            or str(settled_epoch(self.runtime)) != epoch
        ):
            message = "HTTP preparation lost its selected source generation."
            raise ValueError(message)
        index = {
            "schema": _SCHEMA,
            "build": self.build,
            "cycle": cycle.astimezone(dt.UTC).isoformat(),
            "epoch": epoch,
            "sources": sources,
            "documents": documents,
        }
        if previous:
            _install(self.previous, previous)
        else:
            self.previous.unlink(missing_ok=True)
        _install(self.current, index)
        if str(settled_epoch(self.runtime)) != epoch:
            raise RestrictedGenerationError
        _LOGGER.info(
            "Published %d HTTP views in %.3fs (%d reused, %d gzip bytes).",
            len(documents),
            monotonic() - start,
            reused,
            size,
        )


def needs_visibility_refresh(runtime: Path, cycle: dt.datetime) -> bool:
    """Identify a retired selector eligible for local recovery.

    Returns:
        Whether the current build selected an invalidated generation
        for this or an earlier cycle. Missing views use normal startup.
    """
    cache = PreparedViews(runtime)
    index = _select(cache.current)
    return bool(
        index
        and index.get("build") == cache.build
        and dt.datetime.fromisoformat(index["cycle"]) <= cycle
        and index.get("epoch") != str(restriction_identity(runtime))
    )


def prepared_for(runtime: Path, cycle: dt.datetime) -> bool:
    """Check a scheduled generation without loading its documents.

    Returns:
        Whether the active source and restrictions match the cycle.
    """
    cache = PreparedViews(runtime)
    index = _select(cache.current)
    with suppress(OSError, ValueError, RecursionError):
        return bool(
            index
            and index.get("build") == cache.build
            and index["cycle"] == cycle.astimezone(dt.UTC).isoformat()
            and index.get("epoch") == str(restriction_identity(runtime))
            and index["sources"] == _sources(runtime)
        )
    return False
