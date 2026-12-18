"""Serve paged article and chart views from saved generations."""

from __future__ import annotations

import datetime as dt
import json
import unicodedata
from base64 import b64decode, urlsafe_b64encode
from binascii import Error as Base64Error
from bisect import bisect_left, bisect_right
from functools import lru_cache, partial
from operator import itemgetter
from time import monotonic
from typing import TYPE_CHECKING

import polars as pl
import regex

from data.articles import quality_pages, query_index
from data.articles.article_query import ArticleQuery, QueryOptions
from data.articles.quality_selection import (
    LEGACY_FIRST_YEAR,
    cells,
    violin_groups,
)
from shared.article_query import (
    METADATA_PREDICATES,
    Truth,
    date_bounds,
    parse,
    predicates,
    uses_wiki,
    values,
)
from shared.support.dates import valid_iso_period
from webservice.presentation import (
    Interface,
    display_title,
    kilobyte_label,
    timestamp,
)
from webservice.quality_analysis import (
    ARTICLE_PAGE_SIZE,
    ARTICLE_PAGE_SIZES,
    article_assessment_date,
    article_edit_times,
    article_editor_label,
    article_rows,
    assessment_ranks,
    author_contribution_measurements,
    author_contribution_totals,
    catalog_article,
    cohort_assessment_date,
    cohort_year,
    comparison_details,
    contribution_weights,
    contributor_edit_totals,
    contributor_names,
    coverage_diagnostic_url,
    edit_count_measurement,
    prose_form_grade,
    prose_label,
    quality_grade_group,
    significant_count_measurement,
    weighted_measurement,
    weighted_page_score,
)
from webservice.quality_authorship import article_count_label
from webservice.quality_site import article_title, source_wiki

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from datetime import datetime
    from pathlib import Path

    from shared.article_query import Expression, Predicate

_VIEWS = {
    "article",
    "articles",
    "chart",
    "coverage",
    "summary",
    "authors",
    "author",
}
_ARTICLE_DETAIL_KINDS = {"details", "authorship"}
_MAX_PAGE_ID = (1 << 63) - 1
_PERIOD_FIELDS = ("contribution_from", "contribution_to")
_FIELD_TYPES = {
    **dict.fromkeys(
        (
            "view",
            "search",
            "author",
            "role",
            "group",
            "value",
            "expression",
            "query_generation",
            *_PERIOD_FIELDS,
        ),
        str,
    ),
    **dict.fromkeys(
        (
            "unknown",
            "regex",
            "case_sensitive",
            "script_sensitive",
            "creator_only",
            "descending",
            "measured",
            "query_redirects",
            "query_variants",
            "significant",
            "significant_only",
            "author_totals",
        ),
        bool,
    ),
    **dict.fromkeys(
        (
            "first",
            "last",
            "page",
            "size",
            "column",
            "active_days",
            "year",
            "page_id",
            "revision_id",
        ),
        int,
    ),
    "cells": list,
}
_MAX_SEARCH = 200
_MAX_PAGE = 30_000
_COLUMNS = (
    "page_id",
    "title",
    "grade",
    "importance",
    "listed_date",
    "authors",
    "prose_characters",
    "source_bytes",
)
_AUTHOR_COLUMNS = (
    "",
    "name",
    "credit",
    "contributed_prose",
    "contributed_bytes",
    "last_active",
)
_CHINESE_AUTHOR_COLUMNS = (
    *_AUTHOR_COLUMNS,
    "weighted_contribution",
    "edit_count",
    "significant_count",
    "edited_article_count",
)
_CHINESE_AUTHOR_SORT_COLUMN = _CHINESE_AUTHOR_COLUMNS.index(
    "weighted_contribution"
)
_CHINESE_PROFILE_COLUMNS = (*_COLUMNS, "weighted_contribution")
_CONTRIBUTORS_COLUMN = _COLUMNS.index("authors")
_EDIT_COLUMNS = ("created", "last_edit", "creator", "last_editor")
ENGLISH_ARTICLE_COLUMNS = (*_COLUMNS, "zh_title", *_EDIT_COLUMNS)
_CHINESE_ARTICLE_COLUMNS = (*_COLUMNS, "daily_views", *_EDIT_COLUMNS)
_COHORT_FILTERS = (
    "cells",
    "year",
    *_PERIOD_FIELDS,
    "search",
    "author",
    "role",
    "creator_only",
    "regex",
    "case_sensitive",
    "script_sensitive",
    "expression",
    "query_generation",
    "query_redirects",
    "query_variants",
)


class DirectorySearchError(ValueError):
    """Reject an invalid or excessively expensive regular expression."""


class DirectorySearchTimeoutError(DirectorySearchError):
    """Report that a regular expression consumed the matching budget."""


def encode_directory_query(options: dict) -> str:
    """Encode the controls for a selected directory view.

    Returns:
        An unpadded URL-safe directory selector.
    """
    text = json.dumps(options, ensure_ascii=False, separators=(",", ":"))
    return urlsafe_b64encode(text.encode()).decode().rstrip("=")


def directory_url(path: str, options: dict) -> str:
    """Link to one saved directory view.

    Returns:
        A same-site URL containing the compact view selector.
    """
    return f"{path}?q={encode_directory_query(options)}"


def default_selection(matrix: dict) -> dict:
    """Return the preset's default grade and importance cells."""
    return {
        "cells": [
            f"{grade['value']}:{level['value']}"
            for grade in matrix["grades"]
            if grade["checked"]
            for level in matrix["importance"]
        ],
    }


def author_article_dialog_id(author: dict, query: dict) -> str:
    """Return the anchor for the requested contributor article list."""
    if query.get("significant_only"):
        return f"{author['significant_popup_id']}-articles"
    return author[
        "significant_popup_id" if query.get("significant") else "popup_id"
    ]


