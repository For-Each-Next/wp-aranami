"""Project saved English observations into the shared Article List."""

from __future__ import annotations

import datetime as dt
import re
from collections import Counter, defaultdict
from contextlib import suppress
from dataclasses import dataclass
from hashlib import sha256
from typing import TYPE_CHECKING

import polars as pl
from polars.exceptions import PolarsError

from data import enwiki, project_base, project_data
from data.articles import (
    assessment_comparison,
    enwiki_assessment_dates,
    enwiki_directory,
    enwiki_listing_dates,
    revision_timeline,
)
from data.articles.authorship_store import (
    MAIN_MIN_PROSE_CHARACTERS,
    MAIN_SHARE_THRESHOLD,
)
from data.revision_invalidations import restriction_identity
from data.revisions import RevisionStore
from shared.article_query import MAX_QUERY_BYTES
from shared.assessment_profiles import assessment_profile
from shared.support.files import file_identity
from webservice.presentation import Interface, display_title, title_url
from webservice.quality_analysis import (
    ARTICLE_PAGE_SIZE,
    ARTICLE_PAGE_SIZES,
    assessment_color,
    prepare_author_summaries,
    quality_analysis_context,
)
from webservice.quality_authorship import (
    grade_label,
    quality_authorship_context,
)
from webservice.quality_directory import (
    COUNTERPART_COLUMN,
    catalog_cells,
    directory_record,
    directory_url,
    link_article,
    link_author,
    read_directory_record,
    selection_cells,
)
from webservice.quality_site import (
    DIRECTORY_IMPORTANCE,
    ENGLISH_GRADES as GRADES,
    ENGLISH_PROSE_LINEAR,
    EnglishArticleInterface,
)

if TYPE_CHECKING:
    from pathlib import Path

    from data.reports import ReportBundle
    from webservice.presentation import Record

ROUTE = "/article-list-enwiki/"
ANCHOR = "enwiki-directory"
QUERY_ROUTE = ROUTE + "query/"
DIRECTORY_ROUTE = ROUTE + "directory/"
_PROFILE = assessment_profile("enwiki", "Video games")
_ZH = assessment_profile("zhwiki", "电子游戏")
_CLASS_CODES = {
    label.raw_value: label.code
    for label in _PROFILE.classes
    if label.code in GRADES
}
_NON_ARTICLE = [
    label.raw_value for label in _PROFILE.classes if not label.is_article
]
_IMPORTANCE_CODES = {
    label.raw_value: label.code
    for label in _PROFILE.importance
    if label.code in DIRECTORY_IMPORTANCE
}
_MEASUREMENTS = ("prose", "credits", "attribution")
_DETAILS = ("creators", "editors")
_OBSERVATIONS = ("details", *_MEASUREMENTS, *_DETAILS)
_HIDDEN_TEXT = 1
_HIDDEN_USER = 4
_SORTS = {
    "page_id": (0, True),
    "title": (1, False),
    "grade": (2, True),
    "importance": (3, True),
    "date": (4, True),
    "author": (5, False),
    "prose": (6, True),
    "bytes": (7, True),
    "zh_title": (COUNTERPART_COLUMN, False),
}
_CHECKBOXES = ("case_sensitive", "script_sensitive", "regex", "creator_only")
_TEXT = r"[^\x00-\x1f\x7f-\x9f]{0,200}"
_PATTERNS = {
    "q": _TEXT,
    "author": _TEXT,
    "contribution-role": "main|significant|all",
    "sort": "|".join(_SORTS),
    "order": "asc|desc",
    "page": r"[1-9][0-9]{0,4}",
    "size": "|".join(map(str, ARTICLE_PAGE_SIZES)),
    "grade": "|".join((*GRADES, "")),
    "importance": "|".join((*DIRECTORY_IMPORTANCE, "")),
    "year": r"(?:[0-9]{4})?",
    **dict.fromkeys((*_CHECKBOXES, "filter"), "1"),
    **dict.fromkeys(("query_redirects", "query_variants"), "[01]"),
}
_DEFAULT_CELLS = tuple(
    f"{grade}:{level}" for grade in GRADES for level in DIRECTORY_IMPORTANCE
)
QUERY_FIELDS = frozenset((*_PATTERNS, "cell", "expression"))
MAX_QUERY_FIELDS = len(QUERY_FIELDS) + len(_DEFAULT_CELLS) + 1
_FIRST_WIKIPEDIA_YEAR = 2001


