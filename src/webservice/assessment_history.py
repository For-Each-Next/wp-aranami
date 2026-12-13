"""Project saved assessment spans and revision trends."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from dateutil.relativedelta import relativedelta

from data.articles import assessment_history, revision_timeline
from shared.assessment_profiles import assessment_profile
from shared.support.files import encode_json
from webservice.presentation import Interface, catalog
from webservice.quality_analysis import assessment_color

if TYPE_CHECKING:
    from pathlib import Path

_PROFILE = assessment_profile("zhwiki", "电子游戏")


def _tooltip(
    span: dict[str, str],
    label: str,
    observed: str,
    interface: Interface,
) -> str:
    """Describe a grade with dates and up to two calendar units.

    Returns:
        The localized assessment period and its duration.
    """
    start = datetime.fromisoformat(span["start"])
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


def chart_data(runtime: Path, page_id: int, locale: str) -> bytes:
    """Encode saved talk-page grades and article revision trends.

    Args:
        runtime: Existing Toolforge data home.
        page_id: Positive subject page identifier.
        locale: Selected interface language for the grade labels.

    Returns:
        Saved grade periods, annual edits and measured prose lengths.
    """
    history = assessment_history.load_current(runtime, page_id)
    timeline = revision_timeline.load(runtime, page_id) or {}
    timeline.pop("sizes", None)
    spans = []
    colors = {}
    labels = {}
    interface = Interface(locale)
    kind = "class" if locale == "en" else "description.class"
    for span in history.spans if history else ():
        if span.status not in {"listed", "not-listed"}:
            continue
        grade = (
            _PROFILE.resolve(span.raw_class, "class")
            if span.status == "listed"
            else None
        )
        if grade is not None:
            code = grade.code
        elif span.status == "not-listed":
            code = span.status
        else:
            continue
        start_text = span.started_at.isoformat()
        end_text = span.ended_at.isoformat()
        if (
            spans
            and spans[-1]["grade"] == code
            and spans[-1]["end"] == start_text
        ):
            spans[-1]["end"] = end_text
        else:
            spans.append({"start": start_text, "end": end_text, "grade": code})
        if code in colors:
            continue
        if grade is None:
            colors[code] = "transparent"
            labels[code] = interface.text("quality_analysis.no_project_banner")
            continue
        colors[code] = assessment_color(code, "class") or assessment_color(
            "Unassessed",
            "class",
        )
        key = f"assessment.{kind}.{code}"
        labels[code] = (
            interface.text(key) if key in catalog() else grade.long_name
        )
    if history is not None:
        observed = history.observed_at.isoformat()
        for span in spans:
            span["tooltip"] = _tooltip(
                span,
                labels[span["grade"]],
                observed,
                interface,
            )
    return encode_json({
        **timeline,
        "spans": spans,
        "colors": colors,
        "labels": labels,
    })
