"""Validate and stage one source payload without starting publication.

Use ``--dry-run`` to inspect the payload without SSH, and optionally
``--archive`` to retain it. Promote an upload explicitly with the staged
``scripts/toolforge/deploy-source.sh`` script.
"""

from __future__ import annotations

import argparse
import datetime as dt
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import subprocess  # ruff: ignore[suspicious-subprocess-import]
import tarfile
import tempfile
import tomllib
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING
from uuid import uuid4

if TYPE_CHECKING:
    from collections.abc import Mapping
    from typing import BinaryIO

ROOT = Path(__file__).resolve().parents[1]

_CONTRACT = json.loads(
    (ROOT / "scripts/toolforge/payload-contract.json").read_bytes(),
)
_PACKAGES = tuple(_CONTRACT["packages"])
_SUFFIXES = set(_CONTRACT["suffixes"])
_SCRIPTS = tuple(_CONTRACT["scripts"])
_FRONTEND_ARCHIVE = _CONTRACT["frontend_archive"]
_FRONTEND_SOURCES = tuple(_CONTRACT["frontend_sources"])
_FRONTEND_OUTPUTS = tuple(_CONTRACT["frontend_outputs"])
_PRIVATE_NAMES = set(_CONTRACT["private_names"])
_RUNTIME_PARTS = set(_CONTRACT["runtime_parts"])


def _relative_path(name: str) -> PurePosixPath:
    """Validate an exact relative archive path.

    Args:
        name: Untrusted path from the reviewed source contract.

    Returns:
        Safe normalized POSIX path with no traversal or runtime data.

    Raises:
        ValueError: The path is unsafe, private, or not canonical.
    """
    relative = PurePosixPath(name)
    canonical = (
        relative.parts
        and not relative.is_absolute()
        and relative.as_posix() == name
        and "\\" not in name
    )
    private = (
        relative.name in _PRIVATE_NAMES
        or ".." in relative.parts
        or _RUNTIME_PARTS.intersection(relative.parts)
        or (relative.parts and relative.parts[0] == "logs")
    )
    if not canonical or private:
        msg = f"Unsafe deployment path: {name}"
        raise ValueError(msg)
    return relative


def _read_regular(root: Path, name: str) -> bytes:
    """Read a regular deployment file without traversing symlinks.

    Args:
        root: Repository or isolated fixture root.
        name: Exact reviewed relative deployment path.

    Returns:
        Complete source bytes.

    Raises:
        ValueError: A path component is a symlink or the file is absent.
    """
    relative = _relative_path(name)
    path = root
    for part in relative.parts:
        path /= part
        if path.is_symlink():
            msg = f"Deployment symlinks are not allowed: {name}"
            raise ValueError(msg)
    if not path.is_file():
        msg = f"Missing regular deployment file: {name}"
        raise ValueError(msg)
    return path.read_bytes()


def _actual_sources(
    root: Path,
) -> set[str]:
    """Collect runtime sources and reject source symlinks.

    Args:
        root: Repository or isolated fixture root.

    Returns:
        Complete source names within the runtime packages.

    Raises:
        ValueError: A package is missing or contains a symlink.
    """
    actual = set()
    for package in _PACKAGES:
        _read_regular(root, f"src/{package}/__init__.py")
        for path in sorted((root / "src" / package).rglob("*")):
            relative = path.relative_to(root)
            if "__pycache__" in relative.parts or path.name == "AGENTS.md":
                continue
            if path.is_symlink():
                msg = f"Source symlinks are not allowed: {relative}"
                raise ValueError(msg)
            if path.is_file() and path.suffix in _SUFFIXES:
                actual.add(relative.as_posix())
    return actual


