"""Plan or retire superseded Aranami deployments from the tool account.

Use Python 3.11+ with -B. Verify service generations before planning and
pass every additional active source name with --active on both calls.
The default operation is read-only. Supply the reviewed SHA-256 and
exact app link target to apply under the promotion lock.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import stat
import tomllib
from pathlib import Path

_STAGE = re.compile(r"app-staging-([0-9a-f]{32})")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_MAX_RECORD = 4 * 1024 * 1024
_MAX_SOURCE = 128 * 1024 * 1024
_SOURCE_IDENTITY = {
    ".python-version",
    "pyproject.toml",
    "src/shared/config.py",
}
_REQUIRED_FILES = _SOURCE_IDENTITY | {"uv.lock", "src/webservice/server.py"}
_UNVERIFIED = (FileNotFoundError, TypeError, ValueError)
_HISTORY_DEPTH = 2
_OPEN_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def _generation(name: str) -> str:
    """Map a literal selector target to its transaction directory.

    Returns:
        The exact transaction name for both backup and environment.

    Raises:
        ValueError: The selector target is not a bare generation name.
    """
    match = _STAGE.fullmatch(name)
    if match is None:
        message = "Expected a relative Aranami staging directory name."
        raise ValueError(message)
    return f"source-{match[1]}"


def _target(link: Path) -> str:
    # Path.readlink normalizes ./ and repeated path separators.
    return os.readlink(link)  # ruff: ignore[os-readlink]


def _directory(home: Path, path: Path) -> bool:
    """Require ordinary directories below the portable NFS mount.

    Returns:
        Whether the entire directory path exists.

    Raises:
        ValueError: A component is a symlink or other non-directory.
    """
    current = home
    for part in path.relative_to(home).parts:
        current /= part
        try:
            mode = current.lstat().st_mode
        except FileNotFoundError:
            return False
        if not stat.S_ISDIR(mode):
            message = f"Unsafe deployment directory: {current}"
            raise ValueError(message)
    return True


def _read(path: Path) -> tuple[bytes, int]:
    """Read bounded regular evidence.

    Returns:
        File contents and modification time in nanoseconds.

    Raises:
        ValueError: The evidence is unsafe or oversized.
    """
    with os.fdopen(
        os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
    ) as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            message = f"Invalid evidence file: {path}"
            raise ValueError(message)
        data = stream.read(_MAX_RECORD + 1)
    if len(data) > _MAX_RECORD:
        message = f"Oversized evidence: {path}"
        raise ValueError(message)
    return data, info.st_mtime_ns


def _metadata(path: Path) -> tuple[dict, str, int]:
    evidence, timestamp = _read(path)
    value = json.loads(evidence)
    if not isinstance(value, dict):
        message = f"Invalid evidence object: {path}"
        raise TypeError(message)
    return value, hashlib.sha256(evidence).hexdigest(), timestamp


def _receipt(home: Path, name: str) -> tuple[dict, str, int]:
    """Require setup success for this exact source and environment.

    Returns:
        Receipt, its digest and completion time.

    Raises:
        ValueError: Setup evidence does not identify this generation.
    """
    transaction = _generation(name)
    backup = home / "deployment-backups" / transaction
    _directory(home, backup)
    proof, digest, timestamp = _metadata(backup / "setup-success.json")
    if (
        proof.get("schema") != 1
        or proof.get("source") != str(home / name)
        or proof.get("environment")
        != str(home / "deployment-envs" / transaction)
        or not _SHA256.fullmatch(str(proof.get("manifest_sha256")))
        or proof.get("python") != "3.15.0"
    ):
        message = f"Unverified deployment receipt for {name}."
        raise ValueError(message)
    return proof, digest, timestamp


def _retained(home: Path, active: set[str]) -> set[str]:
    """Keep each pinned generation and both frontend asset fallbacks.

    Returns:
        Source names reserved for service, rollback and assets.

    Raises:
        ValueError: An active generation is missing.
    """
    retained = set()
    for name in active:
        stage = name
        _generation(stage)
        if not _directory(home, home / stage):
            message = f"Active generation is unavailable: {stage}"
            raise ValueError(message)
        retained.add(stage)
        for _ in range(_HISTORY_DEPTH):
            record = home / "deployment-backups" / _generation(stage)
            _directory(home, record)
            try:
                stage = _target(record / "app.before")
            except FileNotFoundError:
                break
            _generation(stage)
            retained.add(stage)
    # A protected receipt must pin its own environment.
    for stage in retained:
        try:
            _receipt(home, stage)
        except FileNotFoundError:
            continue
    return retained


def _valid_path(path: Path, name: str, digest: object) -> bool:
    return (
        path.as_posix() == name
        and ".." not in path.parts
        and "\\" not in name
        and name.isprintable()
        and isinstance(digest, str)
        and _SHA256.fullmatch(digest) is not None
    )


def _inventory(root: Path, declared: dict) -> set[str]:
    directories = set()
    for name, digest in declared.items():
        path = Path(name)
        if (
            name not in _REQUIRED_FILES
            and not name.startswith(("src/", "scripts/toolforge/"))
        ) or not _valid_path(path, name, digest):
            message = f"Unsafe manifest entry in {root.name}"
            raise ValueError(message)
        directories.update(root / parent for parent in path.parents)
    files = set()
    pending = [root]
    while pending:
        with os.scandir(pending.pop()) as entries:
            for item in entries:
                if (
                    item.is_dir(follow_symlinks=False)
                    and Path(item.path) in directories
                ):
                    pending.append(Path(item.path))
                elif item.is_file(follow_symlinks=False):
                    files.add(str(Path(item.path).relative_to(root)))
                else:
                    message = f"Unsafe entry in {root.name}"
                    raise ValueError(message)
    return files


def _verify_upload(root: Path, files: dict, version: str) -> None:
    # Validate all surviving files of source-only deployments.
    metadata, _ = _read(root / "pyproject.toml")
    project = tomllib.loads(metadata.decode()).get("project")
    if (
        not isinstance(project, dict)
        or project.get("name") != "aranami"
        or project.get("version") != version
    ):
        message = f"Unverified Aranami upload: {root.name}"
        raise ValueError(message)
    total = 0
    for path, expected in files.items():
        with os.fdopen(
            os.open(root / path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK),
            "rb",
        ) as stream:
            info = os.fstat(stream.fileno())
            total += info.st_size
            if (
                not stat.S_ISREG(info.st_mode)
                or total > _MAX_SOURCE
                or hashlib.file_digest(stream, "sha256").hexdigest()
                != expected
            ):
                message = f"Modified source in {root.name}"
                raise ValueError(message)


def _source_proof(
    root: Path, proof: dict | None, *, source_only: bool = False
) -> str:
    """Check the source inventory and immutable deployment identity.

    Returns:
        Digest of the verified deployment or surviving upload paths.

    Raises:
        ValueError: The inventory contains unexpected or missing files.
    """
    manifest, digest, _ = _metadata(root / "deployment.json")
    files = manifest.get("files")
    if (
        manifest.get("schema") != 1
        or not isinstance(manifest.get("version"), str)
        or not isinstance(files, dict)
        or not files.keys() >= _REQUIRED_FILES
    ):
        message = f"Unrecognized source inventory for {root.name}"
        raise ValueError(message)
    if proof is not None and digest != proof["manifest_sha256"]:
        message = f"Unverified source manifest: {root.name}"
        raise ValueError(message)
    remaining = _inventory(root, files) - {"deployment.json"}
    if not source_only:
        if remaining != files.keys():
            message = f"Incomplete deployment: {root.name}"
            raise ValueError(message)
        return digest
    if not _SOURCE_IDENTITY <= remaining <= files.keys():
        message = f"Unexpected source-only inventory: {root.name}"
        raise ValueError(message)
    _verify_upload(
        root,
        {name: files[name] for name in remaining},
        manifest["version"],
    )
    # Bind the exact surviving paths to the reviewed retirement plan.
    return hashlib.sha256(
        json.dumps([digest, sorted(remaining)]).encode()
    ).hexdigest()


def _artifacts(home: Path, stage: str) -> list[Path]:
    environment = Path("deployment-envs") / _generation(stage)
    roots = [
        home,
        *(
            home / "cache/pycache" / p.relative_to("/")
            for p in sorted({home, home.resolve()})
        ),
    ]
    return [
        path
        for root in roots
        for path in (root / stage, root / environment)
        if _directory(home, path)
    ]


def _identity(path: Path) -> tuple[int, int, int]:
    info = path.lstat()
    return info.st_dev, info.st_ino, info.st_ctime_ns


def _candidate(home: Path, name: str, cutoff: int) -> dict:
    """Require a superseded setup or an older source-only upload.

    Returns:
        Identified retirement paths bound to proof of ownership.

    Raises:
        FileNotFoundError: Setup evidence is missing for an environment.
        ValueError: The generation is unverified or newer than the app.
    """
    source = home / name
    env = home / "deployment-envs" / _generation(name)
    paths = _artifacts(home, name)
    try:
        proof, digest, timestamp = _receipt(home, name)
    except FileNotFoundError:
        if env in paths or source not in paths:
            raise
        proof = None
        timestamp = source.lstat().st_ctime_ns
    if timestamp >= cutoff or not paths:
        message = "Only superseded generations can be retired."
        raise ValueError(message)
    if source in paths:
        digest = _source_proof(source, proof, source_only=env not in paths)
    if env in paths:
        config, _ = _read(env / "pyvenv.cfg")
        lines = config.splitlines()
        versions = [line for line in lines if line.startswith(b"version_info")]
        if b"implementation = CPython" not in lines or versions not in (
            [b"version_info = 3.15"],
            [b"version_info = 3.15.0"],
        ):
            message = "Unknown environment."
            raise ValueError(message)
    return {
        "evidence": digest,
        "paths": {
            str(path.relative_to(home)): _identity(path) for path in paths
        },
    }


def _check_home(home: Path) -> None:
    if (
        not home.is_absolute()
        or ".." in home.parts
        or home == Path("/")
        or not stat.S_ISDIR(home.lstat().st_mode)
    ):
        message = "Expected a canonical tool home."
        raise ValueError(message)


def plan(home: Path, active: set[str]) -> dict:
    """Describe reviewed, superseded generations and their exact roots.

    Returns:
        The selector, protected sources, retirement paths and digest.

    Raises:
        ValueError: The active deployment is incomplete.
    """
    _check_home(home)
    selected = _target(home / "app")
    protected = _retained(home, {selected, *active})
    proof, receipt, cutoff = _receipt(home, selected)
    _source_proof(home / selected, proof)
    if not _directory(home, Path(proof["environment"])):
        message = "The selected deployment environment is missing."
        raise ValueError(message)
    candidates = {
        entry.name for entry in home.iterdir() if _STAGE.fullmatch(entry.name)
    }
    environments = home / "deployment-envs"
    if _directory(home, environments):
        candidates.update(
            f"app-staging-{name.removeprefix('source-')}"
            for path in environments.iterdir()
            if re.fullmatch(r"source-[0-9a-f]{32}", name := path.name)
        )
    retire = {}
    skipped = {}
    for name in sorted(candidates - protected):
        try:
            retire[name] = _candidate(home, name, cutoff)
        except _UNVERIFIED as error:
            skipped[name] = str(error)
    result = {
        "home": str(home),
        "selected": selected,
        "receipt": receipt,
        "protected": sorted(protected),
        "retire": retire,
        "skipped": skipped,
    }
    digest = hashlib.sha256(json.dumps(result, sort_keys=True).encode())
    return {**result, "sha256": digest.hexdigest()}


def _maintenance_window() -> None:
    now = dt.datetime.now(dt.UTC)
    if now.time() >= dt.time(23, 59) or now.time() < dt.time(0, 2):
        message = "Wait until 00:02 UTC to retire source generations."
        raise RuntimeError(message)


def _remove(
    home: Path, relative: Path, expected: tuple[int, int, int]
) -> None:
    """Delete the reviewed directory without following nested links.

    Raises:
        ValueError: A directory identity changed since review.
    """
    parent = os.open(home, _OPEN_DIR)
    try:
        for part in relative.parent.parts:
            child = os.open(part, _OPEN_DIR, dir_fd=parent)
            os.close(parent)
            parent = child
        info = os.stat(relative.name, dir_fd=parent, follow_symlinks=False)
        if not stat.S_ISDIR(info.st_mode) or expected != (
            info.st_dev,
            info.st_ino,
            info.st_ctime_ns,
        ):
            message = f"Deployment path changed: {relative}"
            raise ValueError(message)
        shutil.rmtree(relative.name, dir_fd=parent)
    finally:
        os.close(parent)


def apply(
    home: Path, active: set[str], expected_app: str, digest: str
) -> dict:
    """Rebuild the reviewed plan while holding the deployment lock.

    Returns:
        The applied plan including all retired paths.

    Raises:
        RuntimeError: The system lacks safe directory removal.
        ValueError: The selection changed after review.
    """
    if not shutil.rmtree.avoids_symlink_attacks:
        message = "Directory-relative removal is required."
        raise RuntimeError(message)
    _check_home(home)
    _maintenance_window()
    lock = home / "deployment.lock"
    lock.mkdir(mode=0o700)
    try:
        reviewed = plan(home, active)
        if (
            reviewed["selected"] != expected_app
            or reviewed["sha256"] != digest
        ):
            message = "Deployment selection changed. Review a fresh plan."
            raise ValueError(message)
        for candidate in reviewed["retire"].values():
            for name, identity in candidate["paths"].items():
                _maintenance_window()
                if _target(home / "app") != expected_app:
                    message = "Source selector changed during cleanup."
                    raise ValueError(message)
                _remove(home, Path(name), identity)
        return reviewed
    finally:
        lock.rmdir()


def main() -> None:
    """Print the JSON plan or apply a reviewed digest."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--active", action="append", default=[])
    parser.add_argument("--expected-app")
    parser.add_argument("--apply", metavar="SHA256")
    args = parser.parse_args()
    home = Path(os.environ.get("ARANAMI_TOOL_DIR", "/data/project/aranami"))
    active = set(args.active)
    if (args.apply is None) != (args.expected_app is None):
        parser.error("Provide --expected-app and --apply together.")
    result = (
        plan(home, active)
        if args.apply is None
        else apply(home, active, args.expected_app, args.apply)
    )
    print(json.dumps(result, indent=2))  # ruff: ignore[print]


if __name__ == "__main__":
    main()
