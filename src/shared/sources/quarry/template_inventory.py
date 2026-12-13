"""Project canonical templates and local redirects in the base query."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pywikibot.site import Namespace
from sqlalchemy import literal, select, union

from shared.sources.quarry import tables
from shared.template_sources import template_roots

if TYPE_CHECKING:
    from sqlalchemy.sql import Select

_MAX_REDIRECT_DEPTH = 8


def inventory_statement(wiki: str) -> Select:
    """Follow bounded local template chains and gather direct aliases.

    Walk forward by redirect source ID, then look up direct redirects
    by target namespace and title. Cyclic, foreign and broken paths
    have no canonical row, leaving their observations unavailable.

    Returns:
        One unexecuted selection including each canonical name itself.
    """
    page = tables.Page.__table__
    redirect = tables.Redirect.__table__
    local = (redirect.c.rd_namespace == Namespace.TEMPLATE) & (
        redirect.c.rd_interwiki.is_(None) | redirect.c.rd_interwiki.in_([""])
    )
    path = (
        select(
            page.c.page_title.label("requested"),
            page.c.page_title,
            page.c.page_id,
            page.c.page_latest,
            page.c.page_is_redirect,
            literal(0).label("depth"),
        )
        .where(
            page.c.page_namespace == Namespace.TEMPLATE,
            page.c.page_title.in_(template_roots(wiki)),
        )
        .cte("template_path", recursive=True)
    )
    path = path.union_all(
        select(
            path.c.requested,
            page.c.page_title,
            page.c.page_id,
            page.c.page_latest,
            page.c.page_is_redirect,
            path.c.depth + 1,
        )
        .select_from(path)
        .join(redirect, redirect.c.rd_from == path.c.page_id)
        .join(
            page,
            (page.c.page_namespace == Namespace.TEMPLATE)
            & (page.c.page_title == redirect.c.rd_title),
        )
        .where(
            path.c.page_is_redirect == 1,
            path.c.depth < _MAX_REDIRECT_DEPTH,
            local,
        ),
    )
    roots = (
        select(
            path.c.requested,
            path.c.page_title.label("canonical"),
            path.c.page_latest.label("revision_id"),
        )
        .where(path.c.page_is_redirect == 0)
        .cte("canonical_templates")
    )
    chain = (
        select(
            *roots.c,
            path.c.page_title.label("alias"),
            path.c.page_id.label("alias_id"),
        )
        .select_from(roots)
        .join(path, path.c.requested == roots.c.requested)
    )
    incoming = (
        select(*roots.c, page.c.page_title, page.c.page_id)
        .select_from(roots)
        .join(redirect, local & (redirect.c.rd_title == roots.c.canonical))
        .join(page, page.c.page_id == redirect.c.rd_from)
        .where(
            page.c.page_namespace == Namespace.TEMPLATE,
            page.c.page_is_redirect == 1,
        )
    )
    return select(union(chain, incoming).subquery())
