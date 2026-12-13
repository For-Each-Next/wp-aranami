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
from sys import getsizeof
from threading import Lock
from typing import TYPE_CHECKING

from polars.exceptions import PolarsError

if TYPE_CHECKING:
    from pathlib import Path
    from typing import BinaryIO

from data.prepared import read_values, values_path
from shared.support.files import (
    atomic_json,
    encode_json,
    file_identity,
    open_regular,
    stat_identity,
)

MAX_BYTES = 32 * 1024 * 1024
_MODEL_SCHEMA = 3
_MAX_RESOURCE_BYTES = 16 * 1024 * 1024
_MAX_DIRECTORY_BYTES = 32 * 1024 * 1024
_MAX_CACHED_BYTES = 64 * 1024 * 1024
_MAX_CACHED_BUNDLES = 8
AUTHOR_DETAIL_NAME = re.compile(
    r"author-[1-9][0-9]{0,9}(?:-significant)?\.html",
)
HASHED_AUTHOR_DETAIL_NAME = re.compile(
    r"author-quality-author-[1-9][0-9]*(?:-significant)?-[0-9a-f]{64}\.html",
)
_PACKED_RESOURCE_PREFIX = "zlib:"
_RESOURCE_NAME = re.compile(
    r"(?:(?:catalog|directory)-[0-9a-f]{64}\.json|"
    rf"{HASHED_AUTHOR_DETAIL_NAME.pattern}|"
    rf"{AUTHOR_DETAIL_NAME.pattern})",
)


@dataclass(frozen=True, slots=True)
class _Bundle:
    """Keep validated documents and packed resources."""

    html: str | None
    browser: str | None
    resources: dict[str, str]
    previous_resources: dict[str, str]

    def size(self) -> int:
        """Measure the retained objects for the cache budget.

        Returns:
            Total bytes, counting shared strings each time they appear.
        """
        size = getsizeof(self) + getsizeof(self.html) + getsizeof(self.browser)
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


def identity(path: Path) -> tuple:
    """Observe a saved preset without decoding its contents.

    Returns:
        Atomic-file identity, or an explicit missing identity.
    """
    return file_identity(values_path(path)) or (None,)


def read(path: Path, *, browser: bool = False) -> str | None:
    """Read a saved model or an older document without source reads.

    Returns:
        The browser model, legacy HTML, or none for an absent variant.
    """
    value = _read_bundle(path)
    if value is None:
        return None
    document = value.browser if browser else value.html
    if document is None:
        return None
    return (
        _unpack_resource(document, _MAX_RESOURCE_BYTES)
        if document.startswith(_PACKED_RESOURCE_PREFIX)
        else document
    )


def _read_bundle(path: Path) -> _Bundle | None:
    """Validate one atomic view and resource generation.

    Returns:
        The saved bundle, or None when preparation has not completed.

    Raises:
        ValueError: The saved schema or payload is invalid.
    """  # ruff: ignore[docstring-extraneous-exception]
    try:
        selected = values_path(path)
        if selected.suffix == ".parquet":
            return _validate_bundle(read_values(path, MAX_BYTES))
        with open_regular(selected, MAX_BYTES) as stream:
            return _BUNDLES.read(selected, stream)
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
    return _validate_bundle(json.loads(content))


def _validate_bundle(value: object) -> _Bundle:
    """Validate the saved schema and keep the fields readers use.

    Returns:
        The documents and resource maps.

    Raises:
        ValueError: The saved bundle has an invalid schema or fields.
    """
    if not isinstance(value, dict):
        message = "Saved JSON artifacts must contain an object."
        raise ValueError(message)  # ruff: ignore[type-check-without-type-error]
    schema = value.get("schema")
    document = "browser" if schema == _MODEL_SCHEMA else "html"
    if (
        not isinstance(schema, (int, float))
        or schema not in {1, 2, _MODEL_SCHEMA}
        or not isinstance(value.get(document), str)
        or any(
            key in value and not isinstance(value[key], str)
            for key in ("html", "browser")
        )
    ):
        message = "Invalid prepared quality page."
        raise ValueError(message)
    resources = value.get("resources", {})
    previous = value.get("previous_resources", {})
    for entries in (resources, previous):
        if not isinstance(entries, dict) or any(
            not _RESOURCE_NAME.fullmatch(name) or not isinstance(content, str)
            for name, content in entries.items()
        ):
            message = "Invalid prepared quality resources."
            raise ValueError(message)
    html = value.get("html")
    return _Bundle(html, value.get("browser", html), resources, previous)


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
    """
    if not _RESOURCE_NAME.fullmatch(name):
        return None
    value = _read_bundle(path)
    if value is None:
        return None
    content = value.resources.get(name)
    current_author = bool(AUTHOR_DETAIL_NAME.fullmatch(name))
    if content is None and not current_author:
        content = value.previous_resources.get(name)
    if content is not None:
        if content.startswith(_PACKED_RESOURCE_PREFIX):
            content = _unpack_resource(content, _resource_limit(name))
        if current_author:
            return content
        expected = name.rsplit("-", 1)[1].split(".", 1)[0]
        if hashlib.sha256(content.encode()).hexdigest() != expected:
            message = "Prepared quality resource digest mismatch."
            raise ValueError(message)
    return content


def _resource_limit(name: str) -> int:
    """Select a size limit for a saved quality resource.

    Returns:
        Maximum decoded bytes for the named resource.
    """
    return (
        _MAX_DIRECTORY_BYTES
        if name.startswith("directory-")
        else _MAX_RESOURCE_BYTES
    )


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
    return packed if len(packed) < len(raw) else content


def save(
    path: Path,
    html: str | None,
    source: tuple,
    *,
    resources: dict[str, str] | None = None,
    browser: str | None = None,
) -> None:
    """Select a page model and its resources atomically.

    Previous resources survive ordinary refreshes for in-flight pages.
    They are optional if retaining them would exceed the existing bound.

    Raises:
        ValueError: The prepared model is missing, or data is too large.
    """
    value = {
        "schema": _MODEL_SCHEMA if html is None else 1,
        "source": list(source),
    }
    if html is not None:
        value["html"] = _pack_resource(html, _MAX_RESOURCE_BYTES)
    elif browser is None:
        message = "A prepared page requires a model or an HTML document."
        raise ValueError(message)
    if browser is not None:
        value["browser"] = _pack_resource(browser, _MAX_RESOURCE_BYTES)
    if resources is not None:
        resources = {
            name: _pack_resource(content, _resource_limit(name))
            for name, content in resources.items()
        }
        value.update(resources=resources)
        if html is not None:
            value["schema"] = 2
        try:
            previous = _read_bundle(path)
        except OSError, ValueError, PolarsError:
            previous = None
        if previous is not None:
            old_resources = previous.resources
            value["previous_resources"] = (
                previous.previous_resources
                if old_resources == resources
                else {
                    name: content
                    for name, content in old_resources.items()
                    if not AUTHOR_DETAIL_NAME.fullmatch(name)
                }
            )
            if len(encode_json(value)) > MAX_BYTES:
                value.pop("previous_resources")
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_json(path, value, max_bytes=MAX_BYTES)
