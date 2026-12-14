"""Inspect public saved Parquet metadata and one bounded page of rows.

The viewer reads production caches and retained report data. It rejects
arbitrary runtime paths and symlinks without starting acquisition.
Metadata and lazy slices share one open file generation.
"""

# Filesystem and Polars reader failures propagate to the caller.
# ruff: file-ignore[docstring-extraneous-exception]

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import stat
import sys
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path, PurePosixPath

import polars as pl

from data.paths import read_storage_path, storage_key
from data.project_data import snapshot_path
from shared.review_sources import DISCUSSION_VARIANTS
from shared.support.assessment_encoding import restore_assessment_schema
from shared.support.files import stat_identity
from shared.support.parquet import validate_parquet_metadata
from shared.support.parquet_tables import RELATIONS, TASKFORCE_FLAGS
from shared.support.timestamps import parse_utc_timestamp
lazy from data.articles.query_index import load as load_query_index
lazy from data.revision_invalidations import restriction_identity

PAGE_SIZE = 10
PAGE_SIZES = (PAGE_SIZE, 20, 50, 100)
_MAX_FILE_BYTES = 1024 * 1024 * 1024
_MAX_PAGE_BYTES = 8 * 1024 * 1024
_MAX_COLUMNS = 256
_MAX_ROWS = 20_000_000
_MAX_SELECTOR = 1500
_FIRST_PRINTABLE = 32
_MAX_METADATA_BYTES = 1024 * 1024
_MIN_PARQUET_BYTES = 12
_BASELINES = ("cache", "dataset-updates")
_QUERY = ("data", "parsed", "article-query")
_PRIVATE = {
    "article-extracts",
    "consistency",
    "consistency-repairs",
    "current-article-revisions",
    "discussion-sources-30d-v4",
    "newsletter-revisions",
    "pageview-extracts",
    "project-alerts",
    "report-staging",
    "review-comment-links",
    "review-sources-anchors",
    "revision-contents",
    "today-in-history",
}
# Flat parents have no directory to protect their child generations.
_PRIVATE_CHILDREN = tuple(
    hashlib.sha256(f"{name}.parquet".encode()).hexdigest()[:24] + "-"
    for name in _PRIVATE
)
_PRIVATE_CONTRACTS = {
    "article-extracts",
    "consistency-projection",
    "newsletter-revision-text",
    "project-alert-metadata",
    "public-article-history",
    "review-comment-links",
    "review-sources",
    "today-in-history",
}
_PRIVATE_COLUMNS = (
    {"revision", "text"},
    {"revision_id", "text"},
    {"revision_id", "parent_id", "text_visible"},
    {"record_type", "ordinal", "extensions"},
    {"page_revision", "variant", "extract"},
    {"review_url", "extract"},
    set(DISCUSSION_VARIANTS),
    {"author", "timestamp", "anchors__length"},
)
_DESCRIPTORS = Path("/proc/self/fd" if sys.platform == "linux" else "/dev/fd")


def _public_namespace(path: PurePosixPath) -> bool:
    """Return whether the physical storage owner permits a preview."""
    parts = path.parts
    if parts[0] == "cache":
        owner = parts[1].casefold()
        if owner == "dataset-updates":
            return bool(
                re.fullmatch(
                    r"cache/dataset-updates/[0-9a-f]{32}/[0-9a-f]{64}/"
                    r"[0-9a-f]{64}\.parquet",
                    str(path),
                )
            )
    elif parts[:2] in {
        ("data", "archive"),
        ("data", "jobs"),
        ("data", "parsed"),
        ("data", "raw"),
        ("data", "shared"),
    }:
        owner = parts[2].casefold()
        if owner == "article-query":
            return bool(
                re.fullmatch(
                    r"data/parsed/article-query/[0-9a-f]{32}/[^/]+\.parquet",
                    str(path),
                )
            )
    else:
        return False
    family = owner.removesuffix(".parquet").partition("--")[0]
    return (
        family not in _PRIVATE
        and not path.parent.name.casefold().startswith(_PRIVATE_CHILDREN)
    )


