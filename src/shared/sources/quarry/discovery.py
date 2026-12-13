"""Select one completed UTC day's creations and redirect conversions."""

from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

from pywikibot.site import Namespace
from sqlalchemy import case, func, or_, select

from shared.project_base import DISCOVERY_SCHEMA
from shared.sources.quarry import Replica, tables

if TYPE_CHECKING:
    import polars as pl
    from sqlalchemy.sql import Select

_HIDDEN_USER = 4


def discovery_statement(boundary: dt.date) -> Select:
    """Join eligible events with their page heads in the base statement.

    The event time limits the revision scan to one UTC day. One indexed
    tag lookup per event distinguishes removed redirects. Mask authors
    independently of the public visibility of the page's latest text.

    Returns:
        An unexecuted read-only selection for the preceding UTC day.
    """
    page, event = tables.Page.__table__.c, tables.Revision.__table__.c
    latest = tables.Revision.__table__.alias("discovery_head")
    history = tables.Revision.__table__.alias("discovery_history")
    tag, definition = tables.ChangeTag, tables.ChangeTagDef
    rewrite = (
        select(definition.ctd_id)
        .where(definition.ctd_name == "mw-removed-redirect")
        .scalar_subquery()
    )
    created_at = (
        select(func.min(history.c.rev_timestamp))
        .where(history.c.rev_page == page.page_id)
        .correlate(tables.Page.__table__)
        .scalar_subquery()
    )
    start = boundary - dt.timedelta(days=1)
    return (
        select(
            page.page_id,
            page.page_namespace,
            page.page_title,
            page.page_latest.label("page_revision"),
            latest.c.rev_deleted.label("page_deleted"),
            latest.c.rev_timestamp.label("page_timestamp"),
            latest.c.rev_parent_id.label("page_parent_id"),
            created_at.label("created_at"),
            event.rev_timestamp.label("occurred_at"),
            tables.Actor.actor_user.label("user_id"),
            case((tag.ct_rev_id.is_not(None), 1), else_=0).label("converted"),
        )
        .select_from(tables.Revision.__table__)
        .join(tables.Page.__table__, event.rev_page == page.page_id)
        .join(
            latest,
            (latest.c.rev_id == page.page_latest)
            & (latest.c.rev_page == page.page_id),
        )
        .outerjoin(
            tag,
            (tag.ct_rev_id == event.rev_id) & (tag.ct_tag_id == rewrite),
        )
        .outerjoin(
            tables.Actor,
            (event.rev_actor == tables.Actor.actor_id)
            & (event.rev_deleted.bitwise_and(_HIDDEN_USER) == 0),
        )
        .where(
            event.rev_timestamp >= start.strftime("%Y%m%d000000"),
            event.rev_timestamp < boundary.strftime("%Y%m%d000000"),
            or_(event.rev_parent_id == 0, tag.ct_rev_id.is_not(None)),
            page.page_is_redirect == 0,
            page.page_namespace % 2 == 0,
            page.page_namespace != Namespace.USER,
        )
    )


def recover_discovery(wiki: str, boundary: dt.date) -> pl.DataFrame:
    """Collect one missing historical day using the base selection.

    Returns:
        Typed creation and conversion rows, including empty results.
    """
    return (
        Replica(wiki)
        .query(
            discovery_statement(boundary), schema_overrides=DISCOVERY_SCHEMA
        )
        .collect()
    )
