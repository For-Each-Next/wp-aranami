"""Read WikiProject membership, page metadata, and selected tags.

These queries reuse the Quarry adapter and configured Wiki Replica
credentials.
Callers receive eager Polars frames without handling SQL or connections.
"""

from __future__ import annotations

from functools import cache
from itertools import batched
from typing import TYPE_CHECKING, Literal

import polars as pl
import pywikibot
from pywikibot.site import Namespace
from sqlalchemy import and_, func, select, tuple_, union_all

from shared.newsletter import DYK_PROJECT_DATABASE_TITLES
from shared.project_base import INTERSECTIONS_SCHEMA, template_names
from shared.sources.cycle import (
    category_snapshot,
    read_category_members,
    read_membership,
    selected_base,
)
from shared.sources.quarry import Replica, tables

if TYPE_CHECKING:
    import datetime as dt
    from collections.abc import Iterable, Mapping

    from pywikibot.site import BaseSite
    from sqlalchemy.sql import Select
    from sqlalchemy.sql.selectable import NamedFromClause

_BATCH_SIZE = 500
_MAX_PREFIX_PAGES = 100_000
_MOVE_QUERY_BATCH = 32
_MOVES_PER_PAGE = 16
_MEMBER_SCHEMA = {
    "page_id": pl.Int64,
    "page_namespace": pl.Int64,
    "page_title": pl.String,
}

type TagSpec = tuple[str, Literal["main", "talk"], Literal["cat", "tl"], str]


@cache
def _replica(project: str) -> Replica:
    """Reuse a lazily connected replica for each database name.

    Args:
        project: Wiki Replica database name without its ``_p`` suffix.

    Returns:
        The cached replica connection configuration.
    """
    return Replica(project)


def query_pages_by_wikiproject(
    site: BaseSite,
    project_name: str,
    *,
    include_titles: bool = True,
) -> pl.DataFrame:
    """Read assessments and page identities from the active cycle.

    Args:
        site: Site whose replica holds the project assessments.
        project_name: Exact PageAssessments project title.
        include_titles: Resolve canonical subject and talk titles.

    Returns:
        Page and nullable talk-page IDs, namespace and database titles,
        quality, and importance. When requested, include full subject
        and nullable talk titles.
        Revision IDs describe the current subject and talk revisions at
        observation time, not the edits that caused assessment changes.
        An active source cycle reuses the same database and project read
        across consumers.
    """
    frame = read_membership(site, project_name)
    return _with_titles(site, frame) if include_titles else frame


def history_redirects(
    site: BaseSite,
    membership: pl.DataFrame,
    redirects: pl.DataFrame,
) -> pl.DataFrame:
    """Project a daily redirect observation under each source's own ID.

    Returns:
        Redirect titles and public heads outside current membership.
        Only redirects with independent talk pages supply history.
    """
    return _with_titles(
        site,
        redirects
        .filter(pl.col("talk_page_id").is_not_null())
        .join(membership.select("page_id"), on="page_id", how="anti")
        .join(membership.select("talk_page_id"), on="talk_page_id", how="anti")
        .drop("depth")
        .with_columns(
            pl.lit(None, dtype=pl.String).alias("pa_class"),
            pl.lit(None, dtype=pl.String).alias("pa_importance"),
        ),
    )


