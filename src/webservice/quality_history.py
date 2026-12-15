"""Select current high-quality articles and retained events."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from itertools import groupby
from operator import itemgetter
from typing import TYPE_CHECKING

from markupsafe import Markup

from shared.support.dates import parse_iso_date
from webservice.presentation import (
    assessment_rank,
    local_url,
    maintenance_page,
    title_url,
    wiki_link,
)
from webservice.quality_analysis import (
    ARTICLE_PAGE_SIZE,
    ARTICLE_PAGE_SIZES,
    article_pager,
    assessment_color,
    chinese_counterpart,
)
from webservice.quality_authorship import grade_label, importance_label
from webservice.quality_directory import (
    DirectorySearchError,
    DirectorySearchTimeoutError,
    title_matcher,
)
from webservice.quality_figures import (
    quality_history_chart,
    quality_recognition_chart,
)
from webservice.quality_history_directory import GRADES, workgroups
from webservice.quality_site import EnglishArticleInterface, article_title

if TYPE_CHECKING:
    from data.articles.quality_history import (
        Directory,
        HistoryEvent,
        QuarterStanding,
    )
    from webservice.presentation import Interface
    from webservice.quality_history_directory import QualityArticle

ROUTE = "/quality-history/"
ENGLISH_ROUTE = "/quality-history-enwiki/"
_ROUTES = {"zhwiki": ROUTE, "enwiki": ENGLISH_ROUTE}
_RESULTS = ("added", "removed")
_EVENT_CHOICE_FIELDS = ("grade", "view")
_LEGACY_ANY = {"grade": "", "view": "all"}
_DATE_FIELDS = ("date_from", "date_to")
_EVENT_FILTER_FIELDS = (
    *_EVENT_CHOICE_FIELDS,
    *_DATE_FIELDS,
    "article",
    "year",
)
_COLUMNS = {
    "article": ("article", "asc"),
    "grade": ("grade", "asc"),
    "action": ("event", "asc"),
    "date": ("date", "desc"),
}
_PATTERNS = {
    "page": r"[1-9][0-9]{0,8}",
    "size": "|".join(map(str, ARTICLE_PAGE_SIZES)),
    "sort": "|".join(_COLUMNS),
    "order": r"asc|desc",
    "article": r"[1-9][0-9]{0,18}",
    "year": r"(?!0000)[0-9]{4}|",
}
_TITLE_LIMIT = 200
_ARTICLE_DATE_FIELDS = ("listed_from", "listed_to")
_ARTICLE_CHOICE_FIELDS = ("article_grade", "workgroup")
_ARTICLE_FLAGS = ("case_sensitive", "script_sensitive", "regex")
_ARTICLE_PATTERNS = {
    "title": rf"[^\x00-\x1f\x7f-\x9f]{{0,{_TITLE_LIMIT}}}",
    "article_page": _PATTERNS["page"],
    "article_size": _PATTERNS["size"],
    **dict.fromkeys(_ARTICLE_FLAGS, "1"),
}
_ARTICLE_FIELDS = (
    *_ARTICLE_PATTERNS,
    *_ARTICLE_DATE_FIELDS,
    *_ARTICLE_CHOICE_FIELDS,
)
FILTER_FIELDS = (*_EVENT_FILTER_FIELDS, *_ARTICLE_FIELDS)
# Allow a field per checked value and one for the interface language.
MAX_QUERY_FIELDS = (
    len(_PATTERNS)
    + len(_DATE_FIELDS)
    + len(_RESULTS)
    + len(_ARTICLE_PATTERNS)
    + len(_ARTICLE_DATE_FIELDS)
    + max(
        2 * len(grades) + len(workgroups(wiki))
        for wiki, grades in GRADES.items()
    )
    + 1
)
_INVALID_SELECTION = "Invalid quality history selection."

type HistoryQuery = dict[str, str | tuple[str, ...]]


@dataclass(frozen=True, slots=True)
class EventSelection:
    """Hold the validated controls, grades and results."""

    fields: dict[str, str]
    grades: tuple[str, ...]
    results: tuple[str, ...]

    def parameters(self) -> HistoryQuery:
        """Return the event query for a link or peer form."""
        return {**self.fields, "grade": self.grades, "view": self.results}


@dataclass(frozen=True, slots=True)
class ArticleSelection:
    """Hold the current article list's independent controls."""

    fields: dict[str, str]
    grades: tuple[str, ...]
    workgroups: tuple[str, ...]

    def parameters(self) -> HistoryQuery:
        """Return the article query for a link or peer form."""
        return {
            **self.fields,
            "article_grade": self.grades,
            "workgroup": self.workgroups,
        }