def _source_names(
    root: Path,
    data: bytes,
) -> list[str]:
    """Check all application sources against the reviewed file contract.

    Args:
        root: Repository or isolated fixture root.
        data: Reviewed versioned source-files manifest bytes.

    Returns:
        Sorted complete source filenames.

    Raises:
        ValueError: The contract or source tree differs from its review.
    """
    contract = json.loads(data)
    if (
        not isinstance(contract, dict)
        or set(contract) != {"schema", "files"}
        or contract.get("schema") != 1
        or not isinstance(contract.get("files"), list)
        or not all(isinstance(name, str) for name in contract["files"])
    ):
        msg = "Invalid reviewed source-files manifest."
        raise ValueError(msg)
    expected = set(contract["files"])
    if len(expected) != len(contract["files"]):
        msg = "Source-files manifest contains duplicate paths."
        raise ValueError(msg)
    for name in expected:
        relative = _relative_path(name)
        if (
            relative.parts[:2]
            not in {("src", package) for package in _PACKAGES}
            or relative.suffix not in _SUFFIXES
        ):
            msg = f"Unexpected reviewed source path: {name}"
            raise ValueError(msg)
    actual = _actual_sources(root)
    if actual != expected:
        msg = (
            "Source files differ from the reviewed payload: "
            f"{sorted(actual ^ expected)}"
        )
        raise ValueError(msg)
    return sorted(expected)


def _existing_metadata(
    root: Path,
    files: Mapping[str, str],
) -> dict[str, str]:
    """Retain source metadata when rebuilding an existing payload.

    Args:
        root: Directory being packaged.
        files: Hashes of the reviewed files being packaged.

    Returns:
        A UTC source timestamp and any still-matching Git revision.

    Raises:
        ValueError: The recorded timestamp or Git revision is invalid.
        TypeError: The saved manifest is not an object.
    """
    name = "deployment.json"
    if not (root / name).exists():
        return {"built_at": dt.datetime.now(dt.UTC).isoformat()}
    saved = json.loads(_read_regular(root, name))
    if not isinstance(saved, dict):
        msg = "Expected a source deployment manifest."
        raise TypeError(msg)
    metadata = {}
    if "built_at" in saved:
        value = saved["built_at"]
        try:
            instant = dt.datetime.fromisoformat(value)
            valid = instant.utcoffset() == dt.timedelta(0)
        except TypeError, ValueError:
            valid = False
        if not valid:
            message = "Invalid UTC source build timestamp."
            raise ValueError(message)
        metadata["built_at"] = value
    if saved.get("files") == files and "revision" in saved:
        revision = saved["revision"]
        if not isinstance(revision, str) or not re.fullmatch(
            r"[0-9a-f]{40}",
            revision,
        ):
            msg = "Invalid source Git revision."
            raise ValueError(msg)
        metadata["revision"] = revision
    return metadata


def _frontend_archive(root: Path, payload: Mapping[str, bytes]) -> bytes:
    """Package browser build inputs and output hashes.

    Reuse the archive in unpacked deployments if its bytes and shared
    build files match the recorded manifest.

    Args:
        root: Repository or unpacked deployment root.
        payload: Reviewed runtime files including browser build outputs.

    Returns:
        Reproducible source download bytes for this deployment.

    Raises:
        ValueError: Unpacked frontend bytes differ from the manifest.
    """
    shared = {
        name: payload[name] for name in _FRONTEND_SOURCES if name in payload
    }
    outputs = {
        name: hashlib.sha256(payload[name]).hexdigest()
        for name in _FRONTEND_OUTPUTS
    }
    if (root / "frontend").is_dir():
        sources = shared | {
            name: _read_regular(root, name)
            for name in _FRONTEND_SOURCES
            if name not in shared
        }
        sources["SHA256SUMS"] = "".join(
            f"{digest}  {name}\n" for name, digest in sorted(outputs.items())
        ).encode()
        stream = io.BytesIO()
        write_archive(stream, sources)
        return stream.getvalue()

    archive = _read_regular(root, _FRONTEND_ARCHIVE)
    saved = json.loads(_read_regular(root, "deployment.json"))
    artifacts = shared | {_FRONTEND_ARCHIVE: archive}
    digests = outputs | {
        name: hashlib.sha256(content).hexdigest()
        for name, content in artifacts.items()
    }
    if (
        not isinstance(saved, dict)
        or not isinstance(files := saved.get("files"), dict)
        or any(files.get(name) != digest for name, digest in digests.items())
    ):
        msg = "The staged frontend source archive or build files have changed."
        raise ValueError(msg)
    return archive