def link_author(author: dict, path: str, selection: dict) -> dict:
    """Attach native links to one contributor's article tables.

    Returns:
        The row with links to selected contributions and the complete
        project profile.
    """
    options = {
        "view": "author",
        "value": author["popup_id"],
    }
    selected = {
        key: selection[key] for key in _COHORT_FILTERS if key in selection
    }
    linked = {
        **author,
        "detail_url": directory_url(path, {**selected, **options})
        + "#"
        + author["popup_id"],
        "significant_detail_url": directory_url(
            path,
            {**options, "significant": True},
        )
        + "#"
        + author["significant_popup_id"],
    }
    if "significant_count" in author:
        significant = {**selected, **options, "significant_only": True}
        linked["selected_significant_detail_url"] = (
            directory_url(path, significant)
            + "#"
            + author_article_dialog_id(author, significant)
        )
    return linked


def link_article(article: dict, path: str) -> dict:
    """Link the row to details from its exact saved generation.

    Returns:
        The article row with native links for its available popups.
    """
    if "popup" in article and article["popup"] is None:
        return {**article, "article_popup_id": None}
    options = {"view": "article", "page_id": article["page_id"]}
    linked = {
        **article,
        "article_detail_url": directory_url(
            path,
            {**options, "value": "details"},
        )
        + "#"
        + article["article_popup_id"],
    }
    popup = article.get("popup")
    if popup and (revision := popup.get("revision_id")):
        linked["popup"] = {
            **popup,
            "revision_id": str(revision),
            "history_url": directory_url(
                path,
                {**options, "value": "history", "revision_id": revision},
            ),
        }
    if article["authorship"]["available"]:
        linked["authorship_detail_url"] = (
            directory_url(
                path,
                {**options, "value": "authorship"},
            )
            + "#"
            + article["authorship_popup_id"]
        )
    return linked


@lru_cache(maxsize=1)
def _snapshot(path: Path, name: str, identity: tuple) -> dict:
    """Reuse one decoded directory until its saved resource changes.

    Args:
        path: Selected, locale-specific quality preset.
        name: Exact directory named by the page.
        identity: File identity used as part of the cache key.

    Returns:
        Private, validated saved data and reusable search lookups.

    Raises:
        LookupError: The requested generation is no longer available.
    """
    saved = quality_pages.read_directory(path, name)
    if saved is None:
        message = "The article directory has expired."
        raise LookupError(message)
    return directory_record(saved, (path, name, identity))


def directory_record(saved: dict, identity: tuple) -> dict:
    """Index one validated directory.

    Returns:
        Article lookups and the catalog's acquisition identity.
    """
    return {
        "data": saved,
        "directory": identity,
        "articles_by_id": {row["page_id"]: row for row in saved["articles"]},
        "roles": {},
    }


def decode_query(encoded: str, *, counterpart: bool = False) -> dict:
    """Decode the compact, bounded GET query without accepting aliases.

    Returns:
        The validated shape of the request before cohort validation.

    Raises:
        ValueError: The query is malformed or exceeds supported bounds.
    """
    try:
        value = json.loads(
            b64decode(
                encoded + "=" * (-len(encoded) % 4),
                altchars=b"-_",
                validate=True,
            ),
        )
    except (Base64Error, RecursionError) as error:
        message = "Invalid directory query encoding."
        raise ValueError(message) from error
    return _validate_query(value, counterpart=counterpart)


def _directory_columns(query: dict, *, counterpart: bool) -> tuple[str, ...]:
    """Select available ordering keys by table and source wiki.

    Returns:
        Column names in the original directory request order.
    """
    view = query.get("view", "articles")
    if view == "authors":
        return _AUTHOR_COLUMNS if counterpart else _CHINESE_AUTHOR_COLUMNS
    if view == "author" and query.get("significant") and not counterpart:
        return _CHINESE_PROFILE_COLUMNS
    if view == "articles":
        return (
            ENGLISH_ARTICLE_COLUMNS
            if counterpart
            else _CHINESE_ARTICLE_COLUMNS
        )
    return _COLUMNS


def _validate_query(value: object, *, counterpart: bool = False) -> dict:
    """Check query types and limits before reading a saved directory.

    Returns:
        The validated selector shared by JSON and native controls.

    Raises:
        ValueError: A selector field is unsupported or out of bounds.
    """
    if not isinstance(value, dict) or any(
        type(item) is not _FIELD_TYPES.get(key) for key, item in value.items()
    ):
        message = "Invalid directory query fields."
        raise ValueError(message)
    if (
        value.get("view") not in _VIEWS
        or any(
            len(value.get(key, "")) > _MAX_SEARCH
            for key in ("search", "author")
        )
        or value.get("role", "main") not in {"main", "significant", "all"}
    ):
        message = "Invalid directory search controls."
        raise ValueError(message)
    if "active_days" in value and (
        value["view"] != "authors" or value["active_days"] < 0
    ):
        message = "Invalid recent activity filter."
        raise ValueError(message)
    if "significant_only" in value and (
        counterpart or value["view"] != "author" or value.get("significant")
    ):
        message = "Invalid significant contribution scope."
        raise ValueError(message)
    if any(key in value for key in _PERIOD_FIELDS) and (
        value["view"] not in {"authors", "author"}
        or value.get("significant")
        or not valid_iso_period(*(value.get(key) for key in _PERIOD_FIELDS))
    ):
        message = "Invalid contribution period."
        raise ValueError(message)
    if value["view"] == "article":
        history = counterpart and value.get("value") == "history"
        ids = {"page_id", "revision_id"} if history else {"page_id"}
        if (
            set(value) != {"view", "value", *ids}
            or not all(1 <= value[key] <= _MAX_PAGE_ID for key in ids)
            or (not history and value["value"] not in _ARTICLE_DETAIL_KINDS)
        ):
            message = "Invalid article detail controls."
            raise ValueError(message)
        return value
    if "page_id" in value or "revision_id" in value:
        message = "Page and revision IDs apply to article details."
        raise ValueError(message)
    view = value["view"]
    first_column = 0 if view == "articles" else 1
    columns = _directory_columns(value, counterpart=counterpart)
    if (
        not 1 <= value.get("page", 1) <= _MAX_PAGE
        or value.get("size", ARTICLE_PAGE_SIZE) not in ARTICLE_PAGE_SIZES
        or not first_column <= value.get("column", first_column) < len(columns)
        or (view == "author" and value.get("column") == _CONTRIBUTORS_COLUMN)
    ):
        message = "Invalid article directory controls."
        raise ValueError(message)
    # Older saved links still carry retired year controls.
    return {
        key: item
        for key, item in value.items()
        if key not in {"first", "last", "unknown"}
    }


