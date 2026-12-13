"""Read a wiki's project, page, category and link state atomically.

Each bounded branch contributes rows to one UNION ALL statement.
Numeric and text slots keep the result as narrow as the largest branch.
The declared table schemas drive both the projection and its inverse.
"""

from __future__ import annotations

import logging
from time import monotonic
from typing import TYPE_CHECKING

import polars as pl
from pywikibot.site import Namespace
from sqlalchemy import (
    Integer,
    func,
    literal,
    null,
    select,
    tuple_,
    type_coerce,
    union_all,
)

from shared.alert_sources import SPLIT_CATEGORY, SUBSTUB_CATEGORY
from shared.article_query import RELATION_BATCH_SIZE
from shared.article_revision import public_actor
from shared.newsletter import DYK_PROJECT_DATABASE_TITLES
from shared.project_base import (
    MAX_BASE_ROWS,
    MAX_EXTRA_CATEGORIES,
    MAX_EXTRA_TITLES,
    REQUESTED_TITLES_SCHEMA,
    TABLE_SCHEMAS,
    ProjectBase,
    category_names,
    template_names,
)
from shared.report_sources import report_titles
from shared.review_sources import source_titles
from shared.sources.quarry import Replica, tables, users
from shared.sources.quarry.article_query import refresh_relationships
from shared.sources.quarry.discovery import discovery_statement
from shared.sources.quarry.freshness import heartbeat_rows, validate_heartbeat
from shared.sources.quarry.history_redirects import (
    history_redirect_rows,
    validate_redirects,
)
from shared.sources.quarry.projects import (
    category_membership_rows,
    intersection_rows,
    membership_rows,
)
from shared.sources.quarry.template_inventory import inventory_statement

if TYPE_CHECKING:
    import datetime as dt
    from collections.abc import Iterator

    from sqlalchemy.sql import Select

_LOGGER = logging.getLogger(__name__)
_HIDDEN_USER = 4
_SCHEMAS = {**TABLE_SCHEMAS, "heartbeat": {"last_updated": pl.String}}


def _slots(schema: dict) -> dict[str, str]:
    """Assign compatible outer columns by type and ordinal.

    Returns:
        A map from domain field names to shared result columns.
    """
    numbers, strings = iter(range(len(schema))), iter(range(len(schema)))
    return {
        name: (
            f"n{next(numbers)}"
            if dtype in {pl.Int64, pl.Boolean}
            else f"s{next(strings)}"
        )
        for name, dtype in schema.items()
    }


_SLOTS = {name: _slots(schema) for name, schema in _SCHEMAS.items()}
_WIRE_SCHEMA = {
    "dataset": pl.String,
    **{
        slot: pl.Int64 if slot.startswith("n") else pl.String
        for slots in _SLOTS.values()
        for slot in slots.values()
    },
}


def _branch(name: str, statement: Select) -> Select:
    """Bind one typed branch, retaining its own row limits.

    Returns:
        A projection with explicit nulls for unused result columns.
    """
    source = statement.subquery()
    columns = {slot: source.c[field] for field, slot in _SLOTS[name].items()}
    return select(
        literal(name).label("dataset"),
        *(
            type_coerce(
                columns.get(slot, null()),
                tables.StringDecoder if dtype == pl.String else Integer,
            ).label(slot)
            for slot, dtype in _WIRE_SCHEMA.items()
            if slot != "dataset"
        ),
    )


def _table(rows: pl.DataFrame, name: str) -> pl.DataFrame:
    """Restore one typed table with UTC MediaWiki timestamps.

    Returns:
        Only the fields present in the selected branch.
    """
    schema = _SCHEMAS[name]
    slots = _SLOTS[name]
    return (
        rows
        .select("dataset", *slots.values())
        .filter(pl.col("dataset") == name)
        .select(
            (
                pl.col(slots[field]).str.to_datetime(
                    "%Y%m%d%H%M%S", time_zone="UTC"
                )
                if isinstance(dtype, pl.Datetime)
                else pl.col(slots[field]).cast(dtype)
            ).alias(field)
            for field, dtype in schema.items()
        )
    )