def pages_with_prefix(
    site: BaseSite,
    title_prefix: str,
    *,
    recent_limit: int,
) -> pl.DataFrame:
    """List bounded page identities beneath a literal title prefix.

    Args:
        site: Wiki whose replica owns the namespace metadata.
        title_prefix: Full title prefix including its namespace.
        recent_limit: Number of most recent page identities to select.

    Returns:
        Stable page IDs and canonical titles, without content reads.

    Raises:
        ValueError: The requested page count exceeds the sampling bound.
    """
    if not 1 <= recent_limit <= _MAX_PREFIX_PAGES:
        message = "A source-page sample must have a bounded page count."
        raise ValueError(message)
    prefix = pywikibot.Page(site, title_prefix)
    lower = prefix.title(with_ns=False).replace(" ", "_")
    upper = lower[:-1] + chr(ord(lower[-1]) + 1)
    page = tables.Page
    frame = (
        _replica(site.dbName())
        .query(
            select(
                page.page_id,
                page.page_namespace,
                page.page_title,
            )
            .where(
                page.page_namespace == int(prefix.namespace()),
                page.page_title >= lower,
                page.page_title < upper,
            )
            .order_by(page.page_id.desc())
            .limit(recent_limit),
            schema_overrides={
                "page_id": pl.Int64,
                "page_namespace": pl.Int64,
                "page_title": pl.String,
            },
        )
        .collect()
    )
    return _with_titles(
        site,
        frame.with_columns(pl.lit(None, dtype=pl.Int64).alias("talk_page_id")),
    ).select("page_id", "full_title")


def previous_titles(
    site: BaseSite,
    after: Mapping[int, dt.date],
) -> dict[int, tuple[str, ...]]:
    """Find former titles in recent public moves for exact page IDs.

    Args:
        site: Wiki providing the public move log.
        after: Earliest relevant calendar day per ongoing case's page
        ID.

    Returns:
        Canonical previous titles from bounded matching move events.
    """
    log = tables.Logging
    result: dict[int, list[str]] = {}
    for batch in batched(after.items(), _MOVE_QUERY_BATCH, strict=False):
        queries = []
        for page_id, day in batch:
            moved = (
                select(
                    log.log_page.label("page_id"),
                    log.log_namespace.label("namespace"),
                    log.log_title.label("title"),
                )
                .where(
                    log.log_page == page_id,
                    log.log_type == "move",
                    log.log_action.in_(("move", "move_redir")),
                    log.log_timestamp >= day.strftime("%Y%m%d000000"),
                    log.log_deleted == 0,
                )
                .order_by(log.log_timestamp.desc(), log.log_id.desc())
                .limit(_MOVES_PER_PAGE)
                .subquery()
            )
            queries.append(select(*moved.c))
        rows = (
            _replica(site.dbName())
            .query(
                union_all(*queries),
                schema_overrides={
                    "page_id": pl.Int64,
                    "namespace": pl.Int64,
                    "title": pl.String,
                },
            )
            .collect()
        )
        for page_id, namespace, title in rows.iter_rows():
            name = pywikibot.Page(site, title, ns=namespace).title()
            result.setdefault(page_id, []).append(name)
    return {
        page_id: tuple(dict.fromkeys(names))
        for page_id, names in result.items()
    }


def query_project_intersections(
    site: BaseSite,
    scope_project: str,
    project_names: Iterable[str],
) -> pl.DataFrame:
    """Read secondary memberships from the selected project snapshot.

    Returns:
        Ordered page IDs and project titles, including overlaps.

    Raises:
        ValueError: The requested topics are outside the observation.
    """
    names = tuple(dict.fromkeys(project_names))
    if not names:
        return pl.DataFrame(schema=INTERSECTIONS_SCHEMA)
    database = site.dbName()
    saved = selected_base(database)
    if (
        saved is None
        or database != "zhwiki"
        or scope_project != "电子游戏"
        or not set(names).issubset(DYK_PROJECT_DATABASE_TITLES)
    ):
        message = "No captured intersections for the requested scope."
        raise ValueError(message)
    return saved.intersections.filter(pl.col("project").is_in(names)).sort(
        "page_id", "project"
    )


