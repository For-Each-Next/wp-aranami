"""Project public repair revision owners for file-only HTTP reads."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from typing import TYPE_CHECKING

from data.consistency import MAX_REPAIR_INPUTS
from data.project_revision_database import CONFIG_PATH
from data.revisions import RevisionStore
from shared.support.files import (
    atomic_writer,
    encode_json,
    exclusive_file_lock,
    file_identity,
    read_json_object,
)

if TYPE_CHECKING:
    from pathlib import Path

_CACHE = "cache/zhwiki-repair-owners.json"
_CONTRACT = "zhwiki:repair-owners:1"
_MARKER = "data/revisions/restricted-epoch"
_MAX_BYTES = 1024 * 1024
_PROJECTION_INPUTS = (CONFIG_PATH, _MARKER, _CACHE)


def dependencies(runtime: Path) -> tuple[Path, ...]:
    """Return the file inputs that determine repair eligibility."""
    return (
        RevisionStore.local(runtime, "zhwiki").observed_talk_heads_path(),
        *(runtime / name for name in _PROJECTION_INPUTS),
    )


def _identity(runtime: Path) -> tuple:
    """Identify one configuration, visibility epoch and local selector.

    Returns:
        Stable cross-pod file identities with device numbers omitted.
    """
    return tuple(
        info[1:] if (info := file_identity(runtime / name)) else None
        for name in _PROJECTION_INPUTS
    )


@lru_cache(maxsize=4)
def _owners(path: Path, identity: tuple) -> dict[int, int] | None:
    """Validate the projection before enabling any source excerpts.

    Returns:
        Confirmed revision owners, or none for invalid inputs.
    """
    if identity[-1] is None:
        return None
    try:
        record = read_json_object(path, _MAX_BYTES)
        digest = record.pop("sha256", None)
        owners = record.get("owners")
        if (
            record.get("contract") != _CONTRACT
            or record.get("source") != str(identity[:-1])
            or sha256(encode_json(record)).hexdigest() != digest
            or not isinstance(owners, dict)
            or len(owners) > MAX_REPAIR_INPUTS
        ):
            return None
        validated = _validate_owners(owners)
    except OSError, ValueError, RecursionError:
        return None
    return validated


def _validate_owners(owners: dict) -> dict[int, int] | None:
    """Decode exact revision and talk page identifiers.

    Returns:
        One positive talk page ID for every canonical revision ID.
    """
    validated = {}
    for key, page in owners.items():
        if not isinstance(key, str) or not key.isascii() or not key.isdigit():
            return None
        revision = int(key)
        if (
            revision <= 0
            or str(revision) != key
            or type(page) is not int
            or page <= 0
        ):
            return None
        validated[revision] = page
    return validated


def _confirmed(
    runtime: Path,
    required: dict[int, int],
    known: dict[int, int],
) -> dict[int, int]:
    """Validate new and unresolved ownership against archive headers.

    Returns:
        Current public revision IDs and their confirmed talk-page IDs.
    """
    confirmed = {
        revision: page
        for revision, page in required.items()
        if known.get(revision) == page
    }
    missing = required.keys() - confirmed.keys()
    if missing:
        revisions = RevisionStore.for_wiki(runtime, "zhwiki")
        confirmed.update({
            revision: required[revision]
            for revision, row in revisions.metadata_many(missing).items()
            if row.get("status") == "available"
            and row.get("page_id") == required[revision]
        })
    return confirmed


def prepare(runtime: Path, snapshot: dict | None) -> None:
    """Project visible Chinese talk revisions before page preparation.

    The worker reads exact archive headers together. A missing, hidden
    or transferred revision stays out of the allowlist. Runtimes using
    only file-backed revision metadata need no extra projection.

    Raises:
        ValueError: Invalid project, changed visibility or unsafe path.
    """
    path = runtime / _CACHE
    if file_identity(runtime / CONFIG_PATH) is None:
        return
    if path.parent.is_symlink():
        message = "Repair projections require a regular cache directory."
        raise ValueError(message)
    path.parent.mkdir(exist_ok=True)
    result = (snapshot or {}).get("consistency") or {}
    if result and result.get("wiki") != "zhwiki":
        message = "Repair ownership requires Chinese project revisions."
        raise ValueError(message)
    plans = result.get("repair_inputs", {})
    required = {
        plan["revision_id"]: plan["talk_page_id"] for plan in plans.values()
    }
    with exclusive_file_lock(path.with_suffix(".lock")):
        identity = _identity(runtime)
        saved = _owners(path, identity)
        visible = _confirmed(runtime, required, saved or {})
        if visible == saved and identity == _identity(runtime):
            return
        record = {
            "contract": _CONTRACT,
            "source": str(identity[:-1]),
            "owners": {str(key): value for key, value in visible.items()},
        }
        record["sha256"] = sha256(encode_json(record)).hexdigest()
        payload = encode_json(record)
        if identity != _identity(runtime) or len(payload) > _MAX_BYTES:
            message = "Repair visibility changed or exceeded its bound."
            raise ValueError(message)
        with atomic_writer(path) as stream:
            stream.write(payload)


@dataclass(frozen=True, slots=True)
class RepairMetadata:
    """Pin file-backed visibility and talk heads for one HTTP read."""

    runtime: Path
    talks: RevisionStore
    identity: tuple
    owners: dict[int, int] | None

    def current(self) -> bool:
        """Return whether the observed visibility is still selected."""
        return self.identity == _identity(self.runtime)

    def metadata_identity(self, revision: int) -> tuple[int, ...] | None:
        """Return the selected projection or local revision identity."""
        if self.owners is None:
            return self.talks.metadata_identity(revision)
        return self.identity[-1]

    def unavailable(self, revision: int, page: int) -> bool:
        """Return whether this proposal must withhold its source."""
        if self.owners is not None:
            return self.owners.get(revision) != page
        source = self.talks.metadata(revision)
        if source is None:
            return self.talks.metadata_identity(revision) is not None
        return source["status"] != "available" or source.get(
            "page_id"
        ) not in {None, page}


def reader(runtime: Path) -> RepairMetadata:
    """Select file-only repair visibility without a database connection.

    Returns:
        An isolated metadata reader for the current restriction epoch.
    """
    identity = _identity(runtime)
    packed = identity[0] is not None or identity[-1] is not None
    return RepairMetadata(
        runtime,
        RevisionStore.local(runtime, "zhwiki"),
        identity,
        (_owners(runtime / _CACHE, identity) or {}) if packed else None,
    )
