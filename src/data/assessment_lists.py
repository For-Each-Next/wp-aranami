"""Describe prepared assessment lists report inputs."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

import polars as pl

from data.reports import ReportStore, report_key
from shared.config import TASK_DEFINITIONS
from shared.project_base import category_names

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import datetime
    from pathlib import Path

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class AssessmentList:
    """Describe one assessment list and its icon or review grade."""

    category_title: str
    icon_template: str | None = None
    review_grade: str | None = None
    category_key: str | None = None

    def __post_init__(self) -> None:
        """Require exactly one icon source.

        Raises:
            ValueError: If neither or both icon sources are configured.
        """
        if (self.icon_template is None) == (self.review_grade is None):
            message = "Configure exactly one icon template or review grade."
            raise ValueError(message)


@dataclass(frozen=True, slots=True)
class AssessmentChanges:
    """Describe identity-aware additions and removals without wording.

    Attributes:
        added: Current titles absent from earlier membership.
        removed: Previous titles absent from current membership.
        count: Complete current member count.
    """

    added: tuple[str, ...]
    removed: tuple[str, ...]
    count: int


@dataclass(frozen=True, slots=True)
class AssessmentData:
    """Retain complete assessment facts and interpreted report settings.

    Attributes:
        config: Configuration with the effective category setting.
        members: Current article titles and stable page IDs.
        previous_members: Original members with available cached IDs.
        preview_members: Original members with enriched identities.
        review_targets: Current talk-page titles and review anchors.
        rows: Complete identities, reviews, and project assessments.
        changes: Identity-aware membership changes for presentation.
        wiki: Source wiki database name.
        calculated_at: Actual UTC calculation time.
    """

    config: AssessmentList
    members: Mapping[str, int | None]
    previous_members: Mapping[str, int | None]
    preview_members: Mapping[str, int | None]
    review_targets: Mapping[str, str]
    rows: pl.DataFrame
    changes: AssessmentChanges
    wiki: str
    calculated_at: datetime


def _confirmed_category(store: ReportStore, title: str) -> str | None:
    key = report_key("assessment-lists", "zhwiki", title)
    for previous in (False, True):
        saved = store.read(key, previous=previous)
        if saved is None:
            return None
        publication = saved.manifest.get("publication")
        fields = saved.manifest.get("metadata")
        if isinstance(publication, dict) and publication.get("state") in {
            "saved",
            "unchanged",
        }:
            name = (
                fields.get("category_key")
                if isinstance(fields, dict)
                else None
            )
            return name if isinstance(name, str) and name else None
    return None


def saved_categories(runtime: Path) -> tuple[str, ...]:
    """Select confirmed overrides for the next project observation.

    Returns:
        Additional database keys from verified assessment reports.
    """
    store = ReportStore(runtime / "data/parsed")
    names = set()
    for title in TASK_DEFINITIONS["assessment_lists"].pages.values():
        try:
            if name := _confirmed_category(store, title):
                names.add(name)
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            pl.exceptions.PolarsError,
        ):
            _LOGGER.warning("Unreadable assessment settings for %s.", title)
    return tuple(sorted(names.difference(category_names("zhwiki"))))
