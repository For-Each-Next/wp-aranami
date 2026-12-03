"""Browse the saved English WikiProject Video games membership."""

from __future__ import annotations

import datetime as dt
import re
from typing import TYPE_CHECKING

import polars as pl
from markupsafe import Markup

from data.articles import enwiki_directory as facts
from shared.assessment_profiles import assessment_profile
from webservice.presentation import (
    display_title,
    local_url,
    observed_time,
    title_url,
)
from webservice.quality_analysis import (
    ARTICLE_PAGE_SIZE,
    ARTICLE_PAGE_SIZES,
    assessment_color,
)
from webservice.quality_authorship import grade_label
from webservice.quality_figures import annual_columns, assessment_pie

if TYPE_CHECKING:
    from data.reports import ReportBundle
    from webservice.presentation import Interface, Record

ROUTE = "/article-list-enwiki/"
_RESULTS = ROUTE + "#enwiki-directory"
_PROFILE = assessment_profile("enwiki", "Video games")
_ZH = assessment_profile("zhwiki", "电子游戏")
_ZH_GRADES = {label.code: label for label in _ZH.classes if label.is_article}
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
    "grade": ("enwiki_articles.english_grade", "desc"),
    "importance": ("assessment.dimension.importance", "desc"),
    "zh_title": ("enwiki_articles.zh_article", "asc"),
    "author": ("quality_analysis.contributors", "asc"),
    "prose": ("enwiki_articles.prose_words", "desc"),
    "bytes": ("enwiki_articles.bytes", "desc"),
    "edited": ("quality_analysis.last_edited", "desc"),
}
_TEXT = r"[^\x00-\x1f\x7f-\x9f]{0,200}"
_PAGE = r"[1-9][0-9]{0,8}"
_PAGES = {
    "page": "enwiki-directory",
    "author_page": "enwiki-authors",
}
_PATTERNS = {
    "q": _TEXT,
    "author": _TEXT,
    "counterpart": "yes|no|pending|",
    "zh_grade": "|".join((*_ZH_GRADES, "Missing", "Other", "")),
    "year": r"[0-9]{4}|",
    "grade": "|".join((*_LABELS["grade"], "Other", "Missing", "")),
    "importance": "|".join((*_LABELS["importance"], *_EXTRA_LABELS, "")),
    "sort": "|".join(_COLUMNS),
    "order": "asc|desc",
    **dict.fromkeys(_PAGES, _PAGE),
    "size": "|".join(map(str, ARTICLE_PAGE_SIZES)),
}
QUERY_FIELDS = frozenset(_PATTERNS)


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


def _articles(members: pl.DataFrame) -> pl.DataFrame:
    """Select article content and classify its observed assessments.

    The raw vocabulary distinguishes an observed empty grade from the
    literal source text "Unassessed", which is a presentation code.

    Returns:
        Matching rows with bounded matrix keys and original raw labels.
    """
    return (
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
            facts.list_prose().alias("list_prose"),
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
        .collect()
    )


def _enrich(
    articles: pl.DataFrame, saved: dict[str, pl.DataFrame]
) -> pl.DataFrame:
    """Join sitelinks by English ID and measurements by public revision.

    Returns:
        Directory facts with independent, nullable coverage.
    """
    details = (
        saved["details"].drop("scope_at").rename({"rev_id": "checked_rev"})
    )
    result = articles.join(details, on="page_id", how="left", validate="1:1")
    public = (pl.col("checked_rev") == pl.col("rev_id")) & pl.col(
        "text_visible"
    )
    for kind, column in (("prose", "prose_words"), ("credits", "authors")):
        result = result.join(
            saved[kind].select(*facts.KEY, column),
            on=facts.KEY,
            how="left",
            validate="1:1",
        ).with_columns(pl.when(public).then(pl.col(column)).alias(column))
    return result.with_columns(
        pl
        .when(pl.col("zh_title").is_not_null())
        .then(pl.lit("yes"))
        .when(pl.col("checked_at").is_not_null())
        .then(pl.lit("no"))
        .otherwise(pl.lit("pending"))
        .alias("counterpart"),
        pl
        .when(pl.col("zh_title").is_not_null())
        .then(
            pl
            .when(pl.col("zh_class").is_null())
            .then(pl.lit("Missing"))
            .otherwise(
                _ZH.expression(
                    "zh_class", "class", preserve_unknown=False
                ).replace_strict(
                    {key: key for key in _ZH_GRADES}, default="Other"
                )
            )
        )
        .alias("zh_grade"),
        pl.col("created_at").dt.year().alias("year"),
    )