def intersection_rows(scope_project: str, names: tuple[str, ...]) -> Select:
    """Bound secondary memberships to pages in the selected project.

    Returns:
        A read-only branch for the shared project statement.
    """
    scope = tables.PageAssessmentsProjects.__table__.alias("scope_project")
    members = tables.PageAssessments.__table__.alias("scope_assessment")
    assessment = tables.PageAssessments.__table__.alias("topic_assessment")
    project = tables.PageAssessmentsProjects.__table__.alias("topic_project")
    return (
        select(
            members.c.pa_page_id.label("page_id"),
            project.c.pap_project_title.label("project"),
        )
        .select_from(scope)
        .join(members, scope.c.pap_project_id == members.c.pa_project_id)
        .join(assessment, members.c.pa_page_id == assessment.c.pa_page_id)
        .join(project, assessment.c.pa_project_id == project.c.pap_project_id)
        .where(
            scope.c.pap_project_title == scope_project,
            project.c.pap_project_title.in_(names),
        )
    )


def _with_titles(site: BaseSite, frame: pl.DataFrame) -> pl.DataFrame:
    """Resolve namespace-aware subject and talk names without requests.

    Args:
        site: Wiki namespace definitions already in use.
        frame: Replica rows containing namespace, title, and talk ID.

    Returns:
        Rows with full subject and nullable talk titles.
    """
    # Replica titles are already separated from their namespaces. Ask
    # Pywikibot for each localized prefix once and avoid parsing literal
    # colon prefixes such as "NG:" as interwiki links.
    namespaces = frame["page_namespace"].unique()
    prefixes = {
        namespace: pywikibot.page.BaseLink(
            "", namespace=namespace, site=site
        ).canonical_title()
        for namespace in namespaces
    }
    talks = {
        namespace: pywikibot.page.BaseLink(
            "", namespace=namespace + 1, site=site
        ).canonical_title()
        for namespace in namespaces
        if namespace % 2 == 0 and namespace + 1 in site.namespaces
    }
    ns = pl.col("page_namespace")
    title = pl.col("page_title").str.replace_all("_", " ", literal=True)
    return frame.with_columns(
        full_title=ns.replace_strict(
            prefixes, default=None, return_dtype=pl.String
        )
        + title,
        talk_title=pl.when(pl.col("talk_page_id").is_not_null()).then(
            ns.replace_strict(talks, default=None, return_dtype=pl.String)
            + title
        ),
    )


def page_identity_metadata(
    site: BaseSite,
    identities: pl.DataFrame,
) -> pl.DataFrame:
    """Name saved page identities and their discussion targets.

    Args:
        site: Wiki with already available namespace definitions.
        identities: IDs with database title/namespace or full titles.

    Returns:
        Full subject and discussion titles without fetching pages.
        Discussion links do not assert that the talk page exists.
    """
    if "page_title" not in identities.columns:
        rows = []
        for identifier, title in identities.select(
            "page_id",
            "full_title",
        ).iter_rows():
            page = pywikibot.Page(site, title)
            rows.append((
                identifier,
                int(page.namespace()),
                page.title(with_ns=False),
            ))
        identities = pl.DataFrame(rows, schema=_MEMBER_SCHEMA, orient="row")
    return _with_titles(
        site,
        identities.select(*_MEMBER_SCHEMA).with_columns(
            pl.col("page_id").alias("talk_page_id"),
            pl.lit(None, dtype=pl.Int64).alias("page_revision"),
            pl.lit(None, dtype=pl.Int64).alias("talk_revision"),
        ),
    ).with_columns(pl.lit(None, dtype=pl.Int64).alias("talk_page_id"))


