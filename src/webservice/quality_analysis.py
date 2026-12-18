"""Prepare cached quality-analysis observations for localized charts.

This module maps precomputed summaries to chart geometry and escaped
presentation values without acquiring sources or recalculating metrics.
"""

# Numerical ranges use typographic dashes in displayed prose.
# ruff: file-ignore[ambiguous-unicode-character-string]

from __future__ import annotations

from collections import Counter, defaultdict
from heapq import nlargest
from ipaddress import ip_address
from math import floor, log, log10
from operator import itemgetter
from re import fullmatch
from typing import TYPE_CHECKING

from data.articles.authorship_store import (
    MAIN_MIN_PROSE_CHARACTERS,
    MAIN_SHARE_THRESHOLD,
    SIGNIFICANT_SHARE_THRESHOLD,
)
from data.articles.quality_analysis import QUALITY_GRADES
from data.articles.quality_selection import (
    LEGACY_FIRST_YEAR,
    LENGTH_INTERVALS,
    quartiles,
)
from shared.assessment_profiles import assessment_profile
from webservice.presentation import (
    Interface,
    grouped_number,
    kilobyte_label,
    timestamp,
    title_url,
    utc_time,
)
from webservice.quality_authorship import (
    article_count_label,
    grade_label,
    importance_label,
    review_url,
)
from webservice.quality_site import (
    CHINESE_PROSE_LINEAR,
    DIRECTORY_IMPORTANCE,
    ENGLISH_GRADES,
    article_title,
    project_url,
    source_wiki,
)
lazy from webservice.assessment_history import chart_presentation

if TYPE_CHECKING:
    from collections.abc import Callable

ARTICLE_PAGE_SIZE = 10
ARTICLE_PAGE_SIZES = (ARTICLE_PAGE_SIZE, 20, 50, 100)
_PROFILE = assessment_profile("zhwiki", "电子游戏")
_GRADES = tuple(
    label.code
    for label in _PROFILE.classes
    if label.code
    in {
        *QUALITY_GRADES,
        "B",
        "BL",
        "C",
        "CL",
        "Start",
        "List",
        "Stub",
        "SL",
        "Unassessed",
    }
)
_IMPORTANCE = tuple(
    label.code
    for label in _PROFILE.importance
    if label.code not in {"NA", "Bottom"}
)
_GRADE_GROUPS = {
    label.code: label.article_group
    for label in _PROFILE.classes
    if label.code in _GRADES
}
_GROUP_WEIGHTS = {
    "Unassessed": 1,
    "Stub": 1,
    "Start": 1,
    "C": 3,
    "B": 6,
    "Bplus": 9,
    "GA": 11,
    "A": 16,
    "FA": 20,
}
_GRADE_WEIGHTS = {
    code: _GROUP_WEIGHTS[group] for code, group in _GRADE_GROUPS.items()
}
_DISTRIBUTION_GRADES = tuple(
    label.code
    for group in (0, 1, 2)
    for label in _PROFILE.classes
    if label.code in _GRADES
    and (
        2
        if label.code == "Unassessed"
        else int(label.code != label.article_group)
    )
    == group
)


def assessment_color(code: str, dimension: str) -> str:
    """Use the page's shared gray for unassessed or unknown categories.

    Returns:
        A quality-page color without changing the shared wiki profile.
    """
    if (dimension, code) in {
        ("class", "Unassessed"),
        ("importance", "Unknown"),
    }:
        return "#72989c"
    return _PROFILE.color(code, dimension)


def chinese_counterpart(
    title: str | None, raw: str | None, locale: str
) -> dict:
    """Present a saved Chinese link using the Chinese project scale.

    Returns:
        A localized link with a swatch for a recognized assessment.
    """
    if not title:
        return {}
    chinese = Interface(locale)
    grade = _PROFILE.resolve(raw, "class")
    return {
        "zh_title": article_title(title, chinese),
        "zh_url": title_url(title),
        "zh_grade": grade_label(grade.code, chinese) if grade else None,
        "zh_grade_color": assessment_color(grade.code, "class")
        if grade
        else None,
    }


def assessment_ranks(codes: tuple[str, ...] | list[str]) -> dict[str, int]:
    """Rank the first declared assessment highest, omitting unknowns.

    Returns:
        Numerical keys for known grades or importance levels.
    """
    return {
        code: -index
        for index, code in enumerate(codes)
        if code not in {"Unassessed", "Unknown"}
    }


def _number(value: float | None) -> str:
    """Display a measured value without turning missing data into zero.

    Returns:
        A grouped whole number or the shared unknown marker.
    """
    return "—" if value is None else grouped_number(value, decimals=0)


def prose_label(value: int | None, *, ten_thousands: bool = False) -> str:
    """Round a prose count to the nearest hundred before scaling.

    Returns:
        Thousands or ten thousands at the same precision, or a dash.
    """
    if value is None:
        return "—"
    hundreds = (value + 50) // 100
    if ten_thousands:
        return grouped_number(hundreds / 100, decimals=2)
    return grouped_number(hundreds / 10, decimals=1)


def _range(row: dict, prefix: str) -> str:
    """Format two saved percentile endpoints for a distribution.

    Returns:
        A bounded numerical interval or an unknown marker.
    """
    low, high = row.get(f"{prefix}_low"), row.get(f"{prefix}_high")
    return (
        "—"
        if low is None or high is None
        else (
            grouped_number(low, decimals=0)
            + "–"
            + grouped_number(high, decimals=0)
        )
    )


def _pie(
    rows: list[dict],
    dimension: str,
    total: int,
    interface: Interface,
    importance_codes: tuple[str, ...],
) -> list[dict]:
    """Position saved categories and format their exact share labels.

    Returns:
        Sector geometry and accessible labels without regrouping data.
    """
    categories = []
    for row in rows:
        code = row["grade" if dimension == "class" else "importance"]
        if (dimension == "importance" and code not in importance_codes) or (
            dimension == "class" and code in {"A", "AL"} and row["pages"] == 0
        ):
            continue
        fraction = row["pages"] / max(total, 1)
        categories.append({
            **row,
            "label": grade_label(code, interface)
            if dimension == "class"
            else importance_label(code, interface),
            "color": assessment_color(code, dimension),
            "series": importance_codes.index(code)
            if code in importance_codes
            else len(importance_codes),
            "count_label": _number(row["pages"]),
            "share_label": f"{fraction * 100:.1f}%",
        })
    return categories


def quality_grade_group(code: str) -> str:
    """Find the article grade shared by its corresponding lists.

    Returns:
        The group code, or the supplied code without a known group.
    """
    return _GRADE_GROUPS.get(code, code)


def prose_form_grade(code: str) -> bool:
    """Check whether a Chinese grade belongs to the prose form.

    Returns:
        Whether the exact grade is also its article group.
    """
    return quality_grade_group(code) == code


def _chart_grade_counts(rows: list[dict], *, grouped: bool) -> list[dict]:
    """Group chart counts independently of filters.

    Returns:
        Chart totals for each visible grade or combined group.
    """
    if not grouped:
        return rows
    counts: Counter[str] = Counter()
    for row in rows:
        counts[quality_grade_group(row["grade"])] += row["pages"]
    return [{"grade": code, "pages": pages} for code, pages in counts.items()]


def _chart_grade_options(
    codes: list[str] | tuple[str, ...], interface: Interface
) -> list[dict]:
    """Build chart labels from the article grade in each group.

    Returns:
        Ordered chart labels and colors for the selected grades.
    """
    grouped = source_wiki(interface) == "zhwiki"
    return [
        {
            "value": code,
            "label": grade_label(code, interface),
            "color": assessment_color(code, "class"),
        }
        for code in dict.fromkeys(
            quality_grade_group(code) if grouped else code for code in codes
        )
    ]


