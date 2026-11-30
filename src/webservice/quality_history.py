"""Localize the Article history directory from retained events."""

from __future__ import annotations

import re
from itertools import groupby
from operator import itemgetter
from typing import TYPE_CHECKING

from markupsafe import Markup

from data.articles.quality_analysis import QUALITY_GRADES
from webservice.presentation import (
    assessment_rank,
    display_title,
    grouped_number,
    local_url,
    maintenance_page,
    title_url,
    wiki_link,
)
from webservice.quality_analysis import (
    ARTICLE_PAGE_SIZE,
    ARTICLE_PAGE_SIZES,
    assessment_color,
)
from webservice.quality_authorship import grade_label
from webservice.quality_figures import (
    quality_history_chart,
    quality_recognition_chart,
)

if TYPE_CHECKING:
    from data.articles.quality_history import (
        AnnualStanding,
        Directory,
        HistoryEvent,
    )
    from webservice.presentation import Interface

ROUTE = "/quality-history/"
_EVENTS_URL = f"{ROUTE}#quality-history-events"
_DEFAULT_VIEW = "all"
_VIEWS = (_DEFAULT_VIEW, "removed", "added")
_COLUMNS = {
    "article": ("article", "asc"),
    "grade": ("grade", "asc"),
    "action": ("event", "asc"),
    "date": ("date", "desc"),
}


def selection(parameters: dict[str, list[str]]) -> dict[str, str]:
    """Validate the history view, page and optional event filters.

    Returns:
        One normalized token per supplied control.

    Raises:
        ValueError: A filter is repeated or has an invalid value.
    """
    patterns = {
        "view": "|".join(_VIEWS),
        "grade": "|".join((*QUALITY_GRADES, "")),
        "page": r"[1-9][0-9]{0,8}",
        "size": "|".join(map(str, ARTICLE_PAGE_SIZES)),
        "sort": "|".join(_COLUMNS),
        "order": r"asc|desc",
        "article": r"[1-9][0-9]{0,18}",
        "year": r"(?!0000)[0-9]{4}|",
    }
    if any(
        name not in patterns
        or len(values) != 1
        or re.fullmatch(patterns[name], values[0]) is None
        for name, values in parameters.items()
    ):
        message = "Invalid quality history selection."
        raise ValueError(message)
    return {
        name: values[0] for name, values in parameters.items() if values[0]
    }


def _annual(
    annual: list[AnnualStanding], grades: dict[str, str], interface: Interface
) -> dict:
    """Render saved annual standings and new recognitions.

    Returns:
        Charts and their grade legends, or an empty view.
    """
    if not annual:
        return {}
    entries = [
        {
            "grade": grade,
            "label": label,
            "color": assessment_color(grade, "class") or "currentColor",
        }
        for grade, label in grades.items()
    ]
    legend, recognition_legend = (
        [
            entry
            for entry in entries
            if any(row.get(kind, {}).get(entry["grade"]) for row in annual)
        ]
        for kind in ("active", "recognitions")
    )
    chart = quality_history_chart(annual, legend, interface)
    recognition_chart = (
        quality_recognition_chart(annual, recognition_legend, interface)
        if recognition_legend
        else ""
    )
    return {
        "chart": Markup(chart),  # ruff: ignore[unsafe-markup-use] - ElementTree output.
        "legend": legend,
        "recognition_chart": Markup(recognition_chart),  # ruff: ignore[unsafe-markup-use] - ElementTree output.
        "recognition_legend": recognition_legend,
    }


def _event_columns(fields: dict[str, str], interface: Interface) -> list[dict]:
    """Build sort links that start at page one and keep the filters.

    Returns:
        One localized heading and sort direction per table column.
    """
    sort = fields.get("sort", "date")
    order = fields.get("order", _COLUMNS[sort][1])
    reversed_order = "asc" if order == "desc" else "desc"
    aria_order = "descending" if order == "desc" else "ascending"
    columns = [
        {
            "label": interface.text(f"quality_history.{label}"),
            "order": aria_order if key == sort else None,
            "url": local_url(
                _EVENTS_URL,
                **(
                    fields
                    | {
                        "sort": key,
                        "order": reversed_order if key == sort else default,
                    }
                ),
            ),
        }
        for key, (label, default) in _COLUMNS.items()
    ]
    columns.append({"label": interface.text("quality_history.note")})
    return columns