def membership_rows(names: tuple[str, ...], talk: NamedFromClause) -> Select:
    """Join each requested assessment to its subject and talk page.

    Returns:
        The read-only membership selection before optional enrichment.
    """
    page = tables.Page.__table__
    assessment = tables.PageAssessments
    project = tables.PageAssessmentsProjects
    return (
        select(
            page.c.page_id,
            page.c.page_namespace,
            page.c.page_title,
            page.c.page_latest.label("page_revision"),
            tables.Revision.rev_timestamp.label("page_rev_timestamp"),
            page.c.page_len.label("page_length"),
            page.c.page_is_redirect,
            talk.c.page_id.label("talk_page_id"),
            talk.c.page_latest.label("talk_revision"),
            assessment.pa_class,
            assessment.pa_importance,
            project.pap_project_title.label("membership_project"),
        )
        .select_from(project)
        .join(assessment, project.pap_project_id == assessment.pa_project_id)
        .join(page, assessment.pa_page_id == page.c.page_id)
        .outerjoin(
            tables.Revision,
            (tables.Revision.rev_id == page.c.page_latest)
            & (tables.Revision.rev_page == page.c.page_id),
        )
        .outerjoin(
            talk,
            and_(
                talk.c.page_namespace
                == page.c.page_namespace + 1 - page.c.page_namespace % 2,
                talk.c.page_title == page.c.page_title,
            ),
        )
        .where(project.pap_project_title.in_(names))
    )


def category_members(
    site: BaseSite,
    category_title: str,
    namespace: int | None = None,
) -> pl.DataFrame:
    """Read direct category members from the selected observation.

    A changed assessment-list marker can first become known after
    acquisition. Resolve that exact talk category once. The next daily
    statement includes its confirmed database key.

    Returns:
        Page identities and, for talk pages, nullable subject IDs.

    Raises:
        ValueError: There is no matching observation for the selection.
    """
    category = pywikibot.Page(site, category_title, Namespace.CATEGORY)
    title = category.title(with_ns=False, underscore=True)
    database = site.dbName()
    saved = read_category_members(database, title, namespace)
    if saved is not None:
        return saved
    if (
        database != "zhwiki"
        or namespace != Namespace.TALK
        or selected_base(database) is None
    ):
        message = "No captured observation for this category."
        raise ValueError(message)
    members = category_membership_rows((title,)).subquery()
    columns = members.c
    statement = (
        select(
            columns.page_id,
            columns.page_namespace,
            columns.page_title,
            columns.article_page_id,
        )
        .where(columns.page_namespace == Namespace.TALK)
        .order_by(columns.page_title)
    )
    return (
        _replica(database)
        .query(
            statement,
            schema_overrides={**_MEMBER_SCHEMA, "article_page_id": pl.Int64},
            purpose="category_members",
            scope={
                "categories": [category.title(with_ns=False)],
                "page_kind": "talk_pages",
            },
        )
        .collect()
    )


def category_membership_rows(names: tuple[str, ...] | Select) -> Select:
    """Read the indicated category links through their target index.

    Returns:
        A read-only selection including optional talk subject IDs.
    """
    page, links, target = tables.Page, tables.Categorylinks, tables.Linktarget
    article = tables.Page.__table__.alias("article")
    columns = (
        page.page_id,
        page.page_namespace,
        page.page_title,
        page.page_latest,
        article.c.page_id.label("article_page_id"),
        target.lt_title.label("name"),
    )
    article_join = and_(
        page.page_namespace == Namespace.TALK,
        article.c.page_namespace == Namespace.MAIN,
        article.c.page_title == page.page_title,
    )
    return (
        select(*columns)
        .select_from(target)
        .join(links, links.cl_target_id == target.lt_id)
        .join(page, page.page_id == links.cl_from)
        .outerjoin(article, article_join)
        .where(
            target.lt_namespace == Namespace.CATEGORY,
            target.lt_title.in_(names),
        )
    )


def category_observations(
    site: BaseSite,
    category_titles: Iterable[str],
    *,
    include_link_update: bool = False,
) -> pl.DataFrame:
    """Read complete membership for the named categories only.

    Args:
        site: Wiki whose indexed page and category metadata is read.
        category_titles: Categories needing complete global membership.
        include_link_update: Include the last category-link update time.

    Returns:
        Category/page identities and replica page_latest.

    Raises:
        ValueError: Collection does not cover the requested categories.
    """
    names = [
        pywikibot.Page(site, name, Namespace.CATEGORY).title(
            with_ns=False,
            underscore=True,
        )
        for name in category_titles
    ]
    saved = category_snapshot(site.dbName())
    if saved is None or not set(names) <= saved[1]:
        message = "The selected snapshot does not cover these categories."
        raise ValueError(message)
    columns = [
        "page_id",
        "page_namespace",
        "page_title",
        "page_latest",
        "article_page_id",
        "name",
    ]
    if include_link_update:
        columns.append("link_updated_at")
    return saved[0].filter(pl.col("name").is_in(names)).select(columns)