def selection(parameters: dict[str, list[str]]) -> dict:
    """Validate native English Article List parameters.

    Returns:
        The normalized directory selection and article page controls.

    Raises:
        ValueError: A filter or page control is unsupported.
    """
    error = "Invalid English project article selection."
    if parameters.keys() - QUERY_FIELDS or any(
        len(values) != 1
        for name, values in parameters.items()
        if name != "cell"
    ):
        raise ValueError(error)
    form = {
        name: values[0]
        for name, values in parameters.items()
        if name != "cell"
    }
    chosen = parameters.get("cell", [])
    if (
        len(chosen) != len(set(chosen))
        or set(chosen).difference(_DEFAULT_CELLS)
        or any(
            not re.fullmatch(_PATTERNS[name], value)
            for name, value in form.items()
            if name != "expression"
        )
        or len(form.get("expression", "").encode()) > MAX_QUERY_BYTES
    ):
        raise ValueError(error)
    column, descending = _SORTS[form.get("sort", "page_id")]
    options = {
        "column": column,
        "descending": form.get("order", "desc" if descending else "asc")
        == "desc",
        "page": int(form.get("page", "1")),
        "size": int(form.get("size", ARTICLE_PAGE_SIZE)),
        **{name: True for name in _CHECKBOXES if name in form},
    }
    for field, key in (
        ("q", "search"),
        ("author", "author"),
        ("expression", "expression"),
        ("contribution-role", "role"),
    ):
        if form.get(field):
            options[key] = form[field]
    for name in ("query_redirects", "query_variants"):
        if name in form:
            options[name] = form[name] == "1"
    if (
        chosen
        or "filter" in form
        or form.get("grade")
        or form.get("importance")
    ):
        options["cells"] = (
            chosen
            if chosen or "filter" in form
            else sorted(
                f"{grade}:{level}"
                for grade in ([form["grade"]] if form.get("grade") else GRADES)
                for level in (
                    [form["importance"]]
                    if form.get("importance")
                    else DIRECTORY_IMPORTANCE
                )
            )
        )
    if form.get("year"):
        options["year"] = int(form["year"])
    return options


def public_members(members: pl.DataFrame) -> pl.DataFrame:
    """Exclude restricted revision evidence from directory joins.

    A public project classification still describes the current article.
    Hidden or unverified revision text cannot support length, history
    or talk date evidence. Hidden actors cannot support attribution.

    Returns:
        Membership with inaccessible evidence keys cleared.
    """
    if "page_deleted" not in members.columns:
        return members.with_columns(pl.lit(value=True).alias("public_actor"))
    text = (pl.col("page_deleted") & _HIDDEN_TEXT) == 0
    talk = (pl.col("talk_deleted") & _HIDDEN_TEXT) == 0
    actor = (pl.col("page_deleted") & _HIDDEN_USER) == 0
    return members.with_columns(
        pl.when(text).then(pl.col("rev_id")),
        pl.when(text).then(pl.col("page_length")),
        pl.when(talk).then(pl.col("talk_page_rev")),
        (text & actor).fill_null(value=False).alias("public_actor"),
    )


def _members(members: pl.DataFrame) -> pl.DataFrame:
    """Classify membership using retained English assessments.

    Returns:
        English articles and lists in title order.
    """
    return (
        public_members(members)
        .lazy()
        .filter(
            pl.col("page_namespace") == 0,
            pl.col("page_is_redirect") == 0,
            ~pl.col("pa_class").is_in(_NON_ARTICLE).fill_null(value=False),
        )
        .select(
            "page_id",
            "rev_id",
            "talk_page_id",
            "talk_page_rev",
            "page_rev_timestamp",
            "public_actor",
            "pa_class",
            "pa_importance",
            pl.col("page_title").alias("title"),
            pl.col("page_length").alias("source_bytes"),
            enwiki_directory.list_prose().alias("list_prose"),
            pl
            .col("pa_class")
            .cast(pl.String)
            .replace_strict(
                _CLASS_CODES, default="Unassessed", return_dtype=pl.String
            )
            .fill_null("Unassessed")
            .alias("grade"),
            pl
            .col("pa_importance")
            .cast(pl.String)
            .replace_strict(
                _IMPORTANCE_CODES, default="Unknown", return_dtype=pl.String
            )
            .fill_null("Unknown")
            .alias("importance"),
        )
        .sort(pl.col("title").str.to_lowercase(), "page_id")
        .collect()
    )


