"""Cache bounded source assets, prepared resources and gzip variants."""

from __future__ import annotations

import hashlib
from collections import OrderedDict
from dataclasses import dataclass
from threading import Lock
from typing import TYPE_CHECKING

from data.articles import quality_pages
from shared.support.files import file_identity, read_regular, stat_identity
from webservice.http import encoded_response

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

_MAX_BYTES = 16 * 1024 * 1024
_MAX_ENTRIES = 64
_MAX_FILE_BYTES = 8 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class Asset:
    """Keep identity and encoded bytes for one validated source file."""

    identity: tuple[int | None, ...]
    content: bytes
    compressed: bytes
    digest: str
    gzip: bool

    @property
    def etag(self) -> str:
        """A shared weak validator for original and gzip bytes."""
        return f'W/"{self.digest}"'

    @property
    def size(self) -> int:
        """The retained byte budget for both response variants."""
        return len(self.content) + len(self.compressed)


class AssetCache:
    """Bound memory for encoded assets and invalidate changed files."""

    def __init__(self) -> None:
        """Initialize isolated storage for one public application."""
        self._entries: OrderedDict[Path | tuple[Path, str], Asset] = (
            OrderedDict()
        )
        self._bytes = 0
        self._lock = Lock()

    def read(self, path: Path) -> Asset:
        """Read a regular asset or reuse its unchanged source identity.

        Args:
            path: Source file with routing-validated parent paths.

        Returns:
            Original bytes, deterministic gzip bytes, and content ETag.

        Raises:
            OSError: The source is absent, unsafe, or unreadable.
            ValueError: The source exceeds its read bound.
        """  # ruff: ignore[docstring-extraneous-exception]

        def load() -> tuple[bytes, str]:
            content = read_regular(path, _MAX_FILE_BYTES)
            return content, hashlib.sha256(content).hexdigest()

        return self._read(path, stat_identity(path.lstat()), load)

    def read_quality(self, path: Path, name: str) -> Asset:
        """Read one requested Article List catalog or author detail.

        Args:
            path: Saved Article List preset.
            name: Resource name within the preset.

        Returns:
            Validated bytes and their cached response variants.

        Raises:
            FileNotFoundError: The resource is absent or expired.
        """  # ruff: ignore[docstring-extraneous-exception]

        def load() -> tuple[bytes, str]:
            content = quality_pages.read_resource(path, name)
            if content is None:
                raise FileNotFoundError(name)
            raw = content.encode()
            digest = (
                hashlib.sha256(raw).hexdigest()
                if quality_pages.AUTHOR_DETAIL_NAME.fullmatch(name)
                else name.rsplit("-", 1)[1].split(".", 1)[0]
            )
            return raw, digest

        return self._read(
            (path, name),
            quality_pages.identity(path),
            load,
        )

    def read_generated(
        self,
        path: Path,
        variant: str,
        generate: Callable[[], bytes],
        *,
        dependency: Path | tuple[Path, ...] | None = None,
    ) -> Asset:
        """Reuse a public projection until its saved source changes.

        Args:
            path: File whose atomic replacements invalidate the asset.
            variant: Projection key, such as the interface language.
            generate: Read and encode the bounded source document.
            dependency: Other inputs that invalidate the cache.

        Returns:
            Cached response variants and their content validator.
        """

        def load() -> tuple[bytes, str]:
            content = generate()
            return content, hashlib.sha256(content).hexdigest()

        identity = file_identity(path) or (None,)
        inputs = dependency if isinstance(dependency, tuple) else (dependency,)
        for source in inputs:
            if source is not None:
                identity += file_identity(source) or (None,)
        return self._read((path, variant), identity, load)

    def _read(
        self,
        key: Path | tuple[Path, str],
        identity: tuple[int | None, ...],
        load: Callable[[], tuple[bytes, str]],
    ) -> Asset:
        """Read or encode an asset under the cache lock.

        Returns:
            An asset whose bytes match the requested file generation.
        """
        with self._lock:
            previous = self._entries.get(key)
            if previous is not None:
                if previous.identity == identity:
                    self._entries.move_to_end(key)
                    return previous
                del self._entries[key]
                self._bytes -= previous.size
            content, digest = load()
            compressed, headers = encoded_response(content, "gzip")
            entry = Asset(
                identity,
                content,
                compressed,
                digest,
                "Content-Encoding" in headers,
            )
            if entry.size <= _MAX_BYTES:
                while self._entries and (
                    self._bytes + entry.size > _MAX_BYTES
                    or len(self._entries) >= _MAX_ENTRIES
                ):
                    self._bytes -= self._entries.popitem(last=False)[1].size
                self._entries[key] = entry
                self._bytes += entry.size
            return entry
