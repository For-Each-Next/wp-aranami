"""Browse the saved English WikiProject Video games membership."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import polars as pl

from shared.assessment_profiles import assessment_profile
from webservice.presentation import local_url, observed_time, title_url
from webservice.quality_analysis import ARTICLE_PAGE_SIZE, ARTICLE_PAGE_SIZES

if TYPE_CHECKING:
    from data.reports import ReportBundle
    from webservice.presentation import Interface, Record

ROUTE = "/article-list/enwiki/"
_RESULTS = ROUTE + "#enwiki-directory"
_PROFILE = assessment_profile("enwiki", "Video games")
_RAW_CODES = {
    "grade": {label.raw_value: label.code for label in _PROFILE.classes},
    "importance": {
        label.raw_value: label.code for label in _PROFILE.importance
    },
}
_LABELS = {
    "grade": {
        label.code: label.short_name
        for label in _PROFILE.classes
        if label.is_article
    },
    "importance": {
        label.code: label.short_name for label in _PROFILE.importance
    },
}
_EXTRA_LABELS = {
    "Blank": "enwiki_articles.blank",
    "Other": "enwiki_articles.other",
    "Missing": "data.unknown",
}
_RANKS = {
    "grade": _PROFILE.sort_ranks("class"),
    "importance": _PROFILE.sort_ranks("importance"),
}
_RAW = {"grade": "pa_class", "importance": "pa_importance"}
_COLUMNS = {
    "title": ("quality_analysis.search", "asc"),
    "grade": ("assessment.dimension.class", "desc"),
    "importance": ("assessment.dimension.importance", "desc"),
    "bytes": ("enwiki_articles.bytes", "desc"),
    "edited": ("quality_analysis.last_edited", "desc"),
}
_PATTERNS = {
    "q": r"[^\x00-\x1f\x7f-\x9f]{0,200}",
    "grade": "|".join((*_LABELS["grade"], "Other", "Missing", "")),
    "importance": "|".join((*_LABELS["importance"], *_EXTRA_LABELS, "")),
    "sort": "|".join(_COLUMNS),
    "order": "asc|desc",
    "page": r"[1-9][0-9]{0,8}",
    "size": "|".join(map(str, ARTICLE_PAGE_SIZES)),
}


def selection(parameters: dict[str, list[str]]) -> dict[str, str]:
    """Validate the title, assessment, ordering and page controls.

    Returns:
        One nonempty value per active control.

    Raises:
        ValueError: A field is unknown, repeated or outside its bounds.
    """
    if any(
        name not in _PATTERNS
        or len(values) != 1
        or re.fullmatch(_PATTERNS[name], values[0]) is None
        for name, values in parameters.items()
    ):
        message = "Invalid English project article selection."
        raise ValueError(message)
    return {
        name: values[0] for name, values in parameters.items() if values[0]
    }


def _articles(members: pl.DataFrame, query: str) -> pl.DataFrame:
    """Select article content and classify its observed assessments.

    The raw vocabulary distinguishes an observed empty grade from the
    literal source text "Unassessed", which is a presentation code.

    Returns:
        Matching rows with bounded matrix keys and original raw labels.
    """
    articles = (
        members
        .lazy()
        .filter(
            pl.col("page_namespace") == 0,
            pl.col("page_is_redirect") == 0,
        )
        .select(
            "page_id",
            "rev_id",
            "page_length",
            "page_rev_timestamp",
            "pa_class",
            "pa_importance",
            pl
            .col("page_title")
            .str.replace_all("_", " ", literal=True)
            .alias("title"),
            *(
                pl
                .col(raw)
                .replace_strict(
                    _RAW_CODES[axis], default=None, return_dtype=pl.String
                )
                .alias(axis)
                for axis, raw in _RAW.items()
            ),
        )
        .filter(
            pl.col("grade").is_null()
            | pl.col("grade").is_in(_LABELS["grade"].keys())
        )
        .with_columns(
            pl.col("grade").fill_null(
                pl
                .when(pl.col("pa_class").is_null())
                .then(pl.lit("Missing"))
                .otherwise(pl.lit("Other"))
            ),
            pl.col("importance").fill_null(
                pl
                .when(pl.col("pa_importance").is_null())
                .then(pl.lit("Missing"))
                .when(pl.col("pa_importance").eq(""))
                .then(pl.lit("Blank"))
                .otherwise(pl.lit("Other"))
            ),
            pl.col("title").str.to_uppercase().alias("title_key"),
        )
    )
    if query:
        needle = query.replace("_", " ").upper()
        articles = articles.filter(
            pl.col("title_key").str.contains(needle, literal=True)
        )
    return articles.collect()


def _label(
    axis: str, code: str, interface: Interface, raw: str | None = None
) -> str:
    """Label a filter category or a specific observation.

    Returns:
        An English profile label, raw custom label or localized status.
    """
    if code == "Other" and raw is not None:
        return raw
    if code in _EXTRA_LABELS:
        return interface.text(_EXTRA_LABELS[code])
    return _LABELS[axis][code]


def _matrix(
    articles: pl.DataFrame, fields: dict[str, str], interface: Interface
) -> Record:
    """Count the searched cohort and link each intersection and margin.

    Returns:
        Profile-ordered headers, linked counts and row/column totals.
    """
    grouped = articles.group_by("grade", "importance").len()
    counts = {
        (grade, importance): count
        for grade, importance, count in grouped.iter_rows()
    }
    axes = {}
    for axis, labels in _LABELS.items():
        observed = set(grouped[axis])
        extra = [
            key
            for key in _EXTRA_LABELS
            if key in observed or fields.get(axis) == key
        ]
        axes[axis] = [
            {"value": key, "label": _label(axis, key, interface)}
            for key in (*labels, *extra)
        ]
    selected = {
        key: value for key, value in fields.items() if key not in _LABELS
    }

    def link(count: int, **assessments: str) -> Record:
        return {
            "count": count,
            "url": local_url(_RESULTS, **selected, **assessments),
        }

    rows = []
    totals = dict.fromkeys(
        (column["value"] for column in axes["importance"]), 0
    )
    for grade in axes["grade"]:
        value = grade["value"]
        cells = []
        subtotal = 0
        for importance in totals:
            count = counts.get((value, importance), 0)
            cells.append(link(count, grade=value, importance=importance))
            subtotal += count
            totals[importance] += count
        rows.append({
            **grade,
            "cells": cells,
            "total": link(subtotal, grade=value),
        })
    return {
        "columns": axes["importance"],
        "rows": rows,
        "totals": [
            link(count, importance=key) for key, count in totals.items()
        ],
        "total": link(articles.height),
    }


def _sort(articles: pl.DataFrame, column: str, order: str) -> pl.DataFrame:
    """Sort by full source values, then by title and stable page ID.

    Returns:
        Ordered rows, with unranked assessments and missing data last.
    """
    descending = order == "desc"
    if column in _RANKS:
        code = pl.col(column)
        rank = code.replace_strict(
            _RANKS[column], default=None, return_dtype=pl.Int64
        )
        custom = pl.when(code == "Other").then(
            pl.col(_RAW[column]).str.to_uppercase()
        )
        return articles.sort(
            code == "Missing",
            rank,
            custom,
            "title_key",
            "page_id",
            descending=[False, descending, descending, False, False],
            nulls_last=True,
        )
    field = {
        "title": "title_key",
        "bytes": "page_length",
        "edited": "page_rev_timestamp",
    }[column]
    return articles.sort(
        field,
        "title_key",
        "page_id",
        descending=[descending, False, False],
        nulls_last=True,
    )


def _paging(
    articles: pl.DataFrame,
    requested: str,
    fields: dict[str, str],
    interface: Interface,
) -> tuple[pl.DataFrame, Record]:
    """Slice the ordered rows and configure the shared native pager.

    Returns:
        One result page and its links retaining locale and filters.
    """
    size = int(fields.get("size", ARTICLE_PAGE_SIZE))
    total = articles.height
    pages = max(1, (total + size - 1) // size)
    page = min(int(requested), pages)
    offset = (page - 1) * size
    visible = articles.slice(offset, size)
    return visible, {
        "page": page,
        "page_count": pages,
        "total": total,
        "size": size,
        "size_choices": ARTICLE_PAGE_SIZES,
        "label": interface.text(
            "reports.page_status",
            start=offset + bool(total),
            end=offset + visible.height,
            total=total,
        ),
        **{
            key: local_url(_RESULTS, page=target, **fields) if target else None
            for key, target in (
                ("first", 1 if page > 1 else None),
                ("previous", page - 1 if page > 1 else None),
                ("next", page + 1 if page < pages else None),
                ("last", pages if page < pages else None),
            )
        },
    }


def _row(row: dict, interface: Interface) -> Record:
    """Format an English wiki title and its retained observations.

    Returns:
        English wiki links, assessments, size and latest edit time.
    """
    title = row["title"]
    instant = row["page_rev_timestamp"]
    return {
        "page_id": row["page_id"],
        "title": title,
        "url": title_url(title, "enwiki"),
        "talk_url": title_url("Talk:" + title, "enwiki"),
        "revision_url": local_url(
            "https://en.wikipedia.org/w/index.php", oldid=row["rev_id"]
        )
        if row["rev_id"] is not None
        else None,
        "grade": _label("grade", row["grade"], interface, row["pa_class"]),
        "importance": _label(
            "importance", row["importance"], interface, row["pa_importance"]
        ),
        "bytes": row["page_length"],
        "edited": observed_time(instant.isoformat() if instant else None),
    }


def article_context(
    bundle: ReportBundle | None, filters: dict[str, str], interface: Interface
) -> Record:
    """Build the matrix and one page from the latest complete snapshot.

    Returns:
        Source time, native filter and sort controls, counts and rows.
    """
    context = {"available": bundle is not None, "url": ROUTE}
    if bundle is None:
        return context
    fields = {
        "lang": interface.message_locale,
        **{key: value for key, value in filters.items() if key != "page"},
    }
    articles = _articles(bundle.tables["members"], filters.get("q", ""))
    matrix = _matrix(articles, fields, interface)
    for axis in _LABELS:
        if axis in filters:
            articles = articles.filter(pl.col(axis) == filters[axis])
    sort = filters.get("sort", "title")
    order = filters.get("order", _COLUMNS[sort][1])
    visible, paging = _paging(
        _sort(articles, sort, order),
        filters.get("page", "1"),
        fields,
        interface,
    )
    opposite = "asc" if order == "desc" else "desc"
    return {
        **context,
        "observed": observed_time(bundle.manifest["calculated_at"]),
        "filters": filters,
        "filter_fields": {
            key: value
            for key, value in fields.items()
            if key not in {"q", "grade", "importance"}
        },
        "pager_fields": {
            key: value for key, value in fields.items() if key != "size"
        },
        "columns": [
            {
                "key": key,
                "label": interface.text(message),
                "url": local_url(
                    _RESULTS,
                    **(
                        fields
                        | {
                            "sort": key,
                            "order": opposite if key == sort else default,
                        }
                    ),
                ),
                "order": ("descending" if order == "desc" else "ascending")
                if key == sort
                else None,
            }
            for key, (message, default) in _COLUMNS.items()
        ],
        "paging": paging,
        "rows": [
            _row(row, interface) for row in visible.iter_rows(named=True)
        ],
        "matrix": matrix,
    }