def page_creation_metadata(
    site: BaseSite,
    titles: Iterable[str],
) -> pl.DataFrame:
    """Read page identities and their earliest recorded revision times.

    Args:
        site: Site whose pages are requested.
        titles: Page titles, including recognized namespace aliases.

    Returns:
        Canonical ``full_title``, ``page_id``, and UTC ``created_at``
        columns for existing pages. Creation times are null when no
        revision is available. Redirects keep their identities. Missing
        pages are omitted.
    """
    keys = {}
    for title in titles:
        requested = pywikibot.Page(site, title)
        key = (
            int(requested.namespace()),
            requested.title(
                with_ns=False,
                with_section=False,
                underscore=True,
            ),
        )
        keys[key] = None
    schema = {
        "page_id": pl.Int64,
        "page_namespace": pl.Int64,
        "page_title": pl.String,
        "created_at": pl.String,
    }
    page, revision = tables.Page.__table__, tables.Revision.__table__
    created_at = (
        select(func.min(revision.c.rev_timestamp))
        .where(revision.c.rev_page == page.c.page_id)
        .correlate(page)
        .scalar_subquery()
        .label("created_at")
    )
    statement = select(
        page.c.page_id,
        page.c.page_namespace,
        page.c.page_title,
        created_at,
    ).order_by(page.c.page_id)
    frames = [
        _replica(site.dbName())
        .query(
            statement.where(
                tuple_(page.c.page_namespace, page.c.page_title).in_(batch),
            ),
            schema_overrides=schema,
        )
        .collect()
        for batch in batched(keys, _BATCH_SIZE, strict=False)
    ]
    frame = pl.concat(frames) if frames else pl.DataFrame(schema=schema)
    full_titles = pl.Series(
        "full_title",
        (
            pywikibot.Page(site, title, namespace).title()
            for namespace, title in frame.select(
                "page_namespace",
                "page_title",
            ).iter_rows()
        ),
        dtype=pl.String,
    )
    return frame.select(
        full_titles,
        "page_id",
        pl.col("created_at").str.to_datetime(
            "%Y%m%d%H%M%S",
            time_unit="us",
            time_zone="UTC",
        ),
    )


def _tag_rows(
    site: BaseSite,
    names: Iterable[str],
    page_ids: list[int],
    *,
    category: bool,
) -> pl.DataFrame:
    """Select the covered project category or template relations.

    Returns:
        The matching source identities and database target names.

    Raises:
        ValueError: Collection does not cover the requested relations.
    """
    wiki = site.dbName()
    names = tuple(names)
    saved = selected_base(wiki)
    if saved is None:
        message = "Project tags require a selected observation."
        raise ValueError(message)
    observed = (
        category_snapshot(wiki)
        if category
        else (saved.templates, template_names(wiki))
    )
    if observed is None:
        message = "Missing category observation."
        raise ValueError(message)
    rows, covered = observed
    if not set(names).issubset(covered):
        message = "The project observation does not cover all tags."
        raise ValueError(message)
    return (
        rows
        .filter(
            pl.col("page_id").is_in(page_ids) & pl.col("name").is_in(names)
        )
        .select("page_id", "name")
        .unique()
    )