def source_payload(
    root: Path = ROOT,
    *,
    git_metadata: Mapping[str, str] | None = None,
) -> dict[str, bytes]:
    """Return the exact validated upload, excluding all runtime data.

    Args:
        root: Repository root containing the runtime source components.
        git_metadata: Provenance from the committed source snapshot.

    Returns:
        Relative archive filenames and their validated bytes.

    Raises:
        ValueError: A required file is unsafe, missing, or inconsistent.
    """
    required = ["pyproject.toml", "uv.lock", ".python-version"]
    required += [f"scripts/toolforge/{name}" for name in _SCRIPTS]
    payload = {name: _read_regular(root, name) for name in required}
    metadata = tomllib.loads(payload["pyproject.toml"].decode())
    lock = tomllib.loads(payload["uv.lock"].decode())
    policy = _CONTRACT["metadata"]
    project = metadata["project"]
    version = project["version"]
    locked = [
        package
        for package in lock["package"]
        if package["name"] == policy["project_name"]
    ]
    version_invalid = (
        project["name"] != policy["project_name"]
        or not isinstance(version, str)
        or re.fullmatch(policy["version_pattern"], version) is None
    )
    package_invalid = (
        "build-system" in metadata
        or metadata["tool"]["uv"].get("package") is not False
        or policy["required_dependency"] not in project["dependencies"]
    )
    runtime_invalid = (
        project["requires-python"] != policy["requires_python"]
        or lock.get("requires-python") not in policy["lock_requires_python"]
        or payload[".python-version"].decode().strip()
        != policy["python_version"]
    )
    lock_invalid = (
        version_invalid
        or len(locked) != 1
        or locked[0].get("version")
        != re.sub(policy["version_padding_pattern"], "", version)
        or locked[0].get("source") != {"virtual": "."}
    )
    if package_invalid or runtime_invalid or lock_invalid:
        msg = "Expected consistent locked Python 3.15 source metadata."
        raise ValueError(msg)
    for name in _source_names(
        root,
        payload["scripts/toolforge/source-files.json"],
    ):
        payload[name] = _read_regular(root, name)
    for name in (
        "src/webservice/pages.py",
        "src/webservice/server.py",
        "src/shared/config.py",
    ):
        if name not in payload:
            msg = f"Incomplete deployment: {name}"
            raise ValueError(msg)
    payload[_FRONTEND_ARCHIVE] = _frontend_archive(root, payload)
    files = {
        name: hashlib.sha256(data).hexdigest()
        for name, data in sorted(payload.items())
    }
    if git_metadata is None:
        git_metadata = _existing_metadata(root, files)
    payload["deployment.json"] = json.dumps(
        {
            "schema": 1,
            "version": version,
            **git_metadata,
            "files": files,
        },
        sort_keys=True,
    ).encode()
    return dict(sorted(payload.items()))


