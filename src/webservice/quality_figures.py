"""Draw the Article List and high-quality history charts as native SVG.

These inline charts use saved counts and length observations.
Their links open the same bounded article lists as filtered charts.
"""

# Use ElementTree to escape authored SVG text and attributes.
# ruff: file-ignore[suspicious-xml-etree-import]

from __future__ import annotations

import datetime as dt
import math
from calendar import monthrange
from typing import TYPE_CHECKING
from xml.etree import ElementTree as ET

import numpy as np

from data.articles.quality_analysis import GRADES
from webservice.presentation import grouped_number
from webservice.quality_analysis import assessment_color, prose_length_position
from webservice.quality_site import CHINESE_PROSE_LINEAR, DIRECTORY_IMPORTANCE

if TYPE_CHECKING:
    from data.articles.quality_history import AnnualStanding, QuarterStanding
    from webservice.presentation import Interface

_MAX_YEARS = 200
_MAX_DENSITY_POINTS = 129
_LINE_POINTS = 2
_QUARTILE_SAMPLE = 4
_MEDIAN_SAMPLE = 3
_HALF_CIRCLE = 0.5
_STATISTICS = ("minimum", "p25", "p50", "p75", "maximum", "mean")

type Category = tuple[str, str, str]


def _mark(
    parent: ET.Element,
    tag: str,
    *,
    css: str = "",
    text: str | None = None,
    **attributes: str | float,
) -> ET.Element:
    """Add one SVG mark with kebab-case attributes and escaped text.

    Returns:
        The attached element.
    """
    values = {
        key.replace("_", "-"): str(value) for key, value in attributes.items()
    }
    if css:
        values["class"] = css
    element = ET.SubElement(parent, tag, values)
    element.text = text
    return element


def _figure(width: int, height: int, css: str, label: str) -> ET.Element:
    """Create an accessible, explicitly sized chart.

    Returns:
        The SVG root for the visible marks.
    """
    return ET.Element(
        "svg",
        {
            "xmlns": "http://www.w3.org/2000/svg",
            "viewBox": f"0 0 {width} {height}",
            "width": str(width),
            "height": str(height),
            "class": css,
            "role": "group",
            "aria-label": label,
            "data-chart-renderer": "prepared",
        },
    )


def _link(  # ruff: ignore[too-many-arguments] - Chart link and mark identity.
    parent: ET.Element,
    category: Category,
    description: str,
    *,
    year: int | None = None,
    url: str | None = None,
    directory_anchor: str = "#analysis-articles",
) -> ET.Element:
    """Add a labeled chart link for the corresponding directory cohort.

    Returns:
        The anchor ready to hold its SVG shape.
    """
    group, value, label = category
    anchor = _mark(
        parent,
        "a",
        href=url or directory_anchor,
        tabindex=0,
        data_chart_group=group,
        data_chart_value=value,
        data_chart_label=label,
        aria_label=description,
    )
    if url is None:
        anchor.set("aria-controls", "analysis-chart-articles")
        anchor.set("aria-haspopup", "dialog")
    if year is not None:
        anchor.set("data-chart-year", str(year))
    _mark(anchor, "title", text=description)
    return anchor


def _pie_point(angle: float) -> str:
    """Return one endpoint along the pie circumference."""
    return (
        f"{120 + 112 * math.cos(angle):.3f} {120 + 112 * math.sin(angle):.3f}"
    )