@dataclass(frozen=True, slots=True)
class HistorySelection:
    """Retain both validated selections for one source wiki."""

    events: EventSelection
    articles: ArticleSelection
    wiki: str = "zhwiki"


def _checked(values: list[str], allowed: tuple[str, ...]) -> tuple[str, ...]:
    """Read distinct choices from one checkbox group.

    Returns:
        The checked values, or an empty tuple for all choices.

    Raises:
        ValueError: A choice is invalid or repeated.
    """
    if len(values) != len(set(values)) or not set(values).issubset(allowed):
        raise ValueError(_INVALID_SELECTION)
    return tuple(values)


def _checkbox_choices(
    name: str, values: list[str], wiki: str
) -> tuple[str, ...]:
    """Accept the legacy any option.

    Returns:
        Distinct checked codes, or an empty tuple for all choices.
    """
    if values == [_LEGACY_ANY[name]]:
        return ()
    return _checked(values, GRADES[wiki] if name == "grade" else _RESULTS)


def _valid_scalar(name: str, value: str) -> bool:
    """Check one calendar date or scalar query value.

    Returns:
        Whether the named control accepts the value.
    """
    if name in _DATE_FIELDS:
        return not value or parse_iso_date(value) is not None
    pattern = _PATTERNS.get(name)
    return pattern is not None and re.fullmatch(pattern, value) is not None


def selection(
    parameters: dict[str, list[str]], *, wiki: str = "zhwiki"
) -> EventSelection:
    """Validate the history page and normalize legacy year filters.

    Returns:
        Selected grades and results, with optional inclusive dates.

    Raises:
        ValueError: Invalid or repeated filters, or reversed dates.
    """
    fields = {}
    choices = {}
    for name, values in parameters.items():
        if name in _EVENT_CHOICE_FIELDS:
            choices[name] = _checkbox_choices(name, values, wiki)
            continue
        if len(values) != 1 or not _valid_scalar(name, values[0]):
            raise ValueError(_INVALID_SELECTION)
        if values[0]:
            fields[name] = values[0]
    if year := fields.pop("year", None):
        if any(name in fields for name in _DATE_FIELDS):
            raise ValueError(_INVALID_SELECTION)
        fields.update(date_from=f"{year}-01-01", date_to=f"{year}-12-31")
    start, end = (fields.get(name) for name in _DATE_FIELDS)
    if start and end and start > end:
        raise ValueError(_INVALID_SELECTION)
    return EventSelection(
        fields, choices.get("grade", ()), choices.get("view", ())
    )


def _article_selection(
    parameters: dict[str, list[str]], wiki: str
) -> ArticleSelection:
    """Read the title, date and page controls for the current cohort.

    Returns:
        The selected article filters and pagination.

    Raises:
        ValueError: An article list control is invalid or repeated.
    """
    if wiki != "zhwiki" and "script_sensitive" in parameters:
        raise ValueError(_INVALID_SELECTION)
    fields = {}
    for name, values in parameters.items():
        if name in _ARTICLE_CHOICE_FIELDS:
            continue
        if len(values) != 1:
            raise ValueError(_INVALID_SELECTION)
        value = values[0]
        valid = (
            not value or parse_iso_date(value) is not None
            if name in _ARTICLE_DATE_FIELDS
            else re.fullmatch(_ARTICLE_PATTERNS[name], value) is not None
        )
        if not valid:
            raise ValueError(_INVALID_SELECTION)
        if value:
            fields[name] = value
    start, end = (fields.get(name) for name in _ARTICLE_DATE_FIELDS)
    if start and end and start > end:
        raise ValueError(_INVALID_SELECTION)
    return ArticleSelection(
        fields,
        _checked(parameters.get("article_grade", []), GRADES[wiki]),
        _checked(parameters.get("workgroup", []), workgroups(wiki)),
    )


def page_selection(
    parameters: dict[str, list[str]], *, wiki: str = "zhwiki"
) -> HistorySelection:
    """Validate the selected wiki's article and event controls.

    Returns:
        The current article and event selections.

    Invalid or repeated values raise a ValueError.
    """
    event_values = {}
    article_values = {}
    for name, values in parameters.items():
        target = article_values if name in _ARTICLE_FIELDS else event_values
        target[name] = values
    return HistorySelection(
        selection(event_values, wiki=wiki),
        _article_selection(article_values, wiki),
        wiki,
    )


