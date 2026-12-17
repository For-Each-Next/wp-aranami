"""Retain per-article assessment spans and independent scan checkpoints.

Only a finished scan replaces the completed observation read by web
consumers. The collector owns the collection lease during writes.
"""

# File and validation errors propagate through the public storage APIs.
# ruff: file-ignore[docstring-extraneous-exception]

from __future__ import annotations

import datetime as dt
import hashlib
import logging
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, cast

import polars as pl

from data import project_data
from data.articles.storage import DEFAULT_ROOT
from data.paths import storage_path
from data.revisions import RevisionStore
from shared.assessment_profiles import (
    ZHWIKI_WPBS_REFORM,
    video_games_history_grade,
)
from shared.support.cache import ParquetCache
from shared.support.files import atomic_json, encode_json, read_json_object
from shared.support.timestamps import parse_utc_timestamp

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

type AssessmentStatus = Literal[
    "listed",
    "blank",
    "not-listed",
    "hidden",
    "unparseable",
    "gap",
]
type GradeObservation = tuple[dt.datetime, int, str]

_LOG = logging.getLogger(__name__)
_SCHEMA = 1
_MAX_BYTES = 1024 * 1024
_CURSOR_BYTES = 256
_MAX_CLASS_LENGTH = 128
_TRANSITION_FIELDS = 3
_STATE = "state/article-assessment-history"
_CURSOR = f"{_STATE}/grade-cursor.json"
BACKFILL_KEY = ["page_id", "talk_page_id", "talk_revision_id"]
BACKFILL_SCHEMA = {
    **dict.fromkeys(BACKFILL_KEY, pl.Int64),
    "parser_contract": pl.String,
    "charted": pl.Boolean,
    "parser_checked_at": pl.Datetime("us", "UTC"),
    "visibility_version": pl.String,
}
_BACKFILL_PATH = "cache/article-assessment-backfill.parquet"
_BACKFILL_CACHE = ParquetCache(
    schema=BACKFILL_SCHEMA,
    contract="article-assessment-backfill:2",
    max_rows=100_000,
    max_bytes=8 * 1024 * 1024,
)
_STATUSES = {"listed", "blank", "not-listed", "hidden", "unparseable", "gap"}
_FIELDS = {
    "schema",
    "page_id",
    "talk_page_id",
    "checked_head",
    "head_timestamp",
    "observed_at",
    "parser_contract",
    "spans",
}
_OPTIONAL_FIELDS = {"visibility_version", "parsed_at", "source_revisions"}


@dataclass(frozen=True, slots=True)
class AssessmentSpan:
    """Retain one time range with uniform project assessment evidence.

    Attributes:
        started_at: Inclusive UTC start.
        ended_at: Exclusive UTC end.
        raw_class: Raw project class when listed.
        status: Listed, blank effective class, absent banner,
            unavailable content, unparseable class, or a link gap.
        source_revision_id: First exact talk revision for this span.
    """

    started_at: dt.datetime
    ended_at: dt.datetime
    raw_class: str | None
    status: AssessmentStatus
    source_revision_id: int | None = None


@dataclass(frozen=True, slots=True)
class AssessmentHistory:
    """Identify a checked talk history and its observation boundary.

    Attributes:
        page_id: Subject article ID.
        talk_page_id: Exact talk page that supplied the revisions.
        checked_head: Talk revision selected by the source observation.
        head_timestamp: Actual timestamp of that talk revision.
        observed_at: UTC snapshot observation of the selected head.
        parser_contract: Digest of the audited extraction contract.
        spans: Oldest-first spans through the exclusive boundary.
        visibility_version: Revision availability used for the scan.
        parsed_at: Actual time the last source batch completed.
    """

    page_id: int
    talk_page_id: int
    checked_head: int
    head_timestamp: dt.datetime
    observed_at: dt.datetime
    parser_contract: str
    spans: tuple[AssessmentSpan, ...]
    visibility_version: str | None = None
    parsed_at: dt.datetime | None = None


@dataclass(frozen=True, slots=True)
class ScanCheckpoint:
    """Retain a parsed prefix and its exact next predecessor.

    Attributes:
        history: The parsed prefix from the pinned observation head.
        next_revision: Exact next revision to scan.
        anchor_revision: Excluded saved head, or zero for a full scan.
    """

    history: AssessmentHistory
    next_revision: int
    anchor_revision: int