def _years(data: dict, interface: Interface) -> dict:
    """Prepare exact annual plot values and compact legends.

    Returns:
        Annual chart values and the selected nonempty legend categories.
    """
    coverage = data.get("coverage", {})
    raw_grades = data.get("grade_codes", _GRADES)
    grouped = source_wiki(interface) == "zhwiki"
    grades = _chart_grade_options(raw_grades, interface)
    missing = coverage.get("total", 0) - coverage.get(
        "created",
        coverage.get("dated", 0),
    )
    years = []
    for row in sorted(data.get("years", []), key=itemgetter("year")):
        original = row.get("grades", {})
        counts: Counter[str] = Counter()
        for code in raw_grades:
            group = quality_grade_group(code) if grouped else code
            counts[group] += original.get(code, 0)
        years.append({
            **row,
            "grades": dict(counts),
            "segments": [
                {
                    "grade": grade["value"],
                    "count": counts[grade["value"]],
                    "color": grade["color"],
                    "label": grade["label"],
                }
                for grade in grades
                if counts[grade["value"]]
            ],
        })
    return {
        "years": years,
        "unknown_dates": _number(missing) if missing > 0 else None,
        "year_legend": [
            {
                "grade": grade["value"],
                "label": grade["label"],
                "color": grade["color"],
            }
            for grade in grades
            if any(year["grades"][grade["value"]] for year in years)
        ],
    }


def prose_length_maximum(
    data: dict, *, prose_forms_only: bool = False
) -> float:
    """Share one scale across groups and filters using saved lengths.

    Returns:
        Catalog-wide observed maximum, at least the 25,000 linear limit.
    """
    selection = data.get("selection")
    values = (
        (
            item["value"]
            for cell in selection.get("cells", [])
            if not prose_forms_only or prose_form_grade(cell["grade"])
            for item in cell.get("histogram", [])
            if item["count"] > 0
        )
        if selection is not None
        else (
            row["prose_characters"]
            for row in data.get("articles", [])
            if row.get("prose_characters") is not None
            and (not prose_forms_only or prose_form_grade(row["grade"]))
        )
    )
    return max(
        data.get("prose_linear_maximum", CHINESE_PROSE_LINEAR),
        max(values, default=0),
    )


def prose_length_position(
    prose: float, maximum: float, linear: float = CHINESE_PROSE_LINEAR
) -> float:
    """Reserve 90% for the linear range and compress the tail by log.

    The shared observed maximum closes the logarithmic tail at 100%.
    Zero or missing observations never change the fixed linear segment.

    Returns:
        SVG coordinate between zero and 1,000, inclusive.
    """
    if prose <= linear:
        return max(0, prose / linear * 900)
    if maximum <= linear:
        return 900
    return min(
        1000,
        900 + 100 * log(prose / linear) / log(maximum / linear),
    )


def _importance_plot_adjustments(
    data: dict,
    selection: dict,
) -> dict[str, tuple[Counter[str], dict | None]]:
    """Remove list pages from prepared Chinese importance distributions.

    Returns:
        List page counts and replacement curves for importance groups
        that contain measured list pages.
    """
    grades = {row["grade"] for row in data.get("grade_totals", [])}
    removed: dict[str, Counter[str]] = defaultdict(Counter)
    selected = []
    for cell in selection.get("cells", []):
        grade = cell["grade"]
        if grade not in grades:
            continue
        if prose_form_grade(grade):
            selected.append(cell)
        else:
            counts = removed[cell["importance"]]
            counts["pages"] += cell["pages"]
            counts["measured"] += cell["measured"]
    affected = {
        level for level, counts in removed.items() if counts["measured"]
    }
    corrected = {
        row["importance"]: row
        for row in quartiles(
            [cell for cell in selected if cell["importance"] in affected],
            [grade for grade in grades if prose_form_grade(grade)],
            selection.get("last_year", 9999),
            first_year=selection.get("first_year", LEGACY_FIRST_YEAR),
            include_density=True,
            include_intervals=True,
        )
        if row["group"] == "importance"
    }
    return {
        level: (
            counts,
            corrected.get(level, {}) if level in affected else None,
        )
        for level, counts in removed.items()
    }


def _lengths(
    data: dict,
    interface: Interface,
    maximum: float,
) -> list[dict]:
    """Position saved percentile intervals on a shared visual scale.

    Returns:
        Localized ranges on the shared linear and logarithmic scale.
    """
    selection = data.get("selection") or {}
    linear = data.get("prose_linear_maximum", CHINESE_PROSE_LINEAR)
    importance_codes = data.get("importance_codes", _IMPORTANCE)
    adjustments = (
        _importance_plot_adjustments(data, selection)
        if source_wiki(interface) == "zhwiki"
        else {}
    )
    quartile_lookup = {
        (row["group"], row[row["group"]]): row
        for row in quartiles(
            selection.get("cells", []) if "length_groups" not in data else [],
            [row["grade"] for row in data.get("grade_totals", [])],
            selection.get("last_year", 9999),
            first_year=selection.get("first_year", LEGACY_FIRST_YEAR),
            include_density=True,
        )
    }
    for dimension, groups in data.get("length_groups", {}).items():
        for value, row in groups.items():
            quartile_lookup[dimension, value] = {
                **row,
                "p25": row["quartiles"][0],
                "p50": row["quantiles"][2],
                "p75": row["quartiles"][1],
                "density": [
                    {"position": position, "density": density}
                    for position, density in row["density"]
                ],
            }
    visible = [
        row
        for row in data.get("lengths", [])
        if not (
            (
                row["group"] == "importance"
                and row["importance"] not in importance_codes
            )
            or (
                row["group"] == "grade"
                and row["grade"] in {"A", "AL"}
                and row["pages"] == 0
            )
        )
    ]
    lengths = []
    for length in visible:
        row = length
        points = quartile_lookup.get(
            (row["group"], row["grade"] or row["importance"]),
            {},
        )
        if adjustment := adjustments.get(row["importance"]):
            removed, corrected = adjustment
            row = {
                **row,
                "pages": row["pages"] - removed["pages"],
                "measured": row["measured"] - removed["measured"],
            }
            if corrected is not None:
                points = corrected
                row.update(
                    median_characters=points.get("p50"),
                    density=points.get("density", []),
                    **{name: points.get(name) for name in LENGTH_INTERVALS},
                )
        low, high = row.get("central_68_low"), row.get("central_68_high")
        median = row.get("median_characters", points.get("p50"))
        lengths.append({
            **row,
            "density": points.get("density", row.get("density", [])),
            "label": grade_label(row["grade"], interface)
            if row["group"] == "grade"
            else interface.text(f"assessment.importance.{row['importance']}"),
            "median_label": _number(median),
            "range_68": _range(row, "central_68"),
            "range_95": _range(row, "central_95"),
            "low": round(prose_length_position(low or 0, maximum, linear), 2),
            "width": round(
                prose_length_position(high or 0, maximum, linear)
                - prose_length_position(low or 0, maximum, linear),
                2,
            ),
            "median_x": round(
                prose_length_position(median or 0, maximum, linear), 2
            ),
            "mean": points.get("mean"),
            "mean_x": round(
                prose_length_position(points["mean"], maximum, linear),
                2,
            )
            if points.get("mean") is not None
            else None,
            "marker_titles": {
                key: interface.text(
                    f"quality_analysis.violin_{key}",
                    value=grouped_number(value / 1000, decimals=1)
                    if value is not None
                    else "—",
                    unit=interface.text("quality_analysis.words"),
                )
                for key, value in (
                    ("minimum", points.get("minimum")),
                    ("p25", points.get("p25")),
                    ("p50", median),
                    ("p75", points.get("p75")),
                    ("maximum", points.get("maximum")),
                    ("mean", points.get("mean")),
                )
            },
            "extrema": [
                {
                    "kind": kind,
                    "value": points[kind],
                    "x": round(
                        prose_length_position(points[kind], maximum, linear),
                        2,
                    ),
                }
                for kind in ("minimum", "maximum")
                if points.get(kind) is not None
            ],
            "quartiles": [
                {
                    "percentile": percentile,
                    "value": points[f"p{percentile}"],
                    "x": round(
                        prose_length_position(
                            points[f"p{percentile}"],
                            maximum,
                            linear,
                        ),
                        2,
                    ),
                }
                for percentile in (25, 75)
                if points.get(f"p{percentile}") is not None
            ],
            "summary": interface.text(
                "quality_analysis.violin_summary",
                pages=_number(row.get("pages")),
                measured=_number(row.get("measured")),
                minimum=_percentile_label(points.get("minimum")),
                p25=_percentile_label(points.get("p25")),
                p50=_percentile_label(median),
                p75=_percentile_label(points.get("p75")),
                maximum=_percentile_label(points.get("maximum")),
            ),
            "color": assessment_color(
                row["grade"] or row["importance"],
                "class" if row["group"] == "grade" else "importance",
            ),
        })
    return lengths