def assessment_pie(
    rows: list[dict],
    group: str,
    caption: str,
    *,
    directory_anchor: str = "#analysis-articles",
) -> str:
    """Draw one shape per nonempty saved pie category.

    Returns:
        An inline pie with a neutral circle for an empty cohort.
    """
    svg = _figure(240, 240, "analysis-pie", caption)
    dimension = "class" if group == "grade" else group
    svg.set("data-analysis-pie", dimension)
    total = sum(row["pages"] for row in rows)
    if not total:
        _mark(svg, "circle", css="analysis-pie-empty", cx=120, cy=120, r=112)
    angle = -math.pi / 2
    for row in rows:
        count = row["pages"]
        if not count:
            continue
        value, label = row[group], row["label"]
        share = count / total
        anchor = _link(
            svg,
            (group, value, label),
            f"{label} · {grouped_number(count)} ({share:.1%})",
            url=row.get("url"),
            directory_anchor=directory_anchor,
        )
        color = row.get("color") or assessment_color(value, dimension)
        if count == total:
            _mark(
                anchor,
                "circle",
                css="analysis-pie-slice",
                cx=120,
                cy=120,
                r=112,
                fill=color,
            )
            continue
        end = angle + math.tau * share
        arc = (
            f"M 120 120 L {_pie_point(angle)} "
            f"A 112 112 0 {int(share > _HALF_CIRCLE)} 1 {_pie_point(end)} Z"
        )
        _mark(anchor, "path", css="analysis-pie-slice", fill=color, d=arc)
        angle = end
    return ET.tostring(svg, encoding="unicode")


def _year_ticks(maximum: int) -> range:
    """Choose a rounded annual count scale.

    Returns:
        Integer axis values extending through the maximum count.
    """
    approximate = max(1, maximum / 5)
    magnitude = 10 ** math.floor(math.log10(approximate))
    interval = next(
        step * magnitude
        for step in (1, 2, 5, 10)
        if step * magnitude >= approximate
    )
    return range(0, max(interval, maximum) + interval, interval)


def _annual_mark_label(year: int, grade: str, count: int) -> str:
    """Format the tooltip and accessible name for an annual mark.

    Returns:
        The year, localized short grade and grouped count.
    """
    return f"{year} · {grade} · {grouped_number(count)}"


def annual_columns(
    years: list[dict],
    grades: list[dict],
    caption: str,
    *,
    directory_anchor: str = "#analysis-articles",
) -> str:
    """Plot one rectangle per nonempty saved year and grade.

    Returns:
        The stacked chart with its exact cohort links and count labels.
    """
    width = max(420, 54 + len(years) * 44)
    svg = _figure(width, 300, "analysis-year-columns", caption)
    ticks = _year_ticks(max((row["pages"] for row in years), default=0))
    scale = 216 / ticks[-1]
    baseline = 260
    for count in ticks:
        y = round(baseline - count * scale, 2)
        _mark(
            svg,
            "line",
            css="analysis-year-grid" if count else "analysis-year-axis",
            x1=48,
            x2=width - 6,
            y1=y,
            y2=y,
        )
        _mark(
            svg,
            "text",
            css="analysis-axis-label analysis-year-count-label",
            text=str(count),
            x=42,
            y=y,
            text_anchor="end",
            dominant_baseline="middle",
        )
    step = (width - 54) / max(1, len(years))
    for index, row in enumerate(years):
        year = row["year"]
        x = 48 + step * (index + 0.5)
        bottom = baseline
        for grade in grades:
            value, label = grade["value"], grade["label"]
            count = row.get("grades", {}).get(value, 0)
            if not count:
                continue
            height = count * scale
            bottom -= height
            link = _link(
                svg,
                ("grade", value, label),
                _annual_mark_label(year, label, count),
                year=year,
                url=row.get("urls", {}).get(value),
                directory_anchor=directory_anchor,
            )
            _mark(
                link,
                "rect",
                x=round(x - step * 0.36, 2),
                y=round(bottom, 2),
                width=round(step * 0.72, 2),
                height=round(height, 2),
                fill=grade.get("color") or assessment_color(value, "class"),
                data_analysis_year=year,
                data_year_count=count,
            )
        _mark(
            svg,
            "text",
            css="analysis-axis-label",
            text=str(year),
            x=round(x, 2),
            y=280,
            text_anchor="middle",
        )
        if row["pages"]:
            _mark(
                svg,
                "text",
                css="analysis-column-total",
                text=grouped_number(row["pages"]),
                x=round(x, 2),
                y=round(bottom - 5, 2),
                text_anchor="middle",
            )
    return ET.tostring(svg, encoding="unicode")