def path_for(runtime: Path, page_id: int) -> Path:
    """Locate one completed artifact without creating files.

    Args:
        runtime: Runtime root for durable facts.
        page_id: Subject article ID.

    Returns:
        Validated runtime path used by the reader and cache identity.

    Raises:
        ValueError: The article ID is invalid.
        OSError: The storage path is unsafe.
    """
    return storage_path(
        runtime,
        str(DEFAULT_ROOT / f"assessment-history--{_article_id(page_id)}.json"),
    )


def _article_id(page_id: int) -> int:
    """Validate the numeric identity used in filenames.

    Returns:
        The positive subject article ID.

    Raises:
        ValueError: The article ID is invalid.
    """
    if type(page_id) is not int or page_id <= 0:
        message = "Assessment history requires a positive article ID."
        raise ValueError(message)
    return page_id


def _checkpoint_path(runtime: Path, page_id: int) -> Path:
    """Separate partial scan metadata from completed evidence.

    Returns:
        The collector's checkpoint path for one subject article ID.
    """
    return storage_path(runtime, f"{_STATE}/{_article_id(page_id)}.json")


def _read(path: Path, max_bytes: int = _MAX_BYTES) -> dict | None:
    """Distinguish absent metadata from invalid saved content.

    Returns:
        The bounded JSON document, or none when the file is absent.

    Raises:
        ValueError: The saved content is invalid or oversized.
    """
    try:
        return read_json_object(path, max_bytes)
    except FileNotFoundError:
        return None
    except RecursionError as error:
        message = "Assessment history JSON is too deeply nested."
        raise ValueError(message) from error


def _valid_state(span: AssessmentSpan) -> bool:
    """Check which spans can carry a raw class.

    Returns:
        Whether status and raw class agree.
    """
    if not isinstance(span.status, str):
        return False
    if span.source_revision_id is not None and (
        type(span.source_revision_id) is not int
        or span.source_revision_id <= 0
        or span.status == "gap"
    ):
        return False
    if span.status == "listed":
        raw = span.raw_class
        return (
            isinstance(raw, str)
            and 0 < len(raw) <= _MAX_CLASS_LENGTH
            and raw.isprintable()
        )
    return span.status in _STATUSES and span.raw_class is None


def _validate(history: AssessmentHistory, page_id: int) -> None:
    """Reject changed identities, unsupported values and invalid ranges.

    Raises:
        ValueError: The history violates the saved observation contract.
    """
    identities = (history.page_id, history.talk_page_id, history.checked_head)
    if (
        history.page_id != page_id
        or any(type(value) is not int or value <= 0 for value in identities)
        or history.page_id == history.talk_page_id
        or not isinstance(history.parser_contract, str)
        or re.fullmatch(r"[0-9a-f]{64}", history.parser_contract) is None
    ):
        message = "Invalid article assessment history identity."
        raise ValueError(message)
    version = history.visibility_version
    if version is not None and (
        not isinstance(version, str)
        or re.fullmatch(r"[0-9a-f]{32}", version) is None
    ):
        message = "Invalid article assessment visibility version."
        raise ValueError(message)
    if (
        history.parsed_at is not None
        and history.parsed_at.utcoffset() != dt.timedelta(0)
    ):
        message = "Assessment processing time requires UTC."
        raise ValueError(message)
    if (
        history.head_timestamp.utcoffset() != dt.timedelta(0)
        or history.observed_at.utcoffset() != dt.timedelta(0)
        or not history.spans
        or not history.spans[-1].started_at
        <= history.head_timestamp
        <= history.observed_at
        or history.spans[-1].ended_at != history.observed_at
    ):
        message = "Invalid article assessment history observation boundary."
        raise ValueError(message)
    previous = None
    for span in history.spans:
        if (
            not _valid_state(span)
            or (span.source_revision_id or 0) > history.checked_head
            or span.started_at.utcoffset() != dt.timedelta(0)
            or span.ended_at.utcoffset() != dt.timedelta(0)
            or span.started_at > span.ended_at
        ):
            message = "Invalid article assessment span."
            raise ValueError(message)
        if previous is not None and (
            previous.ended_at != span.started_at
            or previous.started_at == previous.ended_at
            or (previous.status, previous.raw_class)
            == (span.status, span.raw_class)
        ):
            message = "Discontinuous article assessment span."
            raise ValueError(message)
        previous = span