def query_tags(
    site: BaseSite,
    page_data: pl.DataFrame,
    tags: Iterable[TagSpec],
) -> pl.DataFrame:
    """Attach unique source labels to project metadata rows.

    Args:
        site: Site on which category and template membership is read.
        page_data: Metadata keyed by ``page_id``, with ``talk_page_id``
            when talk-page tags are requested.
        tags: Label, page kind, membership kind, and target-name tuples.

    Returns:
        Original rows with unique string-list ``tags`` in specification
        order. Unmatched rows receive an empty list.
    """
    groups: dict[tuple[str, str], dict[str, str]] = {}
    priority: dict[str, int] = {}
    for label, page_kind, membership, title in tags:
        namespace = (
            Namespace.CATEGORY if membership == "cat" else Namespace.TEMPLATE
        )
        target = pywikibot.Page(site, title, namespace).title(
            with_ns=False,
            underscore=True,
        )
        groups.setdefault((page_kind, membership), {})[target] = label
        priority.setdefault(label, len(priority))
    pieces = []
    for (page_kind, membership), names in groups.items():
        field = "page_id" if page_kind == "main" else "talk_page_id"
        ids = (
            page_data.select(pl.col(field).drop_nulls()).to_series().to_list()
        )
        if not ids:
            continue
        matches = _tag_rows(
            site,
            names,
            ids,
            category=membership == "cat",
        )
        pieces.append(
            matches
            .rename({"page_id": "_source_id"})
            .join(
                page_data.select(
                    pl.col(field).alias("_source_id"),
                    "page_id",
                ).unique(),
                on="_source_id",
            )
            .select(
                "page_id",
                pl.col("name").replace_strict(names).alias("tag"),
            ),
        )
    if not pieces:
        return page_data.with_columns(
            pl.lit([], dtype=pl.List(pl.String)).alias("tags"),
        )
    labels = (
        pl
        .concat(pieces)
        .with_columns(
            pl.col("tag").replace_strict(priority).alias("_priority"),
        )
        .sort("page_id", "_priority")
        .group_by("page_id")
        .agg(
            pl.col("tag").unique(maintain_order=True).alias("tags"),
        )
    )
    return page_data.join(
        labels,
        on="page_id",
        how="left",
        maintain_order="left",
    ).with_columns(
        pl.col("tags").fill_null(pl.lit([], dtype=pl.List(pl.String))),
    )


def historical_revision_counts(
    site: BaseSite,
    heads: Iterable[int],
    start: dt.date,
    stop: dt.date,
) -> pl.DataFrame:
    """Fill missing annual counts at exact saved article heads.

    Args:
        site: Wiki owning the selected revision identifiers.
        heads: Only article heads missing a complete local interval.
        start: Inclusive UTC reporting date.
        stop: Exclusive UTC reporting date.

    Returns:
        Selected owners, exact heads and public revision counts. An
        existing owner can have zero edits. Missing heads are omitted
        so the caller can reject incomplete or reassigned histories.
    """
    schema = {"page_id": pl.Int64, "head": pl.Int64, "revisions": pl.Int64}
    revision = tables.Revision
    target = revision.__table__.alias("target")
    results = [pl.DataFrame(schema=schema)]
    for batch in batched(dict.fromkeys(heads), _BATCH_SIZE, strict=False):
        statement = (
            select(
                target.c.rev_page.label("page_id"),
                target.c.rev_id.label("head"),
                func.count(revision.rev_id).label("revisions"),
            )
            .select_from(target)
            .outerjoin(
                revision,
                and_(
                    target.c.rev_page == revision.rev_page,
                    revision.rev_timestamp >= start.strftime("%Y%m%d000000"),
                    revision.rev_timestamp < stop.strftime("%Y%m%d000000"),
                    tuple_(revision.rev_timestamp, revision.rev_id)
                    <= tuple_(target.c.rev_timestamp, target.c.rev_id),
                ),
            )
            .where(target.c.rev_id.in_(batch))
            .group_by(target.c.rev_page, target.c.rev_id)
        )
        results.append(
            _replica(site.dbName())
            .query(statement, schema_overrides=schema)
            .collect()
        )
    return pl.concat(results)
