"""Read lazy saved-data previews with canonical project selectors.

Selectors identify production caches or retained Parquet datasets.
Previews validate metadata without accepting a complete content digest.
Collection and publication retain their strict owner-reader contracts.
"""

# Owner-reader failures are part of the public contract.
# ruff: file-ignore[docstring-extraneous-exception]

from __future__ import annotations

import datetime as dt
import re
from typing import TYPE_CHECKING
from urllib.parse import unquote

from data.parquet_preview import (
    PAGE_SIZE,
    preview_available,
    preview_path,
    read_preview,
)
from data.project_data import snapshot_path
from data.reports import report_key

if TYPE_CHECKING:
    from pathlib import Path

_PROJECT_PATH_PARTS = 7


class DatasetSelectionError(ValueError):
    """Distinguish malformed selectors from damaged saved data."""


def _identity(
    filename: str,
    runtime: Path,
    manifest: dict | None = None,
) -> tuple[str, str, dt.date]:
    """Resolve only the canonical logical name of a project capture.

    Returns:
        Wiki, project and the actual capture boundary date.

    Raises:
        ValueError: The selector is not a canonical project-data name.
    """
    path = preview_path(filename)
    if manifest is None:
        if path.parts[:2] == ("data", "archive") and re.fullmatch(
            r"\d{8}\.parquet",
            path.name,
        ):
            return (
                "zhwiki",
                "电子游戏",
                dt.date.fromisoformat(path.stem) + dt.timedelta(days=1),
            )
        message = "Project identity requires saved metadata."
        raise ValueError(message)
    target = manifest.get("target", {})
    wiki, project = target.get("site"), target.get("title")
    boundary = dt.date.fromisoformat(manifest["metadata"]["boundary_date"])
    expected = snapshot_path(wiki, project, boundary, runtime=runtime)
    logical = (
        report_key("projects", wiki, project)
        + f"/{(boundary - dt.timedelta(days=1)):%Y/%Y%m%d}"
    )
    if (
        filename != expected.relative_to(runtime).as_posix()
        and filename != "data/parsed/" + logical + ".parquet"
    ) or manifest.get("report_key") != logical:
        message = "Project-data selectors must use their canonical spelling."
        raise ValueError(message)
    return wiki, project, boundary


def _project_filename(filename: str, runtime: Path) -> str:
    """Resolve logical project links to their retained daily capture.

    Returns:
        Physical filename for an existing capture, or the selector as
        supplied if the physical path already has its canonical name.

    Raises:
        DatasetSelectionError: The capture path has inconsistent dates.
    """
    parts = preview_path(filename).parts
    if (
        parts[:3] == ("data", "parsed", "projects")
        and len(parts) == _PROJECT_PATH_PARTS
    ):
        wiki, project, year, leaf = parts[3:]
        day = dt.date.fromisoformat(leaf.removesuffix(".parquet"))
        if year != str(day.year) or leaf != f"{day:%Y%m%d}.parquet":
            message = "Invalid completed date."
            raise DatasetSelectionError(message)
        current = snapshot_path(
            wiki,
            unquote(project),
            day + dt.timedelta(days=1),
            runtime=runtime,
        )
        if current.exists():
            return current.relative_to(runtime).as_posix()
    return filename


def dataset_available(filename: str, runtime: Path) -> bool:
    """Check whether the viewer can open a saved file.

    Returns:
        Whether the resolved file can be linked to its preview.
    """
    try:
        name = _project_filename(filename, runtime)
        return preview_available(name, runtime)
    except OSError, ValueError, KeyError, TypeError, OverflowError:
        return False


def read_dataset(
    filename: str,
    runtime: Path,
    page: int = 1,
    page_size: int = PAGE_SIZE,
) -> dict[str, object]:
    """Read one public saved file for an online paginated preview.

    Args:
        filename: Exact logical name retained in source activity.
        runtime: Tool home containing production project snapshots.
        page: One-based page of records in stored order.
        page_size: One of the supported preview sizes.

    Returns:
        Public file identity, original metadata, physical schema and the
        selected records. Nulls remain distinct from empty text.

    Raises:
        DatasetSelectionError: The selector is invalid.
        ValueError: Retained data violates the owner contract.
        LookupError: The selected capture does not exist.
        OSError: The selected capture is unsafe or unreadable.
    """
    requested = filename
    if type(page) is not int or page < 1:
        message = "Preview pages must be positive integers."
        raise DatasetSelectionError(message)
    try:
        filename = _project_filename(filename, runtime)
        if filename.startswith("data/archive/"):
            _identity(filename, runtime)
    except ValueError, UnicodeError, OverflowError:
        message = "Choose one canonical saved Parquet file."
        raise DatasetSelectionError(message) from None
    try:
        value = read_preview(filename, runtime, page, page_size)
    except FileNotFoundError:
        message = "The selected saved file is unavailable."
        raise LookupError(message) from None
    if value.get("manifest") is not None:
        wiki, project, _ = _identity(
            str(value["file"]),
            runtime,
            value["manifest"],
        )
        value.update(wiki=wiki, project=project)
    if value["file"] != requested:
        value["requested_file"] = requested
    return value