def _selection(query: dict, saved: dict) -> set[str]:
    """Check requested grades and importance levels against the grid.

    Returns:
        The exact selected grade/importance pairs.

    Raises:
        ValueError: A grade or importance level is outside the grid.
    """
    allowed = {
        f"{grade}:{level}"
        for grade in saved["grades"]
        for level in saved["importance"]
    }
    cells = query.get("cells")
    if len(cells or []) > len(allowed) or not all(
        isinstance(cell, str) and cell in allowed for cell in (cells or [])
    ):
        message = "Selection is outside the saved directory."
        raise ValueError(message)
    return set(cells or [])


def _importance(row: dict) -> str:
    """Return the directory's explicit unknown-importance category."""
    return row.get("importance") or "Unknown"


def _cohort(saved: dict, cells: set[str]) -> list[dict]:
    """Select rows for the requested grade and importance.

    Returns:
        Saved rows in source order for stable table sorting.
    """
    return [
        row
        for row in saved["articles"]
        if f"{row['grade']}:{_importance(row)}" in cells
    ]


def _has_authorship(row: dict) -> bool:
    """Return whether the row has observed authorship proof."""
    return bool(
        (row.get("authorship") or {}).get(
            "available",
            row.get("authorship_available"),
        ),
    )


@lru_cache(maxsize=32_768)
def _folded(
    value: str,
    *,
    case_sensitive: bool = False,
    script_sensitive: bool = False,
) -> str:
    """Return the normalized text used by literal search."""
    text = unicodedata.normalize("NFKC", value)
    if not script_sensitive:
        text = display_title(text, "zh-hans")
    return text if case_sensitive else text.lower()


def title_matcher(
    text: str,
    *,
    regular: bool,
    case_sensitive: bool = False,
    script_sensitive: bool = False,
) -> Callable[[str], bool]:
    """Build a literal or time-bounded match for one query field.

    Returns:
        A match predicate with a finite regex budget.

    Raises:
        DirectorySearchError: The expression is invalid or too slow.
    """
    if not regular or not text:
        fold = partial(
            _folded,
            case_sensitive=case_sensitive,
            script_sensitive=script_sensitive,
        )
        needles = _alternatives(text, fold)

        def literal(value: str) -> bool:
            folded = fold(value)
            return not needles or any(needle in folded for needle in needles)

        return literal
    if not script_sensitive:
        text = display_title(text, "zh-hant")
    flags = regex.VERSION0
    if not case_sensitive:
        flags |= regex.IGNORECASE
    try:
        pattern = regex.compile(text, flags)
    except regex.error as error:
        message = "Invalid directory regular expression."
        raise DirectorySearchError(message) from error
    remaining = 0.25

    def matches(value: str) -> bool:
        nonlocal remaining
        if not script_sensitive:
            value = display_title(value, "zh-hant")
        started = monotonic()
        try:
            return bool(pattern.search(value, timeout=remaining))
        except TimeoutError as error:
            message = "Directory regular expression timed out."
            raise DirectorySearchTimeoutError(message) from error
        finally:
            remaining = max(0.0, remaining - (monotonic() - started))

    return matches


def _alternatives(text: str, fold: Callable[[str], str]) -> tuple[str, ...]:
    """Normalize literal alternatives in a text field.

    Returns:
        The nonempty search terms in input order.
    """
    return tuple(
        filter(None, (fold(term.strip()) for term in text.split("|")))
    )


def _contributor_name(value: str) -> str:
    """Normalize account name spellings for directory search.

    Returns:
        A folded name with spaces in place of underscores.
    """
    return " ".join(_folded(value).replace("_", " ").split())


def _role_names(record: dict, row: dict, interface: Interface) -> dict:
    """Return cached contributor names for the given article."""
    roles = record["roles"]
    key = (interface.locale, row["page_id"])
    if key not in roles:
        roles[key] = contributor_names(row, interface)
    return roles[key]


def _search_contributors(
    record: dict,
    row: dict,
    interface: Interface,
    role: str,
    *,
    creator_only: bool,
) -> dict[str, str]:
    """Normalize names whose evidence supports the active role.

    Returns:
        Raw names and their search keys. A verified creator confirms a
        public edit even when the separate editor list is unavailable.
    """
    metadata = record["data"].get("article_metadata", {})
    evidence = metadata.get(str(row["page_id"]), {})
    creator = (
        evidence.get("creator") if creator_only or role == "all" else None
    )
    creator_key = (
        _contributor_name(creator) if isinstance(creator, str) else ""
    )
    if creator_only and not creator_key:
        return {}
    if creator_only and role == "all":
        return {creator: creator_key}
    candidates = evidence.get("public_editors") if role == "all" else None
    if candidates is None:
        names = _role_names(record, row, interface)
        candidates = (
            [*names["main"], *names["labels"]]
            if role == "main"
            else names["significant"]
        )
        if role == "all" and creator_key:
            candidates = [*candidates, creator]
        if role == "all" and source_wiki(interface) == "enwiki":
            candidates = [*candidates, *names["main"]]
    normalized = {name: _contributor_name(name) for name in candidates}
    if creator_only:
        return (
            {creator: creator_key}
            if creator_key in normalized.values()
            else {}
        )
    return normalized


