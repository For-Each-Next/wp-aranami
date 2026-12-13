"""Contribute bounded Article List relations to the base statement."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import and_, literal, null, or_, select

from shared.article_query import PROJECTS, RELATION_BATCH_SIZE, RELATION_LIMITS
from shared.sources.quarry import tables

if TYPE_CHECKING:
    from sqlalchemy.orm import InstrumentedAttribute
    from sqlalchemy.sql import ColumnElement, Select
    from sqlalchemy.sql.selectable import FromClause

_LOCAL_REDIRECT = or_(
    tables.Redirect.rd_interwiki.is_(None),
    tables.Redirect.rd_interwiki == "",  # ruff: ignore[compare-to-empty-string] - SQL comparison.
)


def _observation(
    kind: str, **columns: ColumnElement | InstrumentedAttribute
) -> Select:
    """Project one union branch, with a sentinel row for truncation.

    Returns:
        Relationship observations in shared project base schema order.
    """
    names = (
        "page_id",
        "namespace",
        "title",
        "target_id",
        "redirect_ns",
        "redirect_title",
        "grade",
        "importance",
    )
    return select(
        literal(kind).label("kind"),
        *(columns.get(name, null()).label(name) for name in names),
    ).limit(RELATION_LIMITS[kind] + 1)


def _scope(wiki: str, ids: tuple[int, ...]) -> FromClause:
    """Select the scheduled batch or bootstrap from indexed members.

    Returns:
        Page identity and head metadata for every admitted source.
    """
    page = tables.Page
    chosen = select(
        page.page_id,
        page.page_namespace,
        page.page_title,
        page.page_latest,
    )
    if ids:
        chosen = chosen.where(page.page_id.in_(ids))
    else:
        project = tables.PageAssessmentsProjects
        assessment = tables.PageAssessments
        chosen = (
            chosen
            .select_from(project)
            .join(
                assessment, assessment.pa_project_id == project.pap_project_id
            )
            .join(page, page.page_id == assessment.pa_page_id)
            .where(
                project.pap_project_title
                == PROJECTS[wiki.removesuffix("wiki")],
                page.page_namespace == 0,
                page.page_is_redirect == 0,
            )
        )
    return chosen.limit(RELATION_BATCH_SIZE).cte("article_relationship_scope")


def _outgoing(
    chosen: FromClause,
    kind: str,
    source: InstrumentedAttribute,
    link: InstrumentedAttribute,
) -> Select:
    """Resolve direct targets, existence and local redirects together.

    Returns:
        Category, template or page links with exact title observations.
    """
    page = tables.Page
    target = tables.Linktarget
    redirect = tables.Redirect
    statement = (
        _observation(
            kind,
            page_id=chosen.c.page_id,
            namespace=target.lt_namespace,
            title=target.lt_title,
            target_id=page.page_id,
            redirect_ns=redirect.rd_namespace,
            redirect_title=redirect.rd_title,
        )
        .select_from(chosen)
        .join(source.table, source == chosen.c.page_id)
        .join(target, target.lt_id == link)
        .outerjoin(
            page,
            and_(
                page.page_namespace == target.lt_namespace,
                page.page_title == target.lt_title,
            ),
        )
        .outerjoin(
            redirect, and_(redirect.rd_from == page.page_id, _LOCAL_REDIRECT)
        )
    )
    if kind != "cat":
        statement = statement.where(chosen.c.page_namespace.in_((0, 1)))
    return statement


def _incoming(chosen: FromClause, *, aliases: bool) -> Select:
    """Collect incoming links via the title and target indexes.

    Returns:
        Incoming page titles for literal targets or a local redirect.
    """
    page, target, links = tables.Page, tables.Linktarget, tables.Pagelinks
    statement = _observation(
        "alias" if aliases else "backlink",
        page_id=chosen.c.page_id,
        namespace=page.page_namespace,
        title=page.page_title,
        target_id=page.page_id,
    ).select_from(chosen)
    name = chosen.c
    if aliases:
        redirect = tables.Redirect
        alias = page.__table__.alias("relationship_alias")
        statement = statement.join(
            redirect,
            and_(
                redirect.rd_namespace == name.page_namespace,
                redirect.rd_title == name.page_title,
                _LOCAL_REDIRECT,
            ),
        ).join(alias, alias.c.page_id == redirect.rd_from)
        name = alias.c
    return (
        statement
        .join(
            target,
            and_(
                target.lt_namespace == name.page_namespace,
                target.lt_title == name.page_title,
            ),
        )
        .join(links, links.pl_target_id == target.lt_id)
        .join(page, page.page_id == links.pl_from)
        .where(chosen.c.page_namespace.in_((0, 1)))
    )


def refresh_relationships(
    wiki: str, ids: tuple[int, ...]
) -> tuple[Select, ...]:
    """Supply only bounded SELECT branches to the single Replica query.

    Returns:
        Project names and revision-scoped observations for the batch.
        The head marker also covers pages with no relationship rows.
    """
    scope = _scope(wiki, ids)
    project = tables.PageAssessmentsProjects
    assessment = tables.PageAssessments
    return (
        _observation("projects", title=project.pap_project_title),
        _observation(
            "head",
            page_id=scope.c.page_id,
            namespace=scope.c.page_namespace,
            title=scope.c.page_title,
            target_id=scope.c.page_latest,
        ),
        _observation(
            "assessment",
            page_id=scope.c.page_id,
            title=project.pap_project_title,
            grade=assessment.pa_class,
            importance=assessment.pa_importance,
        )
        .select_from(scope)
        .join(assessment, assessment.pa_page_id == scope.c.page_id)
        .join(project, project.pap_project_id == assessment.pa_project_id)
        .where(scope.c.page_namespace == 0),
        _outgoing(
            scope,
            "cat",
            tables.Categorylinks.cl_from,
            tables.Categorylinks.cl_target_id,
        ),
        _outgoing(
            scope,
            "tl",
            tables.Templatelinks.tl_from,
            tables.Templatelinks.tl_target_id,
        ),
        _outgoing(
            scope,
            "link",
            tables.Pagelinks.pl_from,
            tables.Pagelinks.pl_target_id,
        ),
        _incoming(scope, aliases=False),
        _incoming(scope, aliases=True),
    )
