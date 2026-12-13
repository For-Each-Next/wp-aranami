"""Declare the typed tables collected together for each Wiki Replica."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import polars as pl

from shared.alert_sources import alert_categories
from shared.assessment_profiles import (
    ANNOTATION_CATEGORIES,
    HISTORY_CATEGORY_CANDIDATES,
)
from shared.config import (
    ARTICLE_GRADE_CATEGORIES,
    PROJECT_DATA_TASKFORCES,
    TASK_DEFINITIONS,
)
from shared.review_sources import PROJECT_CATEGORIES, TALK_TEMPLATES

if TYPE_CHECKING:
    import datetime as dt

MAX_EXTRA_TITLES = 5000
MAX_EXTRA_CATEGORIES = len(TASK_DEFINITIONS["assessment_lists"].pages)
MAX_BASE_ROWS = 2_000_000
REVIEW_CATEGORIES = {
    "Wikipedia_featured_article_candidates": "FAC",
    "Wikipedia_featured_list_candidates": "FLC",
    "Good_article_nominees": "GAN",
    "Good_article_reassessment_nominees": "GAR",
    "Wikipedia_featured_article_review_candidates": "FAR",
    "Wikipedia_featured_list_removal_candidates": "FLRC",
}
ENGLISH_ARTICLE_GRADE_CATEGORIES = {
    **{
        f"{grade}-Class_video_game_articles": grade
        for grade in ("FA", "FL", "GA", "B", "C", "Start", "Stub", "List")
    },
    "Unassessed_video_game_articles": "Unassessed",
}
_TIMESTAMP = pl.Datetime("us", "UTC")
_PAGE = {
    "page_id": pl.Int64,
    "page_namespace": pl.Int64,
    "page_title": pl.String,
}
MEMBER_SCHEMA = {
    **_PAGE,
    "page_revision": pl.Int64,
    "talk_page_id": pl.Int64,
    "talk_revision": pl.Int64,
    "membership_project": pl.String,
    "pa_class": pl.String,
    "pa_importance": pl.String,
    "pa_page_revision": pl.Int64,
    "qid": pl.String,
    "en_defaultsort": pl.String,
    "en_displaytitle": pl.String,
    **{
        f"{prefix}_{name}": dtype
        for prefix in ("page", "talk")
        for name, dtype in {
            "deleted": pl.Int64,
            "parent_id": pl.Int64,
            "rev_timestamp": _TIMESTAMP,
            "touched": _TIMESTAMP,
            "length": pl.Int64,
            "is_redirect": pl.Int64,
            "user_id": pl.Int64,
            "user": pl.String,
            "minor": pl.Boolean,
        }.items()
    },
}
PAGES_SCHEMA = {
    **_PAGE,
    "page_latest": pl.Int64,
    "deleted": pl.Int64,
    "touched": _TIMESTAMP,
    "page_rev_timestamp": _TIMESTAMP,
    "page_parent_id": pl.Int64,
    "page_is_redirect": pl.Int64,
    "page_length": pl.Int64,
}
CATEGORY_SCHEMA = {
    **PAGES_SCHEMA,
    "article_page_id": pl.Int64,
    "name": pl.String,
    "link_updated_at": _TIMESTAMP,
}
TEMPLATES_SCHEMA = {"page_id": pl.Int64, "name": pl.String}
INTERSECTIONS_SCHEMA = {"page_id": pl.Int64, "project": pl.String}
RELATIONSHIP_SCHEMA = {
    "kind": pl.String,
    "page_id": pl.Int64,
    "namespace": pl.Int64,
    "title": pl.String,
    "target_id": pl.Int64,
    "redirect_ns": pl.Int64,
    "redirect_title": pl.String,
    "grade": pl.String,
    "importance": pl.String,
}
DISCOVERY_SCHEMA = {
    "page_id": pl.Int64,
    "page_namespace": pl.Int64,
    "page_title": pl.String,
    "page_revision": pl.Int64,
    "page_deleted": pl.Int64,
    "page_timestamp": pl.String,
    "page_parent_id": pl.Int64,
    "created_at": pl.String,
    "occurred_at": pl.String,
    "user_id": pl.Int64,
    "converted": pl.Int64,
}
ALIASES_SCHEMA = {
    "requested": pl.String,
    "canonical": pl.String,
    "revision_id": pl.Int64,
    "alias": pl.String,
    "alias_id": pl.Int64,
}
REDIRECTS_SCHEMA = {
    **_PAGE,
    "page_revision": pl.Int64,
    "page_length": pl.Int64,
    "page_is_redirect": pl.Int64,
    "page_deleted": pl.Int64,
    "talk_page_id": pl.Int64,
    "talk_revision": pl.Int64,
    "talk_deleted": pl.Int64,
    "talk_rev_timestamp": _TIMESTAMP,
    "talk_parent_id": pl.Int64,
    "depth": pl.Int64,
}
ACTIVITY_SCHEMA = {"name": pl.String, "last_active": _TIMESTAMP}
REQUESTED_TITLES_SCHEMA = {"page_title": pl.String}
TABLE_SCHEMAS = {
    "members": MEMBER_SCHEMA,
    "categories": CATEGORY_SCHEMA,
    "pages": PAGES_SCHEMA,
    "templates": TEMPLATES_SCHEMA,
    "intersections": INTERSECTIONS_SCHEMA,
    "relationships": RELATIONSHIP_SCHEMA,
    "discovery": DISCOVERY_SCHEMA,
    "aliases": ALIASES_SCHEMA,
    "redirects": REDIRECTS_SCHEMA,
    "activity": ACTIVITY_SCHEMA,
    "requested_titles": REQUESTED_TITLES_SCHEMA,
}


@dataclass(frozen=True, slots=True)
class ProjectBase:
    """Keep the Replica read time attached to all observed tables."""

    observed_at: dt.datetime
    members: pl.DataFrame
    categories: pl.DataFrame
    pages: pl.DataFrame = field(
        default_factory=lambda: pl.DataFrame(schema=PAGES_SCHEMA)
    )
    templates: pl.DataFrame = field(
        default_factory=lambda: pl.DataFrame(schema=TEMPLATES_SCHEMA)
    )
    intersections: pl.DataFrame = field(
        default_factory=lambda: pl.DataFrame(schema=INTERSECTIONS_SCHEMA)
    )
    relationships: pl.DataFrame = field(
        default_factory=lambda: pl.DataFrame(schema=RELATIONSHIP_SCHEMA)
    )
    discovery: pl.DataFrame = field(
        default_factory=lambda: pl.DataFrame(schema=DISCOVERY_SCHEMA)
    )
    aliases: pl.DataFrame = field(
        default_factory=lambda: pl.DataFrame(schema=ALIASES_SCHEMA)
    )
    redirects: pl.DataFrame = field(
        default_factory=lambda: pl.DataFrame(schema=REDIRECTS_SCHEMA)
    )
    activity: pl.DataFrame = field(
        default_factory=lambda: pl.DataFrame(schema=ACTIVITY_SCHEMA)
    )
    requested_titles: pl.DataFrame = field(
        default_factory=lambda: pl.DataFrame(schema=REQUESTED_TITLES_SCHEMA)
    )
    extra_categories: tuple[str, ...] = ()


def category_names(wiki: str) -> tuple[str, ...]:
    """List category database keys covered in full by each capture.

    Returns:
        The configured groups before discovering dated subcategories.
    """
    names = list(ANNOTATION_CATEGORIES[wiki].values())
    if wiki == "zhwiki":
        names.extend((
            *ARTICLE_GRADE_CATEGORIES,
            *alert_categories(),
            *PROJECT_CATEGORIES.values(),
            *HISTORY_CATEGORY_CANDIDATES,
            "新條目推薦候選",
            "请求专题评审的电子游戏条目",
            "PexBot数据库报告订阅",
        ))
    else:
        names.extend((
            *ENGLISH_ARTICLE_GRADE_CATEGORIES,
            *REVIEW_CATEGORIES,
            "Wikipedia former featured articles",
            "Wikipedia former featured lists",
            "Delisted good articles",
        ))
    return tuple(
        dict.fromkeys(
            name.removeprefix("Category:").replace(" ", "_") for name in names
        )
    )


def template_names(wiki: str) -> tuple[str, ...]:
    """List template keys covered in full by each capture.

    Returns:
        Database titles whose complete incoming links are included.
    """
    if wiki != "zhwiki":
        return ()
    return tuple(
        title.replace(" ", "_")
        for names in (
            *TALK_TEMPLATES.values(),
            ("Article history", "DYKtalk", "ITNtalk"),
        )
        for title in names
    )


def select_members(
    rows: pl.DataFrame, database: str, project_name: str
) -> pl.DataFrame:
    """Select a single project's assessed pages and task forces.

    Returns:
        Source fields plus every matching configured task force.
    """
    frame = rows.filter(pl.col("membership_project") == project_name).drop(
        "membership_project",
    )
    children = sorted(
        PROJECT_DATA_TASKFORCES.get((database, project_name), ()),
    )
    flags = [
        pl
        .when(
            pl.col("page_id").is_in(
                rows.filter(pl.col("membership_project") == name)[
                    "page_id"
                ].implode(),
            ),
        )
        .then(pl.lit(name))
        .otherwise(None)
        for name in children
    ]
    return frame.with_columns(
        (
            pl.concat_list(flags).list.drop_nulls()
            if flags
            else pl.lit([], dtype=pl.List(pl.String))
        ).alias("taskforces"),
    )