def _percentile_label(value: float | None) -> str:
    """Round lengths to two significant digits without decimal places.

    Returns:
        A grouped integer with half values rounded up, or unknown.
    """
    if value is None:
        return "—"
    if value == 0:
        return "0"
    step = 10 ** max(0, floor(log10(value)) - 1)
    return grouped_number(floor(value / step + 0.5) * step)


def cohort_assessment_date(row: dict) -> str | None:
    """Read the date used for assessment evidence and coverage.

    Returns:
        The banner date, or the listing date for a legacy catalog.
    """
    return row.get("assessment_date", row.get("listed_date"))


def cohort_year(row: dict) -> int | None:
    """Read the selected cohort year from a prepared article record.

    Returns:
        Creation year for current catalogs or the original assessment
        year for a legacy assessment-year catalog.
    """
    if "creation_year" in row:
        return row["creation_year"]
    date = cohort_assessment_date(row)
    return int(date[:4]) if date else None


def coverage_diagnostic_url(
    row: dict,
    saved: dict,
    kind: str,
) -> str | None:
    """Link public lookup evidence from saved revision or article IDs.

    Returns:
        The failing talk revision's fixed diff, the article revision,
        or the article's public history.
    """
    host = (
        "en.wikipedia.org"
        if row.get("source_wiki") == "enwiki"
        else "zh.wikipedia.org"
    )
    if kind == "dates" and saved.get("date_status") not in {
        "automatic_list",
        "automatic_grade",
    }:
        revision = saved.get("date_failure_revision")
        if type(revision) is int and revision > 0:
            return f"https://{host}/wiki/Special:Diff/{revision}"
    if kind == "authorship":
        revision = row.get("article_revision_id")
        if type(revision) is int and revision > 0:
            return f"https://{host}/wiki/Special:PermanentLink/{revision}"
        page = row.get("page_id")
        if type(page) is int and page > 0:
            return f"https://{host}/w/index.php?curid={page}&action=history"
    return None


def article_assessment_date(
    row: dict,
    saved: dict,
) -> tuple[str | None, str | None]:
    """Select the date displayed and sorted in article tables.

    Args:
        row: Saved article with its projected listing date.
        saved: Additional evidence for the same saved article.

    Returns:
        The display date and source of verified banner evidence.
    """
    if row.get("grade") not in QUALITY_GRADES:
        return cohort_assessment_date(row), None
    banner_date = row.get("assessment_date", saved.get("banner_grade_date"))
    return banner_date, "banner" if banner_date else None


def article_pager(
    page: dict,
    total: int,
    size: int,
    page_url: Callable[[int], str],
    interface: Interface,
) -> dict:
    """Format the selected range for the shared native table pager.

    Returns:
        The displayed range, page size choices and navigation links.
    """
    current, pages, offset = page["page"], page["pages"], page["offset"]
    return {
        "page": current,
        "page_count": pages,
        "total": total,
        "size": size,
        "size_choices": ARTICLE_PAGE_SIZES,
        "label": interface.text(
            "reports.page_status",
            start=grouped_number(offset + bool(total)),
            end=grouped_number(offset + len(page["items"])),
            total=grouped_number(total),
        ),
        **{
            key: page_url(target) if target is not None else None
            for key, target in (
                ("first", 1 if current > 1 else None),
                ("previous", current - 1 if current > 1 else None),
                ("next", current + 1 if current < pages else None),
                ("last", pages if current < pages else None),
            )
        },
    }


def _article_dates(row: dict, saved: dict, interface: Interface) -> dict:
    """Keep the observed banner date and registered milestone separate.

    Returns:
        Table values for the assessment, milestone and review evidence.
    """
    date, source = article_assessment_date(row, saved)
    cohort_date = cohort_assessment_date(row)
    reviewed = row.get("grade") in QUALITY_GRADES
    milestone = row.get("listed_date") if reviewed else None
    return {
        "assessment_date": date,
        "assessment_year": cohort_date[:4] if cohort_date else None,
        "listed_date_source": source,
        "date_label": interface.table_date(date) if date else None,
        "milestone_date": milestone,
        "milestone_date_label": interface.table_date(milestone)
        if milestone
        else None,
        "review_url": None
        if reviewed
        else review_url({
            "nomination_link": row.get("listed_review_link"),
            "title": row["title"],
        }),
    }


def article_editor_label(name: str | None, interface: Interface) -> str | None:
    """Label a creator or last editor consistently with main authors.

    Returns:
        The saved account name, anonymous label or a missing value.
    """
    if not name:
        return None
    if "." not in name and ":" not in name:
        return name
    try:
        ip_address(name)
    except ValueError:
        return name
    return interface.text("quality_analysis.anonymous_user")


def _article_editors(saved: dict, interface: Interface) -> dict:
    """Link publicly named creators and last editors on their wiki.

    Returns:
        Display labels and optional account links for known editors.
    """
    editors = {}
    for key in ("creator", "last_editor"):
        name = saved.get(key)
        if label := article_editor_label(name, interface):
            editors[key] = {
                "label": label,
                "url": title_url(f"User:{name}", source_wiki(interface))
                if label == name
                else None,
            }
    return editors


