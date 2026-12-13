"""Expand local Chinese article-history redirects in the daily capture.

The indexed incoming redirect walk includes intermediate pages without
talk pages. A sentinel depth and row detect incomplete observations.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import polars as pl
from sqlalchemy import func, literal, select

from shared.sources.quarry import tables

if TYPE_CHECKING:
    from sqlalchemy.sql import Select

_MAX_DEPTH = 8
_MAX_ROWS = 100_000


def history_redirect_rows() -> Select:
    """Select incoming redirects and their independent talk identities.

    Returns:
        A bounded branch for the Chinese project's daily statement.
        The shortest route establishes depth. Project members have
        depth zero and remain in the primary membership table.
    """
    page = tables.Page.__table__
    project = tables.PageAssessmentsProjects.__table__
    assessment = tables.PageAssessments.__table__
    redirect = tables.Redirect.__table__
    source = page.alias("history_source")
    talk = page.alias("history_talk")
    revision = tables.Revision.__table__
    discussion = revision.alias("history_discussion")
    roots = (
        select(page.c.page_id, page.c.page_title, literal(0).label("depth"))
        .select_from(project)
        .join(
            assessment, assessment.c.pa_project_id == project.c.pap_project_id
        )
        .join(page, page.c.page_id == assessment.c.pa_page_id)
        .where(
            project.c.pap_project_title == "电子游戏",
            page.c.page_namespace == 0,
        )
        .cte("history_targets", recursive=True)
    )
    incoming = roots.union(
        select(source.c.page_id, source.c.page_title, roots.c.depth + 1)
        .select_from(roots)
        .join(
            redirect,
            (redirect.c.rd_namespace == 0)
            & (redirect.c.rd_title == roots.c.page_title),
        )
        .join(source, source.c.page_id == redirect.c.rd_from)
        .where(
            roots.c.depth <= _MAX_DEPTH,
            source.c.page_namespace == 0,
            source.c.page_is_redirect == 1,
            redirect.c.rd_interwiki.is_(None)
            | redirect.c.rd_interwiki.in_([""]),
        )
    )
    depth = func.min(incoming.c.depth)
    reached = (
        select(incoming.c.page_id, depth.label("depth"))
        .group_by(incoming.c.page_id)
        .having(depth > 0)
        .limit(_MAX_ROWS + 1)
        .subquery()
    )
    return (
        select(
            page.c.page_id,
            page.c.page_namespace,
            page.c.page_title,
            page.c.page_latest.label("page_revision"),
            page.c.page_len.label("page_length"),
            page.c.page_is_redirect,
            revision.c.rev_deleted.label("page_deleted"),
            talk.c.page_id.label("talk_page_id"),
            talk.c.page_latest.label("talk_revision"),
            discussion.c.rev_deleted.label("talk_deleted"),
            discussion.c.rev_timestamp.label("talk_rev_timestamp"),
            discussion.c.rev_parent_id.label("talk_parent_id"),
            reached.c.depth,
        )
        .select_from(reached)
        .join(page, page.c.page_id == reached.c.page_id)
        .outerjoin(
            talk,
            (talk.c.page_namespace == 1)
            & (talk.c.page_title == page.c.page_title),
        )
        .outerjoin(
            revision,
            (revision.c.rev_page == page.c.page_id)
            & (revision.c.rev_id == page.c.page_latest),
        )
        .outerjoin(
            discussion,
            (discussion.c.rev_page == talk.c.page_id)
            & (discussion.c.rev_id == talk.c.page_latest),
        )
    )


def validate_redirects(rows: pl.DataFrame) -> None:
    """Require complete redirects before publishing the daily selection.

    Raises:
        ValueError: Redirect depth, coverage or identities are invalid.
    """
    if rows.height > _MAX_ROWS:
        message = "Article history redirect scope exceeds its row bound."
        raise ValueError(message)
    if rows.filter(~pl.col("depth").is_between(1, _MAX_DEPTH)).height:
        message = "Article history redirect chains exceed their depth bound."
        raise ValueError(message)
    if (
        rows["page_id"].n_unique() != rows.height
        or rows.filter(
            pl.any_horizontal(
                pl.col(
                    "page_id",
                    "page_namespace",
                    "page_title",
                    "page_revision",
                    "page_is_redirect",
                    "depth",
                ).is_null()
            )
            | (pl.col("page_id") <= 0)
            | (pl.col("page_revision") <= 0)
            | (pl.col("page_namespace") != 0)
            | (pl.col("page_is_redirect") != 1)
            | (
                pl.col("talk_page_id").is_null()
                != pl.col("talk_revision").is_null()
            )
            | (pl.col("talk_page_id") <= 0)
            | (pl.col("talk_revision") <= 0)
        ).height
    ):
        message = (
            "Incomplete or conflicting article history redirect identities."
        )
        raise ValueError(message)