def _enriched(
    bundle: ReportBundle, saved: dict[str, pl.DataFrame], stamp: dt.datetime
) -> pl.DataFrame:
    """Join retained evidence at the saved revision boundaries.

    Returns:
        English membership enriched with matching public observations.
    """
    members = _members(bundle.tables["members"])
    details = (
        saved
        .get("details", enwiki_directory.empty("details"))
        .filter(pl.col("scope_at") <= stamp)
        .select(
            "page_id",
            "rev_id",
            "zh_title",
            "zh_class",
            "created_at",
            "text_visible",
        )
        .rename({"rev_id": "checked_rev"})
    )
    rows = members.join(details, on="page_id", how="left", validate="1:1")
    visible = (pl.col("checked_rev") == pl.col("rev_id")) & pl.col(
        "text_visible"
    )
    attributed = visible & pl.col("public_actor")
    for kind in _MEASUREMENTS:
        facts = saved.get(kind)
        if facts is None:
            continue
        columns = [
            name
            for name in facts.columns
            if name not in {*enwiki_directory.KEY, "scope_at", "checked_at"}
        ]
        permitted = visible if kind == "prose" else attributed
        rows = rows.join(
            facts.filter(pl.col("scope_at") <= stamp).select(
                *enwiki_directory.KEY, *columns
            ),
            on=enwiki_directory.KEY,
            how="left",
            validate="1:1",
        ).with_columns(
            pl.when(permitted).then(pl.col(name)) for name in columns
        )
    for kind in _DETAILS:
        if (facts := saved.get(kind)) is not None:
            field = "creator" if kind == "creators" else "public_editors"
            rows = rows.join(
                facts.filter(pl.col("scope_at") <= stamp).drop(
                    "scope_at", "checked_at"
                ),
                on=["page_id", "rev_id"],
                how="left",
                validate="1:1",
            ).with_columns(pl.when(attributed).then(pl.col(field)))
    if (dates := saved.get("dates")) is not None:
        rows = rows.join(
            dates,
            on=["page_id", "pa_class", "talk_page_id", "talk_page_rev"],
            how="left",
            validate="1:1",
        )
    return rows


def _iso(value: dt.date | None) -> str | None:
    """Keep an observed timestamp or date in its ISO representation.

    Returns:
        The ISO value or its preserved absence.
    """
    return value.isoformat() if value is not None else None


def _proof(row: dict) -> dict | None:
    """Adapt exact-revision English attribution.

    Returns:
        Stored contributor scores and coverage for the shared report.
    """
    editors = row.get("contributors")
    if editors is None:
        return None
    return {
        "available": True,
        "contributors": [
            {**editor, "prose_characters": editor["words"]}
            for editor in editors
        ],
        "eligible_bytes": row.get("assigned_bytes"),
        "range_end_revision": row["rev_id"],
        "range_end_timestamp": _iso(row["page_rev_timestamp"]),
        "summary": {
            key: {**row[key], "prose_characters": row[key]["words"]}
            for key in ("total", "other")
            if row.get(key) is not None
        }
        if row.get("total") is not None and row.get("other") is not None
        else None,
    }


def _counterpart(row: dict, interface: Interface) -> dict:
    """Carry the recorded Chinese title and its assessment swatch.

    Returns:
        Link and grade display data for a saved counterpart.
    """
    if not (title := row["zh_title"]):
        return {}
    raw = row["zh_class"]
    grade = _ZH.resolve(raw, "class") if raw is not None else None
    return {
        "zh_title": display_title(title, interface.locale),
        "zh_url": title_url(title),
        "zh_grade": grade_label(grade.code, interface) if grade else raw,
        "zh_grade_color": assessment_color(grade.code, "class")
        if grade
        else None,
    }