def article_rows(
    data: dict,
    interface: Interface,
    *,
    details: bool = True,
) -> list[dict]:
    """Localize requested saved rows and their exact revision links.

    Args:
        data: Saved article rows and their metadata.
        interface: Negotiated interface language.
        details: Include full inline dialogs and filter evidence.
            Paged rows carry just the display data for their popups.

    Returns:
        Article table rows with missing observations preserved.
    """
    articles = []
    metadata = data.get("article_metadata", {})
    wiki = source_wiki(interface)
    grades = assessment_ranks(ENGLISH_GRADES if wiki == "enwiki" else _GRADES)
    priorities = assessment_ranks(
        DIRECTORY_IMPORTANCE if wiki == "enwiki" else _IMPORTANCE
    )
    for row in data.get("articles", []):
        page_id = row["page_id"]
        listed = row.get("listed_date")
        saved = metadata.get(str(page_id), {})
        importance = row.get("importance") or "Unknown"
        authorship = _authorship(row, interface)
        contributors = _main_contributors(authorship, interface)
        title = article_title(row["title"], interface)
        article = {
            **(row if details else {}),
            "page_id": page_id,
            "title": row["title"],
            "grade": row["grade"],
            "listed_date": listed,
            **_article_dates(row, saved, interface),
            **_article_editors(saved, interface),
            **(
                {"creation_year": row["creation_year"]}
                if "creation_year" in row
                else {}
            ),
            "prose_characters": row.get("prose_characters"),
            "source_bytes": row.get("source_bytes"),
            "default_selected": bool(
                row["grade"] in QUALITY_GRADES or data.get("all_grades"),
            ),
            "title_label": title,
            "url": title_url(row["title"], wiki),
            "grade_label": row.get("grade_label")
            or grade_label(row["grade"], interface),
            "grade_color": assessment_color(row["grade"], "class"),
            "grade_order": grades.get(row["grade"], ""),
            "importance": importance,
            "importance_label": row.get("importance_label")
            or importance_label(importance, interface),
            "importance_color": assessment_color(importance, "importance"),
            "importance_order": priorities.get(importance, ""),
            "characters_label": prose_label(row.get("prose_characters")),
            "contributors": contributors,
            "authorship_popup_id": f"quality-article-{page_id}-authorship",
            "authorship_popup_title": interface.text(
                "quality_analysis.authorship_details",
                title=title,
            ),
            "article_popup_id": f"quality-article-{page_id}-details",
            "article_popup_title": interface.text(
                "quality_analysis.article_details",
                title=title,
            ),
            "authorship": authorship,
            "source_label": kilobyte_label(row.get("source_bytes")),
        }
        if wiki == "enwiki":
            article.update(
                source_wiki=wiki,
                talk_url=title_url("Talk:" + row["title"], wiki),
                zh_title=saved.get("zh_title"),
                zh_url=saved.get("zh_url"),
                zh_grade=saved.get("zh_grade"),
                zh_grade_color=saved.get("zh_grade_color"),
            )
        else:
            article.update(
                daily_views=saved.get("daily_views"),
                daily_views_label=_number(saved.get("daily_views")),
            )
        if details:
            article.update(
                main_authors=[author["name"] for author in contributors],
                main_author_labels=[
                    author["label"] for author in contributors
                ],
                significant_authors=[
                    author["name"] for author in authorship["editors"]
                ]
                if authorship["available"]
                else [],
                details=_article_details(
                    row,
                    saved,
                    interface,
                ),
                source_url=_revision_url(row.get("article_revision_id"), wiki),
            )
        else:
            article["popup"] = _page_popup(row, saved, authorship, interface)
            article["authorship"] = {
                "available": authorship["available"],
                "main_available": authorship["main_available"],
            }
        articles.append(article)
    return articles


def _page_popup(
    row: dict, saved: dict, proof: dict, interface: Interface
) -> dict | None:
    """Keep one row's measured values and public editor display data.

    Returns:
        The data shared by both detail links, or none if unmeasured.
    """
    popup = _detail_measurements(row, saved, interface)
    if not proof["available"] and all(item is None for item in popup.values()):
        return None
    if proof["available"]:
        columns = (
            "name",
            "url",
            "prose_characters",
            "raw_bytes",
            "bytes_title",
            "share_label",
        )
        popup["authorship"] = {
            "available": True,
            "range_end": {"url": end["url"]}
            if (end := proof["range_end"])
            else None,
            "editors": [
                {key: editor[key] for key in columns}
                for editor in proof["editors"]
            ],
            "summary_rows": proof["summary_rows"],
        }
    if source_wiki(interface) == "enwiki":
        popup.update(
            source_wiki="enwiki",
            talk_url=title_url("Talk:" + row["title"], "enwiki"),
            revision_id=row.get("article_revision_id"),
        )
    return popup


def _edit_activity(years: list[dict]) -> dict | None:
    """Supply saved annual counts and their peak to the browser.

    Returns:
        Annual observations and the earliest year tied for peak edits.
    """
    if not years:
        return None
    peak = max(row["edits"] for row in years)
    peak_year = min(row["year"] for row in years if row["edits"] == peak)
    return {
        "years": years,
        "peak_year": peak_year,
        "peak_label": f"{peak_year} · {grouped_number(peak)}",
    }


def article_edit_times(
    row: dict, saved: dict
) -> tuple[str | None, str | None]:
    """Read the article's recorded creation and latest edit times.

    Returns:
        The two timestamps, using attribution's end only at the
        article's recorded head revision.
    """
    proof = row.get("authorship") or {}
    created = (
        saved.get("created_at")
        or proof.get("range_start_timestamp")
        or row.get("authorship_start_timestamp")
    )
    latest = saved.get("latest_at")
    revision = row.get("article_revision_id")
    if not latest and revision:
        if revision == proof.get("range_end_revision"):
            latest = proof.get("range_end_timestamp")
        elif revision == row.get("authorship_end_revision"):
            latest = row.get("authorship_end_timestamp")
    return created, latest


def _edit_timestamp(
    value: str | None, url: str | None, interface: Interface
) -> dict | None:
    """Keep the source instant and a comparable UTC key for the browser.

    Returns:
        Minute labels and a full sort key, or no time when unavailable.
    """
    if (instant := timestamp(value)) is None:
        return None
    return {
        "value": value,
        "label": utc_time(value),
        "table_label": (
            f"{interface.table_date(instant.date().isoformat())} "
            f"{instant:%H:%M}"
        ),
        "sort": instant.isoformat(),
        **({"url": url} if url else {}),
    }


def _detail_measurements(row: dict, saved: dict, interface: Interface) -> dict:
    """Return the measured fields shared by inline and paged dialogs."""
    created, latest = article_edit_times(row, saved)
    wiki = source_wiki(interface)
    proof = row.get("authorship") or {}
    start_time = proof.get("range_start_timestamp") or row.get(
        "authorship_start_timestamp"
    )
    start_revision = proof.get("range_start_revision") or row.get(
        "authorship_start_revision"
    )
    creation_link = (
        _revision_url(start_revision, wiki)
        if created
        and start_time
        and timestamp(created) == timestamp(start_time)
        else None
    )
    trend = saved.get("assessment_trend") or {}
    prose = saved.get("prose") or []
    return {
        "created": _edit_timestamp(created, creation_link, interface),
        "latest": _edit_timestamp(
            latest,
            _revision_url(row.get("article_revision_id"), wiki),
            interface,
        ),
        "activity": _edit_activity(saved.get("years", [])),
        "prose_characters": row.get("prose_characters"),
        "source_bytes": row.get("source_bytes"),
        **(
            {
                "history": chart_presentation(
                    {"created_at": created, "prose": prose}, trend, interface
                )
                if prose or trend
                else None,
            }
            if wiki == "zhwiki"
            else {}
        ),
    }


def _article_details(row: dict, saved: dict, interface: Interface) -> dict:
    """Localize full-article measurements and edit metadata.

    Returns:
        Available timestamps, lengths, and editing activity.
    """
    return {
        **_detail_measurements(row, saved, interface),
        "date_status": saved.get("date_status"),
        "date_diagnostic_url": coverage_diagnostic_url(row, saved, "dates"),
        "authorship_status": saved.get("authorship_status"),
        "authorship_diagnostic_url": coverage_diagnostic_url(
            row,
            saved,
            "authorship",
        ),
        "length_status": saved.get("length_status"),
        "characters_label": prose_label(row.get("prose_characters")),
        "source_label": kilobyte_label(row.get("source_bytes")),
        "unknown": interface.text("data.unknown"),
    }