def _history(value: dict, page_id: int) -> AssessmentHistory:
    """Decode compact transitions into a validated immutable history.

    Returns:
        One bounded history including explicit range endpoints.

    Raises:
        ValueError: The stored identity, schema or coverage is invalid.
    """
    if "source_revisions" in value or "sha256" in value:
        digest = value.pop("sha256", None)
        if hashlib.sha256(encode_json(value)).hexdigest() != digest:
            message = "Invalid article assessment history digest."
            raise ValueError(message)
    if (
        value.keys() - _OPTIONAL_FIELDS != _FIELDS
        or type(value["schema"]) is not int
        or value["schema"] != _SCHEMA
        or not isinstance(value["spans"], list)
    ):
        message = "Invalid article assessment history schema."
        raise ValueError(message)
    observed_at = parse_utc_timestamp(value["observed_at"])
    head_timestamp = parse_utc_timestamp(value["head_timestamp"])
    parsed_at = parse_utc_timestamp(value.get("parsed_at"))
    if (
        observed_at is None
        or head_timestamp is None
        or ("parsed_at" in value and parsed_at is None)
    ):
        message = "Assessment history requires UTC source timestamps."
        raise ValueError(message)
    spans = []
    end = observed_at
    sources = value.get("source_revisions", [None] * len(value["spans"]))
    if not isinstance(sources, list) or len(sources) != len(value["spans"]):
        message = "Invalid article assessment source revisions."
        raise ValueError(message)
    for row, source in zip(
        reversed(value["spans"]),
        reversed(sources),
        strict=True,
    ):
        if not isinstance(row, list) or len(row) != _TRANSITION_FIELDS:
            message = "Invalid article assessment transition."
            raise ValueError(message)
        started_at = parse_utc_timestamp(row[0])
        if started_at is None:
            message = "Assessment transitions require UTC timestamps."
            raise ValueError(message)
        # The assembled record is checked by _validate before use.
        spans.append(
            AssessmentSpan(
                started_at,
                end,
                cast("str | None", row[1]),
                cast("AssessmentStatus", row[2]),
                cast("int | None", source),
            )
        )
        end = started_at
    history = AssessmentHistory(
        value["page_id"],
        value["talk_page_id"],
        value["checked_head"],
        head_timestamp,
        observed_at,
        value["parser_contract"],
        tuple(reversed(spans)),
        visibility_version=value.get("visibility_version"),
        parsed_at=parsed_at,
    )
    _validate(history, page_id)
    return history


def _record(history: AssessmentHistory) -> dict:
    """Serialize the validated checked observation.

    Returns:
        The compact JSON record with implicit range ends.
    """
    _validate(history, history.page_id)
    record = {
        "schema": _SCHEMA,
        "page_id": history.page_id,
        "talk_page_id": history.talk_page_id,
        "checked_head": history.checked_head,
        "head_timestamp": history.head_timestamp.isoformat(),
        "observed_at": history.observed_at.isoformat(),
        "parser_contract": history.parser_contract,
        "source_revisions": [
            span.source_revision_id for span in history.spans
        ],
        "spans": [
            [span.started_at.isoformat(), span.raw_class, span.status]
            for span in history.spans
        ],
    }
    if history.visibility_version is not None:
        record["visibility_version"] = history.visibility_version
    if history.parsed_at is not None:
        record["parsed_at"] = history.parsed_at.isoformat()
    record["sha256"] = hashlib.sha256(encode_json(record)).hexdigest()
    return record


def load(runtime: Path, page_id: int) -> AssessmentHistory | None:
    """Read the last complete assessment history for one article.

    Args:
        runtime: Runtime root for durable facts.
        page_id: Subject article ID.

    Returns:
        Validated saved spans, or none before the first complete scan.

    Raises:
        ValueError: Saved content or the article ID is invalid.
        OSError: The artifact is unreadable or unsafe.
    """
    value = _read(path_for(runtime, page_id))
    return _history(value, page_id) if value is not None else None