def _annual(
    data: Directory, grades: dict[str, str], interface: Interface
) -> dict:
    """Render quarterly standings and annual new recognitions.

    Returns:
        Charts and their grade legends, or an empty view.
    """
    annual = data["annual"]
    if not annual:
        return {}
    # Older published directories contain only the annual observations.
    samples: list[QuarterStanding] = data.get("quarterly") or [
        {"date": f"{row['year']}-12-31", "active": row["active"]}
        for row in annual
    ]
    entries = [
        {
            "grade": grade,
            "label": label,
            "color": assessment_color(grade, "class") or "currentColor",
        }
        for grade, label in grades.items()
    ]
    legend = [
        entry
        for entry in entries
        if any(row["active"][entry["grade"]] for row in samples)
    ]
    recognition_legend = [
        entry
        for entry in entries
        if any(
            row.get("recognitions", {}).get(entry["grade"]) for row in annual
        )
    ]
    chart = quality_history_chart(samples, legend, interface)
    recognition_chart = (
        quality_recognition_chart(annual, recognition_legend, interface)
        if recognition_legend
        else ""
    )
    return {
        "chart": Markup(chart),  # ruff: ignore[unsafe-markup-use] - ElementTree output.
        "quarterly": bool(data.get("quarterly")),
        "legend": legend,
        "recognition_chart": Markup(recognition_chart),  # ruff: ignore[unsafe-markup-use] - ElementTree output.
        "recognition_legend": recognition_legend,
    }


