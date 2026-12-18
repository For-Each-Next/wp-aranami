"""Retain one current-cohort quality report and its author directory.

Background collectors call ``refresh_saved_quality`` after source work.
Readers select normal or complete-grade presets from one universal
catalog without joining data or calculating statistics.
"""

from __future__ import annotations

import datetime as dt
import logging
from pathlib import Path
from typing import TYPE_CHECKING

import polars as pl

from data import pageviews, project_base
from data.articles import (
    assessment_comparison,
    assessment_history,
    authorship_store,
    current_authorship,
    history_store,
    quality_analysis,
    quality_authors,
    quality_details,
    quality_pages,
    quality_selection,
    rating_history,
)
from data.articles.storage import DEFAULT_ROOT, HISTORY_PATH
from data.caching.quality_density import DensityCache
from data.reports import ReportStore
from data.revisions import RevisionStore
from shared.assessment_profiles import assessment_profile
from shared.config import ARTICLE_REFRESH_MINUTES
from shared.support.dataset_activity import dataset_activity
from shared.support.files import atomic_json, file_identity, read_json_object
from shared.support.timestamps import parse_utc_timestamp
from shared.toolforge.state import article_data_cycle

if TYPE_CHECKING:
    from collections.abc import Iterator

STAMP = pl.Datetime("us", "UTC")
_LOGGER = logging.getLogger(__name__)
GRADES = quality_analysis.GRADES
_QUALITY = quality_analysis.QUALITY_GRADES
_CONTRIBUTORS = pl.List(pl.Struct(authorship_store.CONTRIBUTOR_SCHEMA))
_EDITOR_TOTALS = pl.Struct({
    "editors": pl.UInt32,
    "prose_characters": pl.UInt64,
    "raw_bytes": pl.UInt64,
    "bytes": pl.UInt64,
})
_PROOF_SCHEMA = {
    "page_id": pl.Int64,
    "authorship_start_revision": pl.Int64,
    "authorship_end_revision": pl.Int64,
    "authorship_start_timestamp": STAMP,
    "authorship_end_timestamp": STAMP,
    "authorship_eligible_bytes": pl.UInt32,
    "contributors": _CONTRIBUTORS,
}
ARTICLE_SCHEMA = {
    **quality_analysis.ARTICLE_SCHEMA,
    "assessment_date": pl.Date,
    "creation_year": pl.Int32,
    **{
        key: dtype
        for key, dtype in _PROOF_SCHEMA.items()
        if key not in {"page_id", "contributors"}
    },
    "authorship_available": pl.Boolean,
    "authorship_editors": _CONTRIBUTORS,
    "authorship_summary": pl.Struct({
        "other": _EDITOR_TOTALS,
        "total": _EDITOR_TOTALS,
    }),
}
_QUANTILES = {
    "median_characters": pl.Float64,
    "central_68_low": pl.Float64,
    "central_68_high": pl.Float64,
    "central_95_low": pl.Float64,
    "central_95_high": pl.Float64,
}
GRADE_SCHEMA = {
    "grade": pl.String,
    "pages": pl.Int64,
    "measured": pl.Int64,
    "dated": pl.Int64,
    **_QUANTILES,
}
IMPORTANCE_SCHEMA = {
    "importance": pl.String,
    "pages": pl.Int64,
    "measured": pl.Int64,
    "dated": pl.Int64,
}
LENGTH_SCHEMA = {
    "group": pl.String,
    "grade": pl.String,
    "importance": pl.String,
    "pages": pl.Int64,
    "measured": pl.Int64,
    **_QUANTILES,
}
YEAR_SCHEMA = {"year": pl.Int32, "grade": pl.String, "pages": pl.Int64}
YEARS_SCHEMA = {
    "year": pl.Int32,
    "pages": pl.Int64,
    **dict.fromkeys(GRADES, pl.Int64),
}
COVERAGE_SCHEMA = {
    "total": pl.Int64,
    "measured": pl.Int64,
    "dated": pl.Int64,
    "created": pl.Int64,
    "median_characters": pl.Float64,
    "authorship_collected": pl.Int64,
}
_AUTHOR_ARTICLE = {
    "page_id": pl.Int64,
    "title": pl.String,
    "grade": pl.String,
    "date": pl.Date,
    "nomination_link": pl.String,
    "coauthors": pl.List(pl.String),
    "coauthor_count": pl.UInt32,
    "credit": pl.UInt32,
    "revision_id": pl.Int64,
    "source_url": pl.String,
}
AUTHOR_SCHEMA = {
    "name": pl.String,
    "credit": pl.UInt32,
    "high_quality_credit": pl.UInt32,
    "grades": pl.Struct(dict.fromkeys(GRADES, pl.UInt32)),
    "articles": pl.List(pl.Struct(_AUTHOR_ARTICLE)),
    "last_active": STAMP,
}
_SCHEMAS = {
    "articles": ARTICLE_SCHEMA,
    "grade_totals": GRADE_SCHEMA,
    "importance_totals": IMPORTANCE_SCHEMA,
    "year_totals": YEAR_SCHEMA,
    "years": YEARS_SCHEMA,
    "lengths": LENGTH_SCHEMA,
    "coverage": COVERAGE_SCHEMA,
    "authors": AUTHOR_SCHEMA,
}
_KEY = "articles/current-quality/zhwiki-video-games"
_ROOT = DEFAULT_ROOT
_PATH = DEFAULT_ROOT / "current-quality.json"
_DUPLICATED_TABLE_SCHEMA = 2
_SCHEMA_VERSION = 3
_SHARED_TABLES = ("articles", "authors")
_MAX_ROWS = 100_000
_MAX_BYTES = 64 * 1024 * 1024
_TALK_IDENTITY = ["page_id", "talk_page_id", "talk_revision_id"]
_COVERAGE_PERIOD = dt.timedelta(minutes=ARTICLE_REFRESH_MINUTES)
_COVERAGE_FIELDS = {
    "total": "total",
    "length": "measured",
    "dates": "dated",
    "authorship": "authorship_collected",
}


def _revision_keys(articles: pl.DataFrame) -> pl.DataFrame:
    """Select the article cohort's exact revision identities.

    Returns:
        Page and revision IDs shared by retained attribution records.
    """
    return articles.select(
        "page_id",
        pl.col("article_revision_id").alias("revision_id"),
    )


def _editor_totals(scope: pl.Expr) -> pl.Expr:
    """Aggregate a complete set of retained contributor measurements.

    Returns:
        Editor count and sums with unavailable measurements left null.
    """
    return pl.struct(
        (scope & pl.col("editor").ne(authorship_store.HIDDEN_EDITOR))
        .sum()
        .alias("editors"),
        *(
            pl
            .when(pl.col(name).filter(scope).null_count() == 0)
            .then(pl.col(name).filter(scope).cast(pl.UInt64).sum())
            .alias(name)
            for name in ("prose_characters", "raw_bytes", "bytes")
        ),
    )