def _history_axis(
    svg: ET.Element, width: int, maximum: int
) -> tuple[int, float]:
    """Draw a count scale from zero through the largest value.

    Returns:
        Zero's vertical position and the height of one article.
    """
    ticks = _year_ticks(maximum)
    scale = 224 / ticks[-1]
    baseline = 252
    for count in ticks:
        y = round(baseline - count * scale, 2)
        _mark(
            svg,
            "line",
            css="analysis-year-grid" if count else "analysis-year-axis",
            x1=48,
            x2=width - 6,
            y1=y,
            y2=y,
        )
        _mark(
            svg,
            "text",
            css="analysis-axis-label analysis-year-count-label",
            text=str(count),
            x=42,
            y=y,
            text_anchor="end",
            dominant_baseline="middle",
        )
    return baseline, scale


def _history_line(
    svg: ET.Element,
    grade: dict[str, str],
    points: list[tuple[float, float]],
) -> None:
    """Draw a class-colored grade line."""
    series = _mark(
        svg,
        "g",
        data_history_grade=grade["grade"],
        aria_hidden="true",
    )
    coordinates = " ".join(f"{x},{y}" for x, y in points)
    _mark(
        series,
        "polyline",
        css="quality-history-line",
        points=coordinates,
        stroke=grade["color"],
    )


def _history_year_label(svg: ET.Element, year: int, x: float) -> None:
    """Label the year-end tick or the center of an annual column."""
    _mark(
        svg,
        "text",
        css="analysis-axis-label",
        text=str(year),
        x=round(x, 2),
        y=278,
        text_anchor="middle",
    )


def _quarter_position(day: dt.date) -> float:
    """Return the elapsed fraction of a year in equal quarter slots."""
    index = (day.month - 1) // 3
    month = (index + 1) * 3
    start = day.replace(month=month - 2, day=1)
    end = day.replace(month=month, day=monthrange(day.year, month)[1])
    fraction = ((day - start).days + 1) / ((end - start).days + 1)
    return (index + fraction) / 4


def quality_history_chart(
    samples: list[QuarterStanding],
    grades: list[dict[str, str]],
    interface: Interface,
) -> str:
    """Connect quarter-end standings and mark completed year ends.

    Returns:
        One vertex per observation and one label per calendar year.
    """
    dates = [dt.date.fromisoformat(row["date"]) for row in samples]
    first, last = dates[0].year, dates[-1].year
    years = range(first, last + 1)
    width = max(420, 72 + len(years) * 44)
    svg = _figure(
        width,
        300,
        "quality-history-trend",
        interface.text("quality_history.annual"),
    )
    svg.set("data-quality-history-chart", "")
    svg.set("data-history-through", samples[-1]["date"])
    baseline, scale = _history_axis(
        svg,
        width,
        max(max(row["active"].values()) for row in samples),
    )
    step = (width - 72) / len(years)
    positions = [
        round(48 + step * (day.year - first + _quarter_position(day)), 2)
        for day in dates
    ]
    series = [
        [
            (x, round(baseline - row["active"][grade["grade"]] * scale, 2))
            for x, row in zip(positions, samples, strict=True)
        ]
        for grade in grades
    ]
    for grade, points in zip(grades, series, strict=True):
        _history_line(svg, grade, points)
    for index, year in enumerate(years, start=1):
        _history_year_label(svg, year, 48 + step * index)
    for index, (day, row) in enumerate(zip(dates, samples, strict=True)):
        if day != day.replace(month=12, day=31):
            continue
        for grade, points in zip(grades, series, strict=True):
            count = row["active"][grade["grade"]]
            if count:
                _history_mark(
                    svg,
                    "circle",
                    grade,
                    day.year,
                    count,
                    css="quality-history-dot",
                    cx=positions[index],
                    cy=points[index][1],
                    r=4,
                )
    return ET.tostring(svg, encoding="unicode")