def _article_filter(
    rows: list[dict],
    record: dict,
    query: dict,
    interface: Interface,
) -> tuple[list[dict], list[str], bool]:
    """Filter the whole cohort before slicing one directory page.

    Returns:
        Matching articles, up to twenty contributor suggestions, and
        whether incomplete public history could hide another match.
    """
    search = query.get("search", "").strip()
    author = query.get("author", "").strip()
    if not (search or author):
        return rows, [], False
    role = query.get("role", "main")
    creator_only = query.get("creator_only", False)
    matching = {
        "regular": query.get("regex", False),
        "case_sensitive": query.get("case_sensitive", False),
        "script_sensitive": query.get("script_sensitive", False),
    }
    title_matches = title_matcher(search, **matching)
    names_wanted = set(_alternatives(author, _contributor_name))
    checks_history = role == "all" and not creator_only
    metadata = record["data"].get("article_metadata", {})
    suggestions = set()
    filtered = []
    incomplete = False
    for row in rows:
        matches_author = True
        if names_wanted:
            normalized = _search_contributors(
                record, row, interface, role, creator_only=creator_only
            )
            suggestions.update(
                name
                for name, key in normalized.items()
                if any(term in key for term in names_wanted)
            )
            matches_author = not names_wanted.isdisjoint(normalized.values())
            if not matches_author and (
                incomplete
                or not checks_history
                or metadata.get(str(row["page_id"]), {}).get("public_editors")
                is not None
            ):
                continue
        if search and not (
            title_matches(row["title"])
            or title_matches(
                row["title"].replace("_", " ")
                if matching["script_sensitive"]
                else _display_title(row, interface),
            )
        ):
            continue
        if matches_author:
            filtered.append(row)
        else:
            incomplete = True
    return filtered, sorted(suggestions, key=_folded)[:20], incomplete


def _display_title(row: dict, interface: Interface) -> str:
    """Return the localized title used in the result row."""
    return article_title(row["title"], interface)


def _sort_articles(
    rows: list[dict],
    record: dict,
    query: dict,
    interface: Interface,
) -> list[dict]:
    """Sort saved values stably, keeping missing observations last.

    Returns:
        The requested article order before pagination.
    """
    english = source_wiki(interface) == "enwiki"
    columns = _directory_columns(query, counterpart=english)
    default_column = 4 if query.get("view") in {"chart", "author"} else 0
    if "weighted_contribution" in columns:
        default_column = columns.index("weighted_contribution")
    key = columns[query.get("column", default_column)]
    saved = record["data"]
    metadata = saved.get("article_metadata", {})
    grade_order = assessment_ranks(saved.get("grades", ()))
    importance_order = assessment_ranks(saved.get("importance", ()))

    def edit_time(row: dict) -> datetime | None:
        times = article_edit_times(row, metadata.get(str(row["page_id"]), {}))
        return timestamp(times[0 if key == "created" else 1])

    def editor(row: dict) -> str | None:
        name = metadata.get(str(row["page_id"]), {}).get(key)
        label = article_editor_label(name, interface)
        return label.casefold() if label else None

    keys = {
        "title": lambda row: _display_title(row, interface).casefold(),
        "grade": lambda row: grade_order.get(row["grade"]),
        "importance": lambda row: importance_order.get(_importance(row)),
        "listed_date": lambda row: article_assessment_date(
            row,
            metadata.get(str(row["page_id"]), {}),
        )[0],
        "authors": lambda row: (
            ", ".join(
                _role_names(record, row, interface)["labels"],
            ).casefold()
            or None
        ),
        "zh_title": lambda row: (
            metadata
            .get(str(row["page_id"]), {})
            .get("zh_title", "")
            .casefold()
            or None
        ),
        "daily_views": lambda row: metadata.get(str(row["page_id"]), {}).get(
            "daily_views"
        ),
        "created": edit_time,
        "last_edit": edit_time,
        "creator": editor,
        "last_editor": editor,
    }
    return _sort_rows(
        rows,
        keys.get(key, lambda row: row.get(key)),
        descending=query.get(
            "descending",
            key
            not in {"title", "authors", "zh_title", "creator", "last_editor"},
        ),
    )


def _sort_rows(
    rows: list[dict],
    extract: Callable[[dict], object],
    *,
    descending: bool,
) -> list[dict]:
    """Order by one field with stable ties.

    Returns:
        The requested order with missing values at the end.
    """
    observed, missing = [], []
    for row in rows:
        value = extract(row)
        if value is None:
            missing.append(row)
        else:
            observed.append((value, row))
    observed.sort(
        key=itemgetter(0),
        reverse=descending,
    )
    return [row for _, row in observed] + missing


def _chart_articles(
    rows: list[dict], query: dict, saved: dict, *, grouped: bool = False
) -> list[dict]:
    """Choose the chart mark within the applied article cohort.

    Returns:
        Entries for the selected chart category, year and measurement.

    Raises:
        ValueError: The chart category is unknown.
    """
    group, value = query.get("group"), query.get("value")
    options = {"grade": saved["grades"], "importance": saved["importance"]}
    combine = (
        grouped
        and group == "grade"
        and value in {quality_grade_group(code) for code in saved["grades"]}
    )
    if not combine and value not in options.get(group, []):
        message = "Unknown chart group."
        raise ValueError(message)
    field = itemgetter("grade") if group == "grade" else _importance
    year = query.get("year")
    return [
        row
        for row in rows
        if (
            (quality_grade_group(field(row)) if combine else field(row))
            == value
        )
        and (year is None or cohort_year(row) == year)
        and (
            not query.get("measured")
            or row.get("prose_characters") is not None
        )
    ]