def _head_evidence(
    articles: pl.DataFrame,
    evidence: pl.DataFrame,
) -> pl.DataFrame:
    """Bind contributors to the selected revision and scoring policy.

    Returns:
        Matching evidence for the selected current article heads.
    """
    return articles.select(
        "page_id",
        pl.col("article_revision_id").alias("revision_id"),
        pl.lit(current_authorship.CONTRACT).alias("contract"),
    ).join(
        evidence,
        on=[*current_authorship.KEY, "contract"],
        how="inner",
        validate="1:1",
    )


def _head_proofs(
    articles: pl.DataFrame,
    evidence: pl.DataFrame,
) -> pl.DataFrame:
    """Compute the denominator for public contributor shares.

    Returns:
        Matching evidence with assigned byte totals for public shares.
        The original denominator stays in the durable evidence store.
    """
    return (
        _head_evidence(articles, evidence.drop("contribution_days"))
        .select(
            "page_id",
            pl.col("creation_revision").alias("authorship_start_revision"),
            pl.col("revision_id").alias("authorship_end_revision"),
            pl.col("creation_timestamp").alias("authorship_start_timestamp"),
            pl.col("revision_timestamp").alias("authorship_end_timestamp"),
            pl
            .col("contributors")
            .list.eval(pl.element().struct.field("bytes").cast(pl.UInt64))
            .list.sum()
            .alias("authorship_eligible_bytes"),
            "contributors",
        )
        .cast(pl.Schema(_PROOF_SCHEMA))
    )


def _editor_rows(proofs: pl.DataFrame) -> pl.DataFrame:
    """Normalize public shares for both activity and directory views.

    Returns:
        Contributor rows with percentages of attributed bytes.
    """
    eligible = pl.col("authorship_eligible_bytes")
    return (
        proofs
        .select("page_id", "authorship_eligible_bytes", "contributors")
        .explode("contributors", empty_as_null=False)
        .unnest("contributors")
        .with_columns(
            (
                pl.col("editor").ne(authorship_store.HIDDEN_EDITOR)
                & (
                    pl.col("bytes").cast(pl.UInt64) * 10
                    >= eligible.cast(pl.UInt64)
                )
            ).alias("_significant"),
            pl
            .when(eligible > 0)
            .then(pl.col("bytes") / eligible)
            .otherwise(0.0)
            .alias("share"),
        )
    )


def _article_rows(
    articles: pl.DataFrame,
    proofs: pl.DataFrame,
) -> pl.DataFrame:
    """Attach main authors and inclusive ten-percent dialog evidence.

    Returns:
        Complete articles with shares based on the saved editor bytes.
        These scores already exclude whitespace in exact source proofs.
    """
    contributors = _editor_rows(proofs)
    eligible = pl.col("authorship_eligible_bytes")
    editors = (
        contributors
        .filter(pl.col("_significant") & (eligible > 0))
        .sort("page_id", "bytes", "editor", descending=[False, True, False])
        .group_by("page_id", maintain_order=True)
        .agg(
            pl.struct(list(authorship_store.CONTRIBUTOR_SCHEMA)).alias(
                "authorship_editors",
            ),
        )
    )
    summary = contributors.group_by("page_id").agg(
        pl.struct(
            _editor_totals(~pl.col("_significant")).alias("other"),
            _editor_totals(pl.col("editor").is_not_null()).alias("total"),
        ).alias("authorship_summary"),
    )
    return (
        articles
        .join(
            proofs.drop("contributors"),
            on="page_id",
            how="left",
            validate="1:1",
        )
        .join(editors, on="page_id", how="left", validate="1:1")
        .join(summary, on="page_id", how="left", validate="1:1")
        .with_columns(
            pl
            .col("authorship_end_revision")
            .is_not_null()
            .alias("authorship_available"),
            pl.col("authorship_editors").fill_null(
                pl.lit([], dtype=_CONTRIBUTORS),
            ),
        )
        .select(list(ARTICLE_SCHEMA))
        .cast(pl.Schema(ARTICLE_SCHEMA))
    )


def _counts() -> list[pl.Expr]:
    """Prepare common page and measured-character coverage counts.

    Returns:
        Native page and nonnull measurement count expressions.
    """
    return [
        pl.len().cast(pl.Int64).alias("pages"),
        pl.col("prose_characters").count().cast(pl.Int64).alias("measured"),
    ]


def _summary_tables(
    articles: pl.DataFrame,
    grades: tuple[str, ...],
    observed_at: dt.datetime,
    first_year: int,
) -> dict[str, pl.DataFrame]:
    """Precompute every chart and comparison for one current cohort.

    Returns:
        Complete dimension keys and continuous years with explicit zero.
    """
    profile = assessment_profile("zhwiki", "电子游戏")
    grade_keys = pl.DataFrame({"grade": grades})
    importance_keys = pl.DataFrame({
        "importance": [label.code for label in profile.labels("importance")],
    })
    grade_totals = (
        grade_keys
        .join(
            articles.group_by("grade").agg(
                *_counts(),
                pl.col("assessment_date").count().alias("dated"),
                *quality_analysis.length_quantiles(
                    "prose_characters",
                    "median_characters",
                ),
            ),
            on="grade",
            how="left",
            maintain_order="left",
        )
        .with_columns(pl.col("pages", "measured", "dated").fill_null(0))
        .cast(pl.Schema(GRADE_SCHEMA))
    )
    importance_totals = (
        importance_keys
        .join(
            articles.group_by("importance").agg(
                *_counts(),
                pl.col("assessment_date").count().alias("dated"),
            ),
            on="importance",
            how="left",
            maintain_order="left",
        )
        .with_columns(pl.col("pages", "measured", "dated").fill_null(0))
        .cast(pl.Schema(IMPORTANCE_SCHEMA))
    )
    lengths = []
    for dimension, keys in (
        ("grade", grade_keys),
        ("importance", importance_keys),
    ):
        lengths.append(
            keys
            .join(
                articles.group_by(dimension).agg(
                    *_counts(),
                    *quality_analysis.length_quantiles(
                        "prose_characters",
                        "median_characters",
                    ),
                ),
                on=dimension,
                how="left",
                maintain_order="left",
            )
            .with_columns(
                pl.lit(dimension).alias("group"),
                pl.lit(None, dtype=pl.String).alias(
                    "importance" if dimension == "grade" else "grade",
                ),
                pl.col("pages", "measured").fill_null(0),
            )
            .select(list(LENGTH_SCHEMA))
            .cast(pl.Schema(LENGTH_SCHEMA)),
        )
    year_keys = pl.DataFrame(
        {"year": range(first_year, observed_at.year + 1)},
        schema={"year": pl.Int32},
    )
    year_totals = (
        year_keys
        .join(grade_keys, how="cross")
        .join(
            articles
            .select(pl.col("creation_year").alias("year"), "grade")
            .drop_nulls("year")
            .group_by("year", "grade")
            .agg(pl.len().alias("pages")),
            on=["year", "grade"],
            how="left",
            maintain_order="left",
        )
        .with_columns(pl.col("pages").fill_null(0))
        .cast(pl.Schema(YEAR_SCHEMA))
    )
    year_grades = GRADES if set(grades) <= set(GRADES) else grades
    years = (
        year_totals
        .group_by("year")
        .agg(
            pl.col("pages").sum(),
            *[
                pl
                .col("pages")
                .filter(pl.col("grade") == grade)
                .sum()
                .alias(grade)
                for grade in year_grades
            ],
        )
        .cast({
            "year": pl.Int32,
            "pages": pl.Int64,
            **dict.fromkeys(year_grades, pl.Int64),
        })
        .sort("year")
    )
    coverage = articles.select(
        pl.len().alias("total"),
        pl.col("prose_characters").count().alias("measured"),
        pl.col("assessment_date").count().alias("dated"),
        pl.col("creation_year").count().alias("created"),
        pl.col("prose_characters").median().alias("median_characters"),
        pl
        .col("authorship_available")
        .sum()
        .cast(pl.Int64)
        .alias("authorship_collected"),
    ).cast(pl.Schema(COVERAGE_SCHEMA))
    return {
        "articles": articles,
        "grade_totals": grade_totals,
        "importance_totals": importance_totals,
        "year_totals": year_totals,
        "years": years,
        "lengths": pl.concat(lengths),
        "coverage": coverage,
    }