def _history_mark(
    svg: ET.Element,
    tag: str,
    grade: dict[str, str],
    year: int,
    count: int,
    **attributes: str | float,
) -> None:
    """Give one grade mark a focus target and a native tooltip."""
    label = _annual_mark_label(year, grade["label"], count)
    mark = _mark(
        svg,
        tag,
        role="img",
        tabindex=0,
        aria_label=label,
        data_history_grade=grade["grade"],
        data_history_year=year,
        fill=grade["color"],
        **attributes,
    )
    _mark(mark, "title", text=label)


def quality_recognition_chart(
    years: list[AnnualStanding],
    grades: list[dict[str, str]],
    interface: Interface,
) -> str:
    """Stack yearly grade recognitions on a common zero baseline.

    Returns:
        A stacked bar chart with exact counts for each year.
    """
    width = max(420, 54 + len(years) * 44)
    svg = _figure(
        width,
        300,
        "analysis-year-columns",
        interface.text("quality_history.recognitions"),
    )
    svg.set("data-quality-recognition-chart", "")
    largest = max(sum(row["recognitions"].values()) for row in years)
    baseline, scale = _history_axis(svg, width, largest)
    step = (width - 54) / len(years)
    for index, row in enumerate(years):
        x = 48 + step * (index + 0.5)
        edge = baseline
        counts = row["recognitions"]
        for grade in grades:
            count = counts[grade["grade"]]
            if not count:
                continue
            height = count * scale
            edge -= height
            _history_mark(
                svg,
                "rect",
                grade,
                row["year"],
                count,
                css="quality-history-bar",
                x=round(x - step * 0.36, 2),
                y=round(edge, 2),
                width=round(step * 0.72, 2),
                height=round(height, 2),
            )
        _history_year_label(svg, row["year"], x)
    return ET.tostring(svg, encoding="unicode")


def _violin_marks(length: dict) -> dict[str, float]:
    """Select exact marks from the observed prose-length summary.

    Returns:
        Observed endpoints and statistics supported by the sample.
    """
    extrema = {
        mark["kind"]: mark["value"] for mark in length.get("extrema", ())
    }
    if not {"minimum", "maximum"}.issubset(extrema):
        return {}
    if extrema["minimum"] == extrema["maximum"]:
        return {"length": extrema["minimum"]}
    marks = dict(extrema)
    if length["measured"] >= _QUARTILE_SAMPLE:
        marks.update({
            f"p{mark['percentile']}": mark["value"]
            for mark in length.get("quartiles", ())
        })
    if (
        length["measured"] >= _MEDIAN_SAMPLE
        and (median := length.get("median_characters")) is not None
    ):
        marks["p50"] = median
    if (mean := length.get("mean")) is not None:
        marks["mean"] = mean
    return marks


def _length_text(value: float) -> str:
    """Round an observed length to two significant integer digits.

    Returns:
        The label as a grouped integer.
    """
    step = 10 ** max(0, math.floor(math.log10(value)) - 1) if value else 1
    return grouped_number(math.floor(value / step + 0.5) * step)


def _marker_title(kind: str, value: float, interface: Interface) -> str:
    """Format a localized tooltip for a measured value.

    Returns:
        The marker label with its length in thousands of characters.
    """
    return interface.text(
        f"quality_analysis.violin_{kind}",
        value=grouped_number(value / 1000, decimals=1),
        unit=interface.text("quality_analysis.words"),
    )


