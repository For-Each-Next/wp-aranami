"""Retain reversible per-page token histories independently of caches.

Token IDs are indexes into a page-local string vector. Each edit appends
new tokens and records how to undo its changes to the ordered live IDs.
Old sequences and deleted spans remain available for exact reversions,
restoration and repair from the longest unchanged prefix. Editor
names are resolved separately from the current public history.
"""

from __future__ import annotations

import hashlib
import json
import logging
from compression import zstd
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, NamedTuple

from shared.support.files import (
    atomic_writer,
    exclusive_file_lock,
    read_regular,
    sync_directory,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

SCHEMA_VERSION = 1
ALGORITHM_VERSION = 1
_MAX_BYTES = 32 * 1024 * 1024
_SOURCE_FIELDS = 4
_DIGEST_BYTES = hashlib.sha256().digest_size
_LOG = logging.getLogger(__name__)

type Source = tuple[int, str, int, bool]
type Splice = tuple[int, int, list[int]]


class Edit(NamedTuple):
    """Bind a revision to its token allocation and reverse splices."""

    source: Source
    digest: str | None
    token_count: int
    undo: list[Splice]


@dataclass(slots=True)
class Checkpoint:
    """Track allocated tokens and the sequence at the latest edit."""

    words: list[str] = field(default_factory=list)
    live: list[int] = field(default_factory=list)
    edits: list[Edit] = field(default_factory=list)

    def sequence(self, count: int) -> list[int]:
        """Recover ordered token identities after a prefix of edits.

        Returns:
            The live IDs at that boundary, independent of current state.
        """
        live = self.live.copy()
        for index in range(len(self.edits) - 1, count - 1, -1):
            for start, length, removed in reversed(self.edits[index].undo):
                live[start : start + length] = removed
        return live

    def truncate(self, count: int) -> None:
        """Retire tokens and undo records after the last valid edit."""
        self.live = self.sequence(count)
        del self.edits[count:]
        del self.words[self.edits[-1].token_count if count else 0 :]


@contextmanager
def _locked(runtime: Path, wiki: str, page_id: int) -> Iterator[Path]:
    """Serialize reads, replacement and invalidation within one shard.

    Yields:
        Private checkpoint path under a validated runtime.

    Raises:
        ValueError: The wiki or page identity is out of scope.
        OSError: A managed path is a symbolic link.
    """
    if (
        wiki not in {"zhwiki", "enwiki"}
        or type(page_id) is not int
        or page_id <= 0
    ):
        message = "Invalid attribution checkpoint scope."
        raise ValueError(message)
    directory = runtime
    for part in (
        "data",
        "attribution-checkpoints",
        wiki,
        f"{page_id % 256:02x}",
    ):
        directory /= part
        if directory.is_symlink():
            message = "Unsafe attribution checkpoint directory."
            raise OSError(message)
        directory.mkdir(mode=0o700, exist_ok=True)
    path = directory / f"{page_id}.zst"
    with exclusive_file_lock(directory / ".lock"):
        if path.is_symlink():
            message = "Unsafe attribution checkpoint."
            raise OSError(message)
        yield path


def invalidate(
    runtime: Path,
    wiki: str,
    page_id: int,
    *,
    restricted: set[int] | None = None,
) -> None:
    """Purge affected tokens, keeping any independently valid prefix."""
    identity = [SCHEMA_VERSION, ALGORITHM_VERSION, wiki, page_id]
    with _locked(runtime, wiki, page_id) as path:
        if restricted is not None and (state := _load(path, identity)).edits:
            for index, edit in enumerate(state.edits):
                if edit.source[0] in restricted:
                    state.truncate(index)
                    _replace(path, identity, state)
                    return
            return
        _replace(path, identity, Checkpoint())


def _validate(edits: list[Edit], live_count: int) -> None:
    """Check visibility, allocation bounds and reverse splice positions.

    Raises:
        ValueError: A reverse edit cannot reconstruct a valid prefix.
    """
    previous = length = 0
    for edit in edits:
        if (
            type(edit.token_count) is not int
            or edit.token_count < previous
            or len(edit.source) != _SOURCE_FIELDS
            or edit.source[-1] != (edit.digest is not None)
        ):
            message = "Invalid attribution edit boundary."
            raise ValueError(message)
        length += sum(size - len(removed) for _, size, removed in edit.undo)
        offset = 0
        for start, size, removed in edit.undo:
            if not (
                offset <= start <= start + size <= length
                and all(0 <= token < previous for token in removed)
            ):
                message = "Invalid attribution edit splice."
                raise ValueError(message)
            offset = start + size
        previous = edit.token_count
    if length != live_count:
        message = "Attribution token count differs from the edit history."
        raise ValueError(message)


def _decode(path: Path, identity: list) -> Checkpoint:
    """Read a single bounded frame, checking scope and content.

    Returns:
        Versioned token history for this page.

    Raises:
        ValueError: Content integrity or the schema check failed.
    """
    contents = read_regular(path, _MAX_BYTES)
    decoder = zstd.ZstdDecompressor(
        options={zstd.DecompressionParameter.window_log_max: 25},
    )
    raw = decoder.decompress(
        contents[_DIGEST_BYTES:], max_length=_MAX_BYTES + 1
    )
    if (
        not decoder.eof
        or decoder.unused_data
        or len(raw) > _MAX_BYTES
        or hashlib.sha256(raw).digest() != contents[:_DIGEST_BYTES]
    ):
        message = "Invalid attribution checkpoint digest or frame."
        raise ValueError(message)
    scope, words, live, edits = json.loads(raw)
    if scope != identity or not edits:
        message = "Attribution checkpoint identity mismatch."
        raise ValueError(message)
    if (
        any(not isinstance(word, str) or not word for word in words)
        or any(
            type(index) is not int or not 0 <= index < len(words)
            for index in live
        )
        or len(set(live)) != len(live)
        or edits[-1][2] != len(words)
    ):
        message = "Attribution checkpoint does not match this page."
        raise ValueError(message)
    history = [
        Edit(tuple(key), digest, limit, undo)
        for key, digest, limit, undo in edits
    ]
    _validate(history, len(live))
    return Checkpoint(words, live, history)


def _load(path: Path, identity: list) -> Checkpoint:
    """Recover missing or damaged state by replaying verified sources.

    Returns:
        A validated checkpoint or an empty history for rebuilding.
    """
    try:
        return _decode(path, identity)
    except FileNotFoundError:
        return Checkpoint()
    except ValueError, TypeError, KeyError, IndexError, zstd.ZstdError:
        _LOG.warning("Rebuilding invalid attribution checkpoint %s", path)
        return Checkpoint()


def _replace(path: Path, identity: list, state: Checkpoint) -> None:
    """Atomically select the new history after verifying size bounds.

    Raises:
        ValueError: The checkpoint exceeds the per-page limit.
    """
    if not state.edits:
        try:
            path.unlink()
        except FileNotFoundError:
            return
        sync_directory(path.parent)
        return
    raw = json.dumps(
        [identity, state.words, state.live, state.edits],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode()
    if len(raw) > _MAX_BYTES:
        message = "Attribution checkpoint exceeds its decoded byte bound."
        raise ValueError(message)
    payload = hashlib.sha256(raw).digest() + zstd.compress(raw)
    if len(payload) > _MAX_BYTES:
        message = "Attribution checkpoint exceeds its encoded byte bound."
        raise ValueError(message)
    with atomic_writer(path) as stream:
        stream.write(payload)


@contextmanager
def checkpoint(
    runtime: Path, wiki: str, page_id: int, sources: list[Source]
) -> Iterator[Checkpoint]:
    """Resume a validated history and persist completed edit boundaries.

    On interruption keep finished edits. A read of an older target
    shares its prefix without displacing the newer checkpoint.

    Yields:
        Mutable token state at the last matching source boundary.
    """
    identity = [SCHEMA_VERSION, ALGORITHM_VERSION, wiki, page_id]
    with _locked(runtime, wiki, page_id) as path:
        state = _load(path, identity)
        previous = len(state.edits)
        prefix = 0
        for source, edit in zip(sources, state.edits, strict=False):
            if source != edit.source:
                break
            prefix += 1
        older = prefix == len(sources) < previous
        if prefix < previous:
            state.truncate(prefix)
            if not older:
                # Drop potentially restricted tokens before acquisition.
                _replace(path, identity, state)
        baseline = state.edits[-1] if state.edits else None
        try:
            yield state
        finally:
            if state.edits and state.edits[-1] is not baseline:
                _replace(path, identity, state)