def _page(rows: Sequence, query: dict) -> dict:
    """Return one valid result page and the total row count."""
    size = query.get("size", ARTICLE_PAGE_SIZE)
    page = min(query.get("page", 1), max(1, (len(rows) + size - 1) // size))
    start = (page - 1) * size
    return {
        "rows": rows[start : start + size],
        "page": page,
        "total": len(rows),
    }


def _period_measurement(
    days: list, start: str | None, end: str | None
) -> tuple[int | None, int] | None:
    """Seek the selected part of one editor's sorted daily index.

    Returns:
        Prose and raw bytes or no surviving work in this period.
    """
    by_day = itemgetter(0)
    first = bisect_left(days, start, key=by_day) if start else 0
    stop = bisect_right(days, end, key=by_day) if end else len(days)
    if first >= stop:
        return None
    # A failed prose alignment applies to the entire revision.
    prose = None if days[first][1] is None else 0
    size = 0
    for index in range(first, stop):
        _, units, raw = days[index]
        if prose is not None:
            prose += units
        size += raw
    return prose, size


def _selected_contributions(
    saved: dict,
    name: str,
    ids: set[int],
    query: dict,
) -> tuple[set[int], list[tuple[int, int | None, int | None]], bool]:
    """Select one editor's surviving work within the article set.

    Returns:
        Main page IDs, significant measurements and whether dates
        were missing for any of the selected contributions.
    """
    main = ids.intersection(saved["authors"][name])
    contributions = saved["contributions"][name]
    start, end = (query.get(key) for key in _PERIOD_FIELDS)
    if not (start or end):
        return main, contributions, False
    metadata = saved.get("article_metadata", {})
    dated = []
    incomplete = False
    for page_id, _, _ in contributions:
        if page_id not in ids:
            continue
        breakdown = metadata.get(str(page_id), {}).get("contribution_days")
        days = (breakdown or {}).get(name)
        if not days:
            incomplete = True
            continue
        if measurement := _period_measurement(days, start, end):
            dated.append((page_id, *measurement))
    return main.intersection(row[0] for row in dated), dated, incomplete


def _author_totals(
    author: dict,
    credit: int,
    measurements: dict,
    interface: Interface,
) -> dict:
    """Present a contributor's selected measurements.

    Returns:
        The profile with selected counts and display labels.
    """
    return {
        **author,
        "credit": credit,
        **article_count_label(credit, interface),
        **measurements,
    }


def _active_contributors(profiles: dict, days: int | None) -> list[dict]:
    """Select contributors by their latest edit on the source wiki.

    Returns:
        Saved profile order, restricted to the requested UTC dates.
    """
    authors = profiles.values()
    if days is None:
        return sorted(authors, key=itemgetter("number"))
    today = dt.datetime.now(dt.UTC).date()
    return sorted(
        (
            author
            for author in authors
            if (
                active := timestamp(
                    (author.get("last_active") or {}).get("value")
                )
            )
            and 0 <= (today - active.date()).days <= days
        ),
        key=itemgetter("number"),
    )


def _authors_page(
    saved: dict,
    query: dict,
    cohort: list[dict],
    interface: Interface,
) -> dict:
    """Count, order and slice contributors in the active cohort.

    Returns:
        One page of localized profiles and the matching count.

    Raises:
        LookupError: This generation has no contributor profiles.
    """
    summaries = saved.get("author_profiles")
    if summaries is None:
        message = "The contributor directory has expired."
        raise LookupError(message)
    ids = {row["page_id"] for row in cohort}
    weights = contribution_weights(cohort, interface)
    edits = (
        contributor_edit_totals(saved.get("article_metadata", {}), ids)
        if weights is not None
        else None
    )
    authors = []
    incomplete = False
    for author in _active_contributors(summaries, query.get("active_days")):
        main, contributions, missing = _selected_contributions(
            saved, author["name"], ids, query
        )
        incomplete |= missing
        if main:
            measurements = author_contribution_measurements(
                contributions,
                ids,
                weights,
                ten_thousands=interface.message_locale != "en",
            )
            if edits is not None:
                measurements.update(
                    edit_count_measurement(author["name"], edits, len(ids)),
                    **significant_count_measurement(
                        contributions, ids, interface
                    ),
                )
            authors.append(
                _author_totals(author, len(main), measurements, interface)
            )
    columns = _directory_columns(query, counterpart=weights is None)
    key = columns[
        query.get(
            "column", 3 if weights is None else _CHINESE_AUTHOR_SORT_COLUMN
        )
    ]
    keys = {
        "name": lambda author: author["name"].casefold(),
        "last_active": lambda author: (author["last_active"] or {}).get(
            "value",
        ),
    }
    result = _page(
        _sort_rows(
            authors,
            keys.get(key, itemgetter(key)),
            descending=query.get("descending", True),
        ),
        query,
    )
    if incomplete:
        result["period_incomplete"] = True
    return result


def _contribution_row(row: dict, prose: int | None, size: int | None) -> dict:
    """Apply the editor's measurements to a copy of an article row.

    Returns:
        The per-article contribution used for display and sorting.
    """
    return {**row, "prose_characters": prose, "source_bytes": size}


def _author_page(
    record: dict,
    cohort: list[dict],
    query: dict,
    interface: Interface,
) -> dict:
    """Order a contributor's articles before localizing one page.

    Returns:
        One article page, the total count and the author profile.

    Raises:
        LookupError: This generation does not include the contributor.
    """
    saved = record["data"]
    author = saved.get("author_profiles", {}).get(query.get("value"))
    if author is None:
        message = "The contributor is unavailable."
        raise LookupError(message)
    significant = query.get("significant", False)
    include_significant = significant or query.get("significant_only")
    if significant and author["name"] in saved.get("author_details", {}):
        return _prepared_profile_page(record, query, author, interface)
    ids = {row["page_id"] for row in cohort}
    main, measurements, _ = _selected_contributions(
        saved, author["name"], ids, query
    )
    weights = contribution_weights(cohort, interface)
    contributions = {
        page_id: (prose, size)
        for page_id, prose, size in measurements
        if page_id in ids
    }
    selected = contributions.keys() if include_significant else main
    measured = [
        _contribution_row(
            row, *contributions.get(row["page_id"], (None, None))
        )
        for row in cohort
        if row["page_id"] in selected
    ]
    if significant and weights is not None:
        for row in measured:
            row["weighted_contribution"] = weighted_page_score(row, weights)
    result = _page(_sort_articles(measured, record, query, interface), query)
    return _localize_author_page(
        result,
        record,
        _author_totals(
            author,
            len(main),
            author_contribution_measurements(measurements, ids, weights),
            interface,
        ),
        interface,
        query,
    )


def _prepared_profile_page(
    record: dict, query: dict, author: dict, interface: Interface
) -> dict:
    """Read the presorted profile or apply an explicit sort.

    Returns:
        Saved article measurements and the prepared project totals.
    """
    saved = record["data"]
    name = author["name"]
    contributions = saved["contributions"][name]
    profile = saved["author_details"][name]

    def measured_row(index: int) -> dict:
        page_id, prose, size = contributions[index]
        return {
            **_contribution_row(
                record["articles_by_id"][page_id], prose, size
            ),
            "weighted_contribution": profile["scores"][index],
        }

    indices = range(len(contributions))
    weighted = _CHINESE_PROFILE_COLUMNS.index("weighted_contribution")
    if query.get("column", weighted) == weighted and query.get(
        "descending", True
    ):
        result = _page(indices, query)
        result["rows"] = [measured_row(index) for index in result["rows"]]
    else:
        ordered = _sort_articles(
            [measured_row(index) for index in indices],
            record,
            query,
            interface,
        )
        result = _page(ordered, query)
    return _localize_author_page(
        result,
        record,
        {**author, **profile["totals"]},
        interface,
        query,
    )


def _localize_author_page(
    result: dict,
    record: dict,
    author: dict,
    interface: Interface,
    query: dict,
) -> dict:
    """Label article results using their requested measurements.

    Returns:
        Localized rows with whole-article evidence for their popups.
    """
    dialog_id = author_article_dialog_id(author, query)
    # Build dialogs from the original rows before labeling the table.
    articles = article_rows(
        {
            "articles": [
                record["articles_by_id"][row["page_id"]]
                for row in result["rows"]
            ],
            "article_metadata": record["data"].get("article_metadata", {}),
        },
        interface,
    )
    for article, row in zip(articles, result["rows"], strict=True):
        article["default_selected"] = True
        if "weighted_contribution" in row:
            article.update(weighted_measurement(row["weighted_contribution"]))
        if source_wiki(interface) == "zhwiki":
            article["article_popup_id"] = (
                f"{dialog_id}-{article['article_popup_id']}"
            )
        article.update(
            characters_label=prose_label(row.get("prose_characters")),
            prose_characters=row.get("prose_characters"),
            source_label=kilobyte_label(row.get("source_bytes")),
            source_bytes=row.get("source_bytes"),
        )
    return {**result, "rows": articles, "author": author}


def _coverage(
    saved: dict,
    cohort: list[dict],
    query: dict,
    chosen: set[str],
    interface: Interface,
) -> dict:
    """Read one page of missing evidence or source comparison.

    Returns:
        The bounded evidence list and comparison availability.

    Raises:
        ValueError: The coverage category is unknown.
    """
    kind = query.get("value")
    metadata = saved.get("article_metadata", {})
    if kind == "total":
        comparison = saved["comparison"] or {}
        grades = {cell.split(":", 1)[0] for cell in chosen}
        filtered = any(
            query.get(key, "").strip()
            for key in ("search", "author", "expression")
        )
        ids = {row["page_id"] for row in cohort} if filtered else None
        rows = [
            row
            for row in comparison.get("rows", [])
            if (ids is None or row["page_id"] in ids)
            and (
                row["pageassessments_grade"] in grades
                or grades.intersection(row["category_grades"])
            )
        ]
        result = _page(rows, query)
        return {
            **result,
            "rows": comparison_details(
                result["rows"],
                saved["articles"],
                metadata,
                interface,
            ),
            "available": bool(comparison.get("available")),
            "category_observed_at": comparison.get("category_observed_at"),
            "pageassessments_observed_at": comparison.get(
                "pageassessments_observed_at",
            ),
        }
    acquired = {
        "authorship": _has_authorship,
        "dates": cohort_assessment_date,
        "length": lambda row: row.get("prose_characters") is not None,
    }.get(kind)
    if acquired is None:
        message = "Unknown quality coverage category."
        raise ValueError(message)
    missing = [row for row in cohort if not acquired(row)]
    if kind == "authorship":
        missing.sort(
            key=lambda row: row.get("listed_date") or "",
            reverse=True,
        )
    result = _page(missing, query)
    status = "date_status" if kind == "dates" else f"{kind}_status"
    details = []
    for row in result["rows"]:
        saved_row = metadata.get(str(row["page_id"]), {})
        detail = {
            "title": row["title"],
            status: saved_row.get(status, "pending"),
        }
        if url := coverage_diagnostic_url(row, saved_row, kind):
            detail["diagnostic_url"] = url
        details.append(detail)
    result["rows"] = details
    return result


def catalog_cells(cohort: list[dict]) -> list[dict]:
    """Rebuild the counted histograms from a narrowed catalog.

    Returns:
        Grade, importance and year cells for the matching rows.
    """
    if not cohort:
        return []
    articles = pl.DataFrame(
        (
            (
                row["grade"],
                _importance(row),
                cohort_year(row),
                row.get("prose_characters"),
            )
            for row in cohort
        ),
        schema={
            "grade": pl.String,
            "importance": pl.String,
            "creation_year": pl.Int64,
            "prose_characters": pl.Int64,
        },
        orient="row",
    )
    return cells(articles).to_dicts()


def _summary(
    saved: dict,
    cohort: list[dict],
    query: dict,
    chosen: set[str],
    interface: Interface,
) -> dict:
    """Return only figure counts, plotted summaries and author totals.

    Returns:
        Shared graph and coverage figures for the confirmed cohort.
    """
    selected = [
        cell
        for cell in saved["cells"]
        if f"{cell['grade']}:{cell['importance']}" in chosen
    ]
    if len(cohort) != sum(cell["pages"] for cell in selected):
        selected = catalog_cells(cohort)
    plot_cells = (
        [cell for cell in selected if prose_form_grade(cell["grade"])]
        if source_wiki(interface) == "zhwiki"
        else selected
    )
    author_data = {}
    if query.get("author_totals", True):
        ids = {row["page_id"] for row in cohort}
        weights = contribution_weights(cohort, interface)
        author_data = {
            "author_counts": {
                name: len(ids.intersection(pages))
                for name, pages in saved["authors"].items()
            },
            "author_totals": {
                name: author_contribution_totals(contributions, ids, weights)
                for name, contributions in saved.get(
                    "contributions",
                    {},
                ).items()
            },
        }
    return {
        "cells": [
            {
                key: cell[key]
                for key in ("grade", "importance", "year", "pages", "measured")
            }
            for cell in selected
        ],
        "lengths": violin_groups(
            plot_cells,
            first_year=saved.get("first_year", LEGACY_FIRST_YEAR),
            last_year=saved["last_year"],
        ),
        "undated": sum(
            cell["pages"] for cell in selected if cell["year"] is None
        ),
        **author_data,
        "coverage": {
            "total": len(cohort),
            "authorship": sum(_has_authorship(row) for row in cohort),
            "dates": sum(
                cohort_assessment_date(row) is not None for row in cohort
            ),
            "length": sum(
                row.get("prose_characters") is not None for row in cohort
            ),
        },
    }


def _author_evidence(
    term: Predicate, rows: list[dict], record: dict, interface: Interface
) -> Truth:
    """Match named contributors against each article's attribution.

    Returns:
        Matches and confirmed absences for the selected role.
    """
    role = term["options"].get("role", "main")
    wanted = {
        _folded(name.strip().replace("_", " "))
        for name in values(term["value"])
    }
    result = Truth(set(), set())
    for row in rows:
        names = _role_names(record, row, interface)
        if any(
            _folded(name.replace("_", " ")) in wanted for name in names[role]
        ):
            result.yes.add(row["page_id"])
        elif names[f"{role}_available"]:
            result.no.add(row["page_id"])
    return result


def _edit_time_evidence(
    term: Predicate, rows: list[dict], metadata: dict
) -> Truth:
    """Compare each article's observed edit time with the UTC bounds.

    Returns:
        Matches and nonmatches among articles with a known time.
    """
    lower, upper = date_bounds(term["value"])
    result = Truth(set(), set())
    for row in rows:
        page_id = row["page_id"]
        created, latest = article_edit_times(
            row, metadata.get(str(page_id), {})
        )
        observed = timestamp(created if term["name"] == "created" else latest)
        if observed is not None:
            matches = (lower is None or lower <= observed) and (
                upper is None or observed <= upper
            )
            (result.yes if matches else result.no).add(page_id)
    return result


def _query_articles(  # ruff: ignore[too-many-arguments] - Saved article and query selections.
    runtime: Path | None,
    query: dict,
    tree: Expression,
    rows: list[dict],
    *,
    record: dict,
    interface: Interface,
) -> dict:
    """Evaluate an advanced filter against the selected article IDs.

    Returns:
        Matches, coverage and English counterparts for this request.
    """
    options = QueryOptions(
        redirects=query.get("query_redirects", True),
        variants=query.get("query_variants", True),
    )
    ids = [row["page_id"] for row in rows]
    article_metadata = record["data"].get("article_metadata", {})
    metadata = {
        term["start"]: _author_evidence(term, rows, record, interface)
        if term["name"] == "author"
        else _edit_time_evidence(term, rows, article_metadata)
        for term in predicates(tree)
        if term["name"] in METADATA_PREDICATES
    }
    needs_wiki = uses_wiki(tree)
    english = source_wiki(interface) == "enwiki"
    index = (
        query_index.load(
            runtime,
            query.get("query_generation"),
            subject_site="en" if english else "zh",
        )
        if needs_wiki and runtime is not None
        else None
    )
    evaluated = ArticleQuery(
        tree,
        index,
        options,
        metadata=metadata,
        **({"subject_site": "en"} if english else {}),
    )
    matches, unknown = evaluated.select(ids)
    return {
        "matches": matches,
        "generation": index.generation if index is not None else None,
        "observed_at": index.observed_at if index is not None else None,
        "unknown": unknown,
        "counterparts": evaluated.counterparts(sorted(matches)),
        **({} if needs_wiki else {"source": "directory"}),
    }


def _apply_advanced(
    cohort: list[dict],
    query: dict,
    *,
    record: dict,
    interface: Interface,
    runtime: Path | None,
) -> tuple[list[dict], dict, dict]:
    """Apply advanced conditions to the shared, locally filtered cohort.

    Returns:
        Matching rows, the observation summary and counterpart names.
    """
    source = query.get("expression", "")
    expression = (
        parse(source, subject_site="en")
        if source_wiki(interface) == "enwiki"
        else parse(source)
    )
    if expression is None:
        return cohort, {}, {}
    details = _query_articles(
        runtime,
        query,
        expression,
        cohort,
        record=record,
        interface=interface,
    )
    matches = set(details.pop("matches"))
    titles = {
        int(key): title for key, title in details.pop("counterparts").items()
    }
    if details["generation"] is not None:
        query["query_generation"] = details["generation"]
    return (
        [row for row in cohort if row["page_id"] in matches],
        details,
        titles,
    )


def _article_detail(record: dict, query: dict, interface: Interface) -> dict:
    """Localize one article's evidence from the requested generation.

    Returns:
        The retained article and its validated detail selector.

    Raises:
        LookupError: The saved article or attribution is unavailable.
    """
    page_id = query["page_id"]
    row = record["articles_by_id"].get(page_id)
    if row is None:
        message = "The article is unavailable."
        raise LookupError(message)
    [article] = article_rows(
        {
            "articles": [row],
            "article_metadata": record["data"].get("article_metadata", {}),
        },
        interface,
    )
    if (
        query["value"] == "authorship"
        and not article["authorship"]["available"]
    ):
        message = "The article's attribution is unavailable."
        raise LookupError(message)
    return {"article": article, "controls": query}


def read_directory(  # ruff: ignore[too-many-arguments] - Saved resource and response controls.
    path: Path,
    name: str,
    locale: str,
    encoded: str,
    *,
    runtime: Path | None = None,
    html: bool = False,
) -> dict:
    """Read one directory page or evaluate a saved filter.

    Returns:
        A bounded result from the saved generation and requested filter.

    Raises:
        LookupError: No usable saved directory exists for the request.
    """
    query = decode_query(encoded)
    coverage = query["view"] == "coverage"
    try:
        record = _snapshot(path, name, quality_pages.identity(path))
    except LookupError:
        current = quality_pages.current_directory(path) if coverage else None
        if current is None:
            raise
        name = current
        record = _snapshot(path, name, quality_pages.identity(path))
    interface = Interface(locale)
    result = read_directory_record(
        record,
        query,
        interface,
        runtime=runtime,
        html=html,
    )
    if coverage:
        result["directory_generation"] = name
    return result


def read_directory_record(
    record: dict,
    query: dict,
    interface: Interface,
    *,
    runtime: Path | None = None,
    html: bool = False,
) -> dict:
    """Serve one validated view of the selected wiki's directory.

    Returns:
        A summary, table page or directory details.
    """
    view = query["view"]
    if view == "article":
        return _article_detail(record, query, interface)
    if view == "author" and query.get("significant"):
        # Retained profile links can still carry directory filters.
        controls = {
            key: value
            for key, value in query.items()
            if key not in _COHORT_FILTERS
        }
        return {
            **_author_page(
                record, record["data"]["articles"], controls, interface
            ),
            "controls": controls,
        }
    return _read_filtered_directory(
        record,
        query,
        interface,
        runtime=runtime,
        html=html,
    )


def _selected_cohort(
    record: dict,
    query: dict,
    interface: Interface,
    *,
    runtime: Path | None,
) -> tuple[list[dict], set[str], list[str], bool, dict, dict]:
    """Resolve one filter selection before charting and pagination.

    Returns:
        The cohort, selected cells and associated search evidence.
    """
    saved = record["data"]
    cells = _selection(query, saved)
    candidates = _cohort(saved, cells)
    if (
        source_wiki(interface) == "enwiki"
        and query.get("view") != "chart"
        and (year := query.get("year")) is not None
    ):
        candidates = [row for row in candidates if cohort_year(row) == year]
    cohort, suggestions, incomplete = _article_filter(
        candidates,
        record,
        query,
        interface,
    )
    cohort, advanced, titles = _apply_advanced(
        cohort,
        query,
        record=record,
        interface=interface,
        runtime=runtime,
    )
    return cohort, cells, suggestions, incomplete, advanced, titles


def selection_cells(
    record: dict,
    query: dict,
    interface: Interface,
    *,
    runtime: Path | None,
) -> tuple[list[dict], dict, dict]:
    """Build the initial view from a single applied selection.

    Returns:
        The cohort, summarized figures and initial article page.
    """
    cohort, cells, _, incomplete, advanced, _ = _selected_cohort(
        record, query, interface, runtime=runtime
    )
    summary = _summary(
        record["data"], cohort, {"author_totals": False}, cells, interface
    )
    if incomplete:
        summary["participation_incomplete"] = True
    if advanced:
        summary["advanced"] = advanced
    page = _page(_sort_articles(cohort, record, query, interface), query)
    return cohort, summary, page


def _read_filtered_directory(
    record: dict,
    query: dict,
    interface: Interface,
    *,
    runtime: Path | None,
    html: bool,
) -> dict:
    """Apply the shared article selection to the requested result view.

    Returns:
        A filtered summary, article page or contributor page.
    """
    saved = record["data"]
    view = query["view"]
    cohort, cells, suggestions, incomplete, advanced, titles = (
        _selected_cohort(
            record,
            query,
            interface,
            runtime=runtime,
        )
    )
    result = {"advanced": advanced} if advanced else {}
    if view == "summary":
        if incomplete:
            result["participation_incomplete"] = True
        return {**result, **_summary(saved, cohort, query, cells, interface)}
    if view == "coverage":
        result = _coverage(saved, cohort, query, cells, interface)
        return {**result, "controls": query} if html else result
    if view == "authors":
        return {
            **_authors_page(saved, query, cohort, interface),
            "controls": query,
        }
    if view == "author":
        return {
            **_author_page(record, cohort, query, interface),
            "controls": query,
        }
    if view == "chart":
        cohort = _chart_articles(
            cohort, query, saved, grouped=source_wiki(interface) == "zhwiki"
        )
    page = _page(_sort_articles(cohort, record, query, interface), query)
    metadata = saved.get("article_metadata", {})
    if advanced and source_wiki(interface) == "zhwiki":
        result["counterparts"] = {
            row["page_id"]: titles[row["page_id"]]
            for row in page["rows"]
            if row["page_id"] in titles
        }
    if html:
        page["rows"] = article_rows(
            {"articles": page["rows"], "article_metadata": metadata},
            interface,
            details=view != "articles",
        )
        page["controls"] = query
    else:
        page["rows"] = [
            catalog_article(row, interface, metadata.get(str(row["page_id"])))
            for row in page["rows"]
        ]
    return {
        **result,
        **page,
        "suggestions": suggestions if view == "articles" else [],
    }