def _search(articles: pl.DataFrame, filters: dict[str, str]) -> pl.DataFrame:
    """Narrow the cohort for the matrix and both directories.

    Returns:
        Matches across English and Chinese titles and saved facts.
    """
    if query := filters.get("q"):
        needle = query.replace("_", " ").upper()
        variants = [
            needle,
            display_title(needle, "zh-hans"),
            display_title(needle, "zh-hant"),
        ]
        articles = articles.filter(
            pl.col("title_key").str.contains(needle, literal=True)
            | pl.col("zh_title").str.to_uppercase().str.contains_any(variants)
        )
    if author := filters.get("author"):
        names = pl.col("authors").list.eval(
            pl
            .element()
            .struct.field("name")
            .str.replace_all("_", " ", literal=True)
            .str.to_uppercase()
        )
        articles = articles.filter(
            names.list.contains(author.replace("_", " ").upper())
        )
    for key in ("counterpart", "zh_grade"):
        if key in filters:
            articles = articles.filter(pl.col(key) == filters[key])
    if year := filters.get("year"):
        articles = articles.filter(pl.col("year") == int(year))
    return articles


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
        "zh_title": pl.col("zh_title").str.to_uppercase(),
        "author": pl
        .col("authors")
        .list.first()
        .struct.field("name")
        .str.to_uppercase(),
        "prose": "prose_words",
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
    fields: dict[str, str],
    interface: Interface,
    page_field: str = "page",
) -> tuple[pl.DataFrame, Record]:
    """Slice the ordered rows and configure the shared native pager.

    Returns:
        One result page and its links retaining locale and filters.
    """
    size = int(fields.get("size", ARTICLE_PAGE_SIZE))
    total = articles.height
    pages = max(1, (total + size - 1) // size)
    page = min(int(fields.get(page_field, "1")), pages)
    action = ROUTE + "#" + _PAGES[page_field]
    others = {key: value for key, value in fields.items() if key != page_field}
    offset = (page - 1) * size
    visible = articles.slice(offset, size)
    return visible, {
        "page": page,
        "page_count": pages,
        "total": total,
        "size": size,
        "size_choices": ARTICLE_PAGE_SIZES,
        "action": action,
        "page_field": page_field,
        "fields": {
            key: value for key, value in others.items() if key != "size"
        },
        "label": interface.text(
            "reports.page_status",
            start=offset + bool(total),
            end=offset + visible.height,
            total=total,
        ),
        **{
            key: local_url(action, **others, **{page_field: target})
            if target
            else None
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
        "counterpart": row["counterpart"],
        "zh_title": display_title(row["zh_title"], interface.locale)
        if row["zh_title"]
        else None,
        "zh_url": title_url(row["zh_title"]) if row["zh_title"] else None,
        "zh_grade": _zh_label(row["zh_grade"], interface, row["zh_class"])
        if row["zh_title"]
        else None,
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
        "authors": [_author(author, interface) for author in row["authors"]]
        if row["authors"] is not None
        else None,
        "prose_words": row["prose_words"],
        "bytes": row["page_length"],
        "edited": observed_time(instant.isoformat() if instant else None),
    }


def _author(author: dict, interface: Interface) -> Record:
    """Link a registered contributor on the English wiki.

    Returns:
        Public account name, or the directory's anonymous editor label.
    """
    name = author["name"]
    if author["editor"].startswith("0|"):
        return {
            "name": interface.text("quality_analysis.anonymous_user"),
            "url": None,
        }
    return {
        "name": name
        or interface.text(
            "quality_analysis.unknown_editor", editor=author["editor"]
        ),
        "url": title_url("User:" + name, "enwiki") if name else None,
    }


def _zh_label(code: str, interface: Interface, raw: str | None = None) -> str:
    """Return a localized Chinese grade or its recorded status."""
    if code == "Missing":
        return interface.text("enwiki_articles.no_grade")
    if code == "Other":
        return raw or interface.text("enwiki_articles.other")
    return grade_label(code, interface)


def _author_directory(
    articles: pl.DataFrame, fields: dict, interface: Interface
) -> Record:
    """Page the registered main contributors to the selected articles.

    Returns:
        Attributed word totals and links to each author's articles.
    """
    authors = (
        articles
        .select("page_id", "authors")
        .explode("authors", empty_as_null=False)
        .unnest("authors")
        .filter(
            pl.col("editor").str.contains(r"^[1-9][0-9]*$"),
            pl.col("name").is_not_null(),
        )
        .group_by("name")
        .agg(
            pl.col("page_id").n_unique().alias("count"), pl.col("words").sum()
        )
        .sort("words", "count", "name", descending=[True, True, False])
    )
    visible, author_paging = _paging(authors, fields, interface, "author_page")
    filters = {
        key: value for key, value in fields.items() if key not in _PAGES
    }
    return {
        "authors": [
            {
                **row,
                "url": title_url("User:" + row["name"], "enwiki"),
                "articles_url": local_url(
                    _RESULTS, **(filters | {"author": row["name"]})
                ),
            }
            for row in visible.iter_rows(named=True)
        ],
        "author_paging": author_paging,
    }


def _overview(
    articles: pl.DataFrame, fields: dict, interface: Interface
) -> Record:
    """Draw quality, importance and annual charts for the selected rows.

    Returns:
        Measured coverage and native chart links into the directory.
    """
    pies = []
    groups = {}
    for axis in ("grade", "importance"):
        counts = dict(articles.group_by(axis).len().iter_rows())
        groups[axis] = [
            {
                axis: key,
                "value": key,
                "label": _label(axis, key, interface),
                "pages": counts[key],
                "color": assessment_color(
                    key, "class" if axis == "grade" else axis
                )
                or "var(--color-subtle)",
                "url": local_url(_RESULTS, **(fields | {axis: key})),
            }
            for key in (*_LABELS[axis], *_EXTRA_LABELS)
            if key in counts
        ]
        heading = interface.text("quality_analysis." + axis + "_pie")
        pies.append({
            "heading": heading,
            "rows": groups[axis],
            "svg": Markup(assessment_pie(groups[axis], axis, heading)),  # ruff: ignore[unsafe-markup-use] - ElementTree escapes all labels.
        })
    years = {}
    for year, grade, count in (
        articles.drop_nulls("year").group_by("year", "grade").len().iter_rows()
    ):
        years.setdefault(year, {})[grade] = count
    annual = []
    if years:
        for year in range(min(years), max(years) + 1):
            grades = years.get(year, {})
            annual.append({
                "year": year,
                "pages": sum(grades.values()),
                "grades": grades,
                "urls": {
                    key: local_url(
                        _RESULTS, **(fields | {"grade": key, "year": year})
                    )
                    for key in grades
                },
            })
    return {
        "total": articles.height,
        "measured": articles["prose_words"].count(),
        "credited": articles["authors"].count(),
        "linked": articles["zh_title"].count(),
        "checked": articles["checked_at"].count(),
        "unknown_years": articles["year"].null_count(),
        "pies": pies,
        "years": Markup(  # ruff: ignore[unsafe-markup-use] - Locally rendered SVG.
            annual_columns(
                annual,
                groups["grade"],
                interface.text("quality_analysis.creation_year"),
            )
        )
        if annual
        else None,
    }


def article_context(
    bundle: ReportBundle | None,
    filters: dict[str, str],
    interface: Interface,
    saved: dict[str, pl.DataFrame] | None = None,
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
        **{key: value for key, value in filters.items() if key not in _PAGES},
    }
    stamp = dt.datetime.fromisoformat(bundle.manifest["calculated_at"])
    tables = {
        kind: value.filter(pl.col("scope_at") <= stamp)
        for kind, value in (saved or {}).items()
    }
    for kind in ("details", "prose", "credits"):
        if kind not in tables:
            tables[kind] = facts.empty(kind)
    enriched = _enrich(_articles(bundle.tables["members"]), tables)
    articles = _search(enriched, filters)
    matrix = _matrix(articles, fields, interface)
    for axis in _LABELS:
        if axis in filters:
            articles = articles.filter(pl.col(axis) == filters[axis])
    sort = filters.get("sort", "title")
    order = filters.get("order", _COLUMNS[sort][1])
    ordered = _sort(articles, sort, order)
    page_fields = {"lang": interface.message_locale, **filters}
    visible, paging = _paging(ordered, page_fields, interface)
    opposite = "asc" if order == "desc" else "desc"
    return {
        **context,
        "observed": observed_time(bundle.manifest["calculated_at"]),
        "filters": filters,
        "filter_fields": {
            key: value
            for key, value in fields.items()
            if key in {"lang", "sort", "order", "size"}
        },
        "zh_grades": [
            {"value": key, "label": _zh_label(key, interface)}
            for key in (*_ZH_GRADES, "Missing", "Other")
        ],
        "lang": interface.message_locale,
        "year_options": sorted(
            enriched["year"].drop_nulls().unique(), reverse=True
        ),
        "overview": _overview(articles, fields, interface),
        **_author_directory(articles, page_fields, interface),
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