def _main_author() -> pl.Expr:
    """Select the named contributors eligible for directory credit.

    Returns:
        Shared registered-account, prose and byte-share criteria.
    """
    return (
        (pl.col("share") > authorship_store.MAIN_SHARE_THRESHOLD)
        & (
            pl.col("prose_characters")
            >= authorship_store.MAIN_MIN_PROSE_CHARACTERS
        )
        & pl.col("editor").str.contains(r"^[1-9][0-9]*$")
        & pl.col("name").is_not_null()
    )


def _author_table(
    articles: pl.DataFrame,
    activity: pl.DataFrame,
) -> pl.DataFrame:
    """Count current selected pages once for each qualified main author.

    Returns:
        Precomputed author totals and their current-cohort page details.
    """
    names = (
        articles
        .select("page_id", "authorship_editors")
        .explode("authorship_editors", empty_as_null=False)
        .unnest("authorship_editors")
        .filter(_main_author())
        .group_by("page_id")
        .agg(
            pl.col("name").unique().sort().alias("authors"),
        )
    )
    article_credits = (
        articles
        .join(names, on="page_id", how="inner", validate="1:1")
        .with_columns(
            pl.col("authors").alias("coauthors"),
            pl
            .col("authors")
            .list.len()
            .cast(pl.UInt32)
            .alias("coauthor_count"),
            pl.col("authors").alias("name"),
        )
        .explode("name")
        .select(
            "name",
            "page_id",
            "title",
            "grade",
            pl.col("listed_date").alias("date"),
            pl.col("listed_review_link").alias("nomination_link"),
            "coauthors",
            "coauthor_count",
            pl.lit(1, dtype=pl.UInt32).alias("credit"),
            pl.col("authorship_end_revision").alias("revision_id"),
            pl.format(
                "https://zh.wikipedia.org/w/index.php?oldid={}",
                pl.col("authorship_end_revision"),
            ).alias("source_url"),
        )
        .cast({"name": pl.String, **_AUTHOR_ARTICLE})
    )
    return (
        article_credits
        .group_by("name", maintain_order=True)
        .agg(
            pl.col("credit").sum(),
            pl
            .col("credit")
            .filter(pl.col("grade").is_in(_QUALITY))
            .sum()
            .alias("high_quality_credit"),
            pl.struct(*[
                pl
                .col("credit")
                .filter(pl.col("grade") == grade)
                .sum()
                .alias(grade)
                for grade in GRADES
            ]).alias("grades"),
            pl.struct(list(_AUTHOR_ARTICLE)).alias("articles"),
        )
        .join(
            activity.select("name", "last_active"),
            on="name",
            how="left",
            validate="1:1",
        )
        .select(list(AUTHOR_SCHEMA))
        .cast(pl.Schema(AUTHOR_SCHEMA))
        .sort(
            "credit",
            "last_active",
            "name",
            descending=[True, True, False],
            nulls_last=True,
        )
    )


def _current_rows(
    articles: pl.DataFrame,
    evidence: pl.DataFrame,
) -> pl.DataFrame:
    """Attach only attribution evidence for the cohort's article heads.

    Returns:
        Catalog rows with available exact current-revision credits.
    """
    columns = articles.columns
    articles = articles.with_columns(
        pl.col("assessment_date")
        if "assessment_date" in columns
        else pl.col("listed_date").alias("assessment_date"),
        pl.col("creation_year")
        if "creation_year" in columns
        else pl.lit(None, dtype=pl.Int32).alias("creation_year"),
    )
    return _article_rows(articles, _head_proofs(articles, evidence))


def prepare_current_quality(
    articles: pl.DataFrame,
    evidence: pl.DataFrame,
    activity: pl.DataFrame,
    *,
    observed_at: dt.datetime,
    cache: DensityCache | None = None,
) -> dict:
    """Prepare one universal catalog and its default selections.

    Args:
        articles: Current catalog with assessment dates and optional
            creation years from retained first edits.
        evidence: Saved attribution evidence keyed by exact revision.
        activity: Saved public-edit observations for author names.
        observed_at: Actual UTC source cohort time.
        cache: Reusable distribution samples for this projection.

    Returns:
        The browser catalog and its normal/all-class presets.
    """
    current_rows = _current_rows(articles, evidence)
    oldest = current_rows["creation_year"].min()
    first_year = oldest if isinstance(oldest, int) else observed_at.year
    cells = quality_selection.cells(current_rows).to_dicts()
    defaults = []
    for grades in (_QUALITY, GRADES):
        selected = current_rows.filter(pl.col("grade").is_in(grades))
        tables = _summary_tables(
            selected,
            grades,
            observed_at,
            first_year,
        )
        tables["authors"] = _author_table(selected, activity)
        _validate_cohort(tables, grades=grades)
        preset = {
            name: _iso(frame.to_dicts()) for name, frame in tables.items()
        }
        preset["length_groups"] = quality_selection.violin_groups(
            [cell for cell in cells if cell["grade"] in grades],
            first_year=first_year,
            last_year=observed_at.year,
            cache=cache,
        )
        defaults.append(preset)
    payload = {
        "articles": defaults[1]["articles"],
        "authors": defaults[1]["authors"],
        "cells": cells,
        "defaults": defaults,
        "first_year": first_year,
        "last_year": observed_at.year,
    }
    return payload


