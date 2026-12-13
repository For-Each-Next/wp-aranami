"""Store complete report generations for publication and later reuse.

Services supply tables and source metadata. Writers persist those
results with generated wikitext before publication. Stable report keys
atomically select the latest complete generation and its predecessor.
Preview stores live below ``dry-run/reports`` and remain isolated.
"""

from __future__ import annotations

import datetime as dt
import fcntl
import hashlib
import json
import logging
import os
import re
import shutil
import tempfile
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from threading import RLock
from typing import TYPE_CHECKING

import polars as pl

from data.paths import (
    artifact_files,
    artifact_path,
    flat_path,
    flat_root,
    owner_directory,
    read_storage_path,
    storage_key,
    storage_path,
    write_storage_path,
)
from shared.deployment import is_source_version, project_version
from shared.support.assessment_encoding import (
    decode_assessments,
    encode_assessments,
    restore_assessment_schema,
)
from shared.support.dataset_activity import dataset_activity
from shared.support.files import (
    file_identity,
    file_sha256,
    read_json_object,
    staging_directory,
    sync_directory,
)
from shared.support.parquet import parquet_metadata, validate_parquet_metadata
from shared.support.parquet_tables import (
    MAX_BYTES as MAX_TABLE_BYTES,
    install_table,
    link_table,
    open_table,
    read_table,
    remove_table,
    write_table,
)

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping
    from typing import TypeGuard

_LOGGER = logging.getLogger(__name__)
_INVALID_GENERATION = (
    FileNotFoundError,
    ValueError,
    KeyError,
    TypeError,
    pl.exceptions.PolarsError,
)
_KEY = re.compile(r"[a-z0-9][a-z0-9._-]{0,127}")
_RUN_ID = re.compile(r"[0-9a-f]{32}")
_GENERATION = re.compile(
    r"(?:[0-9a-f]{32}|[0-9]{8}T[0-9]{12}Z|"
    r"[a-z0-9][a-z0-9._-]{0,127}-[0-9]{14}(?:-[1-9][0-9]*)?)",
)
_GENERATION_STAMP = re.compile(r"-([0-9]{14}(?:-[1-9][0-9]*)?)$")
_MAX_MANIFEST_BYTES = 4 * 1024 * 1024
_LOCKS_GUARD = RLock()
_REPORT_LOCKS: dict[Path, RLock] = {}
_PUBLICATION_STATES = {
    "unattempted",
    "preview",
    "unchanged",
    "saved",
    "failed",
    "unconfirmed",
    "delegated",
    "skipped",
}


@dataclass(frozen=True, slots=True)
class ReportResult:
    """Carry complete calculated tables and their original source facts.

    Attributes:
        family: Stable report-family name.
        tables: Named, explicitly typed tables before display limits.
        metadata: Report dates, periods, settings, and aggregate facts.
        provenance: Actual source identities, revisions, and timestamps.
        calculated_at: Original calculation time, when known. Reusing a
            result must retain this value rather than invent a new time.
    """

    family: str
    tables: Mapping[str, pl.DataFrame]
    metadata: Mapping[str, object] = field(default_factory=dict)
    provenance: Mapping[str, object] = field(default_factory=dict)
    calculated_at: dt.datetime | None = None


@dataclass(frozen=True, slots=True)
class ReportBundle:
    """Expose one validated generation and its reusable data.

    Attributes:
        path: Logical namespace; use artifact_path for its files.
        manifest: Generation, source, and publication metadata.
        tables: Validated named Parquet tables.
        wikitext: Exact text generated from these tables.
        selected: Whether this generation is the latest report result.
    """

    path: Path
    manifest: Mapping[str, object]
    tables: Mapping[str, pl.DataFrame]
    wikitext: str
    selected: bool = True


def is_field_map(value: object) -> TypeGuard[dict[str, object]]:
    """Return whether a stored object has string field names."""
    return isinstance(value, dict) and all(
        isinstance(key, str) for key in value
    )


def manifest_section(
    manifest: Mapping[str, object], name: str
) -> Mapping[str, object]:
    """Read an object-valued section of a stored report.

    Returns:
        The fields of the requested manifest section.

    Raises:
        ValueError: The section is absent or malformed.
    """
    value = manifest.get(name)
    if not is_field_map(value):
        message = f"Invalid report manifest section: {name}."
        raise ValueError(message)
    return value


