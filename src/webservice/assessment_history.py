"""Project saved assessment spans and revision trends."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from dateutil.relativedelta import relativedelta

from data.articles import (
    assessment_history,
    quality_details,
    revision_timeline,
)
from shared.assessment_profiles import ZHWIKI_VIDEO_GAMES
from shared.support.files import encode_json
from webservice.presentation import Interface, catalog
from webservice.quality_analysis import assessment_color

if TYPE_CHECKING:
    from pathlib import Path


def _tooltip(
    span: dict,
    label: str,
    observed: str,
    interface: Interface,
) -> str:
    """Describe a grade with dates and up to two calendar units.

    Returns:
        The localized assessment period and its duration.
    """
    start = datetime.fromisoformat(span["start"])
    if span.get("observation"):
        return interface.text(
            "quality_analysis.assessment_observed",
            grade=label,
            date=interface.date(start.date().isoformat(), compact=True),
        )
    end = datetime.fromisoformat(span["end"])
    elapsed = relativedelta(end, start)
    units = (
        (("year", elapsed.years), ("month", elapsed.months))
        if elapsed.years
        else (("month", elapsed.months), ("day", elapsed.days))
    )
    separator = " " if interface.locale == "en" else ""
    length = separator.join(
        interface.text(
            f"duration.calendar_{unit}{'_one' if count == 1 else ''}",
            count=count,
        )
        for unit, count in units
        if count
    )
    return interface.text(
        "quality_analysis.assessment_period_ongoing"
        if span["end"] == observed
        else "quality_analysis.assessment_period",
        grade=label,
        start=interface.date(start.date().isoformat(), compact=True),
        end=interface.date(end.date().isoformat(), compact=True),
        duration=length or interface.text("duration.calendar_subday"),
    )


def chart_presentation(
    timeline: dict, trend: dict, interface: Interface
) -> dict:
    """Localize saved revision and grade observations.

    Returns:
        Chart data with localized grade names and descriptions.
    """
    spans = []
    colors = {}
    labels = {}
    kind = "class" if interface.locale == "en" else "description.class"
    for span in trend.get("spans", []):
        code = span["grade"]
        if code not in colors:
            if code == "not-listed":
                colors[code] = "transparent"
                labels[code] = interface.text(
                    "quality_analysis.no_project_banner"
                )
            else:
                colors[code] = assessment_color(
                    code, "class"
                ) or assessment_color("Unassessed", "class")
                key = f"assessment.{kind}.{code}"
                grade = ZHWIKI_VIDEO_GAMES.resolve(code, "class")
                labels[code] = (
                    interface.text(key)
                    if key in catalog()
                    else grade.long_name
                    if grade
                    else code
                )
        spans.append({
            **span,
            "tooltip": _tooltip(
                span, labels[code], trend["observed_at"], interface
            ),
        })
    return {
        **timeline,
        "spans": spans,
        "colors": colors,
        "labels": labels,
    }


def chart_data(runtime: Path, page_id: int, locale: str) -> bytes:
    """Encode the standalone assessment chart from saved observations.

    Returns:
        JSON containing saved grade periods, edits and prose lengths.
    """
    history = assessment_history.load_current(runtime, page_id)
    trend = quality_details.assessment_trend(history) if history else {}
    timeline = revision_timeline.load(runtime, page_id) or {}
    timeline.pop("sizes", None)
    return encode_json(chart_presentation(timeline, trend, Interface(locale)))
