"""Describe newsletter grade series and annual distributions.

Use shared assessment metadata for labels and normalization. These
inventories select grades for persisted newsletter observations.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from shared.assessment_profiles import assessment_profile

if TYPE_CHECKING:
    from collections.abc import Mapping

_ASSESSMENTS = assessment_profile("zhwiki", "电子游戏")
QUALITY_HISTORY_GRADES = ("FA", "FL", "A", "AL", "GA", "Bplus")
NEW_PAGE_GRADES = frozenset(
    label.code
    for label in _ASSESSMENTS.labels("class")
    if label.order is not None or label.code == "Unknown"
)
# Saved annual observations use lowercase keys.
QUALITY_SERIES = (
    "FA",
    "FL",
    "A",
    "AL",
    "GA",
    "Bplus",
    "B",
    "BL",
    "C",
    "CL",
    "Start",
    "List",
    "Stub",
    "SL",
    "Unassessed",
)
QUALITY_GRADES = tuple(code.lower() for code in QUALITY_SERIES)


def annual_pie_counts(counts: Mapping[str, int]) -> dict[str, int]:
    """Combine list grades with articles for a single annual pie.

    Returns:
        Positive totals in project order, leaving saved counts intact.
    """
    totals: dict[str, int] = {}
    for grade in _ASSESSMENTS.classes:
        group = grade.article_group
        if group and grade.code in QUALITY_SERIES:
            total = counts.get(grade.code.lower(), 0)
            totals[group] = totals.get(group, 0) + total
    return {group: total for group, total in totals.items() if total}


def annual_quality_rows(review: Mapping, year: int) -> list[dict]:
    """Select two annual distributions with positive totals.

    Returns:
        Saved distributions eligible for the annual comparison.
    """
    return [
        row
        for row in review.get("quality_statistics") or []
        if row["year"] in {year - 1, year} and any(row["counts"].values())
    ]