def report_key(
    family: str,
    site: str,
    target: str,
    *,
    variant: str = "",
) -> str:
    """Create a logical report identity with reversible title escaping.

    Args:
        family: Internal family slug.
        site: Wiki database identity.
        target: Full destination title, with unsafe characters escaped.
        variant: Optional internal target or configuration slug.

    Returns:
        Logical identity distinct for every report destination. Storage
        owners map its components to bounded ASCII physical paths.

    Raises:
        ValueError: An identity is empty or unsafe for a report path.
    """
    _validate_key(family)
    _validate_key(site)
    if variant:
        _validate_key(variant)
    if not target:
        message = "Report targets must not be empty."
        raise ValueError(message)
    title = re.sub(
        r"[/%\\\x00-\x1f\x7f]",
        lambda match: f"%{ord(match[0]):02X}",
        target,
    )
    if title.startswith("."):
        title = "%2E" + title[1:]
    key = "/".join(value for value in (family, site, title, variant) if value)
    _validate_report_key(key)
    return key


def _validate_report_key(value: str) -> None:
    """Reject traversal and unsafe components in a readable report path.

    Args:
        value: Caller-supplied relative report path.

    """
    storage_key(value)


def _validate_key(value: str) -> None:
    """Reject path components that are not stable internal identifiers.

    Args:
        value: Untrusted report, family, or artifact identifier.

    Raises:
        ValueError: The identifier is not a safe internal slug.
    """
    if not isinstance(value, str) or _KEY.fullmatch(value) is None:
        message = "Report keys and table names must be safe internal slugs."
        raise ValueError(message)


def _timestamp(value: dt.datetime) -> str:
    """Format an aware instant without changing its recorded meaning.

    Args:
        value: Original timezone-aware instant.

    Returns:
        A canonical UTC timestamp with microseconds.

    Raises:
        ValueError: The instant has no timezone.
    """
    if value.tzinfo is None or value.utcoffset() is None:
        message = "Report timestamps must include a timezone."
        raise ValueError(message)
    return value.astimezone(dt.UTC).isoformat(timespec="microseconds")


def _generation_ids(directory: Path) -> set[str]:
    """Identify the generation names in either directory layout.

    Returns:
        Logical names without the flat file prefix and artifact suffix.
    """
    files = artifact_files(directory)
    if flat_root(directory) is None:
        return {path.name for path in files}
    prefix = flat_path(directory).name + "--"
    return {path.name.removeprefix(prefix).split("--", 1)[0] for path in files}


def _generation_name(directory: Path, family: str, now: dt.datetime) -> str:
    """Allocate a readable UTC identity while holding the report lock.

    Args:
        directory: Retained bundles and interrupted complete writes.
        family: Validated report-family slug.
        now: Actual generation time, separate from run ordering.

    Returns:
        Family and UTC second, with an increasing suffix for collisions.
    """
    prefix = f"{family}-{now.astimezone(dt.UTC):%Y%m%d%H%M%S}"
    collision = re.compile(re.escape(prefix) + r"(?:-([1-9][0-9]*))?")
    sequences = [
        int(match[1] or 0)
        for name in _generation_ids(directory)
        if (match := collision.fullmatch(name)) is not None
    ]
    return f"{prefix}-{max(sequences) + 1}" if sequences else prefix


def _write_table(path: Path, frame: pl.DataFrame) -> dict[str, object]:
    """Persist a complete table and describe its actual storage schema.

    Args:
        path: Parquet artifact inside the staging directory.
        frame: Source facts with the caller's public column types.

    Returns:
        Verified-row metadata and digest for the encoded storage table.
    """
    frame = encode_assessments(frame)
    digest = write_table(
        path,
        frame,
        parquet_metadata(frame, contract=f"report-table:{path.stem}"),
    )
    return {
        "file": path.name,
        "rows": frame.height,
        "schema": {
            column: str(dtype) for column, dtype in frame.schema.items()
        },
        "sha256": digest,
    }


def _stage_report_table(
    destination: Path,
    frame: pl.DataFrame,
    previous: tuple[Path, object] | None,
) -> object:
    """Reuse a verified immutable table or write changed rows.

    Returns:
        The storage metadata validated before the selector changes.
    """
    if previous is None:
        return _write_table(destination, frame)
    source, metadata = previous
    link_table(source, destination)
    return metadata


def _install_flat_generation(staged: Path, final: Path) -> None:
    """Install immutable artifacts before the generation is selected."""
    for artifact in sorted(staged.iterdir()):
        if artifact.is_file():
            destination = artifact_path(final, artifact.name)
            if artifact.suffix == ".parquet":
                install_table(artifact, destination)
            else:
                artifact.replace(destination)


def _read_json(path: Path) -> dict[str, object]:
    """Read a bounded regular JSON object without following symlinks.

    Args:
        path: Metadata artifact to inspect.

    Returns:
        Decoded metadata object.

    Raises:
        OSError: The file is irregular, unsafe, or unreadable.
        ValueError: The file is oversized, malformed, or not an object.
    """  # ruff: ignore[docstring-extraneous-exception]
    return read_json_object(path, _MAX_MANIFEST_BYTES)


