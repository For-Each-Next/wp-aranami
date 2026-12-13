"""Publish a wiki's quarter-hour Replica observation as one selection.

Each selection binds the query completion time to verified immutable
tables. Identical tables can be shared across quarters. Keep the prior
quarter and the first observation of the current UTC day for readers
and daily work. Readers never acquire a source lease or invoke a client.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import logging
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

import polars as pl

from data.paths import storage_path
from shared.config import PROJECT_DATA_SCOPES
from shared.project_base import (
    MAX_BASE_ROWS,
    MAX_EXTRA_CATEGORIES,
    TABLE_SCHEMAS,
    ProjectBase,
    select_members,
)
from shared.support.cache import FileReadCache
from shared.support.files import (
    atomic_writer,
    encode_json,
    exclusive_file_lock,
    file_sha256,
    read_json_object,
)
from shared.support.parquet import parquet_metadata, validate_parquet_metadata
from shared.support.parquet_tables import (
    install_table,
    read_table,
    stage_table,
)
from shared.support.timestamps import parse_utc_timestamp
from shared.toolforge.state import article_data_cycle

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import BinaryIO

_LOGGER = logging.getLogger(__name__)
_VERSION = 1
_MAX_SELECTOR = 16 * 1024
_MAX_BYTES = 128 * 1024 * 1024
_DIGEST = re.compile(r"[a-f0-9]{64}")
_TABLES = FileReadCache[pl.DataFrame](
    max_bytes=32 * 1024 * 1024,
    size=lambda frame: int(frame.estimated_size()),
)
_INVALID = "Invalid project base selector."


@dataclass(frozen=True, slots=True)
class _Generation:
    """Bind immutable table digests to one UTC source observation."""

    cycle: dt.datetime
    observed_at: dt.datetime
    tables: dict[str, str]
    extra_categories: tuple[str, ...]


def _quarter(cycle: dt.datetime) -> dt.datetime:
    if cycle.utcoffset() is None:
        message = "A project observation requires an aware cycle."
        raise ValueError(message)
    return article_data_cycle(cycle)


def selector_path(
    wiki: str,
    *,
    runtime: Path | None = None,
    dry: bool = False,
) -> Path:
    """Locate the atomic selector without touching the source.

    Returns:
        A private selector path for this wiki and execution mode.

    Raises:
        ValueError: The database is outside configured project scopes.
    """
    if not any(f"{lang}wiki" == wiki for lang, _ in PROJECT_DATA_SCOPES):
        message = "Unknown Wikipedia database."
        raise ValueError(message)
    name = f"data/project-base/{wiki}/latest.json"
    return storage_path(
        runtime or Path.cwd(), f"dry-run/{name}" if dry else name
    )


def _decode(value: dict) -> _Generation:
    cycle = parse_utc_timestamp(value["cycle"])
    completed = parse_utc_timestamp(value["observed_at"])
    tables = value["tables"]
    categories = value["extra_categories"]
    if (
        cycle is None
        or cycle != _quarter(cycle)
        or completed is None
        or completed < cycle
        or completed.date() != cycle.date()
    ):
        raise ValueError(_INVALID)
    if (
        not isinstance(tables, dict)
        or tables.keys() != TABLE_SCHEMAS.keys()
        or not all(_DIGEST.fullmatch(item) for item in tables.values())
    ):
        raise ValueError(_INVALID)
    if (
        not isinstance(categories, list)
        or len(categories) > MAX_EXTRA_CATEGORIES
        or not all(isinstance(name, str) and name for name in categories)
    ):
        raise ValueError(_INVALID)
    return _Generation(cycle, completed, tables, tuple(categories))


def _check_selector(data: dict, wiki: str) -> dict[str, _Generation]:
    digest = data.pop("sha256")
    if (
        digest != hashlib.sha256(encode_json(data)).hexdigest()
        or data["schema"] != _VERSION
        or data["wiki"] != wiki
    ):
        raise ValueError(_INVALID)
    selected = {
        name: _decode(value) for name, value in data["selection"].items()
    }
    latest, daily = selected["latest"], selected["daily"]
    if (
        daily.cycle.date() != latest.cycle.date()
        or daily.cycle > latest.cycle
        or (
            "previous" in selected
            and selected["previous"].cycle >= latest.cycle
        )
    ):
        raise ValueError(_INVALID)
    return selected


def _selection(path: Path) -> dict[str, _Generation]:
    try:
        data = read_json_object(path, _MAX_SELECTOR)
        return _check_selector(data, path.parent.name)
    except FileNotFoundError:
        return {}
    except (KeyError, TypeError, AttributeError, RecursionError) as exc:
        raise ValueError(_INVALID) from exc


def _select(
    path: Path,
    cycle: dt.datetime | None,
    *,
    daily: bool,
    previous: bool = False,
) -> _Generation | None:
    selected = _selection(path)
    if previous:
        if daily or cycle is not None:
            message = "Previous selection requires an unpinned cycle."
            raise ValueError(message)
        return selected.get("previous")
    if cycle is None:
        return selected.get("daily" if daily else "latest")
    slot = _quarter(cycle)
    if daily:
        first = selected.get("daily")
        return first if first and first.cycle.date() == slot.date() else None
    return next(
        (entry for entry in selected.values() if entry.cycle == slot), None
    )


def observed_at(
    wiki: str,
    *,
    cycle: dt.datetime | None = None,
    runtime: Path | None = None,
    dry: bool = False,
    daily: bool = False,
) -> dt.datetime | None:
    """Read only the source clock from the bounded selection.

    Returns:
        SQL completion in UTC, or none if the cycle is unavailable.
    """
    path = selector_path(wiki, runtime=runtime, dry=dry)
    entry = _select(path, cycle, daily=daily)
    return entry.observed_at if entry else None


def _validate_members(wiki: str, frame: pl.DataFrame) -> None:
    required = {
        project
        for lang, project in PROJECT_DATA_SCOPES
        if f"{lang}wiki" == wiki
    }
    if (
        not required.issubset(frame["membership_project"].unique().to_list())
        or frame.select(
            pl.struct("membership_project", "page_id").is_duplicated().any(),
        ).item()
        or frame.filter(
            pl.any_horizontal(
                pl.col(
                    "page_id",
                    "membership_project",
                    "page_namespace",
                    "page_title",
                    "page_revision",
                ).is_null(),
            )
            | (pl.col("page_id") <= 0)
            | (pl.col("page_revision") <= 0)
            | (pl.col("page_namespace") < 0)
            | (pl.col("page_title").str.len_bytes() == 0)
            | (
                pl.col("talk_page_id").is_null()
                != pl.col("talk_revision").is_null()
            )
            | (pl.col("talk_revision") <= 0)
            | (pl.col("talk_page_id") <= 0)
        ).height
    ):
        message = "Incomplete or conflicting project identities."
        raise ValueError(message)
    for prefix in ("page", "talk"):
        flags = pl.col(f"{prefix}_deleted")
        if frame.filter(
            (flags.is_null() | ((flags & 4) != 0))
            & (
                pl.col(f"{prefix}_user").is_not_null()
                | pl.col(f"{prefix}_user_id").is_not_null()
            )
        ).height:
            message = "Unavailable revision authors must remain unknown."
            raise ValueError(message)


def _validate(wiki: str, name: str, frame: pl.DataFrame) -> None:
    if (
        frame.schema != pl.Schema(TABLE_SCHEMAS[name])
        or frame.height > MAX_BASE_ROWS
        or frame.estimated_size() > _MAX_BYTES * 2
    ):
        message = f"Invalid project base schema or size for {name}."
        raise ValueError(message)
    if name == "members":
        _validate_members(wiki, frame)


def _contract(directory: Path, name: str) -> str:
    return f"project-base:{_VERSION}:{directory.name}:{name}"


def _read_table(directory: Path, name: str, digest: str) -> pl.DataFrame:
    path = directory / f"{name}-{digest}.parquet"

    def decode(stream: BinaryIO) -> pl.DataFrame:
        checksum = hashlib.sha256()
        while block := stream.read(1024 * 1024):
            checksum.update(block)
        if checksum.hexdigest() != digest:
            message = f"Invalid project base checksum for {name}."
            raise ValueError(message)
        stream.seek(0)
        frame, metadata = read_table(
            path, stream, max_rows=MAX_BASE_ROWS, max_bytes=_MAX_BYTES
        )
        validate_parquet_metadata(
            metadata,
            frame,
            contract=_contract(directory, name),
            allow_legacy=False,
        )
        _validate(directory.name, name, frame)
        return frame

    return _TABLES.read(path, _MAX_BYTES, (digest,), decode).clone()


def _load(path: Path, entry: _Generation) -> ProjectBase:
    return ProjectBase(
        observed_at=entry.observed_at,
        extra_categories=entry.extra_categories,
        **{
            name: _read_table(path.parent, name, digest)
            for name, digest in entry.tables.items()
        },
    )


def read(
    wiki: str,
    *,
    cycle: dt.datetime | None = None,
    runtime: Path | None = None,
    dry: bool = False,
    daily: bool = False,
) -> ProjectBase | None:
    """Load a complete selection, optionally the first of its UTC day.

    Returns:
        The selected query or none when its quarter is unavailable.
    """
    path = selector_path(wiki, runtime=runtime, dry=dry)
    entry = _select(path, cycle, daily=daily)
    return _load(path, entry) if entry else None


def observed_table(  # ruff: ignore[too-many-arguments] - Explicit selection controls.
    wiki: str,
    name: str,
    *,
    cycle: dt.datetime | None = None,
    runtime: Path | None = None,
    dry: bool = False,
    daily: bool = False,
    previous: bool = False,
) -> tuple[dt.datetime, pl.DataFrame] | None:
    """Read one table and its clock without loading unrelated data.

    Select the immediate predecessor with previous=True. Leave cycle
    unset in this mode so a skipped quarter does not break comparisons.

    Returns:
        SQL completion and a detached frame from the same selection,
        or none if the selected quarter is unavailable.
    """
    path = selector_path(wiki, runtime=runtime, dry=dry)
    entry = _select(path, cycle, daily=daily, previous=previous)
    if entry is None:
        return None
    return entry.observed_at, _read_table(
        path.parent, name, entry.tables[name]
    )


def table(  # ruff: ignore[too-many-arguments] - Explicit selection controls.
    wiki: str,
    name: str,
    *,
    cycle: dt.datetime | None = None,
    runtime: Path | None = None,
    dry: bool = False,
    daily: bool = False,
    previous: bool = False,
) -> pl.DataFrame:
    """Read just one table from the selected Replica statement.

    Returns:
        An independently mutable view of a verified saved frame.

    Raises:
        FileNotFoundError: The specified cycle is not retained.
    """
    selected = observed_table(
        wiki,
        name,
        cycle=cycle,
        runtime=runtime,
        dry=dry,
        daily=daily,
        previous=previous,
    )
    if selected is None:
        raise FileNotFoundError(selector_path(wiki, runtime=runtime, dry=dry))
    return selected[1]


def project_members(  # ruff: ignore[too-many-arguments] - Same selection as table.
    wiki: str,
    project: str,
    *,
    cycle: dt.datetime | None = None,
    runtime: Path | None = None,
    dry: bool = False,
    daily: bool = False,
    previous: bool = False,
) -> tuple[dt.datetime, pl.DataFrame] | None:
    """Read a project's membership and clock from one selector.

    Returns:
        The query completion and native membership including canonical
        taskforce lists, or none when the generation is unavailable.
    """
    selected = observed_table(
        wiki,
        "members",
        cycle=cycle,
        runtime=runtime,
        dry=dry,
        daily=daily,
        previous=previous,
    )
    if selected is None:
        return None
    return selected[0], select_members(selected[1], wiki, project)


def members(  # ruff: ignore[too-many-arguments] - Same selection as table.
    wiki: str,
    project: str,
    *,
    cycle: dt.datetime | None = None,
    runtime: Path | None = None,
    dry: bool = False,
    daily: bool = False,
    previous: bool = False,
) -> pl.DataFrame:
    """Read one project's subjects with assessments and talk revisions.

    Returns:
        Native membership including canonical taskforce lists.

    Raises:
        FileNotFoundError: The specified cycle is not retained.
    """
    selected = project_members(
        wiki,
        project,
        cycle=cycle,
        runtime=runtime,
        dry=dry,
        daily=daily,
        previous=previous,
    )
    if selected is None:
        raise FileNotFoundError(selector_path(wiki, runtime=runtime, dry=dry))
    return selected[1]


def _intact(path: Path, entry: _Generation) -> bool:
    """Check for disappeared or modified files before retaining a set.

    Each immutable file predates the atomic selector. Recheck the full
    checksum only when that ordering no longer holds.

    Returns:
        Whether all selected artifacts can still be retained.
    """
    try:
        published = path.stat().st_mtime_ns
        for name, digest in entry.tables.items():
            table_path = path.parent / f"{name}-{digest}.parquet"
            if table_path.lstat().st_mtime_ns >= published:
                _read_table(path.parent, name, digest)
    except FileNotFoundError, ValueError, pl.exceptions.PolarsError:
        return False
    return True


def needs_daily(
    wiki: str,
    cycle: dt.datetime,
    *,
    runtime: Path | None = None,
    dry: bool = False,
) -> bool:
    """Determine whether to include daily rows during acquisition.

    Call from the locked loader. Replacing a damaged first observation
    still requires the daily rows.

    Returns:
        True for the first load of the UTC day or its repair.
    """
    path = selector_path(wiki, runtime=runtime, dry=dry)
    try:
        entry = _select(path, cycle, daily=True)
    except ValueError:
        return True
    return (
        entry is None
        or entry.cycle == _quarter(cycle)
        or not _intact(path, entry)
    )


def _persist(
    directory: Path,
    name: str,
    frame: pl.DataFrame,
    latest: _Generation | None,
) -> str:
    _validate(directory.name, name, frame)
    if latest:
        digest = latest.tables[name]
        try:
            if _read_table(directory, name, digest).equals(frame):
                return digest
        except ValueError, FileNotFoundError, pl.exceptions.PolarsError:
            _LOGGER.warning("Replacing damaged project table %s.", name)
    target = directory / f"{name}.parquet"
    metadata = parquet_metadata(frame, contract=_contract(directory, name))
    with stage_table(
        target, frame, metadata, max_bytes=_MAX_BYTES, staging=directory
    ) as staged:
        digest = file_sha256(staged)
        install_table(staged, directory / f"{name}-{digest}.parquet")
    return digest


def _redact(
    saved: pl.DataFrame,
    current: pl.DataFrame,
) -> pl.DataFrame:
    """Withdraw editor evidence when its visibility cannot be confirmed.

    A disappeared page or suppressed head can no longer establish a
    public author. Preserve the original membership, assessments and
    revision IDs and flags for subsequent change detection.

    Returns:
        The original rows if unaffected, or a redacted replacement.
    """
    for prefix, key in (("page", "page_id"), ("talk", "talk_page_id")):
        hidden = f"{prefix}_deleted"
        revision = f"{prefix}_revision"
        user = f"{prefix}_user"
        blocked = current.filter(
            pl.col(hidden).is_null() | ((pl.col(hidden) & 4) != 0),
        )[revision].drop_nulls()
        affected = (
            pl.col(revision).is_in(blocked.implode())
            | ~pl.col(key).is_in(current[key].implode())
        ) & (pl.col(user).is_not_null() | pl.col(f"{user}_id").is_not_null())
        if saved.select(affected.any()).item():
            saved = saved.with_columns(
                pl
                .when(affected)
                .then(None)
                .otherwise(pl.col(name))
                .alias(name)
                for name in (user, f"{user}_id")
            )
    return saved


def _restrict_retained(
    directory: Path,
    retained: dict[str, _Generation],
    current: pl.DataFrame,
) -> None:
    """Apply current editor restrictions to retained memberships."""
    latest = retained["latest"].tables["members"]
    replaced = {latest: latest}
    for key, entry in retained.items():
        digest = entry.tables["members"]
        if digest not in replaced:
            original = _read_table(directory, "members", digest)
            masked = _redact(original, current)
            replaced[digest] = (
                digest
                if masked is original
                else _persist(directory, "members", masked, None)
            )
        if replaced[digest] != digest:
            retained[key] = replace(
                entry,
                tables={**entry.tables, "members": replaced[digest]},
            )


def _publish(path: Path, selected: dict[str, _Generation]) -> None:
    data = {
        "schema": _VERSION,
        "wiki": path.parent.name,
        "selection": {
            name: {
                "tables": entry.tables,
                "cycle": entry.cycle.isoformat(),
                "observed_at": entry.observed_at.isoformat(),
                "extra_categories": list(entry.extra_categories),
            }
            for name, entry in selected.items()
        },
    }
    data["sha256"] = hashlib.sha256(encode_json(data)).hexdigest()
    payload = encode_json(data)
    if len(payload) > _MAX_SELECTOR:
        raise ValueError(_INVALID)
    with atomic_writer(path) as stream:
        stream.write(payload)


def _prune(directory: Path, selected: dict[str, _Generation]) -> int:
    """Retire unreferenced tables after atomic selection.

    Returns:
        The bytes occupied by distinct retained Parquet files.
    """
    kept = {
        f"{name}-{digest}.parquet"
        for entry in selected.values()
        for name, digest in entry.tables.items()
    }
    size = 0
    for path in directory.glob("*.parquet"):
        name, _, digest = path.stem.rpartition("-")
        if path.name in kept:
            size += path.lstat().st_size
        elif name in TABLE_SCHEMAS and _DIGEST.fullmatch(digest):
            path.unlink(missing_ok=True)
    return size


def _retain(
    path: Path,
    selected: dict[str, _Generation],
    current: _Generation,
) -> dict[str, _Generation]:
    prior = selected.get("latest")
    if prior and prior.cycle == current.cycle:
        prior = selected.get("previous")
    daily = selected.get("daily")
    retained = {"latest": current, "daily": current}
    if prior and _intact(path, prior):
        retained["previous"] = prior
    if (
        daily
        and daily.cycle.date() == current.cycle.date()
        and daily.cycle != current.cycle
        and _intact(path, daily)
    ):
        retained["daily"] = daily
    return retained


def capture(
    wiki: str,
    cycle: dt.datetime,
    load: Callable[[], ProjectBase],
    *,
    runtime: Path | None = None,
    dry: bool = False,
) -> ProjectBase:
    """Commit one complete observation per wiki and UTC quarter.

    Serialize contenders and validate the selected result before asking
    the owner to acquire new rows. The selector remains unchanged when
    the loader or a table write fails.

    Returns:
        The exact selected result, including its SQL completion clock.

    Raises:
        ValueError: A stale or invalid observation cannot be committed.
    """
    path = selector_path(wiki, runtime=runtime, dry=dry)
    path.parent.mkdir(parents=True, exist_ok=True)
    slot = _quarter(cycle)
    with exclusive_file_lock(path.with_name(".capture.lock")):
        try:
            selected = _selection(path)
        except ValueError:
            _LOGGER.warning(
                "Rebuilding damaged project selector for %s.", wiki
            )
            selected = {}
        latest = selected.get("latest")
        if latest and slot < latest.cycle:
            message = "Project capture cannot move backwards."
            raise ValueError(message)
        if latest and slot == latest.cycle:
            try:
                return _load(path, latest)
            except ValueError, FileNotFoundError, pl.exceptions.PolarsError:
                _LOGGER.warning(
                    "Repairing damaged base observation for %s.", wiki
                )
        result = load()
        completed = result.observed_at
        if (
            completed.utcoffset() is None
            or completed < slot
            or completed.astimezone(dt.UTC).date() != slot.date()
            or (latest and completed < latest.observed_at)
        ):
            message = "Invalid Replica query completion timestamp."
            raise ValueError(message)
        tables = {
            name: _persist(path.parent, name, getattr(result, name), latest)
            for name in TABLE_SCHEMAS
        }
        current = _Generation(
            slot, completed.astimezone(dt.UTC), tables, result.extra_categories
        )
        retained = _retain(path, selected, current)
        _restrict_retained(path.parent, retained, result.members)
        _publish(path, retained)
        size = _prune(path.parent, retained)
        reused = len(tables.items() & latest.tables.items()) if latest else 0
        _LOGGER.info(
            "%s project base %s reused %d of %d tables, %d retained bytes.",
            wiki,
            completed.isoformat(),
            reused,
            len(tables),
            size,
        )
        return result
