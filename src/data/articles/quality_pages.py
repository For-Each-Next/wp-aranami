"""Retain prepared article-statistics data and its resources.

Background presentation writes one bounded JSON document per preset.
Page and resource readers can reuse the same validated generation.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import zlib
from base64 import b64decode, b64encode
from binascii import Error as Base64Error
from collections import OrderedDict
from concurrent.futures import Future
from dataclasses import dataclass
from functools import partial
from sys import getsizeof
from threading import Lock
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path
    from typing import BinaryIO

from data.revision_invalidations import restriction_identity
from shared.support.files import (
    atomic_json,
    encode_json,
    file_identity,
    open_regular,
    stat_identity,
)

MAX_BYTES = 32 * 1024 * 1024
_MODEL_SCHEMA = 4
_MAX_RESOURCE_BYTES = 16 * 1024 * 1024
_MAX_DIRECTORY_BYTES = 32 * 1024 * 1024
_METADATA_SHARDS = 8
_MAX_METADATA_BYTES = 8 * 1024 * 1024
_MAX_PAGE_ID = (1 << 63) - 1
_MAX_CACHED_BYTES = 64 * 1024 * 1024
_MAX_CACHED_BUNDLES = 8
AUTHOR_DETAIL_NAME = re.compile(
    r"author-[1-9][0-9]{0,9}(?:-significant(?:-articles)?)?\.html",
)
HASHED_AUTHOR_DETAIL_NAME = re.compile(
    r"author-quality-author-[1-9][0-9]*(?:-significant(?:-articles)?)?"
    r"-[0-9a-f]{64}\.html",
)
_PACKED_RESOURCE_PREFIX = "zlib:"
_METADATA_NAME = re.compile(r"metadata-[0-9a-f]{64}\.json")
_RESOURCE_NAME = re.compile(
    r"(?:(?:catalog|directory)-[0-9a-f]{64}\.json|"
    rf"{_METADATA_NAME.pattern}|"
    rf"{HASHED_AUTHOR_DETAIL_NAME.pattern}|"
    rf"{AUTHOR_DETAIL_NAME.pattern})",
)


@dataclass(frozen=True, slots=True)
class _Bundle:
    """Keep validated documents and packed resources."""

    preset: str
    source: str
    epoch: str
    model: str
    resources: dict[str, str]
    previous_resources: dict[str, str]

    def size(self) -> int:
        """Measure the retained objects for the cache budget.

        Returns:
            Total bytes, counting shared strings each time they appear.
        """
        size = sum(
            map(
                getsizeof,
                (self, self.preset, self.source, self.epoch, self.model),
            )
        )
        for entries in (self.resources, self.previous_resources):
            size += getsizeof(entries) + sum(
                getsizeof(name) + getsizeof(content)
                for name, content in entries.items()
            )
        return size


type _BundleKey = tuple[Path, tuple[int, ...]]


class _BundleCache:
    """Reuse a bounded set of validated JSON generations in process."""

    def __init__(self) -> None:
        """Start with no retained bundles or active reads."""
        self._entries: OrderedDict[_BundleKey, tuple[_Bundle, int]] = (
            OrderedDict()
        )
        self._pending: dict[_BundleKey, Future[_Bundle]] = {}
        self._bytes = 0
        self._lock = Lock()

    def read(self, path: Path, stream: BinaryIO) -> _Bundle:
        """Share a decode across readers of the same open generation.

        Args:
            path: Selected physical preset path.
            stream: Safely opened preset file.

        Returns:
            The validated payload of that file generation.
        """
        generation = stat_identity(os.fstat(stream.fileno()))
        key = path.absolute(), generation
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None:
                self._entries.move_to_end(key)
                return entry[0]
            result = self._pending.get(key)
            load = result is None
            if result is None:
                result = self._pending[key] = Future()
        if not load:
            return result.result()
        try:
            bundle = _decode_bundle(stream)
            if stat_identity(os.fstat(stream.fileno())) == generation:
                self._remember(key, bundle)
        except BaseException as error:
            result.set_exception(error)
            raise
        else:
            result.set_result(bundle)
            return bundle
        finally:
            with self._lock:
                del self._pending[key]

    def _remember(self, key: _BundleKey, bundle: _Bundle) -> None:
        """Retain a validated generation if it fits the heap budget."""
        size = bundle.size()
        if size > _MAX_CACHED_BYTES:
            return
        with self._lock:
            while self._entries and (
                len(self._entries) >= _MAX_CACHED_BUNDLES
                or self._bytes + size > _MAX_CACHED_BYTES
            ):
                self._bytes -= self._entries.popitem(last=False)[1][1]
            self._entries[key] = bundle, size
            self._bytes += size


_BUNDLES = _BundleCache()


def path_for(
    runtime: Path,
    locale: str,
    *,
    all_grades: bool = True,
) -> Path:
    """Locate a validated flat presentation preset.

    Returns:
        One file under the webservice data directory.

    Raises:
        ValueError: A preset contains an unsupported value.
    """
    if locale not in {"en", "zh-hans", "zh-hant"}:
        message = "Unsupported quality-page preset."
        raise ValueError(message)
    cohort = "all" if all_grades else "0"
    return (
        runtime
        / "data/webservice"
        / f"quality-page-{locale}-{cohort}-current.json"
    )


def _epoch(path: Path) -> tuple[int, ...]:
    """Resolve the restrictions for a particular presentation preset.

    Returns:
        The current saved visibility identity for the runtime.
    """
    return restriction_identity(path.parent.parent.parent)


def identity(path: Path) -> tuple:
    """Observe a saved preset and the visibility of its linked data.

    Returns:
        Atomic-file identity, or an explicit missing identity.
    """
    selected = file_identity(path)
    return (*selected, *_epoch(path)) if selected else (None,)


def read(path: Path) -> str | None:
    """Read the saved browser model without opening source data.

    Returns:
        A JSON model or none before a usable generation is available.
    """
    value = _read_bundle(path)
    return value.model if value is not None else None


def matches(path: Path, source: tuple) -> bool:
    """Validate the preset against its observed source selectors.

    Returns:
        Whether a refresh can reuse the entire saved presentation.
    """
    try:
        bundle = _read_bundle(path)
    except OSError, ValueError, RecursionError:
        return False
    return bundle is not None and bundle.source == _source_key(source)


def _source_key(source: tuple) -> str:
    """Record all generation inputs in one compact identity.

    Returns:
        The digest of the preset's projection dependencies.
    """
    return hashlib.sha256(repr(source).encode()).hexdigest()


def _read_bundle(path: Path) -> _Bundle | None:
    """Validate one atomic view and resource generation.

    Returns:
        The saved bundle, or None when preparation has not completed.

    Raises:
        ValueError: The saved schema or payload is invalid.
    """
    try:
        with open_regular(path, MAX_BYTES) as stream:
            bundle = _BUNDLES.read(path, stream)
        if bundle.preset != path.name:
            message = "Incorrect quality preset."
            raise ValueError(message)
        return bundle if bundle.epoch == str(_epoch(path)) else None
    except FileNotFoundError:
        return None


def _decode_bundle(stream: BinaryIO) -> _Bundle:
    """Decode the pinned JSON generation within its read bound.

    Returns:
        The validated documents and resources.

    Raises:
        ValueError: The saved bundle is oversized or invalid.
    """
    content = stream.read(MAX_BYTES + 1)
    if len(content) > MAX_BYTES:
        message = "The saved artifact exceeds its size limit."
        raise ValueError(message)
    value = json.loads(content)
    if (
        not isinstance(value, dict)
        or value.get("schema") != _MODEL_SCHEMA
        or not all(
            isinstance(value.get(field), str)
            for field in ("preset", "model", "source", "epoch")
        )
    ):
        message = "Invalid prepared quality page."
        raise ValueError(message)
    digest = value.pop("sha256", None)
    if hashlib.sha256(encode_json(value)).hexdigest() != digest:
        message = "Invalid prepared quality page digest."
        raise ValueError(message)
    resources = value.get("resources")
    previous = value.get("previous_resources", {})
    for entries in (resources, previous):
        if not isinstance(entries, dict) or any(
            not _RESOURCE_NAME.fullmatch(name) or not isinstance(content, str)
            for name, content in entries.items()
        ):
            message = "Invalid prepared quality resources."
            raise ValueError(message)
    model = value["model"]
    if model.startswith(_PACKED_RESOURCE_PREFIX):
        model = _unpack_resource(model, _MAX_RESOURCE_BYTES)
    return _Bundle(
        value["preset"],
        value["source"],
        value["epoch"],
        model,
        resources,
        previous,
    )


def current_directory(path: Path) -> str | None:
    """Find the private directory resource in the current preset.

    Returns:
        The digest-addressed resource name, if one has been prepared.
    """
    bundle = _read_bundle(path)
    if bundle is None:
        return None
    return next(
        (name for name in bundle.resources if name.startswith("directory-")),
        None,
    )


def read_resource(path: Path, name: str) -> str | None:
    """Read a resource by its exact digest or current account identity.

    Returns:
        A matching catalog or detail page, or None for an expired URL.

    Raises:
        ValueError: Saved content no longer matches its URL digest.
    """  # ruff: ignore[docstring-extraneous-exception]
    if not _RESOURCE_NAME.fullmatch(name):
        return None
    value = _read_bundle(path)
    return _resource_content(value, name) if value is not None else None


def _resource_content(value: _Bundle, name: str) -> str | None:
    """Resolve one exact resource in a pinned preset.

    Returns:
        The verified content, or none if the generation expired.

    Raises:
        ValueError: An unpacked resource exceeds its size bound.
    """
    content = value.resources.get(name)
    current_author = bool(AUTHOR_DETAIL_NAME.fullmatch(name))
    if content is None and not current_author:
        content = value.previous_resources.get(name)
    if content is not None:
        if content.startswith(_PACKED_RESOURCE_PREFIX):
            content = _unpack_resource(content, _resource_limit(name))
        elif len(content.encode()) > _resource_limit(name):
            message = "Oversized quality resource."
            raise ValueError(message)
        _verify_resource(name, content)
    return content


def _metadata_bucket(key: str, row: dict) -> int:
    """Validate one metadata entry and locate its stable shard.

    Returns:
        The bucket for a canonical positive page ID.

    Raises:
        ValueError: The page key or metadata object is invalid.
    """
    if (
        not isinstance(key, str)
        or not re.fullmatch(r"[1-9][0-9]{0,18}", key)
        or int(key) > _MAX_PAGE_ID
        or not isinstance(row, dict)
    ):
        message = "Invalid directory metadata entry."
        raise ValueError(message)
    return int(key) % _METADATA_SHARDS


def metadata_shards(metadata: dict) -> list[dict]:
    """Group metadata by page ID without copying editor histories.

    Returns:
        One map per bucket in directory reference order.
    """
    shards = [{} for _ in range(_METADATA_SHARDS)]
    for key, row in metadata.items():
        shards[_metadata_bucket(key, row)][key] = row
    return shards


def _directory_data(
    content: str,
    resolve: Callable[[str], str | None],
    *,
    validate_only: bool = False,
) -> dict:
    """Check private references against a single generation.

    Returns:
        The directory, with metadata reassembled only for query readers.

    Raises:
        ValueError: The directory or a referenced shard is invalid.
    """
    saved = json.loads(content)
    if not isinstance(saved, dict) or (
        "metadata_shards" in saved and "article_metadata" in saved
    ):
        message = "Invalid private directory."
        raise ValueError(message)
    if "metadata_shards" not in saved:
        return saved
    names = saved.pop("metadata_shards")
    message = "Invalid directory metadata shards."
    if not isinstance(names, list) or len(names) != _METADATA_SHARDS:
        raise ValueError(message)
    metadata = {}
    for bucket, name in enumerate(names):
        if name is None:
            continue
        if not isinstance(name, str) or not _METADATA_NAME.fullmatch(name):
            raise ValueError(message)
        content = resolve(name)
        if content is None:
            raise ValueError(message)
        shard = json.loads(content)
        if (
            not isinstance(shard, dict)
            or not shard
            or any(
                _metadata_bucket(key, row) != bucket
                for key, row in shard.items()
            )
        ):
            raise ValueError(message)
        if not validate_only:
            metadata.update(shard)
    saved["article_metadata"] = metadata
    return saved


def read_directory(path: Path, name: str) -> dict | None:
    """Resolve a private directory and all its data in a single bundle.

    Returns:
        The full directory, or none when its generation has expired.
    """
    if not name.startswith("directory-") or not _RESOURCE_NAME.fullmatch(name):
        return None
    bundle = _read_bundle(path)
    if bundle is None:
        return None
    content = _resource_content(bundle, name)
    if content is None:
        return None
    return _directory_data(content, partial(_resource_content, bundle))


def _verify_resource(name: str, content: str) -> None:
    """Check immutable filenames on both publication and delivery.

    Raises:
        ValueError: A resource digest differs from its filename.
    """
    if not AUTHOR_DETAIL_NAME.fullmatch(name):
        expected = name.rsplit("-", 1)[1].split(".", 1)[0]
        if hashlib.sha256(content.encode()).hexdigest() != expected:
            message = "Prepared quality resource digest mismatch."
            raise ValueError(message)


def _resource_limit(name: str) -> int:
    """Select a size limit for a saved quality resource.

    Returns:
        Maximum decoded bytes for the named resource.
    """
    if name.startswith("directory-"):
        return _MAX_DIRECTORY_BYTES
    if name.startswith("metadata-"):
        return _MAX_METADATA_BYTES
    return _MAX_RESOURCE_BYTES


def _unpack_resource(content: str, limit: int) -> str:
    """Decode a compressed page resource within the storage bound.

    Returns:
        The original UTF-8 data.

    Raises:
        ValueError: The resource cannot be decoded within its bound.
    """
    message = "Invalid compressed quality resource."
    try:
        encoded = b64decode(
            content.removeprefix(_PACKED_RESOURCE_PREFIX),
            validate=True,
        )
        stream = zlib.decompressobj()
        raw = stream.decompress(encoded, limit + 1)
        if len(raw) > limit or not stream.eof or stream.unused_data:
            raise ValueError(message)
        return raw.decode()
    except (Base64Error, zlib.error, UnicodeDecodeError) as error:
        raise ValueError(message) from error


def _pack_resource(content: str, limit: int) -> str:
    """Compress resources without changing their served bytes.

    Returns:
        The smaller of the compressed and original representations.

    Raises:
        ValueError: The resource exceeds the bounded storage size.
    """
    raw = content.encode()
    if len(raw) > limit:
        message = (
            f"The quality resource exceeds its size limit ({len(raw)} bytes "
            f"with a {limit} byte limit)."
        )
        raise ValueError(message)
    packed = _PACKED_RESOURCE_PREFIX + b64encode(
        zlib.compress(raw),
    ).decode("ascii")
    if len(packed) < len(raw) or content.startswith(_PACKED_RESOURCE_PREFIX):
        return packed
    return content


def _pack_resources(
    resources: dict[str, str], previous: _Bundle | None
) -> dict[str, str]:
    """Validate resource identities before selecting a replacement.

    Returns:
        Packed documents ready for a single preset.

    Raises:
        ValueError: A resource name or content digest is invalid.
    """
    packed = {}
    for name, content in resources.items():
        if not _RESOURCE_NAME.fullmatch(name):
            message = "Invalid prepared quality resource."
            raise ValueError(message)
        _verify_resource(name, content)
        if (
            previous is not None
            and name in previous.resources
            and not AUTHOR_DETAIL_NAME.fullmatch(name)
        ):
            packed[name] = previous.resources[name]
        else:
            packed[name] = _pack_resource(content, _resource_limit(name))
    for name, content in resources.items():
        if name.startswith("directory-"):
            _directory_data(content, resources.get, validate_only=True)
    return packed


def save(
    path: Path,
    model: str,
    source: tuple,
    *,
    resources: dict[str, str] | None = None,
    expected_epoch: tuple[int, ...] | None = None,
) -> None:
    """Select a JSON model and its resources atomically.

    Retain the preceding hashed resources for in-flight pages while
    their visibility is unchanged and the preset fits the size bound.

    Raises:
        ValueError: The model, resources or visibility are invalid.
    """
    epoch = str(_epoch(path) if expected_epoch is None else expected_epoch)
    document = _pack_resource(model, _MAX_RESOURCE_BYTES)
    if not isinstance(json.loads(model), dict):
        message = "A prepared page requires a JSON object."
        raise ValueError(message)  # ruff: ignore[type-check-without-type-error] - Validate decoded data.
    try:
        previous = _read_bundle(path)
    except OSError, ValueError, RecursionError:
        previous = None
    packed = _pack_resources(resources or {}, previous)
    value = {
        "schema": _MODEL_SCHEMA,
        "preset": path.name,
        "source": _source_key(source),
        "epoch": epoch,
        "model": document,
        "resources": packed,
    }
    if previous is not None and previous.epoch == epoch:
        value["previous_resources"] = (
            previous.previous_resources
            if previous.resources == packed
            else {
                name: content
                for name, content in previous.resources.items()
                if name not in packed
                and not AUTHOR_DETAIL_NAME.fullmatch(name)
            }
        )
    value["sha256"] = hashlib.sha256(encode_json(value)).hexdigest()
    if "previous_resources" in value and len(encode_json(value)) > MAX_BYTES:
        del value["previous_resources"], value["sha256"]
        value["sha256"] = hashlib.sha256(encode_json(value)).hexdigest()
    if epoch != str(_epoch(path)):
        message = "Quality page visibility changed during preparation."
        raise ValueError(message)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_json(path, value, max_bytes=MAX_BYTES)