def load_current(
    runtime: Path,
    page_id: int,
    *,
    visibility_versions: Mapping[int, str] | None = None,
) -> AssessmentHistory | None:
    """Read spans supported by the current revision inventory.

    Args:
        runtime: Runtime root for durable facts.
        page_id: Subject article ID.
        visibility_versions: Validated talk visibility for a bulk read.

    Returns:
        Existing complete spans, or none while affected facts rebuild.
    """
    history = load(runtime, page_id)
    if history is None:
        return None
    if visibility_versions is None:
        visibility_versions = dict(
            RevisionStore
            .for_wiki(runtime, "zhwiki")
            .talk_visibility_versions()
            .iter_rows(),
        )
    current = visibility_versions.get(history.talk_page_id)
    return history if current == history.visibility_version else None


def grade_observations(
    runtime: Path,
    talks: Mapping[int, int],
    through: dt.datetime,
) -> dict[int, list[GradeObservation]]:
    """Read retained effective grades for matching subject and talk IDs.

    Returns:
        Captured UTC times, exact talk heads and grades. Repeated
        observations of the same grade and talk head share one point.
    """
    if not talks:
        return {}
    subject_talks = pl.DataFrame(
        list(talks.items()),
        schema={"page_id": pl.Int64, "talk_page_id": pl.Int64},
        orient="row",
    )
    observations: dict[int, list[GradeObservation]] = {}
    for day in project_data.snapshot_dates(
        "zhwiki", "电子游戏", through.date(), runtime
    ):
        if day < ZHWIKI_WPBS_REFORM.date():
            continue
        try:
            snapshot = project_data.read_snapshot(
                "zhwiki", "电子游戏", day, runtime=runtime
            )
        except OSError, ValueError:
            _LOG.warning(
                "Cannot read automatic assessment observations for %s.",
                day,
                exc_info=True,
            )
            continue
        if snapshot is None:
            continue
        captured_at = parse_utc_timestamp(snapshot.manifest["calculated_at"])
        if captured_at is None or not (
            ZHWIKI_WPBS_REFORM <= captured_at <= through
        ):
            continue
        grades = (
            snapshot
            .tables["members"]
            .join(subject_talks, on=["page_id", "talk_page_id"], how="semi")
            .filter(
                (pl.col("page_namespace") == 0)
                & (pl.col("page_is_redirect") == 0)
                & (pl.col("rev_id") > 0)
                & (pl.col("talk_page_rev") > 0),
            )
            .select(
                "page_id",
                "talk_page_rev",
                video_games_history_grade().alias("grade"),
            )
            .drop_nulls("grade")
        )
        for page, head, grade in grades.iter_rows():
            points = observations.setdefault(page, [])
            if not points or points[-1][1:] != (head, grade):
                points.append((captured_at, head, grade))
    return observations


def _valid_checkpoint(checkpoint: ScanCheckpoint) -> bool:
    """Check unfinished scan bounds.

    Returns:
        Whether the cursor lies between its head and excluded anchor.
    """
    return (
        type(checkpoint.anchor_revision) is int
        and type(checkpoint.next_revision) is int
        and 0
        <= checkpoint.anchor_revision
        < checkpoint.next_revision
        < checkpoint.history.checked_head
    )


def load_checkpoint(runtime: Path, page_id: int) -> ScanCheckpoint | None:
    """Read the collector's validated exact resume position.

    Args:
        runtime: Runtime root for durable facts.
        page_id: Subject article ID.

    Returns:
        The parsed prefix, or none before any partial progress.

    Raises:
        ValueError: The checkpoint is malformed or has inconsistent IDs.
        OSError: The checkpoint is unreadable or unsafe.
    """
    value = _read(_checkpoint_path(runtime, page_id))
    if value is None:
        return None
    digest = value.pop("sha256", None)
    if digest != hashlib.sha256(encode_json(value)).hexdigest():
        message = "Invalid article assessment checkpoint digest."
        raise ValueError(message)
    if value.keys() != {
        "history",
        "next_revision",
        "anchor_revision",
    } or not isinstance(value["history"], dict):
        message = "Invalid article assessment checkpoint schema."
        raise ValueError(message)
    checkpoint = ScanCheckpoint(
        _history(value["history"], page_id),
        value["next_revision"],
        value["anchor_revision"],
    )
    if not _valid_checkpoint(checkpoint):
        message = "Invalid article assessment checkpoint boundary."
        raise ValueError(message)
    return checkpoint


def _write(path: Path, value: dict, max_bytes: int = _MAX_BYTES) -> None:
    """Create the owner directory and flush an atomic replacement."""
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_json(path, value, max_bytes=max_bytes)


