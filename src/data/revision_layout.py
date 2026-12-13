"""Convert verified one-level Chinese revision files in place."""

# Migration shares physical reads and writer locks with RevisionStore.
# ruff: file-ignore[private-member-access, docstring-extraneous-exception]

from __future__ import annotations

import argparse
import datetime as dt
import gzip
import json
import re
import stat
import sys
from contextlib import nullcontext
from pathlib import Path
from typing import TYPE_CHECKING

from data.paths import storage_path
from data.revisions import (
    _MAX_METADATA,
    REVISION_LAYOUT_RECEIPT,
    REVISION_LAYOUT_RECEIPT_BYTES,
    RevisionStore,
    read_revision_layout_receipt,
)
from shared.support.files import (
    atomic_json,
    encode_json,
    exclusive_file_lock,
    sync_directory,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

_BUCKET = re.compile(r"[0-9A-F]{2}")
_REVISION_FILE = re.compile(r"([1-9][0-9]*)\.(?:json|wikitext(?:\.gz)?)")
_MAX_BUCKET_REVISIONS = 1_000_000


def _legacy_revisions(root: Path) -> Iterator[int]:
    """Find one-level revision IDs without following links.

    Yields:
        Exact IDs in stable bucket and revision order.

    Raises:
        OSError: A legacy shard or file is unsafe.
        ValueError: An ID is misplaced or a shard exceeds its bound.
    """
    for bucket in sorted(
        p for p in root.iterdir() if _BUCKET.fullmatch(p.name)
    ):
        if bucket.is_symlink() or not bucket.is_dir():
            message = f"Unsafe revision shard: {bucket}"
            raise OSError(message)
        revisions = set()
        low = int(bucket.name, 16)
        for path in bucket.iterdir():
            match = _REVISION_FILE.fullmatch(path.name)
            if match is None:
                continue
            try:
                mode = path.lstat().st_mode
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(mode):
                message = f"Unsafe legacy revision file: {path}"
                raise OSError(message)
            revision = int(match[1])
            if revision % 256 != low:
                message = f"Legacy revision file is in the wrong shard: {path}"
                raise ValueError(message)
            revisions.add(revision)
            if len(revisions) > _MAX_BUCKET_REVISIONS:
                message = f"Legacy revision shard exceeds its bound: {bucket}"
                raise ValueError(message)
        yield from sorted(revisions)


def _saved_metadata(
    store: RevisionStore, path: Path, revision: int
) -> dict | None:
    """Treat a genuinely absent sidecar as missing.

    Returns:
        Validated metadata or none when no file has committed.
    """
    try:
        return store._stored_metadata(path, revision)
    except FileNotFoundError:
        return None


def _bodies(
    store: RevisionStore,
    revision: int,
    *,
    legacy: bool = False,
) -> Iterator[tuple[bool, Path]]:
    """Locate present regular body files for one exact revision.

    Yields:
        A compression flag and file path for each stored body.

    Raises:
        OSError: A body path is unsafe.
    """
    for compressed, suffix in ((False, "wikitext"), (True, "wikitext.gz")):
        path = store.path(revision, suffix, legacy=legacy)
        try:
            mode = path.lstat().st_mode
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(mode):
            message = f"Unsafe revision body: {path}"
            raise OSError(message)
        yield compressed, path


def _validate_overlap(revision: int, legacy: dict, current: dict) -> None:
    """Ensure two public records represent the same source revision.

    Raises:
        ValueError: The known owners or source hashes disagree.
    """
    owners = {legacy.get("page_id"), current.get("page_id")} - {None}
    if len(owners) > 1 or legacy.get("sha1") != current.get("sha1"):
        message = f"Conflicting public records for revision {revision}."
        raise ValueError(message)


def _metadata_bytes(metadata: dict, destination: Path) -> bytes:
    """Encode a bounded sidecar, including in plan mode.

    Returns:
        The complete bytes to install after validating the encoded size.

    Raises:
        ValueError: The encoded sidecar would exceed its size bound.
    """
    encoded = encode_json(metadata)
    if len(encoded) > _MAX_METADATA:
        message = (
            f"Revision conversion sidecar exceeds its bound: {destination}"
        )
        raise ValueError(message)
    return encoded


def _retain_restriction(
    store: RevisionStore,
    destination: Path,
    metadata: dict,
    *,
    install: bool,
    plan_only: bool,
) -> None:
    """Keep the tombstone and clear durable text copies.

    Raises:
        ValueError: The selected tombstone changed during readback.
    """
    revision = metadata["revision_id"]
    bodies = [
        *_bodies(store, revision),
        *_bodies(store, revision, legacy=True),
    ]
    payload = _metadata_bytes(metadata, destination) if install else None
    if plan_only:
        return
    if payload is not None:
        store._write(destination, payload)
    if store._stored_metadata(destination, revision) != metadata:
        message = f"Restriction readback changed for revision {revision}."
        raise ValueError(message)
    for _, path in bodies:
        path.unlink()
    for parent in {path.parent for _, path in bodies}:
        sync_directory(parent)


def _convert_body(
    store: RevisionStore,
    destination: Path,
    metadata: dict,
    payload: bytes,
    *,
    plan_only: bool,
) -> None:
    """Install verified gzip and metadata, reusing a staged body.

    Raises:
        ValueError: A staged body or the installed pair is inconsistent.
    """
    revision = metadata["revision_id"]
    packed = metadata | {"compression": "gzip"}
    encoded = _metadata_bytes(packed, destination)
    staged = {compressed for compressed, _ in _bodies(store, revision)}
    for compressed in staged:
        if store._read_text(destination, compressed=compressed) != payload:
            message = f"Conflicting staged body for revision {revision}."
            raise ValueError(message)
    if plan_only:
        return
    if True not in staged:
        store._write(
            destination.with_suffix(".wikitext.gz"),
            gzip.compress(payload, compresslevel=3, mtime=0),
        )
    store._write(destination, encoded)
    saved = store._stored_metadata(destination, revision)
    if (
        saved != packed
        or store._verified_payload(destination, saved) != payload
    ):
        message = f"Revision conversion readback differs for {revision}."
        raise ValueError(message)


def _convert(store: RevisionStore, revision: int, *, plan_only: bool) -> str:
    """Validate the selected revision and convert it if necessary.

    Returns:
        The disposition to count in the plan or verified receipt.

    Raises:
        ValueError: The revision has no verifiable sidecar.
    """
    source = store.path(revision, "json", legacy=True)
    destination = store.path(revision, "json")
    legacy = _saved_metadata(store, source, revision)
    current = _saved_metadata(store, destination, revision)
    selected = current if current is not None else legacy
    if selected is None:
        message = f"Revision {revision} has no verifiable metadata."
        raise ValueError(message)
    if selected["status"] == "unavailable":
        _retain_restriction(
            store,
            destination,
            selected,
            install=current is None,
            plan_only=plan_only,
        )
        return "restricted"
    if current is not None and legacy and legacy["status"] == "available":
        _validate_overlap(revision, legacy, current)
    payload = store._verified_payload(
        destination if current is not None else source,
        selected,
    )
    payload.decode()  # Canonical text readers require UTF-8.
    if current is not None and current.get("compression") == "gzip":
        return "current"
    _convert_body(store, destination, selected, payload, plan_only=plan_only)
    return "converted"


def _scan(store: RevisionStore, *, plan_only: bool) -> dict:
    """Check each retained legacy identity with bounded per-shard state.

    Returns:
        Counts of converted, current and restricted revisions.
    """
    counts = dict.fromkeys(("converted", "current", "restricted"), 0)
    for revision in _legacy_revisions(store.root):
        with nullcontext() if plan_only else store._locked(revision):
            result = _convert(store, revision, plan_only=plan_only)
        counts[result] += 1
    return counts


def migrate_revision_layout(runtime: Path, *, plan_only: bool = False) -> dict:
    """Validate and accept one-level Chinese revision bodies offline.

    Args:
        runtime: Existing runtime home with a durable revision archive.
        plan_only: Validate the layout without writing files.

    Returns:
        Proposed counts or the accepted receipt.

    Raises:
        FileNotFoundError: There is no revision archive at this runtime.
        OSError: A managed file is unsafe or unavailable.
        ValueError: A revision or the conversion receipt is invalid.
    """
    home = runtime.resolve(strict=True)
    path = storage_path(home, f"data/revisions/{REVISION_LAYOUT_RECEIPT}")
    if not path.parent.is_dir():
        message = f"No durable revision archive at {path.parent}"
        raise FileNotFoundError(message)
    store = RevisionStore.for_wiki(home, "zhwiki")
    with (
        nullcontext()
        if plan_only
        else exclusive_file_lock(store.root / ".revision-layout-v2.lock")
    ):
        verified = read_revision_layout_receipt(store.root)
        if verified is not None:
            return verified
        result = {
            "schema": 1,
            "wiki": store.wiki,
            **_scan(store, plan_only=plan_only),
        }
        if not plan_only:
            result["verified_at"] = dt.datetime.now(dt.UTC).isoformat()
            atomic_json(path, result, max_bytes=REVISION_LAYOUT_RECEIPT_BYTES)
        return result


def main() -> None:
    """Print the migration plan or verified completion receipt."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", required=True, type=Path)
    parser.add_argument("--plan-only", action="store_true")
    args = parser.parse_args()
    result = migrate_revision_layout(args.runtime, plan_only=args.plan_only)
    sys.stdout.write(json.dumps(result, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
