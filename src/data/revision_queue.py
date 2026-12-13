"""Defer history invalidation until the acquisition locks are released.

A source worker can discover a restriction while updating attribution
under that page's lock. Journal affected identities before publishing
the source, then let a separate pass invalidate the dependent results.
"""

from __future__ import annotations

import re
from contextlib import ExitStack, contextmanager
from hashlib import sha256
from itertools import islice
from typing import TYPE_CHECKING
from uuid import uuid4

from data import revision_invalidations
from data.collection_leases import collection_lease
from data.paths import storage_path
from shared.support.files import (
    atomic_json,
    encode_json,
    exclusive_file_lock,
    read_json_object,
    sync_directory,
)
lazy from data.articles import revision_history

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator
    from pathlib import Path
    from typing import TypeGuard

type Changes = Iterable[tuple[dict, dict]]
type Recorder = Callable[[Changes], None]

_MAX_BYTES = 512 * 1024
_MAX_BATCHES = 32
_REVISION_OWNER_FIELDS = 2
_ID_LIMIT = 2**63
_HISTORY_FIELDS = (
    "user",
    "user_id",
    "timestamp",
    "parent_id",
)


def _directory(runtime: Path, wiki: str) -> Path:
    """Select a durable work queue for a single source database.

    Returns:
        The validated queue location under the tool's data directory.

    Raises:
        ValueError: The project scope is unsupported.
    """
    if wiki not in {"zhwiki", "enwiki"}:
        message = "Revision invalidations require a supported project."
        raise ValueError(message)
    return storage_path(runtime, f"data/revisions/invalidations/{wiki}")


def _affected(changes: Changes) -> dict:
    """Reduce public input changes to identities, omitting source text.

    Returns:
        Affected pages, restricted article bodies and talk revisions.
        File-only owners without a namespace are checked in both stores.
    """
    reset, bodies, talks = set(), [], []
    for old, new in changes:
        page = old.get("page_id")
        if not page or old.get("status") not in {"available", "damaged"}:
            continue
        revision = old["revision_id"]
        namespace = old.get("namespace")
        moved = new.get("page_id", page) != page or (
            namespace is not None
            and new.get("namespace", namespace) != namespace
        )
        withdrawn = new["status"] != "available"
        history = any(
            key in new and old.get(key) != new[key] for key in _HISTORY_FIELDS
        )
        if not (moved or withdrawn or history):
            continue
        if namespace in {None, 0}:
            if moved or history:
                reset.add(page)
            if moved or withdrawn:
                bodies.append([revision, page])
        if namespace in {None, 1}:
            talks.append([revision, page])
        if moved and new.get("namespace") == 0:
            reset.add(new["page_id"])
    return {"reset": sorted(reset), "bodies": bodies, "talks": talks}


@contextmanager
def capture(runtime: Path | None, wiki: str) -> Iterator[Recorder | None]:
    """Hold a private receipt lock across each changed transaction.

    Journal before commit, so even a worker crash can only cause a
    conservative replay. Unchanged inputs perform no filesystem work.

    Yields:
        A hook for previously known observations in a write batch.
    """
    if runtime is None:
        yield None
        return
    with ExitStack() as locks:
        staged = False

        def stage(changes: Changes) -> None:
            nonlocal staged
            groups = _affected(changes)
            if not any(groups.values()):
                return
            directory = _directory(runtime, wiki)
            directory.mkdir(parents=True, exist_ok=True)
            path = directory / f"{uuid4().hex}.json"
            lock = path.with_suffix(".lock")
            locks.enter_context(exclusive_file_lock(lock))
            record = {"schema": 1, "wiki": wiki, **groups}
            record["sha256"] = sha256(encode_json(record)).hexdigest()
            try:
                atomic_json(path, record, max_bytes=_MAX_BYTES)
            finally:
                if path.exists():
                    staged = True
                else:
                    lock.unlink(missing_ok=True)

        try:
            yield stage
        finally:
            if staged:
                revision_invalidations.notify(runtime)


def _valid(values: object) -> TypeGuard[list[int]]:
    return isinstance(values, list) and all(
        type(value) is int and 0 < value < _ID_LIMIT for value in values
    )


def _pairs(values: object) -> bool:
    return isinstance(values, list) and all(
        _valid(pair) and len(pair) == _REVISION_OWNER_FIELDS for pair in values
    )


def _replay(runtime: Path, wiki: str, record: dict) -> None:
    """Withdraw each affected dependency while holding no source locks.

    Raises:
        ValueError: A queue entry has invalid identities or schema.
    """
    digest = record.pop("sha256", None)
    if (
        digest != sha256(encode_json(record)).hexdigest()
        or type(record.get("schema")) is not int
        or record["schema"] != 1
        or record.get("wiki") != wiki
        or not all((
            _valid(record.get("reset")),
            _pairs(record.get("bodies")),
            _pairs(record.get("talks")),
        ))
    ):
        message = "Invalid queued revision dependencies."
        raise ValueError(message)
    reset = set(record["reset"])
    bodies = dict(record["bodies"])
    for subjects, restart in (
        (reset, True),
        (set(bodies.values()) - reset, False),
    ):
        if not subjects:
            continue
        for page in subjects:
            revision_history.discard(runtime, wiki, page)
        revision_invalidations.invalidate(
            runtime,
            wiki,
            subjects,
            restricted={
                key: page for key, page in bodies.items() if page in subjects
            },
            reset=restart,
        )
    if record["talks"]:
        revision_invalidations.invalidate_talks(
            runtime, wiki, dict(record["talks"])
        )


def drain(runtime: Path, wiki: str) -> int:
    """Retry bounded invalidations and acknowledge completed work only.

    Returns:
        Number of acknowledged source transactions.
    """
    directory = _directory(runtime, wiki)
    if not directory.exists():
        return 0
    completed = 0
    with collection_lease(
        runtime, f"revision-invalidations-{wiki}"
    ) as acquired:
        if not acquired:
            return 0
        paths = (
            path
            for path in directory.iterdir()
            if re.fullmatch(r"[0-9a-f]{32}\.json", path.name)
        )
        for path in islice(paths, _MAX_BATCHES):
            lock = path.with_suffix(".lock")
            with exclusive_file_lock(lock):
                record = read_json_object(path, _MAX_BYTES)
            _replay(runtime, wiki, record)
            path.unlink()
            lock.unlink()
            completed += 1
        if completed:
            sync_directory(directory)
    return completed