def _event_pagination(
    page: dict,
    total: int,
    size: int,
    fields: dict[str, str],
    interface: Interface,
) -> dict:
    """Format the selected range for the shared native table pager.

    Returns:
        The displayed range and links to the surrounding pages.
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
            key: local_url(_EVENTS_URL, page=target, **fields)
            if target is not None
            else None
            for key, target in (
                ("first", 1 if current > 1 else None),
                ("previous", current - 1 if current > 1 else None),
                ("next", current + 1 if current < pages else None),
                ("last", pages if current < pages else None),
            )
        },
    }


def _select_events(
    events: list[HistoryEvent], filters: dict[str, str]
) -> list[HistoryEvent]:
    """Apply the validated filters and sort with unknown dates last.

    Returns:
        Literal events in the requested order, ready for pagination.
    """
    mode = filters.get("view", _DEFAULT_VIEW)
    article, year, grade = (
        filters.get(key) for key in ("article", "year", "grade")
    )
    selected = [
        row
        for row in events
        if (mode == "all" or row["action"] == mode)
        and (not grade or row["grade"] == grade)
        and (not article or str(row["page_id"]) == article)
        and (not year or (row["date"] or "").startswith(year + "-"))
    ]
    sort = filters.get("sort", "date")
    order = filters.get("order", _COLUMNS[sort][1])
    if sort == "date" and order == "desc":
        return selected
    sort_keys = {
        "article": lambda row: row["title"].replace("_", " ").casefold(),
        "grade": lambda row: QUALITY_GRADES.index(row["grade"]),
        "action": itemgetter("action"),
        "date": lambda row: (row["date"] is None, row["date"] or ""),
    }
    selected.sort(key=sort_keys[sort], reverse=order == "desc")
    return selected


def _event_promotions(
    events: list[HistoryEvent], articles: set[int]
) -> dict[tuple[int, str, str], str]:
    """Find the active grade each displayed promotion succeeded.

    Replay complete dated histories. Events on one date share the same
    prior standing because the saved directory has day precision.

    Returns:
        Prior grades keyed by article, promotion date and new grade.
    """
    dated = [
        row for row in events if row["page_id"] in articles and row["date"]
    ]
    ranks = {
        grade: assessment_rank(grade, "class") or 0 for grade in QUALITY_GRADES
    }
    promotions = {}
    by_day = itemgetter("page_id", "date")
    active: dict[int, str] = {}
    for (article, day), day_events in groupby(
        sorted(dated, key=by_day), by_day
    ):
        rows = list(day_events)
        previous = active.get(article)
        recognized = min(
            (row["grade"] for row in rows if row["action"] == "added"),
            key=QUALITY_GRADES.index,
            default=None,
        )
        current = recognized or previous
        if any(
            row["action"] == "removed" and row["grade"] == current
            for row in rows
        ):
            active.pop(article, None)
        elif current is not None:
            active[article] = current
            if previous is not None and 0 < ranks[previous] < ranks[current]:
                promotions[article, day, current] = previous
    return promotions


def _event_table(
    events: list[HistoryEvent],
    filters: dict[str, str],
    grades: dict[str, str],
    interface: Interface,
) -> dict:
    """Build the localized records table and its native navigation.

    Returns:
        The selected rows, filters, sortable columns and page controls.
    """
    selected = _select_events(events, filters)
    size = int(filters.get("size", ARTICLE_PAGE_SIZE))
    page = maintenance_page(selected, filters.get("page", "1"), size)
    promotions = _event_promotions(
        events,
        {
            row["page_id"]
            for row in page["items"]
            if row["action"] == "added" and row["date"]
        },
    )
    fields = {
        "lang": interface.locale,
        **{key: value for key, value in filters.items() if key != "page"},
    }
    filter_fields = {
        key: value
        for key, value in fields.items()
        if key not in {"view", "grade", "year"}
    }
    mode = filters.get("view", _DEFAULT_VIEW)
    return {
        "event_url": _EVENTS_URL,
        "event_years": sorted(
            {row["date"][:4] for row in events if row["date"]}, reverse=True
        ),
        "mode": mode,
        "modes": _VIEWS,
        "grade": filters.get("grade"),
        "grades": grades,
        "year": filters.get("year"),
        "filter_fields": filter_fields,
        "pager_fields": {
            key: value for key, value in fields.items() if key != "size"
        },
        "reset": local_url(
            _EVENTS_URL,
            **{
                key: value
                for key, value in filter_fields.items()
                if key != "article"
            },
        )
        if mode != _DEFAULT_VIEW
        or {"article", "year", "grade"} & filters.keys()
        else None,
        "columns": _event_columns(fields, interface),
        "pagination": _event_pagination(
            page, len(selected), size, fields, interface
        ),
        "events": [
            {
                "article": wiki_link(
                    f"https://zh.wikipedia.org/w/index.php?curid={row['page_id']}",
                    display_title(
                        row["title"].replace("_", " "), interface.locale
                    ),
                ),
                "date": row["date"],
                "date_label": interface.date(row["date"], compact=True)
                if row["date"]
                else interface.text("quality_history.unknown_date"),
                "action": interface.text(f"quality_history.{row['action']}"),
                "grade": grades[row["grade"]],
                "source": title_url(
                    f"Special:PermanentLink/{row['revision_id']}"
                ),
                "note": interface.text(
                    "quality_history.promoted_from",
                    grade=interface.text(
                        f"quality_history.grade_name.{prior}"
                    ),
                )
                if row["action"] == "added"
                and (
                    prior := promotions.get((
                        row["page_id"],
                        row["date"],
                        row["grade"],
                    ))
                )
                else "",
            }
            for row in page["items"]
        ],
    }


def history_context(
    data: Directory | None,
    filters: dict[str, str],
    interface: Interface,
) -> dict:
    """Format the selected history page using the saved projection.

    Returns:
        Localized charts, filter options and a page of events.
    """
    grades = {code: grade_label(code, interface) for code in QUALITY_GRADES}
    return {
        "available": data is not None,
        "catalog_url": local_url("/article-list/", lang=interface.locale),
        **(_annual(data["annual"], grades, interface) if data else {}),
        **_event_table(
            data["events"] if data else [], filters, grades, interface
        ),
    }