def preview_path(filename: str) -> PurePosixPath:
    """Validate the canonical name of public retained Parquet data.

    Args:
        filename: Relative runtime path retained by source activity.

    Returns:
        Canonical path below one of the public data roots.

    Raises:
        ValueError: The selector is unsafe or outside public data.
    """
    path = PurePosixPath(filename)
    if (
        not filename
        or len(filename) > _MAX_SELECTOR
        or "\\" in filename
        or any(ord(character) < _FIRST_PRINTABLE for character in filename)
    ):
        message = "Choose one canonical public Parquet file."
        raise ValueError(message)
    if (
        path.is_absolute()
        or str(path) != filename
        or path.suffix != ".parquet"
        or any(part.startswith(".") for part in path.parts)
        or not _public_namespace(path)
    ):
        message = "Choose one canonical public Parquet file."
        raise ValueError(message)
    return path


def baseline_epoch(runtime: Path) -> str:
    """Return a public digest of the current restriction marker."""
    return hashlib.sha256(
        str(restriction_identity(runtime)).encode()
    ).hexdigest()


def selected_for_preview(
    path: PurePosixPath, runtime: Path, *, epoch: str | None = None
) -> bool:
    """Check visibility after validating the path and its ancestors.

    Returns:
        Whether a baseline or index generation is still selected.
    """
    if path.parts[:2] == _BASELINES:
        return path.parent.name == (epoch or baseline_epoch(runtime))
    if path.parts[:3] == _QUERY:
        try:
            return load_query_index(runtime, path.parent.name) is not None
        except LookupError:
            return False
    return True


def _require_selection(path: PurePosixPath, runtime: Path) -> None:
    """Check the selected generation before and after decoding rows.

    Raises:
        FileNotFoundError: The owner has withdrawn this generation.
    """
    if not selected_for_preview(path, runtime):
        raise FileNotFoundError(path)


def public_metadata(source: Path) -> dict[str, str]:
    """Check copied source tables before exposing any rows or links.

    Returns:
        The original footer for an eligible public table.

    Raises:
        ValueError: A private contract or revision schema was found.
    """
    metadata = pl.read_parquet_metadata(source)
    message = "Private source tables cannot be previewed."
    for key in ("aranami.cache", "aranami.storage"):
        encoded = metadata.get(key, "{}")
        if len(encoded.encode()) > _MAX_METADATA_BYTES:
            raise ValueError(message)
        envelope = json.loads(encoded)
        if not isinstance(envelope, dict):
            raise ValueError(message)  # ruff: ignore[type-check-without-type-error]
        contract = str(envelope.get("contract", ""))
        if (
            contract.partition(":")[0] in _PRIVATE_CONTRACTS
            or contract == "report-table:inputs"
        ):
            raise ValueError(message)
    columns = set(pl.read_parquet_schema(source))
    if columns == {"payload"} or any(
        private <= columns for private in _PRIVATE_COLUMNS
    ):
        raise ValueError(message)
    return metadata


