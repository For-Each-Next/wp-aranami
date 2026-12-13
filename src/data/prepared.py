"""Store bounded JSON objects with precomputed presentation values.

Owners validate domain facts and control how generations are selected.
"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

from data.paths import flat_path
from shared.support.files import atomic_json, read_json_object

MAX_BYTES = 16 * 1024 * 1024


def read_values(path: Path, max_bytes: int = MAX_BYTES) -> dict:
    """Read the complete prepared object without calculating facts.

    Returns:
        The saved values, including null and empty values.
    """
    return read_json_object(flat_path(path), max_bytes)


def write_values(
    path: Path,
    value: dict,
    *,
    max_bytes: int = MAX_BYTES,
) -> None:
    """Atomically commit a bounded JSON object before readers run."""
    destination = flat_path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    atomic_json(destination, value, max_bytes=max_bytes)
