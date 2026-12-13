"""Persist Chinese project checks and bounded display coverage.

A check records only a decision about an exact public source revision.
Retain only dependencies used by the latest pass. Each display cursor
belongs to the article cohort, display window and parser that produced
the corresponding durable article-history rows.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import polars as pl

from shared.support.parquet import (
    frame_digest,
    parquet_metadata,
    validate_parquet_metadata,
)
from shared.support.parquet_tables import (
    install_table,
    open_table,
    read_table,
    stage_table,
)

if TYPE_CHECKING:
    from pathlib import Path

_LOGGER = logging.getLogger(__name__)
_CONTRACT = "zhwiki:电子游戏:consistency-checks:1"
_MAX_BYTES = 32 * 1024 * 1024
_MAX_ROWS = 250_000
_SCHEMA = {
    "page_id": pl.Int64,
    "revision_id": pl.Int64,
    "dependencies": pl.String,
    "matched": pl.Boolean,
}
type Key = tuple[int, int, str]


def signature(*values: object) -> str:
    """Fingerprint the rule, its parser version and dynamic inputs.

    Returns:
        Deterministic dependency identity for the Chinese project.
    """
    text = json.dumps(values, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()


@dataclass(slots=True)
class RevisionChecks:
    """Accumulate decisions for the active, visible revision set."""

    previous: dict[Key, bool] = field(default_factory=dict)
    current: dict[Key, bool] = field(default_factory=dict)
    coverage: dict[str, dt.date] = field(default_factory=dict)
    saved_digest: str | None = None

    def known(self, key: Key) -> bool | None:
        """Reuse an exact source check and keep its dependency live.

        Returns:
            The saved decision, or none for an unevaluated source.
        """
        value = self.current.get(key, self.previous.get(key))
        if value is not None:
            self.current[key] = value
        return value

    def reconcile(self, members: pl.DataFrame) -> None:
        """Retire hidden or unused decisions before resume."""
        if not self.previous:
            return
        active = set()
        for prefix, page in (("page", "page_id"), ("talk", "talk_page_id")):
            revision = prefix + "_revision"
            deleted = prefix + "_deleted"
            if not {page, revision, deleted} <= set(members.columns):
                return
            active.update(
                members
                .filter(pl.col(deleted).and_(1) == 0)
                .select(page, revision)
                .iter_rows()
            )
        self.previous = {
            key: value
            for key, value in self.previous.items()
            if key[:2] in active
        }

    def save(self, path: Path, *, partial: bool = False) -> None:
        """Commit the used facts once under the website writer lease.

        Partial checkpoints also retain live decisions for pending rows.

        Raises:
            ValueError: The checked cohort exceeds the storage bounds.
        """
        active = self.previous | self.current if partial else self.current
        frame = pl.DataFrame(
            [(*key, value) for key, value in active.items()],
            schema=_SCHEMA,
            orient="row",
        ).sort("page_id", "revision_id", "dependencies")
        if frame.height > _MAX_ROWS or frame.estimated_size() > _MAX_BYTES:
            message = "The project check inventory exceeds its bound."
            raise ValueError(message)
        coverage = json.dumps(
            {key: day.isoformat() for key, day in self.coverage.items()},
            sort_keys=True,
        )
        digest = signature(frame_digest(frame), coverage)
        if digest == self.saved_digest:
            return
        metadata = parquet_metadata(
            frame,
            contract=_CONTRACT,
            metadata={"coverage": coverage, "digest": digest},
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        with stage_table(
            path, frame, metadata, max_bytes=_MAX_BYTES
        ) as temporary:
            install_table(temporary, path)


def _read(path: Path) -> RevisionChecks:
    """Require a complete matching schema and verify the payload.

    Returns:
        The selected exact source checks and their display coverage.

    Raises:
        ValueError: The generation is inconsistent or exceeds a bound.
    """
    with open_table(path, _MAX_BYTES) as stream:
        frame, metadata = read_table(
            path, stream, max_rows=_MAX_ROWS, max_bytes=_MAX_BYTES
        )
    validate_parquet_metadata(
        metadata, frame, contract=_CONTRACT, allow_legacy=False
    )
    if (
        frame.height > _MAX_ROWS
        or frame.estimated_size() > _MAX_BYTES
        or frame.schema != pl.Schema(_SCHEMA)
    ):
        message = "Invalid project check schema or size."
        raise ValueError(message)
    coverage = metadata["coverage"]
    digest = signature(frame_digest(frame), coverage)
    if (
        metadata["digest"] != digest
        or frame.null_count().sum_horizontal().item()
        or frame.select(pl.exclude("matched")).n_unique() != frame.height
        or frame.filter(
            (pl.col("page_id") <= 0)
            | (pl.col("revision_id") <= 0)
            | ~pl.col("dependencies").str.contains("^[0-9a-f]{64}$")
        ).height
    ):
        message = "Invalid project consistency metadata."
        raise ValueError(message)
    return RevisionChecks(
        previous={
            (page, revision, rule): value
            for page, revision, rule, value in frame.iter_rows()
        },
        coverage={
            name: dt.date.fromisoformat(day)
            for name, day in json.loads(coverage).items()
        },
        saved_digest=digest,
    )


def load(path: Path) -> RevisionChecks:
    """Read verified project decisions or request a complete rebuild.

    Returns:
        Validated decisions and coverage. Damage never qualifies as a
        successful negative result.
    """
    try:
        return _read(path)
    except FileNotFoundError:
        return RevisionChecks()
    except (
        AttributeError,
        KeyError,
        RecursionError,
        TypeError,
        ValueError,
        pl.exceptions.PolarsError,
    ):
        _LOGGER.warning("Rebuilding damaged project checks at %s.", path)
        return RevisionChecks()