def _revision_url(value: object, wiki: str = "zhwiki") -> str | None:
    """Link a retained positive revision without inventing a boundary.

    Returns:
        A source Wikipedia oldid URL, or none without a known revision.
    """
    if type(value) is not int or value <= 0:
        return None
    return f"https://{wiki.removesuffix('wiki')}.wikipedia.org/w/index.php?oldid={value}"


def _authorship(
    row: dict,
    interface: Interface,
    *,
    details: bool = True,
) -> dict:
    """Format saved attribution boundaries and qualifying contributors.

    Returns:
        Dialog labels preserving independently missing range endpoints.
    """
    source = row.get("authorship") or {
        "available": row.get("authorship_available"),
        "eligible_bytes": row.get("authorship_eligible_bytes"),
        "summary": row.get("authorship_summary"),
        "contributors": row.get("authorship_editors", []),
        **{
            f"range_{boundary}_{field}": row.get(
                f"authorship_{boundary}_{field}",
            )
            for boundary in ("start", "end")
            for field in ("revision", "timestamp")
        },
    }
    editors = [
        _editor(editor, interface)
        for editor in source.get("contributors", [])
        if editor.get("share", 0) >= SIGNIFICANT_SHARE_THRESHOLD
    ]
    available = bool(source.get("available"))
    legacy_main = row.get("main_credit")
    wiki = source_wiki(interface)
    attribution = {
        "available": available,
        "main_available": available
        and all(
            editor["share"] <= MAIN_SHARE_THRESHOLD
            or editor["prose_characters"] is not None
            for editor in editors
        ),
        "editors": editors,
        **(
            {
                "main_editors": [
                    _editor(editor, interface) for editor in legacy_main
                ],
                "main_available": True,
            }
            if not available and legacy_main is not None
            else {}
        ),
        **(
            {"main_minimum": MAIN_MIN_PROSE_CHARACTERS // 2}
            if wiki == "enwiki"
            else {}
        ),
    }
    if not details:
        return attribution
    boundaries = {}
    for boundary in ("start", "end"):
        revision = source.get(f"range_{boundary}_revision")
        instant = source.get(f"range_{boundary}_timestamp")
        url = _revision_url(revision, wiki)
        label = str(revision)
        if instant:
            label += " · " + interface.date(str(instant)[:10])
        boundaries[f"range_{boundary}"] = (
            {
                "url": url,
                "label": label,
                "date": interface.date(str(instant)[:10]) if instant else None,
            }
            if url
            else None
        )
    return {
        **attribution,
        **boundaries,
        "eligible_bytes_label": _number(source.get("eligible_bytes")),
        "summary_rows": _authorship_summary(source, interface),
    }


def _authorship_summary(source: dict, interface: Interface) -> list[dict]:
    """Label matching-revision totals and editors below the threshold.

    Returns:
        Other and total editor rows when full evidence was retained.
    """
    summary = source.get("summary")
    if not source.get("available") or not summary:
        return []
    output = []
    eligible = source.get("eligible_bytes")
    for role in ("other", "total"):
        data = summary[role]
        hidden = role == "other" and data["editors"] == 0
        if hidden and not data["raw_bytes"]:
            continue
        share = (
            data["bytes"] / eligible
            if eligible and data["bytes"] is not None
            else None
        )
        output.append({
            "index": "-"
            if role == "other"
            else interface.text("quality_analysis.editor_total"),
            "total": role == "total",
            "label": interface.text(
                "quality_analysis.editors_hidden"
                if hidden
                else f"quality_analysis.editors_{role}",
                count=data["editors"],
            ),
            "prose_characters": data["prose_characters"],
            "characters_label": prose_label(data["prose_characters"]),
            "raw_bytes": data["raw_bytes"],
            "bytes_label": kilobyte_label(data["raw_bytes"]),
            "share_label": f"{share * 100:.1f}%" if share is not None else "—",
        })
    return output


def _editor(source: dict, interface: Interface) -> dict:
    """Link registered accounts and public IP contributions correctly.

    Returns:
        Escaped display values with no invented account for unknown IDs.
    """
    identity = source["editor"]
    name = source.get("name")
    wiki = source_wiki(interface)
    url = title_url(f"User:{name}", wiki) if name else None
    if identity.startswith("0|"):
        name = identity[2:]
        try:
            ip_address(name)
        except ValueError:
            name, url = None, None
        else:
            url = title_url(f"Special:Contributions/{name}", wiki)
    raw_bytes = source.get("raw_bytes")
    share = source.get("share")
    return {
        "name": name
        or interface.text("quality_analysis.unknown_editor", editor=identity),
        "url": url,
        "anonymous": identity.startswith("0|"),
        "user_id": identity
        if fullmatch(r"[1-9][0-9]{0,9}", identity)
        else None,
        "share": share,
        "prose_characters": source.get("prose_characters"),
        "raw_bytes": raw_bytes,
        "share_label": f"{share * 100:.1f}%" if share is not None else "—",
        "characters_label": prose_label(source.get("prose_characters")),
        "bytes_label": kilobyte_label(raw_bytes),
        "bytes_title": _number(raw_bytes) if raw_bytes is not None else None,
    }


def _main_editors(proof: dict) -> list[dict]:
    """Require a share above 33% and 500 attributed prose units.

    Returns:
        Saved editor observations that meet both thresholds.
    """
    if "main_editors" in proof:
        return proof["main_editors"]
    if not proof["available"]:
        return []
    minimum = proof.get("main_minimum", MAIN_MIN_PROSE_CHARACTERS)
    return [
        editor
        for editor in proof["editors"]
        if editor["share"] > MAIN_SHARE_THRESHOLD
        and editor["prose_characters"] is not None
        and editor["prose_characters"] >= minimum
    ]


def _main_contributors(proof: dict, interface: Interface) -> list[dict]:
    """Describe the authors of each article.

    Returns:
        Raw filter identities and separate display labels and links.
    """
    return [
        {
            "name": editor["name"],
            "label": interface.text("quality_analysis.anonymous_user")
            if editor["anonymous"]
            else editor["name"],
            "url": None if editor["anonymous"] else editor["url"],
            **(
                {"article_label": "Renamed user ..."}
                if fullmatch(r"Renamed user [0-9a-f]{32}", editor["name"])
                else {}
            ),
        }
        for editor in _main_editors(proof)
    ]


def catalog_article(
    row: dict,
    interface: Interface,
    saved: dict | None = None,
) -> list:
    """Encode one deferred article with consistent contributor roles.

    Returns:
        Compact article values, observed proof and display descriptors.
    """
    proof = _authorship(row, interface)
    main = _main_contributors(proof, interface)
    saved = saved or {}
    dates = _article_dates(row, saved, interface)
    extra = [row["creation_year"]] if "creation_year" in row else []
    if "daily_views" in saved:
        extra = [row.get("creation_year"), saved["daily_views"]]
    return [
        *(
            (row.get(key) or "Unknown")
            if key == "importance"
            else row.get(key)
            for key in (
                "page_id",
                "title",
                "grade",
                "importance",
                "listed_date",
                "listed_oldid",
                "prose_characters",
                "source_bytes",
            )
        ),
        [editor["name"] for editor in main],
        article_title(row["title"], interface),
        dates["date_label"],
        proof if proof["available"] else None,
        dates["review_url"],
        main,
        {
            **_article_details(row, saved, interface),
            **_article_editors(saved, interface),
        },
        dates["assessment_date"],
        dates["listed_date_source"],
        dates["milestone_date"],
        dates["milestone_date_label"],
        dates["assessment_year"],
        *extra,
    ]


def comparison_details(
    rows: list[dict],
    articles: list[dict],
    metadata: dict,
    interface: Interface,
) -> list[dict]:
    """Attach article details to the selected comparison rows.

    Returns:
        Records with available measurements and contributor evidence.
        A category-only page can open details without a catalog entry.
    """
    page_ids = {row["page_id"] for row in rows}
    matched = {
        row["page_id"]: row for row in articles if row["page_id"] in page_ids
    }
    return [
        {
            **row,
            "article": catalog_article(
                matched.get(row["page_id"], {**row, "listed_date": None}),
                interface,
                metadata.get(str(row["page_id"])),
            ),
        }
        for row in rows
    ]


def contributor_names(row: dict, interface: Interface) -> dict:
    """Use the same evidence thresholds in display and search.

    Returns:
        Names, labels and evidence availability for each role.
    """
    proof = _authorship(row, interface, details=False)
    main = _main_contributors(proof, interface)
    # Both named accounts and public IPs have a source link. An
    # unresolved identity cannot establish absence for a name query.
    return {
        "main_available": proof["main_available"]
        and all(editor["url"] for editor in _main_editors(proof)),
        "significant_available": proof["available"]
        and all(editor["url"] for editor in proof["editors"]),
        "main": [editor["name"] for editor in main],
        "labels": [editor["label"] for editor in main],
        "significant": [editor["name"] for editor in proof["editors"]]
        if proof["available"]
        else [],
    }


def main_author_directory(
    articles: list[dict],
    authors: list[dict],
) -> list[dict]:
    """Apply the website threshold to the registered-author directory.

    Returns:
        Author records containing only articles meeting both thresholds.
    """
    interface = Interface("en")
    qualified = {}
    identities = defaultdict(set)
    names = defaultdict(set)
    contributions = defaultdict(list)
    for row in articles:
        proof = _authorship(row, interface)
        if proof["available"]:
            for editor in proof["editors"]:
                if editor["url"] and not editor["anonymous"]:
                    contributions[editor["name"]].append((
                        row["page_id"],
                        editor["prose_characters"],
                        editor["raw_bytes"],
                    ))
        editors = [
            author
            for author in _main_editors(proof)
            if author["url"] is not None and not author["anonymous"]
        ]
        qualified[row["page_id"]] = {author["name"] for author in editors}
        for author in editors:
            if user_id := author["user_id"]:
                identities[author["name"]].add(user_id)
                names[user_id].add(author["name"])
    output = []
    for author in authors:
        selected = [
            {
                **article,
                "coauthors": [
                    name
                    for name in article.get("coauthors", [])
                    if name in qualified.get(article.get("page_id"), set())
                ],
            }
            for article in author["articles"]
            if author["name"] in qualified.get(article.get("page_id"), set())
        ]
        if selected:
            ids = identities[author["name"]]
            user_id = next(iter(ids)) if len(ids) == 1 else None
            output.append({
                **author,
                "user_id": user_id if len(names[user_id]) == 1 else None,
                "articles": selected,
                "contributions": contributions[author["name"]],
                "credit": len(selected),
                "grades": {
                    grade: sum(
                        article["grade"] == grade for article in selected
                    )
                    for grade in author["grades"]
                },
            })
    return output


def contribution_weights(
    articles: list[dict], interface: Interface
) -> dict[int, int] | None:
    """Index the current Chinese quality weights by subject page ID.

    Returns:
        One weight per page, or none for the English directory.
    """
    if source_wiki(interface) != "zhwiki":
        return None
    return {row["page_id"]: _GRADE_WEIGHTS[row["grade"]] for row in articles}


def author_contribution_totals(
    contributions: list[tuple[int, int | None, int | None]],
    page_ids: set[int] | None,
    weights: dict[int, int] | None = None,
) -> dict[str, int | None]:
    """Sum prose, source bytes and weighted prose in the selection.

    Returns:
        Totals with null for a metric lacking any measured contribution.
    """
    prose = size = weighted = None
    for page_id, characters, raw_bytes in contributions:
        if page_ids is not None and page_id not in page_ids:
            continue
        if characters is not None:
            prose = (prose or 0) + characters
            if weights is not None:
                weighted = (weighted or 0) + characters * weights[page_id]
        if raw_bytes is not None:
            size = (size or 0) + raw_bytes
    totals = {"prose": prose, "bytes": size}
    if weights is not None:
        totals["weighted"] = weighted
    return totals


def weighted_page_score(row: dict, weights: dict[int, int]) -> int | None:
    """Score a single article using the editor's surviving prose.

    Returns:
        Exact weighted contribution or an unknown observation.
    """
    prose = row["prose_characters"]
    return None if prose is None else prose * weights[row["page_id"]]


def weighted_measurement(score: int | None) -> dict:
    """Format a contributor's score for one page or a selection.

    Returns:
        Exact thousandths of a point and the displayed whole points.
    """
    thousands = None if score is None else score // 1000
    return {
        "weighted_contribution": score,
        "weighted_contribution_label": _number(thousands),
    }


def author_contribution_measurements(
    contributions: list[tuple[int, int | None, int | None]],
    page_ids: set[int] | None,
    weights: dict[int, int] | None = None,
    *,
    ten_thousands: bool = False,
) -> dict[str, int | str | None]:
    """Measure a contributor's selected pages.

    Returns:
        Attributed totals with their display labels.
    """
    totals = author_contribution_totals(contributions, page_ids, weights)
    measurements = {
        "contributed_prose": totals["prose"],
        "contributed_prose_label": prose_label(
            totals["prose"], ten_thousands=ten_thousands
        ),
        "contributed_bytes": totals["bytes"],
        "contributed_bytes_label": kilobyte_label(totals["bytes"]),
    }
    if weights is not None:
        measurements.update(weighted_measurement(totals["weighted"]))
    return measurements


def significant_count_measurement(
    contributions: list[tuple[int, int | None, int | None]],
    page_ids: set[int] | None,
    interface: Interface,
) -> dict:
    """Count significant contributions within the selected articles.

    Returns:
        The sortable article count and its localized display fields.
    """
    count = len({
        page_id
        for page_id, _, _ in contributions
        if page_ids is None or page_id in page_ids
    })
    return {
        "significant_count": count,
        "significant_count_display": article_count_label(count, interface),
    }


def contributor_edit_totals(
    metadata: dict, page_ids: set[int]
) -> tuple[Counter[str], Counter[str], int]:
    """Sum public edit counts for the selected exact article heads.

    Returns:
        Edits and pages by editor, and the count of measured histories.
    """
    totals: Counter[str] = Counter()
    edited: Counter[str] = Counter()
    observed = 0
    for page_id in page_ids:
        counts = metadata.get(str(page_id), {}).get("edit_counts")
        if counts is not None:
            totals.update(counts)
            edited.update(counts.keys())
            observed += 1
    return totals, edited, observed


def edit_count_measurement(
    name: str,
    totals: tuple[Counter[str], Counter[str], int],
    selected: int,
) -> dict:
    """Format a contributor's public edits and history coverage.

    Returns:
        Counts for edits and edited articles, with partial labels.
    """
    counts, pages, observed = totals
    count = counts[name] if observed else None
    articles = pages[name] if observed else None
    prefix = "≥" if 0 < observed < selected else ""
    return {
        "edit_count": count,
        "edit_count_label": _number(count),
        "edited_article_count": articles,
        "edited_article_count_label": prefix + _number(articles),
    }


def _author_article(article: dict, prefix: str) -> dict:
    """Give each contributor dialog a unique attribution popup.

    Returns:
        An article row with a dialog-specific popup identifier.
    """
    return {
        **article,
        "authorship_popup_id": f"{prefix}-{article['authorship_popup_id']}",
        "article_popup_id": f"{prefix}-{article['article_popup_id']}",
    }


def prepare_author_summaries(
    authors: list[dict],
    selected_ids: set[int] | None,
    interface: Interface,
    weights: dict[int, int] | None = None,
) -> None:
    """Label profiles and apply the directory's default score order."""
    for author in authors:
        name = author["name"]
        prefix = (
            f"quality-author-user-{author['user_id']}"
            if author["user_id"]
            else author["popup_id"]
        )
        author.update(
            significant_popup_id=f"{prefix}-significant",
            info_title=interface.text(
                "quality_authorship.author_info",
                name=name,
            ),
            **author_contribution_measurements(
                author["contributions"],
                selected_ids,
                weights,
                ten_thousands=interface.message_locale != "en",
            ),
        )
        if weights is not None:
            author.update(
                significant_count_measurement(
                    author["contributions"], selected_ids, interface
                )
            )
    score = "contributed_prose" if weights is None else "weighted_contribution"
    authors.sort(
        key=lambda author: (
            author[score] is not None,
            author[score] or 0,
        ),
        reverse=True,
    )
    for number, author in enumerate(authors, 1):
        author["number"] = number


def prepare_author_articles(
    authors: list[dict],
    analysis: dict,
    interface: Interface,
) -> None:
    """Order Chinese profile articles by weighted credit."""
    page_ids = {
        page_id
        for author in authors
        for page_id, _, _ in author["contributions"]
    }
    if not page_ids:
        return
    selection = analysis.get("selection")
    selected_ids = (
        {
            row["page_id"]
            for row in selection["defaults"][
                int(bool(analysis.get("all_grades")))
            ]["articles"]
        }
        if selection
        else None
    )
    weights = contribution_weights(analysis["articles"], interface)
    prepare_author_summaries(authors, selected_ids, interface, weights)
    rows = article_rows(
        {
            **analysis,
            "articles": [
                row
                for row in analysis["articles"]
                if row["page_id"] in page_ids
            ],
        },
        interface,
    )
    catalog = {
        row["page_id"]: {
            **row,
            "default_selected": selected_ids is None
            or row["page_id"] in selected_ids,
        }
        for row in rows
    }
    for author in authors:
        significant_id = author["significant_popup_id"]
        prefix = significant_id.removesuffix("-significant")
        author["articles"] = [
            _author_article(catalog[record["page_id"]], prefix)
            for record in author["articles"]
        ]
        author["project_totals"] = {
            **article_count_label(len(author["articles"]), interface),
            **author_contribution_measurements(author["contributions"], None),
        }
        author["significant_articles"] = [
            {
                **_author_article(catalog[page_id], significant_id),
                "default_selected": True,
                "prose_characters": prose,
                "characters_label": prose_label(prose),
                "source_bytes": size,
                "source_label": kilobyte_label(size),
            }
            for page_id, prose, size in author["contributions"]
        ]
        if weights is not None:
            author["selected_significant_articles"] = [
                {
                    **_author_article(
                        catalog[row["page_id"]], f"{significant_id}-articles"
                    ),
                    **{
                        key: row[key]
                        for key in (
                            "prose_characters",
                            "characters_label",
                            "source_bytes",
                            "source_label",
                        )
                    },
                }
                for row in author["significant_articles"]
            ]
            for row in author["significant_articles"]:
                row.update(
                    weighted_measurement(weighted_page_score(row, weights))
                )
            author["significant_articles"].sort(
                key=lambda row: (
                    row["weighted_contribution"] is not None,
                    row["weighted_contribution"],
                ),
                reverse=True,
            )


def _coverage_cards(data: dict, interface: Interface) -> list[dict]:
    """Describe selected counts, source times and saved preset changes.

    Returns:
        Four coverage counts at the same project observation, with
        comparable publication changes when available.
    """
    rows = data.get("articles", [])
    selection = data.get("selection")
    if selection:
        variant = int(bool(data.get("all_grades")))
        identities = {
            row["page_id"]
            for row in selection["defaults"][variant]["articles"]
        }
        rows = [row for row in rows if row["page_id"] in identities]
    counts = {
        "total": len(rows),
        "length": sum(row.get("prose_characters") is not None for row in rows),
        "dates": sum(cohort_assessment_date(row) is not None for row in rows),
        "authorship": sum(
            bool((row.get("authorship") or {}).get("available"))
            or bool(row.get("authorship_available"))
            for row in rows
        ),
    }
    observed = data.get("observed_at")
    changes = (
        data.get("coverage_change", {})
        if source_wiki(interface) == "zhwiki"
        else {}
    )
    cards = []
    for key, count in counts.items():
        card = {
            "key": key,
            "label": interface.text(f"quality_coverage.{key}"),
            "count": _number(count),
            "updated_at": observed,
            "updated_label": utc_time(observed),
        }
        if type(change := changes.get(key)) is int:
            label = _number(change)
            card["cycle_change_label"] = interface.text(
                "quality_coverage.cycle_change",
                change=f"+{label}" if change > 0 else label,
            )
        cards.append(card)
    return cards


def _matrix_grade_groups(
    grades: list[dict],
    interface: Interface,
) -> list[dict]:
    """Pair article and list grades using the assessment profile.

    Returns:
        Ordered labels and the article or list grades they select.
    """
    groups = {}
    for grade in grades:
        code = grade["value"]
        group = _GRADE_GROUPS[code]
        if group not in groups:
            groups[group] = {
                "value": group,
                "label": interface.text("quality_analysis.featured_grade")
                if group == "FA"
                else grade_label(group, interface),
                "title": "Featured Content"
                if group == "FA" and interface.message_locale == "en"
                else None,
                "grades": [],
            }
        kind = "article" if code == group else "list"
        groups[group]["grades"].append(
            {**grade, "kind": "unassessed" if code == "Unassessed" else kind},
        )
    return list(groups.values())


def _initial_articles(data: dict) -> list[dict]:
    """Select the same page IDs as the directory's first page.

    Returns:
        The requested page or the preset's highest subject IDs.
    """
    if "initial_rows" in data:
        return data["initial_rows"]
    rows = data.get("articles", [])
    if selection := data.get("selection"):
        preset = selection["defaults"][int(bool(data.get("all_grades")))]
        ids = (row["page_id"] for row in preset["articles"])
        first_page = set(nlargest(ARTICLE_PAGE_SIZE, ids))
        rows = [row for row in rows if row["page_id"] in first_page]
    return sorted(rows, key=itemgetter("page_id"), reverse=True)


def quality_analysis_context(
    data: dict,
    interface: Interface,
    *,
    paged: bool = False,
) -> dict:
    """Localize saved metrics and lay out proportional chart marks.

    Args:
        data: Validated saved article rows and precomputed summaries.
        interface: Negotiated interface language.
        paged: Use a separate server-side directory for article details.

    Returns:
        Chart geometry and complete table rows, with explicit coverage.
    """
    coverage = data.get("coverage", {})
    total = coverage.get("total", 0)
    importance_codes = data.get("importance_codes", _IMPORTANCE)
    grouped = source_wiki(interface) == "zhwiki"
    grades = _pie(
        _chart_grade_counts(data.get("grade_totals", []), grouped=grouped),
        "class",
        total,
        interface,
        importance_codes,
    )
    importance = _pie(
        data.get("importance_totals", []),
        "importance",
        total,
        interface,
        importance_codes,
    )
    length_maximum = prose_length_maximum(data, prose_forms_only=grouped)
    lengths = _lengths(data, interface, length_maximum)
    length_lookup = {
        (row["group"], row["grade"] or row["importance"]): row
        for row in lengths
    }
    grades = [
        {**row, "length": length_lookup.get(("grade", row["grade"]))}
        for row in sorted(
            grades,
            key=lambda row: _DISTRIBUTION_GRADES.index(row["grade"]),
        )
    ]
    importance = [
        {**row, "length": length_lookup.get(("importance", row["importance"]))}
        for row in importance
    ]
    selection = data.get("selection")
    matrix = None
    comparison = data.get("assessment_comparison")
    shown = _initial_articles(data)
    if selection:
        default_ids = {row["page_id"] for row in shown}
        if comparison and not paged:
            comparison = {
                **comparison,
                "rows": comparison_details(
                    comparison.get("rows", []),
                    selection["articles"],
                    data.get("article_metadata", {}),
                    interface,
                ),
            }
        codes = [
            code
            for code in data.get("grade_codes", _GRADES)
            if code not in {"A", "AL"}
            or any(row["grade"] == code for row in selection["articles"])
        ]
        matrix = {
            "cells": selection["cells"],
            "assessment_comparison": comparison,
            "length_scale_maximum": length_maximum,
            **(
                {
                    "grade_groups": _GRADE_GROUPS,
                    "distribution_grades": _chart_grade_options(
                        codes, interface
                    ),
                }
                if grouped
                else {}
            ),
            **(
                {"prose_linear_maximum": data["prose_linear_maximum"]}
                if "prose_linear_maximum" in data
                else {}
            ),
            **(
                {
                    "contribution_weights": _GRADE_WEIGHTS,
                    "edit_counts": {
                        key: row["edit_counts"]
                        for key, row in data.get(
                            "article_metadata",
                            {},
                        ).items()
                        if "edit_counts" in row
                    },
                    "public_editors": {
                        key: row["public_editors"]
                        for key, row in data.get(
                            "article_metadata",
                            {},
                        ).items()
                        if "public_editors" in row
                    },
                    "creators": {
                        key: row["creator"]
                        for key, row in data.get(
                            "article_metadata",
                            {},
                        ).items()
                        if row.get("creator")
                    },
                }
                if not paged
                else {}
            ),
            "extra": []
            if paged
            else [
                catalog_article(
                    row,
                    interface,
                    data.get("article_metadata", {}).get(str(row["page_id"])),
                )
                for row in selection["articles"]
                if row["page_id"] not in default_ids
            ],
            "labels": {
                **{
                    key: interface.text(f"quality_analysis.{key}")
                    for key in (
                        "attributed_revision",
                        "authorship_unavailable",
                        "no_top_editors",
                        "unknown_listing",
                        "milestone_date_source",
                        "contributors",
                        "author_filter",
                        "significant_contributors",
                        "editor_share",
                        "editor_bytes",
                        "editor_characters",
                        "editor_bytes_hint",
                        "editor_characters_hint",
                        "words",
                        "contribution_unit",
                        "authorship_details",
                        "article_details",
                        "created",
                        "last_edited",
                        "edit_history",
                        "edit_tooltip",
                        "assessment_history",
                        "prose",
                        "prose_axis",
                        "prose_unit",
                        "prose_tooltip",
                        "source_size",
                        "review",
                        "violin_summary",
                        "violin_range",
                        "violin_single",
                        "violin_minimum",
                        "violin_p25",
                        "violin_p50",
                        "violin_p75",
                        "violin_maximum",
                        "violin_mean",
                        "main_unavailable",
                        "no_main_contributors",
                        "anonymous_user",
                        *(
                            ("daily_views_unit", "daily_views_unit_one")
                            if source_wiki(interface) == "zhwiki"
                            else ()
                        ),
                    )
                },
                "unknown": interface.text("data.unknown"),
                "article": interface.text("quality_authorship.article"),
                "talk": interface.text("activity.link.talk"),
                "close": interface.text("ops.close"),
                "article_count_unit": interface.text(
                    "quality_authorship.articles",
                    count="",
                ),
                "article_count_unit_one": interface.text(
                    "quality_authorship.articles_one",
                    count="",
                ),
            },
            **{
                key: selection[key]
                for key in ("first_year", "last_year")
                if key in selection
            },
            "grades": [
                {
                    "value": code,
                    "label": grade_label(code, interface),
                    "article_label": grade_label(code, interface),
                    "order": data.get("grade_codes", _GRADES).index(code),
                    "distribution_order": _DISTRIBUTION_GRADES.index(code),
                    "color": assessment_color(code, "class"),
                    "checked": code
                    not in {
                        "B",
                        "BL",
                        "C",
                        "CL",
                        "Start",
                        "List",
                        "Stub",
                        "SL",
                        "Unassessed",
                    }
                    or data.get("all_grades"),
                }
                for code in codes
            ],
            "importance": [
                {
                    "value": code,
                    "label": importance_label(code, interface),
                    "article_color": assessment_color(code, "importance"),
                    "order": importance_codes.index(code),
                    "color": assessment_color(code, "importance"),
                }
                for code in data.get(
                    "importance_codes",
                    DIRECTORY_IMPORTANCE,
                )
            ],
        }
    return {
        "quality_analysis": {
            "available": bool(data.get("available")),
            "page_sizes": ARTICLE_PAGE_SIZES,
            "matrix": matrix,
            "grade_groups": _matrix_grade_groups(matrix["grades"], interface)
            if matrix
            else [],
            "total": _number(total),
            "coverage_cards": _coverage_cards(data, interface),
            "assessment_comparison": comparison,
            "coverage_labels": {
                key: interface.text(f"quality_coverage.{key}")
                for key in (
                    "comparison",
                    "missing_authorship",
                    "missing_dates",
                    "lookup_pending",
                    "lookup_retry",
                    "lookup_unassessed",
                    "lookup_unrecorded",
                    "date_pending",
                    "date_failed",
                    "date_automatic_list",
                    "date_automatic_grade",
                    "date_unassessed",
                    "date_diagnostic",
                    "date_no_talk",
                    "date_awaiting_update",
                    "date_interrupted",
                    "date_in_progress",
                    "date_no_date",
                    "missing_length",
                    "length_needs_measurement",
                    "authorship_no_date",
                    "authorship_unassessed",
                    "authorship_diagnostic",
                    "authorship_revision_retry",
                    "no_missing",
                    "no_differences",
                    "comparison_unavailable",
                    "category",
                    "pageassessments",
                    "difference",
                    "only_categories",
                    "only_pageassessments",
                    "grade_mismatch",
                    "categories_updated",
                    "pa_updated",
                    "unknown_time",
                )
            },
            "measured": _number(coverage.get("measured", 0)),
            "dated": _number(coverage.get("dated", 0)),
            "median": _number(coverage.get("median_characters")),
            "all_grades": bool(data.get("all_grades")),
            "locale": interface.locale,
            "grouped_grades": grouped,
            "project_url": project_url(interface),
            "length_scale_maximum": length_maximum,
            "prose_linear_maximum": data.get(
                "prose_linear_maximum", CHINESE_PROSE_LINEAR
            ),
            "grades": grades,
            "importance_totals": importance,
            "importance_available": data.get("importance_available", True),
            **_years(data, interface),
            "year_chart_grades": _chart_grade_options(
                [
                    grade["value"]
                    for grade in matrix["grades"]
                    if grade["checked"]
                ]
                if matrix
                else [row["grade"] for row in grades],
                interface,
            ),
            "lengths": lengths,
            "lengths_available": data.get("lengths_available", True),
            "grade_lengths": [
                row for row in lengths if row["group"] == "grade"
            ],
            "importance_lengths": [
                row for row in lengths if row["group"] == "importance"
            ],
            "articles": article_rows(
                {**data, "articles": shown},
                interface,
                details=not (paged and selection),
            ),
        },
    }