def _stored_selection(selection: dict) -> dict:
    """Keep one copy of the full catalog within the document bound.

    Returns:
        Both presets with the shared tables only at the top level.
    """
    quality, complete = selection["defaults"]
    summaries = {
        key: value
        for key, value in complete.items()
        if key not in _SHARED_TABLES
    }
    return {**selection, "defaults": [quality, summaries]}


def _validate(selection: dict, *, compact: bool = False) -> None:
    """Reject an incomplete or contradictory browser catalog.

    Raises:
        ValueError: A preset lacks a table or duplicates disagree.
    """
    match selection.get("defaults"):
        case [dict() as quality, dict() as complete]:
            pass
        case _:
            message = "Invalid quality selection presets."
            raise ValueError(message)
    for name in _SHARED_TABLES:
        valid_table = (
            name not in complete
            if compact
            else complete.get(name) == selection.get(name)
        )
        if (
            not valid_table
            or not isinstance(selection.get(name), list)
            or not isinstance(quality.get(name), list)
        ):
            message = "Invalid shared quality selection tables."
            raise ValueError(message)
    quality_selection.validate(
        selection if compact else _stored_selection(selection)
    )


def _validate_cohort(
    tables: dict[str, pl.DataFrame],
    *,
    grades: tuple[str, ...],
) -> None:
    """Validate one saved view without deriving replacement statistics.

    Raises:
        ValueError: Saved counts, identities or ranges are inconsistent.
    """
    for name, schema in _SCHEMAS.items():
        frame = tables[name]
        if (
            frame.schema != pl.Schema(schema)
            or frame.height > _MAX_ROWS
            or frame.estimated_size() > _MAX_BYTES
        ):
            message = "Invalid current-quality table schema or size."
            raise ValueError(message)
    articles = tables["articles"]
    coverage = tables["coverage"]
    allowed = grades
    if (
        articles["page_id"].n_unique() != articles.height
        or coverage.height != 1
        or articles.filter(
            pl.any_horizontal(
                pl.col(
                    "page_id",
                    "grade",
                    "title",
                    "authorship_available",
                ).is_null(),
            )
            | (pl.col("page_id") <= 0)
            | ~pl.col("grade").is_in(allowed)
            | (pl.col("prose_characters") < 0)
            | (pl.col("authorship_start_revision") <= 0)
            | (pl.col("authorship_end_revision") <= 0)
            | (
                pl.col("authorship_available")
                != pl.col("authorship_end_revision").is_not_null()
            )
            | (
                pl.col("authorship_available")
                & pl.col("authorship_end_revision").ne_missing(
                    pl.col("article_revision_id"),
                )
            )
            | (
                pl.col("authorship_start_timestamp")
                > pl.col("authorship_end_timestamp")
            ),
        ).height
    ):
        message = "Current-quality saved article identities are inconsistent."
        raise ValueError(message)
    row = coverage.row(0, named=True)
    comparisons = [(row["total"], articles.height)]
    comparisons.extend(
        (tables[name][field].sum(), row[expected])
        for name, field, expected in (
            ("grade_totals", "pages", "total"),
            ("importance_totals", "pages", "total"),
            ("year_totals", "pages", "created"),
            ("years", "pages", "created"),
            ("grade_totals", "measured", "measured"),
            ("importance_totals", "measured", "measured"),
        )
    )
    if (
        any(actual != expected for actual, expected in comparisons)
        or any(
            row[name] is None or not 0 <= row[name] <= row["total"]
            for name in (
                "measured",
                "dated",
                "created",
                "authorship_collected",
            )
        )
        or (row["measured"] == 0) != (row["median_characters"] is None)
    ):
        message = "Current-quality saved coverage is inconsistent."
        raise ValueError(message)
    for name, keys in (
        ("grade_totals", ["grade"]),
        ("importance_totals", ["importance"]),
        ("year_totals", ["year", "grade"]),
        ("years", ["year"]),
        ("lengths", ["group", "grade", "importance"]),
        ("authors", ["name"]),
    ):
        frame = tables[name]
        if frame.select(pl.struct(keys).n_unique()).item() != frame.height:
            message = (
                "Current-quality saved summary identities are duplicated."
            )
            raise ValueError(message)
    for name in ("grade_totals", "lengths"):
        frame = tables[name]
        if frame.filter(
            ~pl.col("measured").is_between(0, pl.col("pages"))
            | (pl.col("pages") < 0)
            | pl.any_horizontal(
                (~pl.col(*_QUANTILES).is_finite()).fill_null(value=False),
            )
            | pl.any_horizontal(pl.col(*_QUANTILES) < 0)
            | (
                (pl.col("measured") == 0)
                & pl.any_horizontal(pl.col(*_QUANTILES).is_not_null())
            )
            | (
                (pl.col("measured") > 0)
                & pl.any_horizontal(pl.col(*_QUANTILES).is_null())
            )
            | (pl.col("central_95_low") > pl.col("central_68_low"))
            | (pl.col("central_68_low") > pl.col("median_characters"))
            | (pl.col("median_characters") > pl.col("central_68_high"))
            | (pl.col("central_68_high") > pl.col("central_95_high")),
        ).height:
            message = "Current-quality saved character intervals are invalid."
            raise ValueError(message)


def refresh_saved_quality(runtime: Path = Path()) -> bool:
    """Rebuild the unified report after background collection.

    Args:
        runtime: Toolforge runtime containing reusable source evidence.

    Returns:
        Whether a complete source cohort was available to prepare.
    """
    if quality_analysis.quality_analysis_identity(runtime) == (None,):
        return False
    store = ReportStore(runtime / _ROOT)
    with store.locked(_KEY):
        return _refresh_locked(runtime)


def _proven_rating_dates(inference: pl.DataFrame) -> pl.DataFrame:
    """Select proved assessment dates with exact talk identities.

    Returns:
        The saved UTC entry date and exact revision for each proof.
    """
    profile = assessment_profile("zhwiki", "电子游戏")
    return inference.filter(
        (
            (pl.col("banner_transition_status") == "proven")
            | (pl.col("reason") == "earliest_visible")
        )
        & pl.col("banner_entry_timestamp").is_not_null(),
    ).select(
        "page_id",
        "talk_page_id",
        pl.col("scanned_talk_rev_id").alias("talk_revision_id"),
        profile.expression("class", "class", preserve_unknown=False).alias(
            "grade",
        ),
        pl.col("banner_entry_talk_rev_id").alias("listing_talk_revision"),
        pl.col("banner_entry_timestamp").alias("listing_timestamp"),
    )