def _members(wiki: str, names: tuple[str, ...]) -> Select:
    """Collect project assessments and the two exact public heads.

    Returns:
        Membership rows with revision ownership and Wikidata fields.
    """
    page, revision = tables.Page.__table__, tables.Revision.__table__
    talk = page.alias("talk")
    discussion = revision.alias("discussion")
    statement = (
        membership_rows(names, talk)
        .outerjoin(
            discussion,
            (discussion.c.rev_id == talk.c.page_latest)
            & (discussion.c.rev_page == talk.c.page_id),
        )
        .add_columns(
            tables.PageAssessments.pa_page_revision,
            discussion.c.rev_timestamp.label("talk_rev_timestamp"),
            talk.c.page_len.label("talk_length"),
            talk.c.page_is_redirect.label("talk_is_redirect"),
        )
    )
    for prefix, subject, head in (
        ("page", page.c, revision.c),
        ("talk", talk.c, discussion.c),
    ):
        actor = tables.Actor.__table__.alias(f"{prefix}_editor")
        statement = statement.outerjoin(
            actor,
            (actor.c.actor_id == head.rev_actor)
            & (head.rev_deleted.bitwise_and(_HIDDEN_USER) == 0),
        ).add_columns(
            subject.page_touched.label(f"{prefix}_touched"),
            head.rev_deleted.label(f"{prefix}_deleted"),
            head.rev_parent_id.label(f"{prefix}_parent_id"),
            head.rev_minor_edit.label(f"{prefix}_minor"),
            actor.c.actor_user.label(f"{prefix}_user_id"),
            actor.c.actor_name.label(f"{prefix}_user"),
        )
    for prop, field in (
        ("wikibase_item", "qid"),
        ("defaultsort", "en_defaultsort"),
        ("displaytitle", "en_displaytitle"),
    ):
        if wiki != "enwiki" and field != "qid":
            statement = statement.add_columns(null().label(field))
            continue
        value = tables.PageProps.__table__.alias(field)
        statement = statement.outerjoin(
            value,
            (value.c.pp_page == page.c.page_id)
            & (value.c.pp_propname == prop),
        ).add_columns(value.c.pp_value.label(field))
    return statement


def _with_head(statement: Select) -> Select:
    """Include a page's exact public head metadata by primary key.

    Returns:
        The enriched selection with nulls for unavailable metadata.
    """
    page, head = tables.Page, tables.Revision
    return statement.outerjoin(
        head,
        (head.rev_id == page.page_latest) & (head.rev_page == page.page_id),
    ).add_columns(
        head.rev_deleted.label("deleted"),
        page.page_touched.label("touched"),
        head.rev_timestamp.label("page_rev_timestamp"),
        head.rev_parent_id.label("page_parent_id"),
        page.page_is_redirect,
        page.page_len.label("page_length"),
    )


def _pages(wiki: str, day: dt.date, extra_titles: tuple[str, ...]) -> Select:
    """Select monitored boards, report destinations and counterparts.

    Returns:
        Page identities for the exact namespace and title pairs.
    """
    page = tables.Page
    names = (
        *source_titles(wiki, day),
        *report_titles(wiki),
        *((0, title) for title in extra_titles),
    )
    return _with_head(
        select(
            page.page_id,
            page.page_namespace,
            page.page_title,
            page.page_latest,
        )
        .select_from(page)
        .where(tuple_(page.page_namespace, page.page_title).in_(names))
    )


def _categories(names: tuple[str, ...] | Select) -> Select:
    """Include link timestamps in the same UTC format as public heads.

    Returns:
        The complete global category observation for this selection.
    """
    return _with_head(
        category_membership_rows(names).add_columns(
            func.date_format(
                tables.Categorylinks.cl_timestamp, "%Y%m%d%H%i%s"
            ).label("link_updated_at")
        )
    )