def _atomic_json(path: Path, value: Mapping[str, object]) -> None:
    """Durably replace a JSON object only after its complete write.

    Args:
        path: Exact destination metadata artifact.
        value: Complete replacement metadata.

    Raises:
        ValueError: Encoded metadata exceeds the configured bound.
    """
    data = json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2)
    if len(data.encode("utf-8")) > _MAX_MANIFEST_BYTES:
        message = "Report metadata exceeds the supported size."
        raise ValueError(message)
    descriptor, temporary = tempfile.mkstemp(
        prefix=".metadata-",
        dir=staging_directory(path),
    )
    temporary_path = Path(temporary)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(data + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        temporary_path.replace(path)
    finally:
        temporary_path.unlink(missing_ok=True)


def _validate_generation_metadata(
    manifest: Mapping[str, object],
    key: str,
    generation: str,
) -> None:
    """Validate a generation's identity and recorded source facts.

    Args:
        manifest: Decoded generation metadata.
        key: Expected internal report identity.
        generation: Expected generation identity.

    Raises:
        ValueError: Identity, lifecycle, or metadata fields are invalid.
        TypeError: The table collection is not a metadata mapping.
    """
    identity = tuple(
        manifest.get(name)
        for name in (
            "schema",
            "report_key",
            "generation",
            "calculation",
        )
    )
    if identity != (1, key, generation, "complete"):
        message = "Invalid complete report generation."
        raise ValueError(message)
    if _GENERATION.fullmatch(generation) is None:
        message = "Invalid report generation identity."
        raise ValueError(message)
    if not isinstance(manifest.get("tables"), dict):
        message = "Invalid complete report generation."
        raise TypeError(message)
    _validate_publication(manifest.get("publication"))
    _validate_key(manifest.get("family"))
    if not is_source_version(manifest.get("application_version")):
        message = "Invalid report application version."
        raise ValueError(message)
    timestamps = ["started_at", "generated_at"]
    if manifest.get("calculated_at") is not None:
        timestamps.append("calculated_at")
    for name in timestamps:
        value = manifest.get(name)
        if (
            not isinstance(value, str)
            or _timestamp(dt.datetime.fromisoformat(value)) != value
        ):
            message = "Invalid report generation timestamp."
            raise ValueError(message)
    if (
        not isinstance(manifest.get("run_id"), str)
        or _RUN_ID.fullmatch(manifest["run_id"]) is None
        or any(
            not isinstance(manifest.get(name), dict)
            for name in ("target", "metadata", "provenance")
        )
    ):
        message = "Invalid report generation metadata."
        raise ValueError(message)


def _validate_publication(value: object) -> None:
    """Validate recorded save evidence without inventing edit counts.

    Args:
        value: Untrusted publication metadata from a complete bundle.

    Raises:
        ValueError: Publication evidence has invalid fields or values.
    """
    if (
        not isinstance(value, dict)
        or set(value) != {"state", "updated_at", "error", "confirmed_edits"}
        or value.get("state") not in _PUBLICATION_STATES
    ):
        message = "Invalid report publication metadata."
        raise ValueError(message)
    instant = value["updated_at"]
    if (
        not isinstance(instant, str)
        or _timestamp(dt.datetime.fromisoformat(instant)) != instant
    ):
        message = "Invalid report publication timestamp."
        raise ValueError(message)
    count = value["confirmed_edits"]
    if (count is not None and (type(count) is not int or count < 0)) or (
        value["error"] is not None and not isinstance(value["error"], str)
    ):
        message = "Invalid report publication outcome."
        raise ValueError(message)


def report_storage_key(key: str) -> str:
    """Name a prepared report bundle without scope folders.

    Returns:
        A readable family prefix and the full logical-identity digest.
    """
    _validate_report_key(key)
    parts = key.split("/")
    family = (
        parts[1] if parts[0] == "articles" and len(parts) > 1 else parts[0]
    )
    return family + "-" + hashlib.sha256(key.encode()).hexdigest()


class ReportStore:
    """Keep durable report bundles separate from source caches."""

    def __init__(
        self,
        root: Path | None = None,
        *,
        dry: bool = False,
        daily: bool = False,
        keep_previous: bool = True,
        flat_name: str | None = None,
    ) -> None:
        """Select a durable production store or isolated preview store.

        Args:
            root: Explicit path, or the caller's runtime directory.
            dry: Use isolated preview records and staging data.
            daily: Store an immutable snapshot directly at its key.
            keep_previous: Retain a predecessor for durable comparisons.
                Disable for disposable latest-only result caches.
            flat_name: Short namespace for a singleton current store.

        Raises:
            ValueError: The short name or its storage layout is invalid.
        """
        self.root = root or Path.cwd() / (
            "dry-run/data/parsed" if dry else "data/parsed"
        )
        self.dry = dry
        self.daily = daily
        self.keep_previous = keep_previous
        self._flat_name = flat_name
        if flat_name is not None:
            _validate_key(flat_name)
            if daily or flat_root(self.root) != self.root:
                message = (
                    "A short report namespace requires a flat current store."
                )
                raise ValueError(message)
        runtime = (
            self.root.parent.parent
            if self.root.name
            in {
                "data",
                "records",
            }
            or self.root.parent.name in {"cache", "state"}
            else self.root.parent
        )
        if (
            self.root.name in {"archive", "raw", "parsed"}
            and self.root.parent.name == "data"
        ):
            runtime = self.root.parent.parent
        if (owner := flat_root(self.root)) is not None:
            runtime = owner.parent.parent
        for ancestor in (self.root, *self.root.parents):
            if (
                ancestor.name in {"jobs", "shared"}
                and ancestor.parent.name == "data"
            ):
                runtime = ancestor.parent.parent
                break
        self.cache = runtime / "cache" / "report-staging"
        self.lock_root = runtime / "state" / "report-locks"

    def data_path(self, key: str, *, writing: bool = False) -> Path:
        """Locate a report identity without changing its metadata.

        Args:
            key: Original logical report identity.
            writing: Require an ASCII location without legacy data.

        Returns:
            Current physical path or a read-only legacy fallback.
        """
        if self._flat_name is not None:
            _validate_report_key(key)
            compact = storage_path(self.root, self._flat_name)
            if writing or artifact_path(compact, "latest.json").exists():
                return compact
        if self.root.parent.name == "data" and self.root.name in {
            "raw",
            "parsed",
        }:
            key = report_storage_key(key)
        return (
            write_storage_path(self.root, key)
            if writing
            else read_storage_path(self.root, key)
        )

    def selection_path(self, key: str) -> Path:
        """Locate the atomic selector or immutable daily manifest.

        Returns:
            The physical selection metadata path.
        """
        return artifact_path(
            self.data_path(key),
            "manifest.json" if self.daily else "latest.json",
        )

    def has_data(self, key: str) -> bool:
        """Check for a selected observation without reading its data.

        Returns:
            Whether this report has selection metadata.
        """
        return self.selection_path(key).exists()

    def current_identity(
        self,
        key: str,
        *artifacts: str,
    ) -> tuple[tuple[int, ...] | None, ...]:
        """Identify the selected generation and named files by metadata.

        Returns:
            Selector, lock and artifact identities for cache checks.
        """
        selector = self.selection_path(key)
        identity = file_identity(selector)
        if identity is None:
            return (None,)
        directory = self.data_path(key)
        if not self.daily:
            generation = self._selection(key, directory)["latest"]
            if generation is None:
                return (identity,)
            directory = self._generation_path(directory, str(generation))
        return (
            identity,
            file_identity(self.lock_path(key)),
            *(
                file_identity(artifact_path(directory, name))
                for name in artifacts
            ),
        )

    def lock_path(self, key: str) -> Path:
        """Locate an ASCII lock independently of retained legacy data.

        Args:
            key: Original logical report identity.

        Returns:
            Current lock filename without creating its directory.
        """
        return storage_path(self.lock_root, key + "/.lock")

    @contextmanager
    def locked(self, key: str) -> Iterator[None]:
        """Serialize selection and publication of one destination.

        Args:
            key: Stable internal report identity.

        Yields:
            While holding the process and filesystem publication lock.
        """
        _validate_report_key(key)
        path = self.lock_path(key)
        directory = path.parent
        directory.mkdir(parents=True, exist_ok=True)
        with _LOCKS_GUARD:
            process_lock = _REPORT_LOCKS.setdefault(
                directory.resolve(),
                RLock(),
            )
        descriptor = os.open(
            path,
            os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,
            0o600,
        )
        with process_lock, os.fdopen(descriptor, "a+b") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(stream, fcntl.LOCK_UN)

    def _selection(
        self,
        key: str,
        directory: Path | None = None,
    ) -> dict[str, object]:
        """Read the generation selector, failing closed on damage.

        Args:
            key: Validated internal report identity.
            directory: Explicit namespace when copying a selection.

        Returns:
            Latest and previous generation identities, when available.

        Raises:
            ValueError: The selector has an invalid schema or identity.
        """
        try:
            value = _read_json(
                self.selection_path(key)
                if directory is None
                else artifact_path(directory, "latest.json"),
            )
        except FileNotFoundError:
            return {"schema": 1, "latest": None, "previous": None}
        if (
            set(value) != {"schema", "latest", "previous"}
            or value["schema"] != 1
        ):
            message = "Unsupported report selection manifest."
            raise ValueError(message)
        for name in ("latest", "previous"):
            generation = value[name]
            if generation is not None and (
                not isinstance(generation, str)
                or _GENERATION.fullmatch(generation) is None
            ):
                message = "Invalid report generation identity."
                raise ValueError(message)
        return value

    def _generation_path(self, directory: Path, generation: str) -> Path:
        """Use just the timestamp for compact report paths.

        Returns:
            The logical path with its selected generation component.
        """
        if directory.name == self._flat_name and (
            stamp := _GENERATION_STAMP.search(generation)
        ):
            generation = f"g-{stamp[1]}"
        return directory / generation

    def copy_selection(
        self,
        key: str,
        *,
        restore: bool = False,
        locked: bool = False,
    ) -> bool:
        """Publish verified generations under the other flat name.

        Args:
            key: Report identity protected by its existing lock.
            restore: Select the former namespace for a source rollback.
            locked: Caller already holds the report lock.

        Returns:
            Whether a selector was published.

        Raises:
            ValueError: A namespace or selected generation is invalid.
            FileExistsError: The destination owns conflicting artifacts.
        """
        if self._flat_name is None:
            message = "A reserved compact namespace is required."
            raise ValueError(message)
        compact = storage_path(self.root, self._flat_name)
        legacy = read_storage_path(self.root, report_storage_key(key))
        source, target = (compact, legacy) if restore else (legacy, compact)
        with nullcontext() if locked else self.locked(key):
            selector = artifact_path(target, "latest.json")
            if not restore and selector.exists():
                return False
            selection = self._selection(key, source)
            if selection["latest"] is None:
                return False
            identities = {selection["latest"], selection["previous"]} - {None}
            for selected in identities:
                identity = str(selected)
                original = self._generation_path(source, identity)
                destination = self._generation_path(target, identity)
                bundle = self._read_bundle_path(original, key, identity)
                for name in (
                    *(f"{table}.parquet" for table in bundle.tables),
                    "report.wikitext",
                    "manifest.json",
                ):
                    old = artifact_path(original, name)
                    new = artifact_path(destination, name)
                    try:
                        if old.suffix == ".parquet" and not new.exists():
                            link_table(old, new)
                        else:
                            os.link(old, new)
                    except FileExistsError:
                        if file_sha256(old) != file_sha256(new):
                            raise
                self._read_bundle_path(destination, key, identity)
            sync_directory(self.root)
            _atomic_json(selector, selection)
            sync_directory(self.root)
            if restore:
                artifact_path(compact, "latest.json").unlink()
                sync_directory(self.root)
        return True

    def _confirmed_baseline(self, key: str) -> ReportBundle | None:
        """Recover confirmed evidence after selector loss.

        Returns:
            The latest verified save or no-op, if one survives.
        """
        if not self.keep_previous or self._flat_name is not None:
            return None
        current, order = None, ("", "")
        for identity in _generation_ids(self.data_path(key)):
            if not _GENERATION.fullmatch(identity):
                continue
            try:
                candidate = self._read_bundle(key, identity)
            except _INVALID_GENERATION:
                continue
            manifest = candidate.manifest
            stamp = str(manifest["started_at"]), str(manifest["run_id"])
            if (
                manifest_section(manifest, "publication")["state"]
                in {"saved", "unchanged"}
                and stamp > order
            ):
                current, order = candidate, stamp
        return current

    def _baseline(
        self,
        key: str,
        *,
        repair_invalid: bool,
    ) -> tuple[ReportBundle | None, object]:
        """Choose a valid predecessor while holding the writer lock.

        Returns:
            Current valid generation and its previous selection.
        """
        selection = None
        try:
            selection = self._selection(key)
            latest = selection["latest"]
            if latest is None:
                return self._confirmed_baseline(
                    key
                ) if repair_invalid else None, None
            return self._read_bundle(key, str(latest)), selection["previous"]
        except _INVALID_GENERATION:
            if not repair_invalid:
                raise
            _LOGGER.warning(
                "Rebuilding invalid report generation for %s.",
                key,
                exc_info=True,
            )
        if selection and selection["previous"]:
            try:
                return self._read_bundle(key, str(selection["previous"])), None
            except _INVALID_GENERATION:
                _LOGGER.warning(
                    "No verified predecessor for %s.",
                    key,
                    exc_info=True,
                )
        return self._confirmed_baseline(key), None

    def read_checkpoint(self, key: str) -> ReportBundle | None:
        """Read reusable evidence for a current observation.

        Returns:
            Verified inputs or a confirmed predecessor. A caller can
            rebuild from authoritative sources when neither survives.
        """
        with self.locked(key):
            baseline, _ = self._baseline(key, repair_invalid=True)
            return baseline

    def write(  # ruff: ignore[too-many-arguments]
        self,
        key: str,
        result: ReportResult,
        wikitext: str,
        *,
        run_id: str,
        started_at: dt.datetime,
        target: Mapping[str, str],
        locked: bool = False,
        previous_generation: str | None = None,
        repair_invalid: bool = False,
    ) -> ReportBundle:
        """Persist calculated data before selecting it for publication.

        Args:
            key: Stable destination-specific internal report identity.
            result: Complete service result used for rendering.
            wikitext: Exact generated destination content.
            run_id: Identity shared with the routine lifecycle.
            started_at: Original run start for concurrent-run ordering.
            target: Wiki identity and destination, retained as metadata.
            locked: Caller already holds this key's publication lock.
            previous_generation: Last generation selected by this run.
                Allows its next result only while that predecessor is
                still current; omit for the first result in a run.
            repair_invalid: For regenerable current data, allow a new
                complete result to replace a corrupt selection.

        Returns:
            Complete bundle; ``selected`` is false for superseded runs.

        Raises:
            ValueError: Run identity or generation metadata is invalid.
        """
        if not locked:
            with self.locked(key):
                return self.write(
                    key,
                    result,
                    wikitext,
                    run_id=run_id,
                    started_at=started_at,
                    target=target,
                    locked=True,
                    previous_generation=previous_generation,
                    repair_invalid=repair_invalid,
                )
        _validate_report_key(key)
        _validate_key(result.family)
        if not isinstance(run_id, str) or _RUN_ID.fullmatch(run_id) is None:
            message = "Report run identity must be a UUID hex string."
            raise ValueError(message)
        order = (_timestamp(started_at), run_id)
        reusable: dict[str, tuple[Path, object]] = {}
        if self.daily:
            current = self.read(key, locked=True)
            if current is not None:
                return current
        else:
            current, previous = self._baseline(
                key, repair_invalid=repair_invalid
            )
        latest = None
        if current is not None:
            latest = current.manifest["generation"]
            current_order = (
                str(current.manifest["started_at"]),
                str(current.manifest["run_id"]),
            )
            if order < current_order or (
                order == current_order
                and previous_generation != current.manifest["generation"]
            ):
                return ReportBundle(
                    current.path,
                    current.manifest,
                    current.tables,
                    current.wikitext,
                    selected=False,
                )
            # Each selection can reference identical immutable bytes.
            # Release frames before staging a second large dataset.
            metadata = manifest_section(current.manifest, "tables")
            reusable = {
                name: (
                    artifact_path(current.path, f"{name}.parquet"),
                    metadata[name],
                )
                for name, table in result.tables.items()
                if name in current.tables
                and current.tables[name].schema == table.schema
                and current.tables[name].equals(table)
            }
            if (
                self.keep_previous
                and previous
                and manifest_section(current.manifest, "publication")["state"]
                in {
                    "failed",
                    "unconfirmed",
                }
            ):
                # Keep the last confirmed baseline through retries.
                latest = previous
            del current
        if self._flat_name is not None:
            self.copy_selection(key, locked=True)
        return self._persist(
            key,
            result,
            wikitext,
            run_id=run_id,
            started_at=order[0],
            target=target,
            latest=latest,
            reusable=reusable,
        )

    def _persist(  # ruff: ignore[too-many-arguments]
        self,
        key: str,
        result: ReportResult,
        wikitext: str,
        *,
        run_id: str,
        started_at: str,
        target: Mapping[str, str],
        latest: object,
        reusable: Mapping[str, tuple[Path, object]],
    ) -> ReportBundle:
        """Install a verified complete bundle before atomic selection.

        Args:
            key: Locked readable report identity.
            result: Complete reusable calculated data.
            wikitext: Exact rendered report text.
            run_id: Original execution identity.
            started_at: Canonical UTC execution start.
            target: Original destination identity.
            latest: Retained predecessor, when present.
            reusable: Validated identical tables in the selected bundle.

        Returns:
            The newly installed validated bundle.
        """
        directory = self.data_path(key, writing=True)
        now = dt.datetime.now(dt.UTC)
        generation = _generation_name(
            directory,
            "g" if self._flat_name else result.family,
            now,
        )
        if flat_root(directory) is not None:
            owner_directory(directory).mkdir(parents=True, exist_ok=True)
        elif self.daily:
            directory.parent.mkdir(parents=True, exist_ok=True)
        else:
            directory.mkdir(parents=True, exist_ok=True)
        self.cache.mkdir(parents=True, exist_ok=True)
        temporary = Path(
            tempfile.mkdtemp(prefix="generation-", dir=self.cache),
        )
        final = (
            directory
            if self.daily
            else self._generation_path(directory, generation)
        )
        try:
            tables: dict[str, object] = {}
            for name, frame in result.tables.items():
                _validate_key(name)
                dataset_activity(
                    "begin",
                    artifact_path(final, f"{name}.parquet"),
                    baseline=artifact_path(
                        self._generation_path(directory, str(latest)),
                        f"{name}.parquet",
                    )
                    if latest
                    else None,
                )
                tables[name] = _stage_report_table(
                    temporary / f"{name}.parquet",
                    frame,
                    reusable.get(name),
                )
            text_path = temporary / "report.wikitext"
            text_path.write_text(wikitext, encoding="utf-8", newline="")
            with text_path.open("rb") as stream:
                os.fsync(stream.fileno())
            manifest = {
                "schema": 1,
                "application_version": project_version(),
                "report_key": key,
                "family": result.family,
                "generation": generation,
                "run_id": run_id,
                "started_at": started_at,
                "generated_at": _timestamp(now),
                "calculated_at": (
                    _timestamp(result.calculated_at)
                    if result.calculated_at is not None
                    else None
                ),
                "target": dict(target),
                "metadata": dict(result.metadata),
                "provenance": dict(result.provenance),
                "calculation": "complete",
                "publication": {
                    "state": "preview" if self.dry else "unattempted",
                    "updated_at": _timestamp(now),
                    "error": None,
                    "confirmed_edits": 0,
                },
                "tables": tables,
                "wikitext": {
                    "file": text_path.name,
                    "sha256": file_sha256(text_path),
                },
            }
            _atomic_json(temporary / "manifest.json", manifest)
            # Validate the generation before exposing its directory.
            self._read_bundle_path(temporary, key, generation)
            sync_directory(temporary)
            if flat_root(final) is not None:
                # Install immutable artifacts before their selector.
                # A failure leaves the old complete generation selected.
                _install_flat_generation(temporary, final)
            else:
                temporary.replace(final)
            if self.daily:
                sync_directory(owner_directory(directory.parent))
                for name in result.tables:
                    dataset_activity(
                        "completed",
                        artifact_path(final, f"{name}.parquet"),
                    )
                return self._read_bundle_path(final, key, generation)
            sync_directory(owner_directory(directory))
            _atomic_json(
                artifact_path(directory, "latest.json"),
                {
                    "schema": 1,
                    "latest": generation,
                    "previous": latest if self.keep_previous else None,
                },
            )
            sync_directory(owner_directory(directory))
        finally:
            if temporary.exists():
                shutil.rmtree(temporary)
        for name in result.tables:
            dataset_activity(
                "completed",
                artifact_path(final, f"{name}.parquet"),
            )
        try:
            self._prune(key, generation, latest)
        except OSError, ValueError, RecursionError, pl.exceptions.PolarsError:
            _LOGGER.warning(
                "Post-publication cleanup deferred for %s.", key, exc_info=True
            )
        return self._read_bundle(key, generation)

    def _prune(self, key: str, generation: str, latest: object) -> None:
        """Remove unselected records after durable selection.

        Args:
            key: Locked readable report identity.
            generation: Newly selected generation.
            latest: Retained predecessor, when present.
        """
        directory = self.data_path(key, writing=True)
        retained = {self._generation_path(directory, generation).name}
        if self.keep_previous and latest is not None:
            retained.add(self._generation_path(directory, str(latest)).name)
        if flat_root(directory) is not None:
            for candidate in artifact_files(directory):
                prefix = flat_path(directory).name + "--"
                rest = candidate.name.removeprefix(prefix)
                identity, separator, _name = rest.partition("--")
                if (
                    separator
                    and _GENERATION.fullmatch(identity)
                    and identity not in retained
                ):
                    if candidate.suffix == ".parquet":
                        remove_table(candidate)
                    else:
                        candidate.unlink()
            return
        for candidate in directory.iterdir():
            if (
                _GENERATION.fullmatch(candidate.name)
                and candidate.name not in retained
                and candidate.is_dir()
                and not candidate.is_symlink()
            ):
                shutil.rmtree(candidate)

    def set_publication(
        self,
        bundle: ReportBundle,
        state: str,
        *,
        error: str | None = None,
        confirmed_edits: int | None = 0,
        locked: bool = False,
    ) -> None:
        """Record an attempted save alongside its calculated data.

        Args:
            bundle: Complete generation returned by ``write``.
            state: Confirmed, failed, or unconfirmed save outcome.
            error: Concise failure diagnostic, when applicable.
            confirmed_edits: Direct saves, or null for delegated work.
            locked: Caller already holds this key's publication lock.

        Raises:
            ValueError: The publication state or stored data is invalid.
        """
        key = str(bundle.manifest["report_key"])
        if not locked:
            with self.locked(key):
                self.set_publication(
                    bundle,
                    state,
                    error=error,
                    confirmed_edits=confirmed_edits,
                    locked=True,
                )
            return
        if state not in _PUBLICATION_STATES:
            message = "Unsupported report publication outcome."
            raise ValueError(message)
        self.data_path(key, writing=True)
        manifest = _read_json(artifact_path(bundle.path, "manifest.json"))
        manifest["publication"] = {
            "state": state,
            "updated_at": _timestamp(dt.datetime.now(dt.UTC)),
            "error": error,
            "confirmed_edits": confirmed_edits,
        }
        _validate_generation_metadata(
            manifest,
            key,
            str(bundle.manifest["generation"]),
        )
        _atomic_json(artifact_path(bundle.path, "manifest.json"), manifest)
        sync_directory(owner_directory(bundle.path))

    def read(
        self,
        key: str,
        *,
        previous: bool = False,
        locked: bool = False,
    ) -> ReportBundle | None:
        """Read a complete bundle with verified schemas and hashes.

        Args:
            key: Stable internal report identity.
            previous: Select the retained predecessor of the latest.
            locked: Caller already holds this store's lock for the key.

        Returns:
            Validated report, or null without a selected generation.
        """
        _validate_report_key(key)
        if not self.has_data(key):
            return None
        with nullcontext() if locked else self.locked(key):
            if self.daily:
                if previous:
                    return None
                path = self.data_path(key)
                manifest = _read_json(artifact_path(path, "manifest.json"))
                return self._read_bundle_path(
                    path,
                    key,
                    str(manifest.get("generation")),
                )
            selection = self._selection(key)
            if selection["latest"] is None:
                return None
            generation = selection["previous" if previous else "latest"]
            return (
                self._read_bundle(key, str(generation)) if generation else None
            )

    def _read_bundle(self, key: str, generation: str) -> ReportBundle:
        """Read the generation selected by a validated identity.

        Args:
            key: Internal report identity.
            generation: Selected generation identity.

        Returns:
            Complete validated report bundle.
        """
        path = self._generation_path(self.data_path(key), generation)
        return self._read_bundle_path(path, key, generation)

    @staticmethod
    def _read_bundle_path(
        path: Path,
        key: str,
        generation: str,
    ) -> ReportBundle:
        """Validate artifact names, hashes, schemas, and save state.

        Args:
            path: Complete or staged generation directory.
            key: Expected internal report identity.
            generation: Expected generation identity.

        Returns:
            Complete report with validated tables and wikitext.

        Raises:
            ValueError: Generation metadata or an artifact is invalid.
        """
        if path.is_symlink() or not owner_directory(path).is_dir():
            message = "Report generation must be a regular directory."
            raise ValueError(message)
        manifest = _read_json(artifact_path(path, "manifest.json"))
        _validate_generation_metadata(manifest, key, generation)
        tables = {}
        for name, metadata in manifest["tables"].items():
            _validate_key(name)
            if (
                not isinstance(metadata, dict)
                or metadata.get("file") != f"{name}.parquet"
            ):
                message = "Invalid report table artifact."
                raise ValueError(message)
            artifact = artifact_path(path, metadata["file"])
            if artifact.is_symlink() or file_sha256(artifact) != metadata.get(
                "sha256",
            ):
                message = "Report table integrity check failed."
                raise ValueError(message)
            with open_table(artifact, MAX_TABLE_BYTES) as stream:
                frame, embedded = read_table(artifact, stream)
            frame = restore_assessment_schema(
                frame,
                metadata.get("schema", {}),
            )
            validate_parquet_metadata(
                embedded,
                frame,
                contract=f"report-table:{name}",
            )
            schema = {
                column: str(dtype) for column, dtype in frame.schema.items()
            }
            if frame.height != metadata.get("rows") or schema != metadata.get(
                "schema",
            ):
                message = "Report table schema or row count does not match."
                raise ValueError(message)
            tables[name] = decode_assessments(frame)
        text_meta = manifest.get("wikitext")
        if (
            not isinstance(text_meta, dict)
            or text_meta.get("file") != "report.wikitext"
        ):
            message = "Invalid report wikitext artifact."
            raise ValueError(message)
        text_path = artifact_path(path, "report.wikitext")
        if text_path.is_symlink() or file_sha256(text_path) != text_meta.get(
            "sha256",
        ):
            message = "Report wikitext integrity check failed."
            raise ValueError(message)
        return ReportBundle(
            path,
            manifest,
            tables,
            text_path.read_text(encoding="utf-8"),
        )