def _event_columns(
    url: str,
    fields: HistoryQuery,
    sort: str,
    order: str,
    interface: Interface,
) -> list[dict]:
    """Build sort links that start at page one and keep the filters.

    Returns:
        One localized heading and sort direction per table column.
    """
    reversed_order = "asc" if order == "desc" else "desc"
    aria_order = "descending" if order == "desc" else "ascending"
    columns = [
        {
            "label": interface.text(f"quality_history.{label}"),
            "order": aria_order if key == sort else None,
            "url": local_url(
                url,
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


def _in_date_range(
    day: str | None, start: str | None, end: str | None
) -> bool:
    """Keep undated rows only when no date bound has been selected.

    Returns:
        Whether the recorded date satisfies both supplied bounds.
    """
    return not (start or end) or (
        day is not None
        and (not start or day >= start)
        and (not end or day <= end)
    )


def _select_events(
    events: list[HistoryEvent],
    filters: EventSelection,
    sort: str,
    order: str,
    grade_order: tuple[str, ...],
) -> list[HistoryEvent]:
    """Apply the validated filters and sort with unknown dates last.

    Returns:
        Literal events in the requested order, ready for pagination.
    """
    article = filters.fields.get("article")
    start, end = (filters.fields.get(name) for name in _DATE_FIELDS)
    selected = [
        row
        for row in events
        if (not filters.results or row["action"] in filters.results)
        and (not filters.grades or row["grade"] in filters.grades)
        and (not article or str(row["page_id"]) == article)
        and _in_date_range(row["date"], start, end)
    ]
    if sort == "date" and order == "desc":
        return selected
    sort_keys = {
        "article": lambda row: row["title"].replace("_", " ").casefold(),
        "grade": lambda row: grade_order.index(row["grade"]),
        "action": itemgetter("action"),
        "date": lambda row: (row["date"] is None, row["date"] or ""),
    }
    selected.sort(key=sort_keys[sort], reverse=order == "desc")
    return selected


def _event_promotions(
    events: list[HistoryEvent],
    articles: set[int],
    grade_order: tuple[str, ...],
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
        grade: assessment_rank(grade, "class") or 0 for grade in grade_order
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
            key=grade_order.index,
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
    history: HistorySelection,
    grades: dict[str, str],
    interface: Interface,
) -> dict:
    """Build the localized records table and its native navigation.

    Returns:
        The selected rows, filters, sortable columns and page controls.
    """
    wiki = history.wiki
    language = "en" if wiki == "enwiki" else "zh"
    url = f"{_ROUTES[wiki]}#quality-history-events"
    filters = history.events
    grade_order = GRADES[wiki]
    sort = filters.fields.get("sort", "date")
    order = filters.fields.get("order", _COLUMNS[sort][1])
    selected = _select_events(events, filters, sort, order, grade_order)
    scalars = filters.fields.copy()
    size = int(scalars.get("size", ARTICLE_PAGE_SIZE))
    page = maintenance_page(selected, scalars.pop("page", "1"), size)
    promotions = _event_promotions(
        events,
        {
            row["page_id"]
            for row in page["items"]
            if row["action"] == "added" and row["date"]
        },
        grade_order,
    )
    fields: HistoryQuery = {
        "lang": interface.message_locale,
        **history.articles.parameters(),
        **scalars,
        "grade": filters.grades,
        "view": filters.results,
    }
    filter_fields = {
        key: value
        for key, value in fields.items()
        if key not in {*_EVENT_CHOICE_FIELDS, *_DATE_FIELDS}
    }
    return {
        "event_url": url,
        "search_fields": _EVENT_FILTER_FIELDS,
        "grades": {
            grade: interface.text(
                f"quality_history.grade_name.{grade}"
            ).capitalize()
            for grade in grades
        },
        "results": {
            result: interface.text(f"quality_history.{result}")
            for result in _RESULTS
        },
        "selected_grades": filters.grades,
        "selected_results": filters.results,
        "date_from": filters.fields.get("date_from", ""),
        "date_to": filters.fields.get("date_to", ""),
        "filtered": bool(
            filters.results
            or filters.grades
            or ({"article", *_DATE_FIELDS} & filters.fields.keys())
        ),
        "filter_fields": filter_fields,
        "pager_fields": {
            key: value for key, value in fields.items() if key != "size"
        },
        "reset": local_url(
            url,
            **{
                key: value
                for key, value in filter_fields.items()
                if key != "article"
            },
        ),
        "columns": _event_columns(url, fields, sort, order, interface),
        "pagination": article_pager(
            page,
            len(selected),
            size,
            lambda target: local_url(url, page=target, **fields),
            interface,
        ),
        "events": [
            {
                "number": number,
                "article": wiki_link(
                    f"https://{language}.wikipedia.org/w/index.php?curid={row['page_id']}",
                    article_title(row["title"], interface),
                ),
                "date": row["date"],
                "date_label": interface.date(row["date"], compact=True)
                if row["date"]
                else interface.text("quality_history.unknown_date"),
                "action": interface.text(f"quality_history.{row['action']}"),
                "grade": grades[row["grade"]],
                "grade_color": assessment_color(row["grade"], "class"),
                "source": title_url(
                    f"Special:PermanentLink/{row['revision_id']}", wiki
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
            for number, row in enumerate(page["items"], page["offset"] + 1)
        ],
    }


def _select_articles(
    articles: list[QualityArticle],
    filters: ArticleSelection,
    interface: Interface,
    wiki: str,
) -> list[QualityArticle]:
    """Apply current-cohort filters before sorting and pagination.

    Returns:
        Matching articles, with undated rows after dated rows.
    """
    title = filters.fields.get("title", "").strip()
    script_sensitive = wiki == "enwiki" or "script_sensitive" in filters.fields
    matches_title = title_matcher(
        title,
        regular="regex" in filters.fields,
        case_sensitive="case_sensitive" in filters.fields,
        script_sensitive=script_sensitive,
    )
    start, end = (filters.fields.get(name) for name in _ARTICLE_DATE_FIELDS)
    workgroups = set(filters.workgroups)
    matches = []
    for row in articles:
        if (
            (filters.grades and row["grade"] not in filters.grades)
            or (workgroups and workgroups.isdisjoint(row["workgroups"]))
            or not _in_date_range(row["listed_date"], start, end)
        ):
            continue
        if title:
            raw = row["title"]
            label = (
                raw.replace("_", " ")
                if script_sensitive
                else article_title(raw, interface)
            )
            if not matches_title(raw) and (
                label == raw or not matches_title(label)
            ):
                continue
        matches.append(row)
    matches.sort(key=lambda row: (row["title"].casefold(), row["page_id"]))
    matches.sort(key=lambda row: row["listed_date"] or "", reverse=True)
    return matches


def _article_entry(
    row: QualityArticle,
    number: int,
    groups: dict[str, str],
    interface: Interface,
    wiki: str,
) -> dict:
    """Localize a saved article row.

    Returns:
        Display labels, source links, and the known listing date.
    """
    label = article_title(row["title"], interface)
    english = wiki == "enwiki"
    importance = row["importance"] or "Unknown"
    date = row["listed_date"]
    return {
        "number": number,
        "article": wiki_link(title_url(row["title"], wiki), label),
        "grade_label": grade_label(row["grade"], interface),
        "grade_color": assessment_color(row["grade"], "class"),
        "importance_label": interface.text("assessment.importance.Unknown")
        if english and importance == "Unknown"
        else importance_label(importance, interface),
        "importance_color": assessment_color(importance, "importance"),
        "listed_date": date,
        "listed_date_label": interface.date(date, compact=True)
        if date
        else interface.text("quality_history.unknown_date"),
        "workgroups": [groups[key] for key in row["workgroups"]],
        "notes": [
            interface.text(
                "quality_history.enwiki_vital"
                if english and key == "vital"
                else f"quality_history.tag.{key}"
            )
            for key in row["notes"]
        ],
        **chinese_counterpart(
            row["zh_title"], row["zh_class"], interface.locale
        ),
    }


def _article_table(
    articles: list[QualityArticle] | None,
    filters: HistorySelection,
    interface: Interface,
) -> dict:
    """Prepare the localized article list and its controls.

    Returns:
        The saved cohort controls and a page of rows if available.
    """
    wiki = filters.wiki
    english = wiki == "enwiki"
    if articles is None:
        return {"available": False, "english": english}
    grade_counts = Counter(row["grade"] for row in articles)
    url = f"{_ROUTES[wiki]}#quality-history-articles"
    control = filters.articles
    groups = {
        key: interface.text(f"quality_history.workgroup.{key}")
        for key in workgroups(wiki)
    }
    error = ""
    selected = []
    try:
        selected = _select_articles(articles, control, interface, wiki)
    except DirectorySearchTimeoutError:
        error = interface.text("quality_history.directory_regex_error")
    except DirectorySearchError:
        error = interface.text("quality_analysis.regex_error")
    size = int(control.fields.get("article_size", ARTICLE_PAGE_SIZE))
    page = maintenance_page(
        selected, control.fields.get("article_page", "1"), size
    )
    fields: HistoryQuery = {
        "lang": interface.message_locale,
        **filters.events.parameters(),
    }
    filter_fields = fields.copy()
    if requested_size := control.fields.get("article_size"):
        filter_fields["article_size"] = requested_size
    parameters = fields | {
        key: value
        for key, value in control.parameters().items()
        if key != "article_page"
    }
    return {
        "available": True,
        "english": english,
        "total": len(articles),
        "grade_counts": grade_counts,
        "url": url,
        "filter_fields": filter_fields,
        "pager_fields": {
            key: value
            for key, value in parameters.items()
            if key != "article_size"
        },
        "grades": {
            grade: interface.text(
                f"quality_history.grade_name.{grade}"
            ).capitalize()
            for grade in GRADES[wiki]
        },
        "workgroups": groups,
        "selected_grades": control.grades,
        "selected_workgroups": control.workgroups,
        "title": control.fields.get("title", ""),
        "title_limit": _TITLE_LIMIT,
        **{name: name in control.fields for name in _ARTICLE_FLAGS},
        **{
            name: control.fields.get(name, "") for name in _ARTICLE_DATE_FIELDS
        },
        "filtered": bool(
            control.grades
            or control.workgroups
            or control.fields.keys() - {"article_page", "article_size"}
        ),
        "reset": local_url(url, **filter_fields),
        "error": error,
        "pagination": {
            **article_pager(
                page,
                len(selected),
                size,
                lambda target: local_url(
                    url, article_page=target, **parameters
                ),
                interface,
            ),
            "page_field": "article_page",
        },
        "articles": [
            _article_entry(row, number, groups, interface, wiki)
            for number, row in enumerate(page["items"], page["offset"] + 1)
        ],
    }


def history_context(
    data: Directory | None,
    filters: EventSelection | HistorySelection,
    interface: Interface,
    *,
    articles: list[QualityArticle] | None = None,
) -> dict:
    """Format the selected history page using the saved projection.

    Returns:
        Localized charts and the independent article and event tables.
    """
    if isinstance(filters, EventSelection):
        filters = HistorySelection(filters, ArticleSelection({}, (), ()))
    english = filters.wiki == "enwiki"
    if english:
        interface = EnglishArticleInterface(interface.locale)
    grades = {
        code: grade_label(code, interface) for code in GRADES[filters.wiki]
    }
    return {
        "available": data is not None,
        "english": english,
        "intro": interface.text(
            "quality_history.enwiki_intro"
            if english
            else "quality_history.intro"
        ),
        "catalog_url": local_url(
            "/article-list-enwiki/" if english else "/article-list/",
            lang=interface.message_locale,
        ),
        "directory": _article_table(articles, filters, interface),
        **(_annual(data, grades, interface) if data else {}),
        **_event_table(
            data["events"] if data else [],
            filters,
            grades,
            interface,
        ),
    }