def _entries(
    rows: pl.DataFrame, interface: Interface, observed_year: int
) -> tuple[list[dict], dict]:
    """Adapt exact English facts to the shared directory.

    Returns:
        Article rows and their saved evidence by page ID.
    """
    articles = []
    metadata = {}
    chinese = Interface(interface.locale)
    for row in rows.iter_rows(named=True):
        created_year = row["created_at"].year if row["created_at"] else None
        assessment = _iso(row.get("assessment_date"))
        main = row.get("authors")
        importance = row["importance"]
        importance_label = (
            row["pa_importance"] if importance == "Unknown" else None
        )
        if importance_label == "Unknown":
            importance_label = interface.text("assessment.importance.Unknown")
        article = {
            "page_id": row["page_id"],
            "article_revision_id": row["rev_id"],
            "source_wiki": "enwiki",
            "title": row["title"],
            "grade": row["grade"],
            "grade_label": row["pa_class"]
            if row["grade"] == "Unassessed"
            else None,
            "importance": importance,
            "importance_label": importance_label,
            "assessment_date": assessment,
            "listed_date": _iso(row.get("milestone_date")),
            "creation_year": created_year
            if created_year is not None
            and _FIRST_WIKIPEDIA_YEAR <= created_year <= observed_year
            else None,
            "source_bytes": row["source_bytes"],
            # The shared prose field contains English words here.
            "prose_characters": row.get("prose_words"),
            "authorship": _proof(row),
            "main_credit": [
                {**editor, "prose_characters": editor["words"]}
                for editor in main
            ]
            if main is not None
            else None,
        }
        articles.append(article)
        metadata[str(row["page_id"])] = {
            **_counterpart(row, chinese),
            "created_at": _iso(row["created_at"]),
            "latest_at": _iso(row["page_rev_timestamp"]),
            "assessment_at": _iso(row.get("assessment_at")),
            "date_status": row.get("date_status")
            or (
                "unassessed"
                if row["grade"] == "Unassessed"
                else "no_talk"
                if row["talk_page_id"] is None
                else "pending"
            ),
            "date_failure_revision": row.get("date_failure_revision"),
            "creator": row.get("creator"),
            "public_editors": row.get("public_editors"),
        }
    return articles, metadata


def _authors(
    articles: list[dict],
    active: pl.DataFrame | None,
    interface: Interface,
    now: dt.datetime,
) -> dict:
    """Rank English contributors by saved words.

    Returns:
        Main memberships, measurements and contributor profiles.
    """
    memberships = defaultdict(list)
    measurements = defaultdict(list)
    identities = defaultdict(set)
    for row in articles:
        proof = row["authorship"]
        editors = proof["contributors"] if proof else row["main_credit"]
        for editor in editors or ():
            name, identity = editor["name"], editor["editor"]
            if not name or not re.fullmatch(r"[1-9][0-9]*", identity):
                continue
            words = editor["prose_characters"]
            measurements[name].append((
                row["page_id"],
                words,
                editor.get("raw_bytes"),
            ))
            if not proof or (
                editor["share"] > MAIN_SHARE_THRESHOLD
                and words is not None
                and words >= MAIN_MIN_PROSE_CHARACTERS // 2
            ):
                memberships[name].append(row["page_id"])
                identities[name].add(identity)
    last_active = (
        dict(active.select("name", "last_active").iter_rows())
        if active is not None
        else {}
    )
    sources = [
        {
            "name": name,
            "user_id": next(iter(identities[name]))
            if len(identities[name]) == 1
            else None,
            "articles": [],
            "contributions": measurements[name],
            "last_active": _iso(last_active.get(name)),
            "credit": len(memberships[name]),
        }
        for name in sorted(memberships, key=str.casefold)
    ]
    local = quality_authorship_context({"authors": sources}, interface, now)[
        "quality_authorship"
    ]["authors"]
    identity_counts = Counter(
        identity for ids in identities.values() for identity in ids
    )
    for author in local:
        digest = sha256(author["name"].encode()).hexdigest()[:16]
        author["popup_id"] = "quality-author-" + digest
        if identity_counts[author["user_id"]] > 1:
            author["user_id"] = None
    prepare_author_summaries(local, None, interface)
    return {
        "authors": dict(memberships),
        "contributions": {name: measurements[name] for name in memberships},
        "author_profiles": {
            author["popup_id"]: {
                key: value
                for key, value in author.items()
                if key not in {"articles", "contributions"}
            }
            for author in local
        },
    }


