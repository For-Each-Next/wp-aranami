"""Checkpoint daily Wikidata discovery and complete entity batches.

An acquisition lease serializes writers. The public observation remains
selected while the private, independently validated workspace advances.
"""

from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING
from uuid import uuid4

import polars as pl

from data.articles.badges import (
    ITEM_SCHEMA,
    RAW_SCHEMA,
    validate_batch,
    validate_items,
    validate_languages,
)
from data.reports import ReportResult, ReportStore
from shared.wiki_badges import VIDEO_GAME_SUBJECT_CLASSES

if TYPE_CHECKING:
    from pathlib import Path

    from data.reports import ReportBundle

_LOG = logging.getLogger(__name__)
_KEY = "wikidata-badge-progress"
_INVALID = "Invalid Wikidata badge checkpoint."


@dataclass(slots=True)
class Progress:
    """Retain an ordered prefix of queries and checked responses."""

    day: dt.date
    classes: int = 0
    scope: pl.DataFrame = field(
        default_factory=lambda: pl.DataFrame(schema=ITEM_SCHEMA)
    )
    languages: pl.DataFrame | None = None
    items: pl.DataFrame = field(
        default_factory=lambda: pl.DataFrame(schema=ITEM_SCHEMA)
    )
    links: pl.DataFrame = field(
        default_factory=lambda: pl.DataFrame(schema=RAW_SCHEMA)
    )
    retry_at: int = 0

    def validate(self) -> None:
        """Recover only a valid prefix and its associated entities.

        Raises:
            ValueError: The checkpoint is incomplete or contradictory.
        """
        if type(self.retry_at) is not int or self.retry_at < 0:
            raise ValueError(_INVALID)
        if (
            type(self.classes) is not int
            or not 0 <= self.classes <= len(VIDEO_GAME_SUBJECT_CLASSES)
            or (not self.classes and self.scope.height)
        ):
            raise ValueError(_INVALID)
        validate_items(
            self.scope, pl.DataFrame(schema=RAW_SCHEMA), discovery=True
        )
        validate_batch(self.items, self.links)
        if self.languages is not None:
            if self.classes != len(VIDEO_GAME_SUBJECT_CLASSES):
                raise ValueError(_INVALID)
            validate_languages(self.languages)
            if self.items.join(self.scope, on="qid", how="anti").height:
                raise ValueError(_INVALID)

    def save(self, root: Path) -> None:
        """Checkpoint completed work under the source lease."""
        self.validate()
        tables = {
            "scope": self.scope,
            "items": self.items,
            "links": self.links,
        }
        if self.languages is not None:
            tables["languages"] = self.languages
        _store(root).write(
            _KEY,
            ReportResult(
                family=_KEY,
                tables=tables,
                metadata={
                    "version": 1,
                    "day": self.day.isoformat(),
                    "classes": self.classes,
                    "retry_at": self.retry_at,
                    "subjects": list(VIDEO_GAME_SUBJECT_CLASSES),
                },
            ),
            "",
            run_id=uuid4().hex,
            started_at=dt.datetime.now(dt.UTC),
            target={"site": "wikidatawiki", "title": _KEY},
            repair_invalid=True,
        )


def _store(root: Path) -> ReportStore:
    return ReportStore(root / "data/raw", keep_previous=False)


def _decode(saved: ReportBundle) -> Progress:
    """Check an existing checkpoint and its source contract.

    Returns:
        Previously completed queries and exact item facts.

    Raises:
        ValueError: The saved metadata is invalid or incompatible.
    """
    metadata = saved.manifest["metadata"]
    if (
        not isinstance(metadata, dict)
        or metadata.get("version") != 1
        or metadata.get("subjects") != list(VIDEO_GAME_SUBJECT_CLASSES)
    ):
        raise ValueError(_INVALID)
    day, classes = metadata.get("day"), metadata.get("classes")
    retry_at = metadata.get("retry_at", 0)
    if (
        not isinstance(day, str)
        or type(classes) is not int
        or type(retry_at) is not int
    ):
        raise ValueError(_INVALID)
    progress = Progress(
        dt.date.fromisoformat(day),
        classes,
        saved.tables["scope"],
        saved.tables.get("languages"),
        saved.tables["items"],
        saved.tables["links"],
        retry_at,
    )
    progress.validate()
    return progress


def resume(root: Path, day: dt.date) -> Progress:
    """Reopen a checked workspace without repeating successful reads.

    Returns:
        Current progress or earlier responses for revision comparison.
    """
    try:
        saved = _store(root).read(_KEY)
        if saved is None:
            return Progress(day)
        progress = _decode(saved)
    except (
        FileNotFoundError,
        KeyError,
        TypeError,
        ValueError,
        pl.exceptions.PolarsError,
    ):
        _LOG.warning("Recovering invalid Wikidata checkpoint.", exc_info=True)
        return Progress(day)
    if progress.day < day:
        return Progress(
            day,
            items=progress.items,
            links=progress.links,
            retry_at=progress.retry_at,
        )
    return progress
