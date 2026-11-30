"""Read deployment identity from the source project's metadata."""

import json
import re
import tomllib
from pathlib import Path
from typing import TypeGuard

from shared.support.timestamps import parse_utc_timestamp

_SOURCE_VERSION = re.compile(
    r"[1-9][0-9]{3}\.(?:0[1-9]|1[0-2])\.(?:0[1-9]|[12][0-9]|3[01])\.0"
    r"|\d+\.\d+\.\d+(?:\.[1-9]\d*|a[1-9]\d*|\.(?:dev|post)\d+)?",
)


def is_source_version(value: object) -> TypeGuard[str]:
    """Check the version format shared by source and report metadata.

    Args:
        value: Version field from deployment or report metadata.

    Returns:
        Whether the value is a supported source version.
    """
    return (
        isinstance(value, str) and _SOURCE_VERSION.fullmatch(value) is not None
    )


def resource_root(component: str) -> Path:
    """Locate authored resources in checkouts and source deployments.

    Args:
        component: Component whose non-Python files are used.

    Returns:
        The component's source tree, which needs no frontend build.
    """
    return Path(__file__).resolve().parents[2] / "src" / component


def project_version() -> str:
    """Return the project version without an installed distribution.

    Returns:
        Version from the required source project's TOML metadata.

    Raises:
        ValueError: Source metadata has an invalid version.
    """
    root = Path(__file__).resolve().parents[2]
    with (root / "pyproject.toml").open("rb") as stream:
        value = tomllib.load(stream)["project"]["version"]
    if not is_source_version(value):
        msg = "Source deployment has no valid project version."
        raise ValueError(msg)
    return value


def project_build_time() -> str | None:
    """Read the recorded UTC build time independently of process starts.

    Returns:
        The immutable source build timestamp, or none for older or
        unavailable metadata, including an unpackaged source checkout.
    """
    value = _deployment_metadata().get("built_at")
    return value if parse_utc_timestamp(value) is not None else None


def project_revision() -> str | None:
    """Return the Git revision recorded by the source packager."""
    revision = _deployment_metadata().get("revision")
    if isinstance(revision, str) and re.fullmatch(r"[0-9a-f]{40}", revision):
        return revision
    return None


def _deployment_metadata() -> dict[str, object]:
    """Read generated metadata from a deployment payload.

    Returns:
        The saved manifest or an empty object for an ordinary checkout.
    """
    path = Path(__file__).resolve().parents[2] / "deployment.json"
    try:
        saved = json.loads(path.read_bytes())
    except OSError, ValueError:
        return {}
    return saved if isinstance(saved, dict) else {}