@dataclass(slots=True)
class Catalog:
    """Hold one joined set of English observations across locales."""

    stamp: str
    rows: pl.DataFrame
    activity: pl.DataFrame | None

    @classmethod
    def from_saved(
        cls, bundle: ReportBundle, saved: dict[str, pl.DataFrame]
    ) -> Catalog:
        """Join the selected cohort to its exact public evidence.

        Returns:
            Rows and source time for every localized view.

        Raises:
            ValueError: The saved membership lacks a source timestamp.
        """
        stamp = bundle.manifest.get("calculated_at")
        if not isinstance(stamp, str) or not stamp:
            message = "Missing English membership source timestamp."
            raise ValueError(message)
        return cls(
            stamp,
            _enriched(bundle, saved, dt.datetime.fromisoformat(stamp)),
            saved.get("activity"),
        )

    def localized(
        self, interface: Interface, now: dt.datetime, identity: tuple = ()
    ) -> dict:
        """Index the catalog for this locale's pages and queries.

        Returns:
            A directory record scoped to English observations.
        """
        stamp = self.stamp
        year = dt.datetime.fromisoformat(stamp).year
        articles, metadata = _entries(self.rows, interface, year)
        return directory_record(
            {
                "articles": articles,
                "article_metadata": metadata,
                "observed_at": stamp,
                "first_year": min(
                    (item["creation_year"] or year for item in articles),
                    default=year,
                ),
                "last_year": year,
                "grades": GRADES,
                "importance": DIRECTORY_IMPORTANCE,
                "cells": catalog_cells(articles),
                "comparison": None,
                **_authors(articles, self.activity, interface, now),
            },
            identity,
        )


def _distribution(
    cells: list[dict], dimension: str, values: list[str]
) -> list[dict]:
    """Summarize the selected categories.

    Returns:
        Article and measured counts per category.
    """
    totals = {value: {"pages": 0, "measured": 0} for value in values}
    for cell in cells:
        entry = totals[cell[dimension]]
        entry["pages"] += cell["pages"]
        entry["measured"] += cell["measured"]
    return [{dimension: value, **totals[value]} for value in values]


def _overview(
    record: dict, selected: dict, summary: dict, rows: list[dict]
) -> dict:
    """Prepare filtered figures for the shared template.

    Returns:
        Coverage, distributions, annual counts and their matrix.
    """
    saved = record["data"]
    cells = summary["cells"]
    chosen = set(selected["cells"])
    grades = [
        grade
        for grade in GRADES
        if any(f"{grade}:{level}" in chosen for level in DIRECTORY_IMPORTANCE)
    ]
    importance = [
        level
        for level in DIRECTORY_IMPORTANCE
        if any(f"{grade}:{level}" in chosen for grade in GRADES)
    ]
    quality = _distribution(cells, "grade", grades)
    priority = _distribution(cells, "importance", importance)
    applicable = defaultdict(dict)
    for cell in cells:
        year = cell["year"]
        if year is not None:
            counts = applicable[year]
            counts[cell["grade"]] = (
                counts.get(cell["grade"], 0) + cell["pages"]
            )
    years = []
    if applicable:
        for year in range(min(applicable), max(applicable) + 1):
            counts = applicable.get(year, {})
            years.append({
                "year": year,
                "pages": sum(counts.values()),
                "grades": counts,
            })
    return {
        "available": True,
        "all_grades": True,
        "articles": rows,
        "article_metadata": saved["article_metadata"],
        "observed_at": saved["observed_at"],
        "coverage": {
            **summary["coverage"],
            "created": summary["coverage"]["total"] - summary["undated"],
        },
        "grade_codes": GRADES,
        "importance_codes": DIRECTORY_IMPORTANCE,
        "prose_linear_maximum": ENGLISH_PROSE_LINEAR,
        "grade_totals": quality,
        "importance_totals": priority,
        "years": years,
        "lengths": [
            {"group": dimension, "grade": None, "importance": None, **row}
            for dimension, groups in (
                ("grade", quality),
                ("importance", priority),
            )
            for row in groups
        ],
        "length_groups": summary["lengths"],
        "selection": {
            "first_year": saved["first_year"],
            "last_year": saved["last_year"],
            "articles": saved["articles"],
            "defaults": [{}, {"articles": rows}],
            "cells": saved["cells"],
        },
    }


