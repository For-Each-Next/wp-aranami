"""Defer history invalidation until the acquisition locks are released.

A source worker can discover a restriction while updating attribution
under that page's lock. Journal affected identities before publishing
the source, then let a separate pass invalidate the dependent results.
"""

from __future__ import annotations

import fcntl
import re
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from hashlib import sha256
from itertools import batched, islice, zip_longest
from typing import TYPE_CHECKING
from uuid import uuid4

from data import revision_invalidations
from data.collection_leases import collection_lease
from data.paths import storage_path
from shared.support.files import (
    atomic_json,
    encode_json,
    exclusive_file_lock,
    open_regular,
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
# Two 63-bit IDs per pair and up to two page lists fit in 512 KiB.
_DIRECT_BATCH = 4096
_WIKIS = ("zhwiki", "enwiki")
_REPLAYING = ContextVar("replaying_revision_withdrawal", default=False)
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
    if wiki not in _WIKIS:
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
def _receipt(runtime: Path, wiki: str, groups: dict) -> Iterator[Path]:
    """Hold a durable receipt until the writer releases the transaction.

    Yields:
        The path that a successful direct withdrawal can acknowledge.
    """
    directory = _directory(runtime, wiki)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{uuid4().hex}.json"
    lock = path.with_suffix(".lock")
    with exclusive_file_lock(lock):
        record = {"schema": 1, "wiki": wiki, **groups}
        record["sha256"] = sha256(encode_json(record)).hexdigest()
        try:
            atomic_json(path, record, max_bytes=_MAX_BYTES)
            revision_invalidations.notify(runtime)
            yield path
        finally:
            if not path.exists():
                lock.unlink(missing_ok=True)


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

        def stage(changes: Changes) -> None:
            groups = _affected(changes)
            if any(groups.values()):
                locks.enter_context(_receipt(runtime, wiki, groups))

        yield stage


def _direct_groups(
    pages: set[int] | None, restricted: dict[int, int], *, reset: bool
) -> Iterator[dict]:
    """Split large withdrawals without dropping any dependent pages.

    Yields:
        Bounded receipts, each preserving its revision owners.

    Raises:
        ValueError: A restricted revision belongs to an unrelated page.
    """
    if pages is not None and not pages.issuperset(restricted.values()):
        message = "Mismatched revision withdrawal owners."
        raise ValueError(message)
    additional = sorted((pages or set()).difference(restricted.values()))
    for pairs, extra in zip_longest(
        batched(restricted.items(), _DIRECT_BATCH, strict=False),
        batched(additional, _DIRECT_BATCH, strict=False),
        fillvalue=(),
    ):
        if pages is None:
            yield {"reset": [], "bodies": [], "talks": pairs}
        else:
            direct = sorted({owner for _, owner in pairs}.union(extra))
            yield {
                "direct": direct,
                "reset": direct if reset else [],
                "bodies": pairs,
                "talks": [],
            }


@contextmanager
def withdrawal(
    runtime: Path,
    wiki: str,
    restricted: dict[int, int] | None,
    *,
    pages: set[int] | None = None,
    reset: bool = False,
) -> Iterator[None]:
    """Journal direct withdrawals and acknowledge them only on success.

    Yields:
        Control for the original invalidation. Replay already has a
        durable receipt and must not enqueue its own retry.
    """
    if not (restricted or reset):
        yield
        return
    if _REPLAYING.get():
        revision_invalidations.notify(runtime)
        try:
            yield
        finally:
            revision_invalidations.notify(runtime)
        return
    with ExitStack() as locks:
        paths = [
            locks.enter_context(_receipt(runtime, wiki, groups))
            for groups in _direct_groups(pages, restricted or {}, reset=reset)
        ]
        try:
            yield
        finally:
            revision_invalidations.notify(runtime)
        for path in paths:
            path.unlink()
    sync_directory(_directory(runtime, wiki))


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
    if "direct" in record:
        pages = record["direct"]
        if (
            not _valid(pages)
            or not pages
            or record["talks"]
            or not set(pages).issuperset(bodies.values())
        ):
            message = "Invalid direct revision withdrawal."
            raise ValueError(message)
        if reset and reset != set(pages):
            message = "Mismatched direct reset targets."
            raise ValueError(message)
        revision_invalidations.invalidate(
            runtime, wiki, set(pages), restricted=bodies, reset=bool(reset)
        )
        return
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
            try:
                with open_regular(lock, 0) as stream:
                    fcntl.flock(stream, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    record = read_json_object(path, _MAX_BYTES)
            except BlockingIOError, FileNotFoundError:
                # A live writer owns the receipt or just retired it.
                continue
            with _REPLAYING.set(True):
                _replay(runtime, wiki, record)
            path.unlink()
            lock.unlink()
            completed += 1
        if completed:
            sync_directory(directory)
    return completed


def settled_epoch(runtime: Path) -> tuple[int, ...]:
    """Check both queues within one restriction generation.

    Returns:
        The stable identity to pin for local projection and publication.

    Raises:
        ValueError: Withdrawals remain or visibility changed.
    """
    epoch = revision_invalidations.restriction_identity(runtime)
    for wiki in _WIKIS:
        try:
            paths = _directory(runtime, wiki).iterdir()
            if any(path.suffix == ".json" for path in paths):
                message = "Revision withdrawals are still pending."
                raise ValueError(message)
        except FileNotFoundError:
            continue
    if revision_invalidations.restriction_identity(runtime) != epoch:
        message = "Revision visibility changed while checking withdrawals."
        raise ValueError(message)
    return epoch


def drain_pending(runtime: Path) -> tuple[int, ...]:
    """Replay at most one bounded batch per wiki before projection.

    Returns:
        The checked restriction identity after all withdrawals finish.
    """
    for wiki in _WIKIS:
        drain(runtime, wiki)
    return settled_epoch(runtime)
