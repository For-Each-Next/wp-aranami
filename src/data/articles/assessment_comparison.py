"""Retain bidirectional category and PageAssessments disagreements.

Background collection supplies complete independent source observations.
Readers expose saved comparisons without deciding which source is right.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

import polars as pl

from data.articles.storage import DEFAULT_ROOT
from data.reports import ReportResult, ReportStore
from shared.assessment_profiles import assessment_profile
from shared.config import ARTICLE_GRADE_CATEGORIES
from shared.project_base import ENGLISH_ARTICLE_GRADE_CATEGORIES
from shared.support.files import file_identity
from shared.support.timestamps import parse_utc_timestamp

if TYPE_CHECKING:
    import datetime as dt

    from data.reports import ReportBundle

_MAX_ROWS = 1_000_000
_PROJECTS = {"zhwiki": "电子游戏", "enwiki": "Video games"}
_CATEGORIES = {
    "zhwiki": ARTICLE_GRADE_CATEGORIES,
    "enwiki": ENGLISH_ARTICLE_GRADE_CATEGORIES,
}
SCHEMA = {
    "page_id": pl.Int64,
    "title": pl.String,
    "category_grades": pl.List(pl.String),
    "pageassessments_grade": pl.String,
    "kind": pl.String,
}
_KINDS = {"only_categories", "only_pageassessments", "grade_mismatch"}


def _key(wiki: str) -> str:
    """Locate the comparison owned by one supported wiki.

    Returns:
        The report identity in the parsed data store.

    Raises:
        ValueError: The wiki has no project comparison contract.
    """
    if wiki not in _PROJECTS:
        message = "Unsupported assessment comparison wiki."
        raise ValueError(message)
    return f"articles/assessment-comparison/{wiki}-video-games"


def compare(
    members: pl.DataFrame, categories: pl.DataFrame, *, wiki: str = "zhwiki"
) -> pl.DataFrame:
    """Compare complete source sets by subject ID in both directions.

    Args:
        members: Complete project membership with raw PageAssessments.
        categories: Global grade members and project categories.
        wiki: Wiki owning both project observations.

    Returns:
        Only disagreements; multiple category grades remain visible.
        Non-article namespaces and redirects in PA are excluded. Talk
        category members map to their subject IDs, never their talk IDs.

    Raises:
        ValueError: Source size, project wiki or identities are invalid.
    """
    if (
        wiki not in _PROJECTS
        or max(members.height, categories.height) > _MAX_ROWS
    ):
        message = "Invalid assessment comparison source scope."
        raise ValueError(message)
    profile = assessment_profile(wiki, _PROJECTS[wiki])
    category_names = _CATEGORIES[wiki]
    raw_grade = pl.col("pa_class").cast(pl.String)
    eligible = (pl.col("page_namespace") == 0) & (
        pl.col("page_is_redirect") == 0
    )
    if wiki == "enwiki":
        eligible &= ~raw_grade.is_in([
            label.raw_value
            for label in profile.classes
            if not label.is_article
        ]).fill_null(value=False)
    else:
        raw_grade = raw_grade.fill_null("")
    pa = (
        members
        .filter(eligible)
        .select(
            "page_id",
            pl.col("page_title").str.replace_all("_", " ").alias("title"),
            profile.expression(raw_grade, "class").alias(
                "pageassessments_grade"
            ),
            pl.lit(value=True).alias("_pageassessments"),
        )
        .unique()
    )
    if pa["page_id"].n_unique() != pa.height:
        message = "Conflicting PageAssessments subject identities."
        raise ValueError(message)
    cat = (
        categories
        .filter(
            pl.col("name").is_in(list(category_names))
            & pl.col("page_namespace").is_in([0, 1]),
        )
        .select(
            pl
            .when(pl.col("page_namespace") == 1)
            .then(pl.col("article_page_id"))
            .otherwise(pl.col("page_id"))
            .alias("page_id"),
            pl.col("page_title").str.replace_all("_", " ").alias("title"),
            pl
            .col("name")
            .replace_strict(category_names)
            .alias("category_grade"),
        )
        .drop_nulls("page_id")
        .group_by("page_id")
        .agg(
            pl.col("title").first(),
            pl.col("category_grade").unique().sort().alias("category_grades"),
        )
    )
    return (
        pa
        .join(cat, on="page_id", how="full", coalesce=True, validate="1:1")
        .with_columns(
            pl.coalesce("title", "title_right").alias("title"),
            pl
            .when(pl.col("category_grades").is_null())
            .then(pl.lit("only_pageassessments"))
            .when(pl.col("_pageassessments").is_null())
            .then(pl.lit("only_categories"))
            .when(
                (pl.col("category_grades").list.len() != 1)
                | ~pl
                .col("category_grades")
                .list.contains(
                    pl.col("pageassessments_grade"),
                )
                .fill_null(value=False),
            )
            .then(pl.lit("grade_mismatch"))
            .otherwise(None)
            .alias("kind"),
            pl.col("category_grades").fill_null([]),
        )
        .filter(pl.col("kind").is_not_null())
        .select(*SCHEMA)
        .cast(pl.Schema(SCHEMA))
        .sort("title", "page_id")
    )


def save(  # ruff: ignore[too-many-arguments] - Each clock and input retains its identity.
    members: pl.DataFrame,
    categories: pl.DataFrame,
    *,
    category_observed_at: dt.datetime,
    pageassessments_observed_at: dt.datetime | None,
    runtime: Path = Path(),
    wiki: str = "zhwiki",
) -> None:
    """Atomically retain a comparison and its source clocks.

    Raises:
        ValueError: The source data, identity, or clocks are invalid.
    """
    key = _key(wiki)
    metadata = {
        "category_observed_at": category_observed_at.isoformat(),
        "pageassessments_observed_at": (
            pageassessments_observed_at.isoformat()
            if pageassessments_observed_at is not None
            else None
        ),
    }
    store = ReportStore(runtime / DEFAULT_ROOT)
    started_at = (
        _english_snapshot_stamp(metadata)
        if wiki == "enwiki"
        else category_observed_at
    )
    with store.locked(key):
        current = store.read(key, locked=True)
        if current is not None:
            previous = _comparison_metadata(current)
            if previous == metadata or (
                wiki == "enwiki"
                and _english_snapshot_stamp(previous) >= started_at
            ):
                return
        frame = compare(members, categories, wiki=wiki)
        if frame.height > _MAX_ROWS:
            message = "Assessment comparison exceeds its row limit."
            raise ValueError(message)
        result = ReportResult(
            family="assessment-comparison",
            tables={"differences": frame},
            metadata=metadata,
            calculated_at=started_at,
        )
        store.write(
            key,
            result,
            "",
            run_id=uuid4().hex,
            started_at=started_at,
            target={"site": wiki, "title": "Assessment source comparison"},
            locked=True,
        )


def _comparison_metadata(bundle: ReportBundle) -> dict:
    metadata = bundle.manifest["metadata"]
    if not isinstance(metadata, dict) or not metadata:
        message = "Invalid saved comparison metadata."
        raise ValueError(message)
    return metadata


def _english_snapshot_stamp(metadata: dict) -> dt.datetime:
    """Validate the pair of independent English source clocks.

    Returns:
        The selected English PageAssessments snapshot time.

    Raises:
        ValueError: Source times are absent or out of order.
    """
    snapshot = parse_utc_timestamp(metadata.get("pageassessments_observed_at"))
    category = parse_utc_timestamp(metadata.get("category_observed_at"))
    if snapshot is None or category is None or category < snapshot:
        message = "Invalid English assessment comparison source times."
        raise ValueError(message)
    return snapshot


def identity(runtime: Path, *, wiki: str) -> tuple | None:
    """Identify the selected comparison without loading its data.

    Returns:
        The file identity replaced atomically with each comparison.
    """
    selector = ReportStore(runtime / DEFAULT_ROOT).selection_path(_key(wiki))
    return file_identity(selector)


def read(runtime: Path = Path(), *, wiki: str = "zhwiki") -> dict:
    """Read a saved comparison; absent evidence remains unavailable.

    Returns:
        Independent source timestamps and all saved disagreements.

    Raises:
        ValueError: A saved comparison violates its schema or identity.
    """
    bundle = ReportStore(runtime / DEFAULT_ROOT).read(_key(wiki))
    if bundle is None:
        return {"available": False, "rows": []}
    frame = bundle.tables.get("differences")
    if (
        frame is None
        or frame.schema != pl.Schema(SCHEMA)
        or frame.height > _MAX_ROWS
        or frame["page_id"].n_unique() != frame.height
        or frame.filter(
            pl.any_horizontal(pl.exclude("pageassessments_grade").is_null())
            | (pl.col("page_id") <= 0)
            | ~pl.col("kind").is_in(_KINDS),
        ).height
    ):
        message = "Invalid saved assessment comparison."
        raise ValueError(message)
    metadata = _comparison_metadata(bundle)
    if wiki == "enwiki":
        _english_snapshot_stamp(metadata)
    return {
        "available": True,
        **metadata,
        "rows": frame.to_dicts(),
    }