def committed_payload(root: Path = ROOT) -> dict[str, bytes]:
    """Package the exact Git HEAD with a reproducible source timestamp.

    Args:
        root: Root of the Aranami source checkout.

    Returns:
        The reviewed application files and revision-stamped manifest.

    Raises:
        ValueError: Git is unavailable or the checkout root differs.
    """
    git = shutil.which("git")
    if git is None:
        msg = "Git is required to package committed source."
        raise ValueError(msg)
    command = [git, "-C", str(root)]
    checkout = subprocess.check_output(  # ruff: ignore[subprocess-without-shell-equals-true]
        [*command, "rev-parse", "--show-toplevel"],
        text=True,
    ).strip()
    if Path(checkout).resolve() != root.resolve():
        msg = "Use the Aranami Git checkout to package committed source."
        raise ValueError(msg)
    revision, timestamp = subprocess.check_output(  # ruff: ignore[subprocess-without-shell-equals-true]
        [
            *command,
            "show",
            "-s",
            "--no-show-signature",
            "--format=%H%n%ct",
            "HEAD",
        ],
        text=True,
    ).splitlines()
    source_time = dt.datetime.fromtimestamp(int(timestamp), dt.UTC)
    metadata = {
        "revision": revision,
        "built_at": source_time.isoformat(),
    }
    with (
        tempfile.TemporaryDirectory() as directory,
        tempfile.TemporaryFile() as stream,
    ):
        subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true]
            [
                *command,
                "archive",
                "--format=tar",
                revision,
                "--",
                ".python-version",
                "pyproject.toml",
                "uv.lock",
                "scripts/toolforge",
                "src",
                *_FRONTEND_SOURCES,
            ],
            stdout=stream,
            check=True,
        )
        stream.seek(0)
        with tarfile.open(fileobj=stream) as archive:
            archive.extractall(directory, filter="data")
        return source_payload(Path(directory), git_metadata=metadata)


def write_archive(stream: BinaryIO, payload: Mapping[str, bytes]) -> None:
    """Write reproducible gzip tar archives with fixed file modes.

    Args:
        stream: Writable binary archive stream.
        payload: Validated relative names and complete contents.

    Raises:
        ValueError: An archive name is unsafe or points to private data.
    """  # ruff: ignore[docstring-extraneous-exception]
    with (
        gzip.GzipFile(
            fileobj=stream,
            mode="wb",
            filename="",
            mtime=0,
        ) as gzip_stream,
        tarfile.open(
            fileobj=gzip_stream,
            mode="w",
            format=tarfile.USTAR_FORMAT,
        ) as archive,
    ):
        for name, data in sorted(payload.items()):
            _relative_path(name)
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o750 if name.endswith(".sh") else 0o640
            archive.addfile(info, io.BytesIO(data))


def main() -> None:
    """Stage sources without starting either application."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--committed", action="store_true")
    arguments = parser.parse_args()
    payload = committed_payload() if arguments.committed else source_payload()
    target = os.environ.get(
        "TOOLFORGE_SSH_TARGET",
        "for-each-next@login.toolforge.org",
    )
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.@-]*", target):
        parser.error(
            "TOOLFORGE_SSH_TARGET must name an SSH host or user@host.",
        )
    print("\n".join(payload))  # ruff: ignore[print]
    encoded = payload["deployment.json"]
    manifest = json.loads(encoded)
    version = manifest["version"]
    revision = manifest.get("revision", "working source")
    digest = hashlib.sha256(encoded).hexdigest()
    print(  # ruff: ignore[print]
        f"Aranami {version} ({revision}); source manifest SHA-256: {digest}",
    )
    if arguments.archive is not None:
        with arguments.archive.open("xb") as stream:
            write_archive(stream, payload)
    if arguments.dry_run:
        return
    ssh = shutil.which("ssh")
    if ssh is None:
        parser.error("OpenSSH is required for upload.")
    options = [ssh, "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15"]
    hosts = os.environ.get("TOOLFORGE_KNOWN_HOSTS")
    if hosts:
        if not Path(hosts).is_file():
            parser.error("TOOLFORGE_KNOWN_HOSTS must be a readable file.")
        options += [
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            f"UserKnownHostsFile={hosts}",
        ]
    staging = f"/data/project/aranami/app-staging-{uuid4().hex}"
    command = (
        f"become aranami sh -c 'umask 027; mkdir {staging} "
        f"&& tar --no-same-owner -xzf - -C {staging}'"
    )
    with tempfile.TemporaryFile() as archive:
        write_archive(archive, payload)
        archive.seek(0)
        subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true]
            [*options, target, command],
            stdin=archive,
            check=True,
        )
    print(f"Staged: {staging}")  # ruff: ignore[print]
    print(  # ruff: ignore[print]
        f"Promote: become aranami sh {staging}/scripts/toolforge/"
        f"deploy-source.sh {staging}",
    )


if __name__ == "__main__":
    main()
