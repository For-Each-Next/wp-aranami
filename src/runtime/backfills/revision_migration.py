"""Index a selected revision archive and compact its original frames."""

from __future__ import annotations

import datetime as dt
import logging
import re
from collections import deque
from time import monotonic
from typing import TYPE_CHECKING

from data.collection_leases import collection_lease
from data.project_revision_database import migration_archives
from shared.config import PROJECT_DATA_SCOPES
from shared.support.files import atomic_json, read_json_object
from shared.toolforge.state import STATE_DIRECTORY

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

_LOG = logging.getLogger(__name__)
_LEASE = "project-revision-migration"
_RECEIPT = STATE_DIRECTORY / f"{_LEASE}.json"
_WIKIS = {f"{language}wiki" for language, _ in PROJECT_DATA_SCOPES}
_MAX_BYTES = 2048
_MAX_ID = (1 << 63) - 1
_SLICE_SECONDS = 4
_MAX_BATCHES = 8


def _valid_window(window: object) -> bool:
    """Return whether the cursor is inside its pinned range."""
    return (
        isinstance(window, dict)
        and set(window) == {"through", "after", "inputs", "outputs"}
        and all(
            type(value) is int and 0 <= value <= _MAX_ID
            for value in window.values()
        )
        and window["outputs"] <= window["inputs"] <= window["after"]
        and window["after"] <= window["through"]
    )


def _read(runtime: Path, digest: str | None = None) -> dict | None:
    """Read a complete migration record before admitting more work.

    Returns:
        The validated record, or none before explicit activation.

    Raises:
        ValueError: The checkpoint is malformed or for another archive.
    """
    try:
        record = read_json_object(runtime / _RECEIPT, _MAX_BYTES)
    except FileNotFoundError:
        return None
    selection = record.get("archive")
    if (
        not isinstance(selection, str)
        or not re.fullmatch(r"[0-9a-f]{64}", selection)
        or (digest is not None and selection != digest)
    ):
        message = "Invalid project revision migration archive."
        raise ValueError(message)
    windows = record.get("wikis")
    schema = record.get("schema")
    first = record.get("next_wiki")
    valid_header = (
        type(schema) is int
        and schema == 1
        and isinstance(first, str)
        and first in _WIKIS
    )
    if (
        set(record) != {"schema", "archive", "wikis", "next_wiki"}
        or not valid_header
        or not isinstance(windows, dict)
        or set(windows) != _WIKIS
        or not all(map(_valid_window, windows.values()))
    ):
        message = "Invalid project revision migration checkpoint."
        raise ValueError(message)
    return record


def _save(runtime: Path, record: dict) -> None:
    """Publish the next turn or a committed cursor atomically."""
    path = runtime / _RECEIPT
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_json(path, record, max_bytes=_MAX_BYTES)


def _admitted() -> bool:
    """Return whether the current UTC window allows migration."""
    return dt.time(0, 2) <= dt.datetime.now(dt.UTC).time() < dt.time(23, 52)


def _check_time() -> None:
    """Leave room for the operator connection's statement timeout.

    Raises:
        RuntimeError: An index operation could run into UTC midnight.
    """
    if not _admitted():
        message = "Start revision migration outside the UTC midnight window."
        raise RuntimeError(message)


def start(runtime: Path) -> dict:
    """Verify the online index and pin both frame ceilings once.

    Returns:
        Index coverage and compaction progress for the operator.

    Raises:
        RuntimeError: Another process owns this migration.
    """
    _check_time()
    with collection_lease(runtime, _LEASE) as acquired:
        if not acquired:
            message = "Project revision migration is already active."
            raise RuntimeError(message)
        digest, archives = migration_archives(runtime, build_index=True)
        record = _read(runtime, digest)
        created = next(iter(archives.values())).ensure_day_index()
        coverage = {}
        for wiki, archive in archives.items():
            _check_time()
            coverage[wiki] = archive.day_index_stats()
        if record is None:
            windows = {}
            for wiki, archive in archives.items():
                _check_time()
                windows[wiki] = {
                    "through": archive.frame_high_watermark(),
                    "after": 0,
                    "inputs": 0,
                    "outputs": 0,
                }
            record = {
                "schema": 1,
                "archive": digest,
                "wikis": windows,
                "next_wiki": min(windows),
            }
            _save(runtime, record)
        return {
            "index_created": created,
            "coverage": coverage,
            "wikis": record["wikis"],
        }


def pending(runtime: Path) -> bool:
    """Return whether a migration needs another idle revision worker."""
    if not _admitted():
        return False
    try:
        record = _read(runtime)
    except OSError, ValueError, RecursionError:
        _LOG.warning("Cannot read the project revision migration checkpoint.")
        return False
    return record is not None and any(
        window["after"] < window["through"]
        for window in record["wikis"].values()
    )


def _compact(runtime: Path, should_yield: Callable[[], bool]) -> None:
    """Alternate small transactions without moving the upper bounds."""
    deadline = monotonic() + _SLICE_SECONDS
    digest, archives = migration_archives(runtime)
    record = _read(runtime, digest)
    if record is None:
        return
    windows = record["wikis"]
    queue = deque(
        wiki
        for wiki in sorted(windows, key=lambda key: key != record["next_wiki"])
        if windows[wiki]["after"] < windows[wiki]["through"]
    )
    if len(queue) > 1:
        # Alternate first attempts even after an interrupted batch.
        record["next_wiki"] = queue[1]
        _save(runtime, record)
    for _ in range(_MAX_BATCHES):
        if (
            not queue
            or monotonic() >= deadline
            or should_yield()
            or not _admitted()
        ):
            return
        wiki = queue.popleft()
        window = windows[wiki]
        with collection_lease(runtime, f"project-revisions-{wiki}") as owned:
            if not owned:
                continue
            try:
                after, inputs, outputs = archives[wiki].compact_frames(
                    after=window["after"], through=window["through"]
                )
            except Exception as error:  # ruff: ignore[blind-except] - Isolate a damaged wiki from its peer.
                _LOG.warning(
                    "Frame compaction will retry for %s (%s).",
                    wiki,
                    type(error).__name__,
                )
                continue
            window["after"] = after
            window["inputs"] += inputs
            window["outputs"] += outputs
            _save(runtime, record)
            if after < window["through"]:
                queue.append(wiki)


def advance(runtime: Path, *, should_yield: Callable[[], bool]) -> None:
    """Isolate migration failure from normal mirror collection."""
    try:
        if not pending(runtime) or should_yield():
            return
        with collection_lease(runtime, _LEASE) as acquired:
            if acquired:
                _compact(runtime, should_yield)
    except Exception as error:  # ruff: ignore[blind-except] - Keep ordinary collection independent.
        _LOG.warning(
            "Revision migration will retry (%s).", type(error).__name__
        )