def _branches(  # ruff: ignore[too-many-arguments] - Each bounded scope is explicit.
    wiki: str,
    names: tuple[str, ...],
    day: dt.date,
    *,
    ids: tuple[int, ...],
    daily: bool,
    extra_titles: tuple[str, ...],
    extra_categories: tuple[str, ...],
    activity_names: tuple[str, ...],
) -> Iterator[Select]:
    """Bind all project observations to one query boundary.

    Yields:
        Independent indexed selections with the same result columns.
    """
    yield _branch("members", _members(wiki, names))
    yield _branch("heartbeat", heartbeat_rows())
    yield _branch("pages", _pages(wiki, day, extra_titles))
    categories = (*category_names(wiki), *extra_categories)
    yield _branch("categories", _categories(categories))
    yield _branch("aliases", inventory_statement(wiki))
    if wiki == "zhwiki":
        children = (
            category_membership_rows((SPLIT_CATEGORY, SUBSTUB_CATEGORY))
            .with_only_columns(tables.Page.page_title)
            .where(
                tables.Page.page_namespace == Namespace.CATEGORY,
                tables.Page.page_title.not_in(categories),
            )
        )
        yield _branch("categories", _categories(children))
        links, target = tables.Templatelinks, tables.Linktarget
        yield _branch(
            "templates",
            select(
                links.tl_from.label("page_id"),
                target.lt_title.label("name"),
            )
            .select_from(target)
            .join(links, links.tl_target_id == target.lt_id)
            .where(
                target.lt_namespace == Namespace.TEMPLATE,
                target.lt_title.in_(template_names(wiki)),
            ),
        )
        yield _branch(
            "intersections",
            intersection_rows("电子游戏", tuple(DYK_PROJECT_DATABASE_TITLES)),
        )
        if daily:
            yield _branch("discovery", discovery_statement(day))
            yield _branch("redirects", history_redirect_rows())
    if activity_names:
        yield _branch("activity", users.activity_statement(activity_names))
    for statement in refresh_relationships(wiki, ids):
        yield _branch("relationships", statement)


def query_project_base(  # ruff: ignore[too-many-arguments] - Keep the selectors explicit.
    database: str,
    projects: tuple[str, ...],
    boundary: dt.date,
    *,
    ids: tuple[int, ...] = (),
    daily: bool = False,
    extra_titles: tuple[str, ...] = (),
    extra_categories: tuple[str, ...] = (),
    activity_names: tuple[str, ...] = (),
) -> ProjectBase:
    """Collect one replica's exact project state and SQL completion.

    Returns:
        Typed frames from one read-only statement for this database.

    Raises:
        ValueError: An input scope or the result exceeds its bound.
    """
    if (
        database not in {"zhwiki", "enwiki"}
        or not projects
        or len(extra_titles) > MAX_EXTRA_TITLES
        or len(ids) > RELATION_BATCH_SIZE
    ):
        message = "Invalid project observation scope."
        raise ValueError(message)
    if extra_categories and (
        database != "zhwiki"
        or not daily
        or len(extra_categories) > MAX_EXTRA_CATEGORIES
    ):
        message = "Invalid assessment-list categories."
        raise ValueError(message)
    branches = _branches(
        database,
        projects,
        boundary,
        ids=ids,
        daily=daily,
        extra_titles=extra_titles,
        extra_categories=extra_categories,
        activity_names=activity_names,
    )
    statement = union_all(*branches).limit(MAX_BASE_ROWS + 1)
    query = Replica(database).query(
        statement,
        schema_overrides=_WIRE_SCHEMA,
        purpose="project_membership",
        scope={"projects": list(projects)},
    )
    started = monotonic()
    observed_at, rows = query.collect_timed()
    _LOGGER.info(
        "Replica %s completed %s, %d rows in %.3fs, %d bytes in memory.",
        database,
        observed_at.isoformat(),
        rows.height,
        monotonic() - started,
        rows.estimated_size(),
    )
    if rows.height > MAX_BASE_ROWS:
        message = f"{database} exceeded its project observation row limit."
        raise ValueError(message)
    validate_heartbeat(database, boundary, _table(rows, "heartbeat"))
    frames = {
        name: _table(rows, name)
        for name in TABLE_SCHEMAS
        if name != "requested_titles"
    }
    frames["members"] = frames["members"].with_columns(
        public_actor("page_user", "page_user_id"),
        public_actor("talk_user", "talk_user_id"),
    )
    frames["requested_titles"] = pl.DataFrame(
        {"page_title": sorted(set(extra_titles))},
        schema=REQUESTED_TITLES_SCHEMA,
    )
    # Stable order allows whole tables to survive an unchanged pass.
    for name, keys in (
        ("members", ("membership_project", "page_id")),
        ("categories", ("name", "page_id")),
        ("aliases", ("requested", "alias_id")),
        ("templates", ("page_id", "name")),
        ("intersections", ("page_id", "project")),
        ("pages", ("page_id",)),
    ):
        frames[name] = frames[name].sort(keys)
    if activity_names:
        frames["activity"] = pl.DataFrame({"name": activity_names}).join(
            frames["activity"],
            on="name",
            how="left",
            validate="1:1",
            maintain_order="left",
        )
    if database == "zhwiki" and daily:
        validate_redirects(frames["redirects"])
    return ProjectBase(
        observed_at=observed_at, extra_categories=extra_categories, **frames
    )