def save_checkpoint(runtime: Path, checkpoint: ScanCheckpoint) -> None:
    """Save unfinished progress under the caller's collection lease.

    Args:
        runtime: Runtime root for durable facts.
        checkpoint: The parsed prefix and exact next revision.

    Raises:
        ValueError: The checkpoint is invalid or oversized.
        OSError: Atomic persistence failed.
    """
    if not _valid_checkpoint(checkpoint):
        message = "Invalid article assessment checkpoint boundary."
        raise ValueError(message)
    payload = {
        "history": _record(checkpoint.history),
        "next_revision": checkpoint.next_revision,
        "anchor_revision": checkpoint.anchor_revision,
    }
    _write(
        _checkpoint_path(runtime, checkpoint.history.page_id),
        {
            **payload,
            "sha256": hashlib.sha256(encode_json(payload)).hexdigest(),
        },
    )


def commit(runtime: Path, history: AssessmentHistory) -> None:
    """Select finished coverage under the caller's collection lease.

    Args:
        runtime: Runtime root for durable facts.
        history: The finished observation, after stale-source checks.

    Raises:
        ValueError: The complete coverage is invalid or oversized.
        OSError: Atomic persistence failed.
    """
    checkpoint = _checkpoint_path(runtime, history.page_id)
    _write(path_for(runtime, history.page_id), _record(history))
    checkpoint.unlink(missing_ok=True)


def read_cursor(runtime: Path) -> int:
    """Read the last article ID in the assessment-history rotation.

    Args:
        runtime: Runtime root for collector state.

    Returns:
        The saved scheduling cursor, or zero before the first pass.

    Raises:
        ValueError: The cursor record is invalid.
    """
    path = storage_path(runtime, _CURSOR)
    value = _read(path, max_bytes=_CURSOR_BYTES)
    if value is None:
        return 0
    cursor = value.get("page_id")
    if value.keys() != {"page_id"} or type(cursor) is not int or cursor <= 0:
        message = "Invalid article assessment scheduling cursor."
        raise ValueError(message)
    return cursor


def write_cursor(runtime: Path, page_id: int) -> None:
    """Advance the assessment-history cursor under the collection lease.

    Args:
        runtime: Runtime root for collector state.
        page_id: Last considered subject article ID.
    """
    path = storage_path(runtime, _CURSOR)
    _write(path, {"page_id": _article_id(page_id)}, max_bytes=_CURSOR_BYTES)


def load_backfill(runtime: Path) -> pl.DataFrame:
    """Read the assessment-history backfill's exact checked talk heads.

    Args:
        runtime: Runtime directory containing the disposable index.

    Returns:
        Checked heads, their verified parser scope and chart coverage.
        Saved histories and source checks can rebuild a missing index.
    """
    checked = _BACKFILL_CACHE.read(storage_path(runtime, _BACKFILL_PATH))
    if checked.is_empty():
        return checked
    versions = RevisionStore.for_wiki(
        runtime,
        "zhwiki",
    ).talk_visibility_versions()
    return (
        checked
        .drop_nulls(
            subset=[
                name
                for name in BACKFILL_SCHEMA
                if name != "visibility_version"
            ],
        )
        .filter(
            pl.all_horizontal(pl.col(*BACKFILL_KEY) > 0)
            & (pl.col("page_id") != pl.col("talk_page_id"))
            & pl.col("parser_contract").str.contains(r"^[0-9a-f]{64}$"),
        )
        .unique(subset="page_id", keep="none")
        .join(
            versions.rename({"visibility_version": "_current_visibility"}),
            on="talk_page_id",
            how="left",
            validate="m:1",
        )
        .filter(
            pl.col("visibility_version").eq_missing(
                pl.col("_current_visibility"),
            ),
        )
        .drop("_current_visibility")
    )


def save_backfill(runtime: Path, checked: pl.DataFrame) -> None:
    """Checkpoint completed checks under the collection lease.

    Args:
        runtime: Runtime directory containing the disposable index.
        checked: Current exact heads with their verified parser scope.

    Raises:
        OSError: The destination is unsafe or cannot be replaced.
        ValueError: The table does not meet the storage contract.
    """
    _BACKFILL_CACHE.write(storage_path(runtime, _BACKFILL_PATH), checked)
