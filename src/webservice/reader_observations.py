"""Identify saved inputs for the native reader views."""

from __future__ import annotations

import hashlib
import stat
from typing import TYPE_CHECKING

from data.articles.quality_history import COUNTS_PATH
from data.caching.game_titles import DEFAULT_PATH as GAME_TITLES_PATH
from data.website import APPEARANCE_SECTIONS
from shared.support.files import file_identity

if TYPE_CHECKING:
    import datetime as dt
    from pathlib import Path


ROUTES = frozenset({"/", "/discussions/"})
LOCALES = frozenset({"en", "zh", "zh-hans", "zh-hant", "zh-hk", "zh-tw"})
MEDIA_TYPE = "application/vnd.aranami.observations+json"
SCHEMA = 1
MAX_RESPONSE_BYTES = 8 * 1024 * 1024


def _json_identity(path: Path) -> tuple[int, ...] | None:
    """Observe a prepared observation.

    Returns:
        Metadata of the JSON file or its legacy Parquet fallback.
    """
    identity = file_identity(path)
    if identity is None:
        return file_identity(path.with_suffix(".parquet"))
    return identity


def _inputs(
    runtime: Path,
    path: str,
    locale: str,
) -> tuple | None:
    """Check the directory chain and observe the selected regular files.

    Returns:
        File metadata and parent identities, or None for an unsafe path.
    """
    data = runtime / "data"
    root = data / "parsed"
    parents = []
    for directory in (runtime, data, root):
        info = file_identity(directory)
        if info and not stat.S_ISDIR(info[2]):
            return None
        # Unrelated writes in the directory do not change its identity.
        parents.append(info[:3] if info else None)
    files = [_json_identity(root / "dashboard.json")]
    if path == "/":
        files.append(file_identity(runtime / COUNTS_PATH))
        files.extend(
            _json_identity(root / f"{report}.json")
            for report in APPEARANCE_SECTIONS
        )
    if locale == "zh-tw" and not (runtime / "cache").is_symlink():
        files.append(file_identity(runtime / GAME_TITLES_PATH))
    if any(info and not stat.S_ISREG(info[2]) for info in files):
        return None
    return tuple(parents), tuple(files)


def generation(
    runtime: Path,
    path: str,
    locale: str,
    now: dt.datetime,
) -> str | None:
    """Identify the current localized reader view without opening files.

    Returns:
        An opaque validator, including when observations are missing.
        An unsafe or inaccessible path has no usable generation.
    """
    try:
        inputs = _inputs(runtime, path, locale)
    except OSError:
        return None
    if inputs is None:
        return None
    identity = SCHEMA, path, locale, now.date().isoformat(), inputs
    return hashlib.sha256(repr(identity).encode()).hexdigest()


def etag(generation: str) -> str:
    """Format the HTTP validator.

    Returns:
        A weak ETag for a localized view with relative times.
    """
    return f'W/"{generation}"'