def _apply_rating_dates(
    articles: pl.DataFrame,
    ratings: pl.DataFrame,
    members: pl.DataFrame,
) -> pl.DataFrame:
    """Apply ratings collected after the article-table checkpoint.

    Returns:
        Article rows with current dates and matching cutoff revisions.
    """
    identity = [*_TALK_IDENTITY, "grade"]
    cutoff_key = [*identity, "listing_talk_revision", "listing_timestamp"]
    cutoffs = members.select(
        "page_id",
        "talk_page_id",
        pl.col("talk_revision").alias("talk_revision_id"),
        "grade",
        "listing_talk_revision",
        "listing_timestamp",
        pl.col("revision_id").alias("rating_oldid"),
    )
    listings = ratings.join(
        cutoffs,
        on=cutoff_key,
        how="left",
        validate="1:1",
    ).select(*identity, "listing_timestamp", "rating_oldid")
    current = pl.col("listing_timestamp") <= pl.col("observed_at")
    return (
        articles
        .join(listings, on=identity, how="left", validate="1:1")
        .with_columns(
            pl
            .when(current)
            .then(pl.col("listing_timestamp").dt.date())
            .otherwise(pl.col("listed_date"))
            .alias("listed_date"),
            pl
            .when(current)
            .then(pl.col("rating_oldid"))
            .otherwise(pl.col("listed_oldid"))
            .alias("listed_oldid"),
            pl
            .when(current)
            .then(None)
            .otherwise(pl.col("listed_review_link"))
            .alias("listed_review_link"),
        )
        .drop("listing_timestamp", "rating_oldid")
    )


def _missing_date_observations(
    articles: pl.DataFrame,
    histories: pl.DataFrame,
    inference: pl.DataFrame,
    *,
    date_column: str,
) -> pl.DataFrame:
    """Describe missing dates using matching talk revisions and grades.

    Returns:
        Coverage status and any exact failing revision for each article.
    """
    profile = assessment_profile("zhwiki", "电子游戏")
    rating = inference.select(
        "page_id",
        "talk_page_id",
        pl.col("scanned_talk_rev_id").alias("talk_revision_id"),
        profile.expression("class", "class", preserve_unknown=False).alias(
            "grade",
        ),
        "attempted_at",
        "banner_transition_status",
        "banner_entry_timestamp",
        "expected_revision",
        "reason",
    )
    grade = pl.col("grade")
    reviewed = grade.is_in(_QUALITY)
    transition = pl.col("banner_transition_status")
    reason = pl.col("reason")
    automatic_list = reason == "automatic_list"
    failed = reason.is_in([
        "unknown_interval",
        "cohort_mismatch",
        "list_cohort_mismatch",
    ])
    automatic_grade = reason.is_in(["automatic_grade", "automatic_interval"])
    interrupted = (
        (reason == "history_gap") | transition.is_null() | reason.is_null()
    )
    status = (
        pl
        .when(pl.any_horizontal(pl.col(*_TALK_IDENTITY[1:]).is_null()))
        .then(pl.lit("no_talk"))
        .when(reviewed)
        .then(pl.col("_history_status").fill_null("pending"))
        .when(
            ((transition == "proven") | (reason == "earliest_visible"))
            & pl.col("banner_entry_timestamp").is_not_null(),
        )
        .then(pl.lit("awaiting_update"))
        .when(pl.col("attempted_at").is_null())
        .then(pl.lit("pending"))
        .when(automatic_list)
        .then(pl.lit("automatic_list"))
        .when(automatic_grade)
        .then(pl.lit("automatic_grade"))
        .when(failed)
        .then(pl.lit("failed"))
        .when(interrupted)
        .then(pl.lit("interrupted"))
        .when(transition == "partial")
        .then(pl.lit("in_progress"))
        .otherwise(pl.lit("no_date"))
    )
    return (
        articles
        .filter(pl.col(date_column).is_null())
        .select(*_TALK_IDENTITY, "grade")
        .join(histories, on=_TALK_IDENTITY, how="left", validate="1:1")
        .join(
            rating,
            on=[*_TALK_IDENTITY, "grade"],
            how="left",
            validate="1:1",
        )
        .select(
            pl.col("page_id").cast(pl.String),
            status.alias("date_status"),
            pl
            .when(failed & (pl.col("expected_revision") > 0))
            .then(pl.col("expected_revision"))
            .alias("date_failure_revision"),
        )
    )


def _missing_date_statuses(
    articles: pl.DataFrame,
    history: pl.DataFrame,
    inference: pl.DataFrame,
) -> dict[str, str]:
    """Describe pending listing observations for collection progress.

    Returns:
        Listing status codes by page ID. Reviewed grades use the saved
        milestone check.
    """
    histories = history.select(
        "page_id",
        "talk_page_id",
        pl.col("revision_id").alias("talk_revision_id"),
        pl.lit("no_date").alias("_history_status"),
    )
    return dict(
        _missing_date_observations(
            articles,
            histories,
            inference,
            date_column="listed_date",
        )
        .select("page_id", "date_status")
        .iter_rows(),
    )