def _violin_summary(
    pages: int,
    measured: int,
    marks: dict[str, float],
    interface: Interface,
) -> str:
    """Describe the observed plotted marks.

    Returns:
        The accessible figure description.
    """
    counts = {
        "pages": grouped_number(pages),
        "measured": grouped_number(measured),
    }
    values = {kind: _length_text(value) for kind, value in marks.items()}
    if "length" in values:
        return interface.text(
            "quality_analysis.violin_single",
            **counts,
            value=values["length"],
        )
    if marks and measured < _QUARTILE_SAMPLE:
        details = [
            interface.text(
                "quality_analysis.violin_range",
                **counts,
                **values,
            ),
        ]
        details.extend(
            _marker_title(kind, marks[kind], interface) + "."
            for kind in ("p50", "mean")
            if kind in values
        )
        return " ".join(details)
    return interface.text(
        "quality_analysis.violin_summary",
        **counts,
        **(dict.fromkeys(_STATISTICS, "—") | values),
    )


def _violin_outline(
    points: list[dict],
    marks: dict,
    maximum: float,
    height: float,
    linear: float,
) -> str:
    """Mirror the saved density between the measured endpoints.

    Returns:
        A closed path, or empty text for a single measurement.
    """
    if len(points) < _LINE_POINTS or "minimum" not in marks:
        return ""
    positions = np.array([point["position"] for point in points])
    first, last = marks["minimum"], marks["maximum"]
    support = [
        first,
        *positions[(first < positions) & (positions < last)],
        last,
    ]
    heights = np.interp(
        support,
        positions,
        [point["density"] for point in points],
    )
    peak = float(heights.max())
    if peak <= 0:
        return ""
    coordinates = [
        (
            10 + prose_length_position(value, maximum, linear),
            height * density / peak,
        )
        for value, density in zip(support, heights, strict=True)
    ]
    top = [f"{x:.2f} {22 - y:.2f}" for x, y in coordinates]
    bottom = [f"{x:.2f} {22 + y:.2f}" for x, y in reversed(coordinates)]
    return "M " + " L ".join(top + bottom) + " Z"


def _statistic_mark(  # ruff: ignore[too-many-arguments] - Each exact mark has independent geometry and text.
    parent: ET.Element,
    kind: str,
    value: float,
    title: str,
    x: float,
    *,
    cap: float,
) -> None:
    """Draw one localized statistic on the prose-length scale."""
    attributes = {
        "data_statistic": kind,
        "data_value": value,
        "aria_label": title,
    }
    if kind == "mean":
        mark = _mark(
            parent,
            "g",
            css="analysis-violin-mean",
            data_mean_x=x - 10,
            **attributes,
        )
        for direction in (-1, 1):
            _mark(
                mark,
                "line",
                x1=x - 8,
                x2=x + 8,
                y1=22 - 3 * direction,
                y2=22 + 3 * direction,
            )
    else:
        css, half_height = {
            "length": ("single", 7),
            "p25": ("quartile", 3),
            "p50": ("median", 5),
            "p75": ("quartile", 3),
        }.get(kind, ("extreme", cap))
        if css == "quartile":
            attributes["data_percentile"] = kind[1:]
        if css == "extreme":
            attributes["data_extreme"] = kind
        mark = _mark(
            parent,
            "line",
            css=f"analysis-violin-{css}",
            x1=x,
            x2=x,
            y1=22 - half_height,
            y2=22 + half_height,
            **attributes,
        )
    if kind != "length":
        mark.set("data-marker-label", title)
    _mark(mark, "title", text=title)