def article_context(  # ruff: ignore[too-many-arguments] - Shared page inputs and saved generation.
    bundle: ReportBundle | None,
    filters: dict,
    interface: Interface,
    saved: dict[str, pl.DataFrame] | None = None,
    *,
    record: dict | None = None,
    runtime: Path | None = None,
    now: dt.datetime | None = None,
) -> Record:
    """Build the shared template's English Wikipedia page model.

    Returns:
        The localized page model and current filter selection.
    """
    interface = EnglishArticleInterface(interface.locale)
    path = DIRECTORY_ROUTE + interface.message_locale
    settings = {"route": ROUTE, "anchor": ANCHOR}
    if record is None and bundle is not None:
        record = Catalog.from_saved(bundle, saved or {}).localized(
            interface, now or dt.datetime.now(dt.UTC)
        )
    if record is None:
        return {
            **quality_analysis_context({"available": False}, interface),
            "quality_authorship": {"available": False},
            "english_directory": settings,
        }
    selected = {
        "cells": list(_DEFAULT_CELLS),
        "page": 1,
        "size": ARTICLE_PAGE_SIZE,
        "column": 0,
        "descending": True,
        **filters,
    }
    cohort, summary, article_page = selection_cells(
        record,
        selected,
        interface,
        runtime=runtime,
    )
    analysis_data = _overview(record, selected, summary, cohort)
    analysis_data["initial_rows"] = article_page["rows"]
    view = quality_analysis_context(analysis_data, interface, paged=True)
    analysis = view["quality_analysis"]
    selected_year_grades = {
        cell.split(":", 1)[0] for cell in selected["cells"]
    }
    analysis["year_chart_grades"] = [
        grade
        for grade in analysis["year_chart_grades"]
        if grade["value"] in selected_year_grades
    ]
    analysis.update(
        directory_url=path,
        directory_anchor="#" + ANCHOR,
        html_pages=True,
        total=article_page["total"],
        articles=[link_article(row, path) for row in analysis["articles"]],
    )
    analysis["matrix"].update(cells=[], total=article_page["total"])
    author_options = {
        **{
            key: value
            for key, value in selected.items()
            if key not in {"column", "page", "size", "descending"}
        },
        "view": "authors",
    }
    authors = read_directory_record(
        record, author_options, interface, html=True
    )
    view["quality_authorship"] = {
        "available": bool(record["data"]["authors"]),
        "authors": [
            {**link_author(author, path, author_options), "number": offset}
            for offset, author in enumerate(authors["rows"], 1)
        ],
        "total": authors["total"],
        "url": directory_url(path, author_options),
    }
    return {
        **view,
        "english_directory": {
            **settings,
            "selection": {**selected, "page": article_page["page"]},
        },
    }


def read_saved(
    runtime: Path, through: dt.date
) -> tuple[ReportBundle | None, dict[str, pl.DataFrame]]:
    """Open the latest membership and independently saved evidence.

    Returns:
        The current project snapshot and its readable evidence tables.
    """
    bundle = enwiki.current_snapshot(runtime, through)
    facts = {}
    if bundle is None:
        return bundle, facts
    for kind in _OBSERVATIONS:
        with suppress(OSError, ValueError, PolarsError):
            facts[kind] = enwiki_directory.read(runtime, kind)
    with suppress(OSError, ValueError, PolarsError):
        facts["dates"] = enwiki_assessment_dates.read(runtime)
    with suppress(OSError, ValueError, PolarsError):
        facts["activity"] = enwiki_directory.read_author_activity(runtime)
    return bundle, facts