def _project_rating_dates(
    articles: pl.DataFrame,
    members: pl.DataFrame,
    runtime: Path,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Attach proved current rating dates and retain lookup evidence.

    Returns:
        Updated articles and their inference records.
    """
    inference = rating_history.load(runtime)["inference"]
    versions = RevisionStore.for_wiki(
        runtime,
        "zhwiki",
    ).talk_visibility_versions()
    if not versions.is_empty():
        # Inferred dates require proof that matches the inventory.
        tracked = pl.col("visibility_version").is_not_null() & pl.col(
            "grade",
        ).is_in(current_authorship.GRADES)
        articles = (
            articles
            .join(
                versions,
                on="talk_page_id",
                how="left",
                validate="m:1",
            )
            .with_columns(
                *(
                    pl
                    .when(tracked)
                    .then(None)
                    .otherwise(pl.col(name))
                    .alias(name)
                    for name in (
                        "listed_date",
                        "listed_oldid",
                        "listed_review_link",
                    )
                ),
            )
            .drop("visibility_version")
        )
    ratings = _proven_rating_dates(inference)
    return _apply_rating_dates(articles, ratings, members), inference


def project_assessment_dates(
    articles: pl.DataFrame,
    members: pl.DataFrame,
    runtime: Path,
) -> tuple[pl.DataFrame, dict[str, str]]:
    """Resolve current assessment dates using retained rating evidence.

    Args:
        articles: The current article cohort with exact talk identities.
        members: Saved attribution cutoffs for the same project.
        runtime: The runtime root for retained talk history and ratings.

    Returns:
        Dated article rows and missing date states.
    """
    history = history_store.load(runtime / HISTORY_PATH)
    articles, inference = _project_rating_dates(
        articles,
        members,
        runtime,
    )
    return (
        articles,
        _missing_date_statuses(articles, history, inference),
    )


def _banner_entry(
    history: assessment_history.AssessmentHistory,
    grade: str,
) -> dt.datetime | None:
    """Find the observed transition into the latest continuous grade.

    Returns:
        The entry time when a preceding known grade or confirmed banner
        absence proves the change. An unknown or missing predecessor
        leaves the entry unproved.
    """
    profile = assessment_profile("zhwiki", "电子游戏")
    entry = None
    for span in reversed(history.spans):
        code = (
            profile.code(span.raw_class, "class", preserve_unknown=False)
            if span.status == "listed"
            else None
        )
        if code != grade:
            return (
                entry
                if code is not None or span.status == "not-listed"
                else None
            )
        entry = span.started_at
    return None


def _reviewed_banner_dates(
    articles: pl.DataFrame,
    histories: dict[int, assessment_history.AssessmentHistory],
) -> Iterator[tuple[int, dt.date]]:
    """Read exact banner transitions for current reviewed grades.

    Yields:
        Article IDs and confirmed banner entry dates.
        Listing dates and attribution cutoffs have separate sources.
    """
    candidates = articles.filter(pl.col("grade").is_in(_QUALITY)).select(
        "page_id", "grade", "observed_at"
    )
    for page_id, grade, observed_at in candidates.iter_rows():
        history = histories.get(page_id)
        if (
            history is not None
            and history.head_timestamp <= observed_at
            and (entry := _banner_entry(history, grade)) is not None
        ):
            yield page_id, entry.date()


def _authorship_lookup_statuses(
    articles: pl.DataFrame,
    attempts: pl.DataFrame,
) -> dict[str, str]:
    """Match recorded attribution attempts to the current revisions.

    Returns:
        Retry states for current revisions with recorded attempts.
    """
    current = _revision_keys(articles).join(
        attempts,
        on=current_authorship.KEY,
        how="semi",
    )
    return dict.fromkeys(current["page_id"].cast(pl.String), "retry")


def _missing_length_statuses(articles: pl.DataFrame) -> dict[str, str]:
    """Describe recorded measurements that still lack a prose count.

    Returns:
        States for attempted measurements or retained older metrics.
    """
    return dict(
        articles
        .filter(
            pl.col("prose_characters").is_null(),
            pl.any_horizontal(
                pl.col("measured_at", "attempted_at").is_not_null(),
            ),
        )
        .select(
            pl.col("page_id").cast(pl.String),
            pl
            .when(pl.col("measured_at").is_not_null())
            .then(pl.lit("needs_measurement"))
            .otherwise(pl.lit("retry")),
        )
        .iter_rows(),
    )


def author_activity_names(runtime: Path) -> pl.DataFrame:
    """Find registered contributors at the current article revisions.

    Returns:
        Unique account names from the same evidence as the report.
    """
    articles = quality_analysis.load_articles(runtime)
    if articles.is_empty():
        return pl.DataFrame(schema={"name": pl.String})
    evidence = current_authorship.load(runtime)["evidence"]
    return (
        _editor_rows(_head_proofs(articles, evidence))
        .filter(_main_author())
        .select("name")
        .unique()
    )


def _report_assessment_dates(
    articles: pl.DataFrame,
    members: pl.DataFrame,
    runtime: Path,
    histories: dict[int, assessment_history.AssessmentHistory],
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Prepare banner dates and coverage for Article List.

    Returns:
        Dated articles and lookup diagnostics.
    """
    articles, inference = _project_rating_dates(
        articles,
        members,
        runtime,
    )
    banner_dates = pl.DataFrame(
        list(_reviewed_banner_dates(articles, histories)),
        schema={
            "page_id": pl.Int64,
            "_banner_date": pl.Date,
        },
        orient="row",
    )
    reviewed = pl.col("grade").is_in(_QUALITY)
    articles = articles.join(
        banner_dates,
        on="page_id",
        how="left",
        validate="1:1",
    ).with_columns(
        pl
        .when(reviewed)
        .then(pl.col("_banner_date"))
        .otherwise(pl.col("listed_date"))
        .alias("assessment_date"),
    )
    reviewed_scans = assessment_history.load_backfill(runtime)
    date_observations = _missing_date_observations(
        articles,
        reviewed_scans.select(
            *_TALK_IDENTITY,
            pl
            .when(pl.col("charted"))
            .then(pl.lit("no_date"))
            .otherwise(pl.lit("failed"))
            .alias("_history_status"),
        ),
        inference,
        date_column="assessment_date",
    )
    return articles.drop("_banner_date"), date_observations


def _daily_views(runtime: Path, articles: pl.DataFrame) -> dict[str, int]:
    """Select saved Pageviews averages for the current cohort.

    Returns:
        Available daily averages by article page ID.
    """
    try:
        views = pageviews.directory_averages(runtime)
    except OSError, ValueError, pl.exceptions.PolarsError:
        _LOGGER.warning("Saved daily views are unavailable.", exc_info=True)
        return {}
    return {
        str(page_id): average
        for page_id, average in views.join(
            articles.select("page_id"), on="page_id", how="semi"
        ).iter_rows()
    }


def _public_edit_history(
    heads: pl.DataFrame,
    histories: pl.DataFrame,
) -> Iterator[tuple[str, dict]]:
    """Yield editor evidence for the exact heads in the projection."""
    for page_id, _, editors, counts in histories.join(
        heads, on=current_authorship.KEY, how="semi"
    ).iter_rows():
        evidence = {"public_editors": editors}
        if counts is not None:
            evidence["edit_counts"] = dict(zip(editors, counts, strict=True))
        yield str(page_id), evidence


def _coverage_counts(selection: dict) -> list[dict[str, int]]:
    """Read the overview counts for both saved grade selections.

    Returns:
        Counts keyed by card, in preset order.
    """
    return [
        {
            key: preset["coverage"][0][column]
            for key, column in _COVERAGE_FIELDS.items()
        }
        for preset in selection["defaults"]
    ]


def _coverage_sample_cycle(sample: object) -> dt.datetime | None:
    """Admit a complete bounded coverage sample.

    Returns:
        The UTC quarter, or none for an invalid sample.
    """
    match sample:
        case {
            "cycle": raw_cycle,
            "counts": [dict() as narrow, dict() as full],
        }:
            cycle = parse_utc_timestamp(raw_cycle)
        case _:
            return None
    if (
        cycle is None
        or article_data_cycle(cycle) != cycle
        or any(
            counts.keys() != _COVERAGE_FIELDS.keys()
            or any(
                type(value) is not int or value < 0 or value > _MAX_ROWS
                for value in counts.values()
            )
            or any(value > counts["total"] for value in counts.values())
            for counts in (narrow, full)
        )
        or any(narrow[key] > full[key] for key in _COVERAGE_FIELDS)
    ):
        return None
    return cycle


def _coverage_cycles(document: dict) -> dict | None:
    """Read optional coverage attached to the selected catalog.

    Returns:
        Valid current coverage and its optional predecessor.
    """
    cycles = document.get("coverage_cycles")
    observed = parse_utc_timestamp(document.get("observed_at"))
    if not isinstance(cycles, dict) or observed is None:
        return None
    contract = cycles.get("measurement_contract")
    if (
        document.get("schema") != _SCHEMA_VERSION
        or cycles.get("authorship_contract") != current_authorship.CONTRACT
        or not isinstance(contract, str)
        or not contract
        or _coverage_sample_cycle(cycles.get("current"))
        != article_data_cycle(observed)
    ):
        return None
    try:
        selection = document["selection"]
        if cycles["current"]["counts"] != _coverage_counts(selection) or any(
            row.get("measurement_contract") != contract
            for row in selection["articles"]
        ):
            return None
    except AttributeError, IndexError, KeyError, TypeError:
        return None
    return cycles


def _coverage_baseline(
    runtime: Path,
    epoch: tuple[int, ...],
    clock: dt.datetime,
    articles: pl.DataFrame,
) -> tuple[dt.datetime, str, dict | None] | None:
    """Use the last confirmed adjacent quarter under the writer lock.

    Returns:
        The confirmed quarter, its parser and comparable prior coverage.
    """
    contracts = articles["measurement_contract"].unique()
    if len(contracts) != 1:
        return None
    contract = contracts.item()
    cycle = article_data_cycle(clock)
    try:
        confirmed = project_base.observed_at(
            "zhwiki", cycle=cycle, runtime=runtime
        )
    except OSError, ValueError, RecursionError:
        return None
    if confirmed != clock:
        return None
    try:
        document = read_json_object(runtime / _PATH, _MAX_BYTES)
    except OSError, ValueError, RecursionError:
        return cycle, contract, None
    if (
        document.get("epoch") != list(epoch)
        or not (saved := _coverage_cycles(document))
        or saved["measurement_contract"] != contract
    ):
        return cycle, contract, None
    latest = saved["current"]
    baseline = (
        saved.get("previous")
        if _coverage_sample_cycle(latest) == cycle
        else latest
    )
    prior_cycle = _coverage_sample_cycle(baseline)
    return (
        cycle,
        contract,
        (
            baseline
            if prior_cycle and cycle - prior_cycle == _COVERAGE_PERIOD
            else None
        ),
    )


def _coverage_document(
    baseline: tuple[dt.datetime, str, dict | None] | None,
    selection: dict,
) -> dict:
    """Complete the optional coverage with counts from this projection.

    Returns:
        Additional document fields for the same atomic publication.
    """
    if baseline is None:
        return {}
    cycle, contract, previous = baseline
    return {
        "coverage_cycles": {
            "measurement_contract": contract,
            "authorship_contract": current_authorship.CONTRACT,
            "current": {
                "cycle": cycle.isoformat(),
                "counts": _coverage_counts(selection),
            },
            "previous": previous,
        },
    }


def _coverage_change(document: dict, variant: int) -> dict[str, int] | None:
    """Read the signed change for a preset with a comparable baseline.

    Returns:
        Four card deltas, or none when the preceding quarter is unknown.
    """
    cycles = _coverage_cycles(document)
    if cycles is None:
        return None
    latest = cycles["current"]
    previous = cycles.get("previous")
    cycle = _coverage_sample_cycle(latest)
    prior_cycle = _coverage_sample_cycle(previous)
    if not cycle or not prior_cycle or cycle - prior_cycle != _COVERAGE_PERIOD:
        return None
    return {
        key: latest["counts"][variant][key] - previous["counts"][variant][key]
        for key in _COVERAGE_FIELDS
    }


def _refresh_locked(runtime: Path) -> bool:
    """Read sources and select the report under its projection lock.

    Returns:
        Whether a complete current generation was selected.
    """
    epoch = quality_pages.restriction_identity(runtime)
    clock, articles = quality_analysis.load_cohort(runtime)
    if clock is None:
        return False
    baseline = _coverage_baseline(runtime, epoch, clock, articles)
    attribution = current_authorship.load(runtime)
    histories = quality_details.current_assessments(runtime, articles)
    articles, date_observations = _report_assessment_dates(
        articles,
        attribution["members"],
        runtime,
        histories,
    )
    details = {}
    details["articles"], creation_years = quality_details.presentation(
        runtime, articles, observed_at=clock, histories=histories
    )
    for page_id, average in _daily_views(runtime, articles).items():
        details["articles"].setdefault(page_id, {})["daily_views"] = average
    article_heads = _revision_keys(articles)
    for row in (
        _head_evidence(
            articles,
            attribution["evidence"].drop_nulls("contribution_days"),
        )
        .select("page_id", "contributors", "contribution_days")
        .iter_rows(named=True)
    ):
        metadata = details["articles"].setdefault(str(row["page_id"]), {})
        metadata.update(authorship_store.contribution_metadata(row))
    for page_id, evidence in _public_edit_history(
        article_heads, attribution["editors"]
    ):
        details["articles"].setdefault(page_id, {}).update(evidence)
    for page_id, creator in (
        current_authorship
        .load_creators(runtime)
        .filter(pl.col("creator").is_not_null())
        .join(article_heads, on=current_authorship.KEY, how="semi")
        .select("page_id", "creator")
        .iter_rows()
    ):
        details["articles"].setdefault(str(page_id), {})["creator"] = creator
    articles = articles.join(
        creation_years,
        on="page_id",
        how="left",
        validate="1:1",
    )
    cache = DensityCache(runtime)
    selection = prepare_current_quality(
        articles,
        attribution["evidence"],
        quality_authors.load_activity(runtime / quality_authors.ACTIVITY_PATH),
        observed_at=clock,
        cache=cache,
    )
    _validate(selection)
    for page_id, state, revision in date_observations.iter_rows():
        metadata = details["articles"].setdefault(page_id, {})
        metadata["date_status"] = state
        if revision is not None:
            metadata["date_failure_revision"] = revision
    for page_id, state in _missing_length_statuses(articles).items():
        details["articles"].setdefault(page_id, {})["length_status"] = state
    details["authorship_lookup"] = _authorship_lookup_statuses(
        articles,
        attribution["attempts"],
    )
    document = {
        "schema": _SCHEMA_VERSION,
        "epoch": list(epoch),
        "details": details,
        "observed_at": clock.isoformat(),
        "prepared_at": dt.datetime.now(dt.UTC).isoformat(),
        "selection": _stored_selection(selection),
        **_coverage_document(baseline, selection),
    }
    if quality_pages.restriction_identity(runtime) != epoch:
        return False
    path = runtime / _PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    dataset_activity("begin", path)
    atomic_json(path, document, max_bytes=_MAX_BYTES)
    dataset_activity("completed", path)
    cache.save()
    return True


def current_quality_identity(runtime: Path = Path()) -> tuple:
    """Observe the unified report selector for HTML cache invalidation.

    Args:
        runtime: Toolforge runtime containing the prepared report.

    Returns:
        Bounded selector metadata, or an explicit missing identity.
    """
    identity = file_identity(runtime / _PATH)
    if identity is None:
        return (None,)
    return (*identity, *quality_pages.restriction_identity(runtime))


def _iso(value: object) -> object:
    """Serialize saved dates recursively without deriving statistics.

    Returns:
        The same scalar or collection with ISO date strings.
    """
    if isinstance(value, dt.date):
        return value.isoformat()
    if isinstance(value, list):
        return [_iso(item) for item in value]
    if isinstance(value, dict):
        return {key: _iso(item) for key, item in value.items()}
    return value


def read_current_quality(
    runtime: Path = Path(),
    *,
    all_grades: bool = False,
) -> dict:
    """Read a catalog preset without network, locks or aggregation.

    Args:
        runtime: Toolforge runtime independent of uploaded source files.
        all_grades: Select the precomputed complete-grade preset.

    Returns:
        Analysis and current-revision author data for the same cohort.
        ``observed_at`` retains the source cohort's actual clock, while
        ``prepared_at`` is the saved generation's preparation time.

    Raises:
        ValueError: The saved data is invalid.
    """  # ruff: ignore[docstring-extraneous-exception]
    return _select_quality(
        _read_quality_document(runtime),
        assessment_comparison.read(runtime),
        all_grades=all_grades,
    )


def read_quality_presets(runtime: Path) -> Iterator[tuple[bool, dict]]:
    """Reuse one validated generation across both prepared grade scopes.

    Yields:
        Grade scope and its prepared current-revision data.
    """
    document = _read_quality_document(runtime)
    if document is None:
        return
    comparison = assessment_comparison.read(runtime)
    for all_grades in (False, True):
        yield (
            all_grades,
            _select_quality(document, comparison, all_grades=all_grades),
        )


def _read_quality_document(runtime: Path) -> dict | None:
    """Read and validate one universal catalog.

    Returns:
        The complete saved generation, or none if it is unavailable.

    Raises:
        ValueError: The catalog violates its saved contract.
    """
    try:
        document = read_json_object(runtime / _PATH, _MAX_BYTES)
    except FileNotFoundError:
        return None
    schema = document.get("schema")
    selection = document.get("selection")
    if type(schema) is int and 0 < schema < _DUPLICATED_TABLE_SCHEMA:
        return None
    valid_schema = type(schema) is int and schema in {
        _DUPLICATED_TABLE_SCHEMA,
        _SCHEMA_VERSION,
    }
    if (
        not valid_schema
        or parse_utc_timestamp(document.get("observed_at")) is None
        or parse_utc_timestamp(document.get("prepared_at")) is None
        or not isinstance(selection, dict)
        or not isinstance(document.get("details", {}), dict)
    ):
        message = "Invalid current-quality presentation document."
        raise ValueError(message)
    if document.get("epoch", []) != list(
        quality_pages.restriction_identity(runtime)
    ):
        return None
    _validate(selection, compact=schema == _SCHEMA_VERSION)
    for name in _SHARED_TABLES:
        selection["defaults"][1][name] = selection[name]
    return document


def _select_quality(
    document: dict | None,
    comparison: dict | None,
    *,
    all_grades: bool,
) -> dict:
    """Select one saved cohort without decoding the generation again.

    Returns:
        The selected analysis and authorship presentation inputs.
    """
    if document is None:
        return {
            "available": False,
            "observed_at": None,
            "prepared_at": None,
            "all_grades": all_grades,
            "analysis": {
                "available": False,
                "prepared_at": None,
                "all_grades": all_grades,
                "articles": [],
                "years": [],
                "coverage": {
                    "total": 0,
                    "measured": 0,
                    "dated": 0,
                    "median_characters": None,
                },
            },
            "authorship": {
                "available": False,
                "prepared_at": None,
                "authors": [],
                "all_grades": all_grades,
            },
        }
    matrix = document["selection"]
    variant = int(all_grades)
    selected = matrix["defaults"][variant]
    observed = document["observed_at"]
    prepared = document["prepared_at"]
    if comparison and any(
        parse_utc_timestamp(comparison.get(key))
        != parse_utc_timestamp(observed)
        for key in ("category_observed_at", "pageassessments_observed_at")
    ):
        comparison = {"available": False, "rows": []}
    details = document.get("details", {})
    metadata = dict(details.get("articles", {}))
    for page_id, state in details.get("authorship_lookup", {}).items():
        metadata[page_id] = {
            **metadata.get(page_id, {}),
            "authorship_status": state,
        }
    analysis = {
        "available": True,
        "all_grades": all_grades,
        "observed_at": observed,
        "prepared_at": prepared,
        "importance_available": True,
        "lengths_available": True,
        "selection": matrix,
        "article_metadata": metadata,
        "assessment_comparison": comparison,
        **(
            {"length_groups": selected["length_groups"]}
            if "length_groups" in selected
            else {}
        ),
        **{
            name: selected[name]
            for name in (
                "articles",
                "grade_totals",
                "importance_totals",
                "year_totals",
                "lengths",
            )
        },
        "coverage": selected["coverage"][0],
        "years": [
            {
                "year": row["year"],
                "pages": row["pages"],
                "grades": {grade: row[grade] for grade in GRADES},
            }
            for row in selected["years"]
        ],
    }
    if (change := _coverage_change(document, variant)) is not None:
        analysis["coverage_change"] = change
    authorship = {
        "available": True,
        "observed_at": observed,
        "prepared_at": prepared,
        "authors": selected["authors"],
        "all_grades": all_grades,
    }
    return {
        "available": True,
        "observed_at": observed,
        "prepared_at": prepared,
        "all_grades": all_grades,
        "analysis": analysis,
        "authorship": authorship,
    }