def _violin(  # ruff: ignore[too-many-locals, too-many-arguments] - The chart and its scale use exact source geometry.
    category: Category,
    row: dict,
    maximum: float,
    maximum_measured: int,
    interface: Interface,
    *,
    linear: float,
    directory_anchor: str,
) -> str:
    """Draw measurements and density on the shared length scale.

    Returns:
        A linked inline plot, or empty text when no marks can be drawn.
    """
    group, value, label = category
    length = row["length"]
    measured = length["measured"]
    marks = _violin_marks(length)
    if not marks:
        return ""
    summary = _violin_summary(row["pages"], measured, marks, interface)
    caption = f"{label} · {summary}"
    svg = _figure(1020, 44, "analysis-mini-violin", caption)
    svg.attrib.update({
        "preserveAspectRatio": "none",
        "data-analysis-violin": value,
        "data-length-start": "10",
        "data-length-end": "1010",
        "data-length-maximum": str(maximum),
        "data-length-linear-maximum": str(linear),
        "data-length-unit": interface.text("quality_analysis.words"),
    })
    anchor = _link(svg, category, caption, directory_anchor=directory_anchor)
    anchor.set("data-chart-measured", "1")
    height = (
        18 * (1 + math.log10(measured / maximum_measured) / 10)
        if measured
        else 0
    )
    outline = _violin_outline(
        length.get("density", []),
        marks,
        maximum,
        height,
        linear,
    )
    if outline:
        color = row.get("color") or assessment_color(
            value,
            "class" if group == "grade" else group,
        )
        _mark(
            anchor,
            "path",
            css="analysis-violin-density",
            fill=color,
            d=outline,
        )
        start = 10 + prose_length_position(marks["minimum"], maximum, linear)
        end = 10 + prose_length_position(marks["maximum"], maximum, linear)
        _mark(
            anchor,
            "line",
            css="analysis-violin-spine",
            x1=round(start, 2),
            x2=round(end, 2),
            y1=22,
            y2=22,
        )
    for kind, measurement in marks.items():
        title = (
            summary
            if kind == "length"
            else _marker_title(kind, measurement, interface)
        )
        _statistic_mark(
            anchor,
            kind,
            measurement,
            title,
            round(10 + prose_length_position(measurement, maximum, linear), 2),
            cap=height / 2 if outline else 7,
        )
    return ET.tostring(svg, encoding="unicode")


def render_prepared_charts(analysis: dict, interface: Interface) -> dict:
    """Project the saved overview's counts and lengths into native SVG.

    Args:
        analysis: Localized categories and saved figure summaries.
        interface: The saved preset's language.

    Returns:
        Compact figures that can paint before scripts load.

    Raises:
        ValueError: The saved overview exceeds its chart bounds.
    """
    grades = analysis["grades"]
    importance = analysis["importance_totals"]
    years = analysis["years"]
    year_grades = analysis["year_chart_grades"]
    lengths = [
        (group, row)
        for group, rows in (("grade", grades), ("importance", importance))
        for row in rows
        if row.get("length")
    ]
    if (
        len(grades) > len(GRADES)
        or len(importance) > len(DIRECTORY_IMPORTANCE)
        or len(years) > _MAX_YEARS
        or len(year_grades) > len(GRADES)
        or any(
            len(row["length"].get("density", ())) > _MAX_DENSITY_POINTS
            for _, row in lengths
        )
    ):
        message = "Prepared overview exceeds its chart bounds."
        raise ValueError(message)
    maximum = analysis["length_scale_maximum"]
    linear = analysis.get("prose_linear_maximum", CHINESE_PROSE_LINEAR)
    directory_anchor = analysis.get("directory_anchor", "#analysis-articles")
    maximum_measured = max(
        (row["length"]["measured"] for _, row in lengths),
        default=0,
    )
    return {
        "grades_svg": assessment_pie(
            grades,
            "grade",
            interface.text("quality_analysis.grade_pie"),
            directory_anchor=directory_anchor,
        ),
        "importance_svg": assessment_pie(
            importance,
            "importance",
            interface.text("quality_analysis.importance_pie"),
            directory_anchor=directory_anchor,
        ),
        "years_svg": annual_columns(
            years,
            year_grades,
            interface.text(
                "quality_analysis.creation_year"
                if "first_year" in (analysis.get("matrix") or {})
                else "quality_analysis.years",
            ),
            directory_anchor=directory_anchor,
        ),
        "lengths": {
            f"{group}:{row[group]}": _violin(
                (group, row[group], row["label"]),
                row,
                maximum,
                maximum_measured,
                interface,
                linear=linear,
                directory_anchor=directory_anchor,
            )
            for group, row in lengths
        },
    }