def membership_identity(
    runtime: Path, wiki: str, project: str, through: dt.date
) -> tuple:
    """Observe the selected membership without decoding its tables.

    Returns:
        The exact base selector or daily fallback metadata on startup.
    """
    selector = file_identity(project_base.selector_path(wiki, runtime=runtime))
    if selector is not None:
        return through, selector
    daily = project_data.snapshot_path(wiki, project, through, runtime=runtime)
    return through, file_identity(daily), file_identity(daily.parent)


def directory_identity(runtime: Path, through: dt.date) -> tuple:
    """Identify the common English article and quality history inputs.

    Returns:
        Membership, details and talk evidence selector metadata.
    """
    return (
        membership_identity(runtime, "enwiki", "Video games", through),
        file_identity(enwiki_directory.path(runtime, "details")),
        file_identity(enwiki_assessment_dates.path(runtime)),
        file_identity(enwiki_listing_dates.path(runtime)),
        restriction_identity(runtime),
        file_identity(
            RevisionStore.local(runtime, "enwiki").talk_visibility_path()
        ),
    )


def catalog_identity(runtime: Path, through: dt.date) -> tuple:
    """Identify only the inputs used by the English article catalog.

    Returns:
        File identities for the saved article list and its enrichments.
    """
    return (
        directory_identity(runtime, through),
        file_identity(enwiki_directory.author_activity_path(runtime)),
        assessment_comparison.identity(runtime, wiki="enwiki"),
        *(
            file_identity(enwiki_directory.path(runtime, kind))
            for kind in (*_MEASUREMENTS, *_DETAILS)
        ),
    )


def comparison_for(runtime: Path, observed_at: str) -> dict | None:
    """Select the source comparison for this exact membership snapshot.

    Returns:
        The comparison and its observation clocks when both are valid.
    """
    with suppress(OSError, ValueError, PolarsError):
        saved = assessment_comparison.read(runtime, wiki="enwiki")
        stamp = saved.get("pageassessments_observed_at")
        if stamp and dt.datetime.fromisoformat(
            stamp
        ) == dt.datetime.fromisoformat(observed_at):
            return saved
    return None


def _article_history(
    record: dict, article: dict, runtime: Path, interface: Interface
) -> dict | None:
    """Combine revision measures with verified banner evidence.

    Returns:
        Shared chart values when observations support visible marks.
    """
    page_id = article["page_id"]
    row = record["articles_by_id"][page_id]
    metadata = record["data"]["article_metadata"][str(page_id)]
    history = None
    if head := row["article_revision_id"]:
        with suppress(OSError, ValueError, PolarsError):
            history = revision_timeline.load(
                runtime, page_id, wiki="enwiki", head=head
            )
    start = metadata.get("assessment_at")
    if not (start or history):
        return None
    if history is not None:
        history.pop("sizes", None)
    grade = row["grade"]
    end = record["data"]["observed_at"]
    return {
        **(history or {}),
        "spans": [{"grade": grade, "start": start, "end": end}]
        if start
        else [],
        "colors": {grade: assessment_color(grade, "class")},
        "labels": {grade: grade_label(grade, interface)},
    }


def directory_view(
    record: dict,
    query: dict,
    interface: Interface,
    runtime: Path,
    *,
    html: bool,
) -> dict:
    """Read a bounded view of selected English records.

    Returns:
        Rows, chart summaries or contributor and article details.

    Raises:
        LookupError: The selected article revision is unavailable.
    """
    interface = EnglishArticleInterface(interface.locale)
    if query["view"] == "article" and query["value"] == "history":
        article = record["articles_by_id"].get(query["page_id"])
        if (
            not article
            or article["article_revision_id"] != query["revision_id"]
        ):
            message = "The selected English article revision is unavailable."
            raise LookupError(message)
        return _article_history(record, article, runtime, interface) or {
            "spans": []
        }
    if query["view"] == "coverage" and query["value"] == "total":
        saved = record["data"]
        record = {
            **record,
            "data": {
                **saved,
                "comparison": comparison_for(runtime, saved["observed_at"]),
            },
        }
    result = read_directory_record(
        record,
        query,
        interface,
        runtime=runtime,
        html=html,
    )
    if query["view"] == "article" and query["value"] == "details":
        article = result["article"]
        article["details"]["history"] = _article_history(
            record, article, runtime, interface
        )
    return result