def _open(filename: PurePosixPath, runtime: Path) -> int:
    """Open one regular public file without following ancestor links.

    Returns:
        File descriptor owned by the caller.

    Raises:
        OSError: A directory or file is absent, linked or unreadable.
    """
    directory = os.open(runtime, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in filename.parts[:-1]:
            child = os.open(
                part,
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                dir_fd=directory,
            )
            os.close(directory)
            directory = child
        return os.open(
            filename.name,
            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
            dir_fd=directory,
        )
    finally:
        os.close(directory)


def _project_manifest(metadata: dict[str, str], path: PurePosixPath) -> dict:
    """Check project preview identity without accepting all content.

    The collector's owner reader verifies complete content digests.

    Returns:
        Original manifest with bounded, usable presentation fields.

    Raises:
        ValueError: Project metadata is absent, malformed or mismatched.
    """
    encoded = metadata.get("aranami")
    if (
        not isinstance(encoded, str)
        or len(encoded.encode()) > _MAX_METADATA_BYTES
    ):
        message = "Missing or oversized daily project metadata."
        raise ValueError(message)
    value = json.loads(encoded)
    if not isinstance(value, dict) or not isinstance(
        value.get("metadata"),
        dict,
    ):
        message = "Invalid daily project preview metadata."
        raise ValueError(message)  # ruff: ignore[type-check-without-type-error]
    details = value["metadata"]
    target = value.get("target", {})
    day = dt.date.fromisoformat(details["snapshot_date"])
    boundary = day + dt.timedelta(days=1)
    expected = snapshot_path(
        target["site"],
        target["title"],
        boundary,
        runtime=Path("/"),
    )
    legacy = "data/parsed/" + str(value.get("report_key")) + ".parquet"
    if (
        details.get("boundary_date") != boundary.isoformat()
        or path.as_posix()
        not in {
            expected.relative_to("/").as_posix(),
            legacy,
            storage_key(legacy),
        }
        or not isinstance(value.get("columns"), dict)
    ):
        message = "Invalid daily project preview identity or dates."
        raise ValueError(message)
    for key in ("started_at", "finished_at"):
        if parse_utc_timestamp(value[key]) is None:
            message = "Invalid daily project preview times."
            raise ValueError(message)
    return value


def _restore_columns(
    frame: pl.DataFrame,
    metadata: dict[str, str],
) -> pl.DataFrame:
    """Restore declared assessment types for a bounded preview slice.

    Returns:
        Preview rows with the saved physical assessment declarations.

    Raises:
        ValueError: Saved declarations are oversized or invalid.
    """
    envelope = metadata.get("aranami.storage")
    if envelope is None:
        return frame
    if len(envelope.encode()) > _MAX_METADATA_BYTES:
        message = "Oversized preview storage metadata."
        raise ValueError(message)
    declarations = json.loads(envelope)
    if isinstance(declarations, dict) and isinstance(
        declarations.get("columns"),
        dict,
    ):
        return restore_assessment_schema(frame, declarations["columns"])
    return frame


def _open_preview(filename: str, runtime: Path) -> tuple[PurePosixPath, int]:
    """Resolve and open the same canonical file for previews and links.

    Returns:
        The resolved public path and its open descriptor.

    Raises:
        FileNotFoundError: No saved file matches the selector.
    """
    path = preview_path(filename)
    if not filename.isascii() and path.parts[0] == "data":
        path = preview_path(
            read_storage_path(runtime, filename)
            .relative_to(runtime)
            .as_posix(),
        )
    try:
        return path, _open(path, runtime)
    except FileNotFoundError:
        if path.parts[0] != "data":
            raise
        path = preview_path(
            read_storage_path(runtime, filename)
            .relative_to(runtime)
            .as_posix(),
        )
        return path, _open(path, runtime)


def preview_available(filename: str, runtime: Path) -> bool:
    """Check that a preview file can be opened without reading its rows.

    Returns:
        Whether the file is a bounded regular file with Parquet framing.
    """
    try:
        return _preview_has_frame(filename, runtime)
    except OSError, ValueError, RecursionError, pl.exceptions.PolarsError:
        return False


@dataclass(frozen=True, slots=True)
class _OpenedFile:
    """Key by identity and use the descriptor only on a miss."""

    identity: tuple[int, ...]
    descriptor: int = field(compare=False)


@lru_cache(maxsize=512)
def _public_footer(source: _OpenedFile) -> bool:
    """Reuse only a link decision for an unchanged open generation.

    Returns:
        Whether the open file generation passed inspection.
    """
    try:
        public_metadata(_DESCRIPTORS / str(source.descriptor))
    except ValueError, RecursionError, pl.exceptions.PolarsError:
        return False
    return True


def _preview_has_frame(filename: str, runtime: Path) -> bool:
    """Check the envelope of the resolved, open preview file.

    Returns:
        Whether the file is regular, bounded and framed as Parquet.
    """
    path, descriptor = _open_preview(filename, runtime)
    try:
        details = os.fstat(descriptor)
        if not (
            stat.S_ISREG(details.st_mode)
            and _MIN_PARQUET_BYTES <= details.st_size <= _MAX_FILE_BYTES
            and os.pread(descriptor, 4, 0) == b"PAR1"
            and os.pread(descriptor, 4, details.st_size - 4) == b"PAR1"
        ):
            return False
        return selected_for_preview(path, runtime) and _public_footer(
            _OpenedFile(stat_identity(details), descriptor)
        )
    finally:
        os.close(descriptor)


def read_preview(  # ruff: ignore[too-many-locals]
    filename: str,
    runtime: Path,
    page: int,
    page_size: int = PAGE_SIZE,
) -> dict[str, object]:
    """Read metadata and a page without decoding the complete table.

    Args:
        filename: Canonical production cache or retained-data filename.
        runtime: Trusted runtime home containing the public data roots.
        page: One-based requested page, clamped to the final saved page.
        page_size: One of the supported bounded preview sizes.

    Returns:
        Original storage metadata, physical schema and a bounded slice.

    Raises:
        OSError: The file is unavailable, linked or unreadable.
        FileNotFoundError: The requested cache file does not exist.
        ValueError: The selector, page or storage metadata is invalid.
        pl.exceptions.PolarsError: The saved Parquet cannot be decoded.
    """
    if type(page) is not int or page < 1:
        message = "Preview pages must be positive integers."
        raise ValueError(message)
    if page_size not in PAGE_SIZES:
        message = "Choose a supported preview page size."
        raise ValueError(message)
    path, descriptor = _open_preview(filename, runtime)
    with os.fdopen(descriptor, "rb") as stream:
        details = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(details.st_mode)
            or details.st_size > _MAX_FILE_BYTES
        ):
            message = "Preview data must be a bounded regular file."
            raise ValueError(message)
        _require_selection(path, runtime)
        # Python file-like inputs are copied with read(-1) by Polars.
        # Internal fd paths let Rust seek the already opened generation.
        source = _DESCRIPTORS / str(stream.fileno())
        metadata = public_metadata(source)
        owner = json.loads(metadata.get("aranami", "{}"))
        project_file = owner.get("family") == "project-data"
        manifest = _project_manifest(metadata, path) if project_file else None
        scan = pl.scan_parquet(source, glob=False, hive_partitioning=False)
        row_count = scan.select(pl.len()).collect().item()
        if row_count > _MAX_ROWS or len(scan.collect_schema()) > _MAX_COLUMNS:
            message = "Preview data exceeds the viewer bounds."
            raise ValueError(message)
        page_count = max(1, (row_count + page_size - 1) // page_size)
        page = min(page, page_count)
        frame = scan.slice((page - 1) * page_size, page_size).collect()
        frame = _restore_columns(frame, metadata)
        if manifest is not None:
            uses_physical_schema = (
                RELATIONS in metadata or TASKFORCE_FLAGS in metadata
            )
            if not uses_physical_schema:
                frame = restore_assessment_schema(frame, manifest["columns"])
            columns = {
                name: str(dtype) for name, dtype in frame.schema.items()
            }
            if manifest.get("rows") != row_count or (
                not uses_physical_schema and manifest["columns"] != columns
            ):
                message = "Project preview metadata contradicts its file."
                raise ValueError(message)
        if frame.estimated_size() > _MAX_PAGE_BYTES:
            message = "Decoded preview data exceeds the viewer bounds."
            raise ValueError(message)
        storage = validate_parquet_metadata(
            metadata,
            frame,
            allow_legacy=True,
            row_count=row_count,
        )
    _require_selection(path, runtime)
    return {
        "file": path.as_posix(),
        "name": path.name,
        "storage": storage,
        **({"manifest": manifest} if manifest is not None else {}),
        "columns": frame.columns,
        "schema": [(name, str(dtype)) for name, dtype in frame.schema.items()],
        "rows": frame.to_dicts(),
        "row_count": row_count,
        "preview_limit": page_size,
        "page": page,
        "page_count": page_count,
        "size_bytes": details.st_size,
    }
