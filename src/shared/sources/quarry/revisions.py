"""Select exact source revisions using read-only replica queries."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from functools import cache
from itertools import batched
from typing import TYPE_CHECKING

import polars as pl
import pywikibot
from sqlalchemy import (
    String,
    case,
    cast,
    func,
    literal,
    or_,
    select,
    tuple_,
    union_all,
)

from shared.article_revision import ArticleRevision, public_actor
from shared.sources.quarry import Replica, tables
from shared.sources.quarry.heads import current_heads, title_key

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from pywikibot.site import BaseSite
    from sqlalchemy.sql import ColumnElement, Select

_BATCH_SIZE = 50
_CURRENT_BATCH_SIZE = 500
_VISIBILITY_BATCH_SIZE = 2048
TALK_REVISION_BATCH_SIZE = 2000
ARTICLE_TIMELINE_BATCH_SIZE = 32
ARTICLE_CREATOR_BATCH_SIZE = 256
PROJECT_REVISION_BATCH_SIZE = 50
PROJECT_HISTORY_PAGE_BATCH_SIZE = 64
_MAX_HISTORY = 5000
_MAX_ARTICLE_HISTORY = 50_000
_MAX_ARTICLE_EDITORS = 100_000
_MAX_DATED_SOURCES = 100_000
_TIMESTAMP_WIDTH = 14
_REVISION_WIDTH = 20
_SIZE_WIDTH = 10
_HIDDEN_TEXT = 1
_HIDDEN_COMMENT = 2
_HIDDEN_USER = 4
_DAILY_COLUMNS = {
    "page_id": pl.Int64,
    "day": pl.String,
    "edits": pl.Int64,
    "first_edit": pl.String,
    "last_edit": pl.String,
}
_SCHEMA = {
    "page_id": pl.Int64,
    "namespace": pl.Int64,
    "title": pl.String,
    "revision_id": pl.Int64,
    "timestamp": pl.String,
    "parent_id": pl.Int64,
    "hidden": pl.Int64,
}


@dataclass(frozen=True, slots=True)
class RevisionWindow:
    """Bound a single page's history at an inclusive UTC upper time."""

    page_id: int
    end: dt.datetime
    start: dt.datetime | None = None


@dataclass(frozen=True, slots=True)
class PageRevision:
    """Carry public replica metadata for a candidate source revision."""

    page_id: int
    revision_id: int
    parent_id: int | None
    timestamp: dt.datetime
    size: int | None
    text_visible: bool
    author: str | None
    comment: str | None = None


@dataclass(frozen=True, slots=True)
class ProjectRevisionObservation:
    """Identify a project revision and its public replica visibility.

    The timestamp retains the replica's sortable UTC representation.
    The title retains its database spelling without a namespace prefix.
    """

    page_id: int
    namespace: int
    title: str
    revision_id: int
    timestamp: str
    hidden_fields: frozenset[str]
    source_bytes: int | None
    parent_id: int | None


def _window_selection(window: RevisionWindow, limit: int) -> Select:
    """Select a page's bounded tail using its page/timestamp index.

    Returns:
        An unexecuted selection, with each time range limited before
        joining.
    """
    revision = tables.Revision
    statement = select(
        revision.rev_page.label("page_id"),
        revision.rev_id.label("revision_id"),
        revision.rev_parent_id.label("parent_id"),
        revision.rev_timestamp.label("timestamp"),
        revision.rev_deleted.label("hidden"),
        revision.rev_len.label("size"),
        revision.rev_actor.label("actor_id"),
    ).where(
        revision.rev_page == window.page_id,
        revision.rev_timestamp
        <= window.end.astimezone(dt.UTC).strftime("%Y%m%d%H%M%S"),
    )
    if window.start is not None:
        statement = statement.where(
            revision.rev_timestamp
            >= window.start.astimezone(dt.UTC).strftime("%Y%m%d%H%M%S"),
        )
    return statement.order_by(
        revision.rev_timestamp.desc(),
        revision.rev_id.desc(),
    ).limit(limit)


def _window_edits(
    batch: tuple[RevisionWindow, ...],
    limit: int,
) -> Select:
    """Join public authors after limiting each time range.

    Returns:
        A selection with source visibility applied before decoding.
    """
    selections = []
    for index, window in enumerate(batch):
        tail = _window_selection(window, limit).subquery()
        selections.append(select(*tail.c, literal(index).label("window")))
    selected = union_all(*selections).subquery()
    source = selected.c
    actor = tables.Actor
    return (
        select(
            source.window,
            source.page_id,
            source.revision_id,
            source.parent_id,
            source.timestamp,
            source.size,
            (source.hidden.bitwise_and(_HIDDEN_TEXT) == 0).label(
                "text_visible"
            ),
            actor.actor_name.label("author"),
        )
        .select_from(selected)
        .outerjoin(
            actor,
            (source.actor_id == actor.actor_id)
            & (source.hidden.bitwise_and(_HIDDEN_USER) == 0),
        )
        .order_by(
            source.window, source.timestamp.desc(), source.revision_id.desc()
        )
    )


def bounded_page_revisions(
    site: BaseSite,
    windows: Iterable[RevisionWindow],
    *,
    limit: int,
) -> dict[RevisionWindow, list[PageRevision]]:
    """Read recent public metadata within each selected page time range.

    Args:
        site: Wiki whose replica supplies the revision metadata.
        windows: Bounded, optionally overlapping page-specific time
        ranges.
        limit: Maximum number of metadata rows per range, newest first.

    Returns:
        Exact metadata keyed by the requested ranges, including empty
        ones.
    """
    result: dict[RevisionWindow, list[PageRevision]] = {
        window: [] for window in windows
    }
    for batch in batched(result, _BATCH_SIZE, strict=False):
        rows = (
            _replica(site.dbName())
            .query(
                _window_edits(batch, limit),
                schema_overrides={
                    "window": pl.Int64,
                    "page_id": pl.Int64,
                    "revision_id": pl.Int64,
                    "parent_id": pl.Int64,
                    "timestamp": pl.String,
                    "size": pl.Int64,
                    "text_visible": pl.Boolean,
                    "author": pl.String,
                },
            )
            .collect()
            .with_columns(
                public_actor("author"),
                pl.col("timestamp").str.to_datetime(
                    "%Y%m%d%H%M%S",
                    time_zone="UTC",
                ),
            )
        )
        for row in rows.iter_rows(named=True):
            window = batch[row.pop("window")]
            result[window].append(PageRevision(**row))
    return result


def _timeline_selection(heads: Mapping[int, tuple[int, int, int]]) -> Select:
    """Summarize edits and exact public size samples for bounded heads.

    The optional prior head must still belong to the page to reuse its
    history. The head time includes backdated imports even when their
    IDs exceed the target's ID. The high-water mark excludes those rows
    from later deltas. Reconciliation and rollback read complete pages.

    Returns:
        The unexecuted bounded selection with nullable size keys.
    """
    selections = [
        select(
            literal(page_id).label("page_id"),
            literal(head).label("head"),
            literal(previous).label("previous"),
            literal(watermark).label("watermark"),
        )
        for page_id, (head, previous, watermark) in heads.items()
    ]
    selected = (
        union_all(*selections) if len(selections) > 1 else selections[0]
    ).subquery()
    revision = tables.Revision
    prior = revision.__table__.alias("prior")
    target = revision.__table__.alias("target")
    page = tables.Page
    # Fixed-width keys keep timestamp and same-second revision ID order
    # and carry the measured length without a second scan or join.
    size_key = case(
        (
            (revision.rev_deleted.bitwise_and(_HIDDEN_TEXT) == 0)
            & revision.rev_len.is_not(None),
            func.concat(
                cast(revision.rev_timestamp, String),
                func.lpad(revision.rev_id, _REVISION_WIDTH, "0"),
                func.lpad(revision.rev_len, _SIZE_WIDTH, "0"),
            ),
        ),
    )
    day = cast(func.substr(revision.rev_timestamp, 1, 8), String)
    return (
        select(
            revision.rev_page.label("page_id"),
            day.label("day"),
            func.count().label("edits"),
            func.min(revision.rev_timestamp).label("first_edit"),
            func.max(revision.rev_timestamp).label("last_edit"),
            selected.c.head,
            func.coalesce(prior.c.rev_id, 0).label("after"),
            func.max(revision.rev_id).label("maximum_id"),
            func.min(size_key).label("first_size"),
            func.max(size_key).label("size"),
        )
        .select_from(revision)
        .join(selected, selected.c.page_id == revision.rev_page)
        .join(page, page.page_id == selected.c.page_id)
        .join(
            target,
            (target.c.rev_id == selected.c.head)
            & (target.c.rev_page == selected.c.page_id),
        )
        .outerjoin(
            prior,
            (prior.c.rev_id == selected.c.previous)
            & (prior.c.rev_page == selected.c.page_id)
            & (selected.c.watermark < selected.c.head)
            & (prior.c.rev_timestamp <= target.c.rev_timestamp),
        )
        .where(
            revision.rev_page.in_(tuple(heads)),
            tuple_(revision.rev_timestamp, revision.rev_id)
            <= tuple_(target.c.rev_timestamp, target.c.rev_id),
            or_(
                prior.c.rev_id.is_(None),
                revision.rev_id > selected.c.watermark,
            ),
            or_(
                selected.c.previous < selected.c.head,
                page.page_latest == selected.c.head,
            ),
            page.page_namespace == 0,
            page.page_is_redirect == 0,
        )
        .group_by(revision.rev_page, day, selected.c.head, prior.c.rev_id)
        .order_by(revision.rev_page, day)
        .limit(_MAX_ARTICLE_HISTORY + 1)
    )


def article_revision_years(
    site: BaseSite,
    heads: Mapping[int, tuple[int, int, int]],
) -> pl.DataFrame:
    """Read annual article revisions through specified article heads.

    Args:
        site: Wiki owning the article revisions.
        heads: Target ID, previous head and largest included revision
            ID per article. Two zeroes request a full history.

    Returns:
        Daily and annual counts, UTC timestamps and nullable first
        and last measurable sizes. Omit a missing head or a page cut
        short by the day limit. A zero anchor indicates a full scan.

    Raises:
        ValueError: Batch limits or selected revision IDs are invalid.
    """
    if not 1 <= len(heads) <= ARTICLE_TIMELINE_BATCH_SIZE or any(
        page_id <= 0
        or head <= 0
        or not 0 <= previous <= watermark
        or (previous == 0) != (watermark == 0)
        for page_id, (head, previous, watermark) in heads.items()
    ):
        message = "Article timeline reads require bounded, valid heads."
        raise ValueError(message)
    days = (
        _replica(site.dbName())
        .query(
            _timeline_selection(heads),
            schema_overrides={
                **_DAILY_COLUMNS,
                "head": pl.Int64,
                "after": pl.Int64,
                "maximum_id": pl.Int64,
                "first_size": pl.String,
                "size": pl.String,
            },
        )
        .collect()
    )
    if days.height > _MAX_ARTICLE_HISTORY:
        # One more row proves the preceding page IDs are complete.
        # The last page stays due with its old cursor.
        days = days.filter(pl.col("page_id") != days["page_id"][-1])
    return (
        days
        .with_columns(pl.col("day").str.to_date("%Y%m%d"))
        .group_by(
            "page_id",
            pl.col("day").dt.year().alias("year"),
            "head",
            "after",
            maintain_order=True,
        )
        .agg(
            pl.col("edits").sum(),
            pl.struct("day", pl.col("edits").cast(pl.UInt32)).alias("days"),
            pl.col("first_edit", "first_size").min(),
            pl.col("last_edit", "size", "maximum_id").max(),
        )
        .with_columns(
            pl.col("maximum_id").max().over("page_id"),
            pl.col("first_edit", "last_edit").str.to_datetime(
                "%Y%m%d%H%M%S",
                time_zone="UTC",
            ),
            *(
                expression
                for name in ("first_size", "size")
                for expression in (
                    pl
                    .col(name)
                    .str.slice(0, _TIMESTAMP_WIDTH)
                    .str.to_datetime("%Y%m%d%H%M%S", time_zone="UTC")
                    .alias(name + "_at"),
                    pl
                    .col(name)
                    .str.slice(_TIMESTAMP_WIDTH, _REVISION_WIDTH)
                    .cast(pl.Int64)
                    .alias(name + "_revision"),
                    pl
                    .col(name)
                    .str.slice(_TIMESTAMP_WIDTH + _REVISION_WIDTH, _SIZE_WIDTH)
                    .cast(pl.Int64)
                    .alias(name + "_bytes"),
                )
            ),
        )
        .drop("first_size", "size")
    )


@cache
def _replica(database: str) -> Replica:
    """Reuse inert connection settings for each wiki.

    Returns:
        The requested read-only replica adapter.
    """
    return Replica(database)


def _article_history_selection(
    heads: Mapping[int, int],
    *columns: ColumnElement,
    public_text_only: bool = False,
) -> Select:
    """Bind each history to its exact page and revision.

    Returns:
        A selection through each target timestamp and revision ID.
    """
    revision = tables.Revision
    head = revision.__table__.alias("head")
    hidden = _HIDDEN_USER | _HIDDEN_TEXT if public_text_only else _HIDDEN_USER
    return (
        select(*columns)
        .select_from(head)
        .join(
            revision,
            (revision.rev_page == head.c.rev_page)
            & (
                tuple_(revision.rev_timestamp, revision.rev_id)
                <= tuple_(head.c.rev_timestamp, head.c.rev_id)
            ),
        )
        .outerjoin(
            tables.Actor,
            (revision.rev_actor == tables.Actor.actor_id)
            & (revision.rev_deleted.bitwise_and(hidden) == 0),
        )
        .where(tuple_(head.c.rev_page, head.c.rev_id).in_(list(heads.items())))
        .add_columns(head.c.rev_id.label("head"))
    )


def article_revision_editors(
    site: BaseSite,
    heads: Mapping[int, int],
    *,
    include_edit_counts: bool = False,
) -> pl.DataFrame:
    """Read public editor names through the selected heads.

    Returns:
        Page and revision IDs with a list of public editor names and
        optional parallel counts of revisions with public text. An
        absent target yields no row.

    Raises:
        ValueError: The requested batch or its results exceed bounds.
    """
    if not 1 <= len(heads) <= ARTICLE_TIMELINE_BATCH_SIZE or any(
        min(page_id, head) <= 0 for page_id, head in heads.items()
    ):
        message = "Editor history requires a bounded batch of exact heads."
        raise ValueError(message)
    revision = tables.Revision
    actor = tables.Actor.actor_name
    statement = _article_history_selection(
        heads,
        revision.rev_page.label("page_id"),
        actor.label("name"),
        public_text_only=include_edit_counts,
    )
    schema = {"page_id": pl.Int64, "head": pl.Int64, "name": pl.String}
    aggregates = [pl.col("name").drop_nulls().alias("public_editors")]
    if include_edit_counts:
        statement = statement.add_columns(
            func.count(revision.rev_id).label("count"),
        ).group_by(revision.rev_page, statement.selected_columns.head, actor)
        schema["count"] = pl.UInt32
        aggregates.append(
            pl
            .col("count")
            .filter(pl.col("name").is_not_null())
            .alias("edit_counts")
        )
    else:
        statement = statement.distinct()
    rows = (
        _replica(site.dbName())
        .query(
            statement.limit(_MAX_ARTICLE_EDITORS + 1),
            schema_overrides=schema,
        )
        .collect()
    )
    if rows.height > _MAX_ARTICLE_EDITORS:
        message = "Public editor history exceeds its batch bound."
        raise ValueError(message)
    return (
        rows
        .rename({"head": "revision_id"})
        .with_columns(public_actor("name"))
        .sort("name")
        .group_by("page_id", "revision_id")
        .agg(aggregates)
        .sort("page_id")
    )


def article_revision_creators(
    site: BaseSite,
    heads: Mapping[int, int],
    *,
    include_created_at: bool = False,
) -> pl.DataFrame:
    """Read the public creator of each exact article head.

    Returns:
        Exact page and head IDs with a nullable first-revision author.
        Only a surviving root revision with a public author can supply
        a name. A missing target revision yields no row.

    Raises:
        ValueError: Requested identities or the batch size are invalid.
    """
    if not 1 <= len(heads) <= ARTICLE_CREATOR_BATCH_SIZE or any(
        type(value) is not int or value <= 0
        for pair in heads.items()
        for value in pair
    ):
        message = "Article creators require a bounded batch of exact heads."
        raise ValueError(message)
    revision, actor = tables.Revision, tables.Actor
    head = revision.__table__.alias("head")
    first = (
        select(revision.rev_id)
        .where(revision.rev_page == head.c.rev_page)
        .order_by(revision.rev_timestamp, revision.rev_id)
        .limit(1)
        .correlate(head)
        .scalar_subquery()
    )
    statement = (
        select(
            head.c.rev_page.label("page_id"),
            head.c.rev_id.label("revision_id"),
            actor.actor_name.label("creator"),
            revision.rev_timestamp.label("created_at"),
        )
        .select_from(head)
        .join(revision, revision.rev_id == first)
        .outerjoin(
            actor,
            (revision.rev_actor == actor.actor_id)
            & (revision.rev_parent_id == 0)
            & (revision.rev_deleted.bitwise_and(_HIDDEN_USER) == 0),
        )
        .where(tuple_(head.c.rev_page, head.c.rev_id).in_(list(heads.items())))
        .order_by(head.c.rev_page)
    )
    rows = (
        _replica(site.dbName())
        .query(
            statement,
            schema_overrides={
                "page_id": pl.Int64,
                "revision_id": pl.Int64,
                "creator": pl.String,
                "created_at": pl.String,
            },
        )
        .collect()
    )
    rows = rows.with_columns(public_actor("creator"))
    if include_created_at:
        return rows.with_columns(
            pl.col("created_at").str.to_datetime(
                "%Y%m%d%H%M%S", time_zone="UTC"
            ),
        )
    return rows.drop("created_at")


class ArticleHistoryLimitError(ValueError):
    """The selected exact histories exceeded the safe row count."""


def article_histories(
    site: BaseSite,
    heads: Mapping[int, int],
    *,
    anchor: ArticleRevision | None = None,
) -> dict[int, list[ArticleRevision]]:
    """Read a bounded group of exact histories or a single suffix.

    Include the anchor so callers can detect a changed prefix. Exclude
    free-text comments from attribution inputs and retained history.

    Returns:
        Histories in timestamp and revid order, keyed by page ID.
        Missing targets remain absent.

    Raises:
        ValueError: A requested batch is invalid.
        ArticleHistoryLimitError: The resulting histories are too large.
    """
    if (
        not 1 <= len(heads) <= ARTICLE_TIMELINE_BATCH_SIZE
        or any(min(pair) <= 0 for pair in heads.items())
        or (anchor is not None and len(heads) != 1)
    ):
        message = "Article history requires a bounded batch of exact heads."
        raise ValueError(message)
    revision, actor = tables.Revision, tables.Actor
    statement = _article_history_selection(
        heads,
        revision.rev_page.label("page_id"),
        revision.rev_id.label("revision_id"),
        revision.rev_parent_id.label("parent_id"),
        revision.rev_timestamp.label("timestamp"),
        (revision.rev_deleted.bitwise_and(_HIDDEN_TEXT) == 0).label(
            "text_visible"
        ),
        case((
            revision.rev_deleted.bitwise_and(_HIDDEN_TEXT) == 0,
            revision.rev_len,
        )).label("source_bytes"),
        actor.actor_user.label("user_id"),
        actor.actor_name.label("user"),
        (revision.rev_minor_edit != 0).label("minor"),
        (revision.rev_deleted.bitwise_and(_HIDDEN_USER) != 0).label(
            "user_hidden"
        ),
    )
    if anchor is not None:
        stamp = anchor.timestamp.strftime("%Y%m%d%H%M%S")
        statement = statement.where(
            (revision.rev_timestamp > stamp)
            | (
                (revision.rev_timestamp == stamp)
                & (revision.rev_id >= anchor.revision_id)
            )
        )
    rows = (
        _replica(site.dbName())
        .query(
            statement.order_by(
                revision.rev_page, revision.rev_timestamp, revision.rev_id
            ).limit(_MAX_ARTICLE_HISTORY + 1),
            schema_overrides={
                "page_id": pl.Int64,
                "revision_id": pl.Int64,
                "parent_id": pl.Int64,
                "timestamp": pl.String,
                "text_visible": pl.Boolean,
                "user_id": pl.Int64,
                "user": pl.String,
                "minor": pl.Boolean,
                "source_bytes": pl.Int64,
                "user_hidden": pl.Boolean,
                "head": pl.Int64,
            },
        )
        .collect()
    )
    if rows.height > _MAX_ARTICLE_HISTORY:
        message = "Article revision history exceeds the batch limit."
        raise ArticleHistoryLimitError(message)
    output: dict[int, list[ArticleRevision]] = {}
    for row in (
        rows
        .drop("head")
        .with_columns(
            pl.col("timestamp").str.to_datetime(
                "%Y%m%d%H%M%S", time_zone="UTC"
            )
        )
        .iter_rows(named=True)
    ):
        page_id = row.pop("page_id")
        output.setdefault(page_id, []).append(
            ArticleRevision(**row, comment=None),
        )
    return output


def article_replay_history(
    site: BaseSite,
    page_id: int,
    revision_id: int,
    *,
    anchor: ArticleRevision | None = None,
) -> list[ArticleRevision]:
    """Read ordered public history metadata through an exact revision.

    Returns:
        Chronological revision metadata, with suppressed fields omitted.

    Raises:
        ValueError: The exact revision history is missing or too large.
    """
    history = article_histories(
        site, {page_id: revision_id}, anchor=anchor
    ).get(page_id)
    if not history or history[-1].revision_id != revision_id:
        message = "The exact article revision history is missing."
        raise ValueError(message)
    return history


def _selection() -> Select:
    """Select revision ownership and visibility without source bodies.

    Returns:
        An unexecuted indexed revision/page join.
    """
    page, revision = tables.Page, tables.Revision
    return (
        select(
            page.page_id,
            page.page_namespace.label("namespace"),
            page.page_title.label("title"),
            revision.rev_id.label("revision_id"),
            revision.rev_timestamp.label("timestamp"),
            revision.rev_parent_id.label("parent_id"),
            revision.rev_deleted.label("hidden"),
        )
        .select_from(revision)
        .join(page, page.page_id == revision.rev_page)
    )


def _database_title(site: BaseSite, namespace: int, key: str) -> str:
    """Restore a canonical title from the two Replica fields.

    Returns:
        The localized namespace and title. An alias such as PJ inside
        a module name is literal, even at the start of the key.
    """
    title = key.replace("_", " ")
    return f"{site.namespace(namespace)}:{title}" if namespace else title


def _read(
    site: BaseSite,
    statement: Select,
    *,
    current: bool = False,
) -> list[dict]:
    """Decode metadata and canonical titles from a bounded query.

    Returns:
        Rows retaining hidden revisions without exposing their text.
    """
    schema = {**_SCHEMA, "redirect": pl.Int64} if current else _SCHEMA
    rows = (
        _replica(site.dbName())
        .query(statement, schema_overrides=schema)
        .collect()
        .to_dicts()
    )
    for row in rows:
        row["title"] = _database_title(site, row["namespace"], row["title"])
        if not current:
            del row["namespace"]
        row["timestamp"] = dt.datetime.strptime(
            row["timestamp"],
            "%Y%m%d%H%M%S",
        ).replace(tzinfo=dt.UTC)
        row["text_visible"] = not bool(row.pop("hidden") & 1)
    return rows


def _current_selection() -> Select:
    """Build a query for current revision metadata and page status.

    Returns:
        An unexecuted join requiring each page's latest revision.
    """
    page = tables.Page
    return (
        _selection()
        .add_columns(page.page_is_redirect.label("redirect"))
        .where(tables.Revision.rev_id == page.page_latest)
    )


def _pinned(
    site: BaseSite, column: str, keys: Iterable, *, current: bool = True
) -> list[dict]:
    """Normalize pinned metadata to the ordinary source row shape.

    Returns:
        Fresh records from the selected base, including restrictions.
    """
    heads = current_heads(site)
    if heads is None:
        return []
    columns = [
        "page_id",
        "revision_id",
        "timestamp",
        "parent_id",
        "text_visible",
    ]
    if current:
        columns.extend(("namespace", "redirect"))
    result = []
    for row in heads.select(column, keys).iter_rows(named=True):
        item = {name: row[name] for name in columns}
        item["title"] = _database_title(site, row["namespace"], row["title"])
        result.append(item)
    return result


def current_page_revisions(
    site: BaseSite,
    page_ids: Iterable[int],
) -> dict[int, dict]:
    """Read current revision metadata and status by exact page ID.

    Returns:
        Rows keyed by existing page ID, including hidden revisions.
    """
    requested = dict.fromkeys(page_ids)
    result = {
        row["page_id"]: row for row in _pinned(site, "page_id", requested)
    }
    missing = (key for key in requested if key not in result)
    for batch in batched(missing, _CURRENT_BATCH_SIZE, strict=False):
        rows = _read(
            site,
            _current_selection().where(tables.Page.page_id.in_(batch)),
            current=True,
        )
        result.update({row["page_id"]: row for row in rows})
    return result


def dated_archive_revisions(
    site: BaseSite, roots: Iterable[str]
) -> dict[str, dict]:
    """Select dated archive candidates for a missing inventory.

    Match digit-prefixed subpages with indexed namespace/title ranges.
    The caller verifies local date formats and completed UTC days.

    Returns:
        Exact revision metadata with visibility keyed by source title.

    Raises:
        ValueError: The selection exceeds its acquisition bound.
    """
    page = tables.Page
    ranges = []
    for root in dict.fromkeys(roots):
        namespace, prefix = title_key(pywikibot.Page(site, root))
        ranges.append(
            (page.page_namespace == namespace)
            & (page.page_title >= prefix + "0")
            & (page.page_title < prefix + ":")
        )
    if not ranges:
        return {}
    rows = _read(
        site,
        _current_selection().where(or_(*ranges)).limit(_MAX_DATED_SOURCES + 1),
        current=True,
    )
    if len(rows) > _MAX_DATED_SOURCES:
        message = "Dated archive selection exceeds its inventory bound."
        raise ValueError(message)
    return {row["title"]: row for row in rows}


def current_title_revisions(
    site: BaseSite,
    titles: Iterable[str],
) -> dict[str, dict]:
    """Read current revision metadata and status by title.

    Returns:
        Rows keyed by requested title, with the canonical title and
        visibility of its latest revision. Redirects keep their own ID.
    """
    page = tables.Page
    result = {}
    heads = current_heads(site)
    batches = batched(dict.fromkeys(titles), _CURRENT_BATCH_SIZE, strict=False)
    for batch in batches:
        pages = {title: pywikibot.Page(site, title) for title in batch}
        keys = {title: title_key(item) for title, item in pages.items()}
        current = {
            row["title"]: row for row in _pinned(site, "key", keys.values())
        }
        missing = {
            key
            for title, key in keys.items()
            if pages[title].title(with_section=False) not in current
            and (heads is None or key not in heads.monitored)
        }
        if missing:
            rows = _read(
                site,
                _current_selection().where(
                    tuple_(page.page_namespace, page.page_title).in_(missing)
                ),
                current=True,
            )
            current.update({row["title"]: row for row in rows})
        for title, item in pages.items():
            canonical = item.title(with_section=False)
            if canonical in current:
                result[title] = current[canonical]
    return result


def revision_metadata(
    site: BaseSite,
    identifiers: Iterable[int],
) -> dict[int, dict]:
    """Read revision ownership and visibility in bounded batches.

    Returns:
        Available replica rows keyed by revision ID. Missing rows do not
        authorize reusing cached text.
    """
    requested = dict.fromkeys(identifiers)
    result = {
        row["revision_id"]: row
        for row in _pinned(site, "revision_id", requested, current=False)
    }
    missing = (key for key in requested if key not in result)
    for batch in batched(missing, _BATCH_SIZE, strict=False):
        rows = _read(
            site,
            _selection().where(tables.Revision.rev_id.in_(batch)),
        )
        result.update({row["revision_id"]: row for row in rows})
    return result


def revision_text_visibility(
    site: BaseSite,
    identifiers: Iterable[int],
) -> pl.DataFrame:
    """Read lightweight exact owner and visibility observations.

    Returns:
        Rows for known revision IDs. An omitted ID has unknown coverage
        and requires a fresh API result before clearing its cached data.
    """
    revision = tables.Revision
    schema = {
        "page_id": pl.Int64,
        "revision_id": pl.Int64,
        "text_visible": pl.Boolean,
    }
    statement = select(
        revision.rev_page.label("page_id"),
        revision.rev_id.label("revision_id"),
        (revision.rev_deleted.bitwise_and(_HIDDEN_TEXT) == 0).label(
            "text_visible",
        ),
    )
    requested = dict.fromkeys(identifiers)
    heads = current_heads(site)
    known = (
        heads.select("revision_id", requested).select(list(schema))
        if heads is not None
        else pl.DataFrame(schema=schema)
    )
    for key in known["revision_id"]:
        del requested[key]
    return pl.concat([
        known,
        *(
            _replica(site.dbName())
            .query(
                statement.where(revision.rev_id.in_(batch)),
                schema_overrides=schema,
            )
            .collect()
            for batch in batched(
                requested,
                _VISIBILITY_BATCH_SIZE,
                strict=False,
            )
        ),
    ])


def _project_revision_rows(
    site: BaseSite,
    statement: Select,
) -> list[ProjectRevisionObservation]:
    """Decode bounded observations without fetching source bodies.

    Returns:
        Exact identities with text, editor and comment masks.
    """
    rows = (
        _replica(site.dbName())
        .query(
            statement.add_columns(tables.Revision.rev_len.label("size")),
            schema_overrides={**_SCHEMA, "size": pl.Int64},
        )
        .collect()
        .iter_rows(named=True)
    )
    return [_project_observation(row) for row in rows]


def _project_observation(row: dict) -> ProjectRevisionObservation:
    """Decode the same masks from pinned and historical source rows.

    Returns:
        A scoped archive observation with the source timestamp.
    """
    stamp = row["timestamp"]
    return ProjectRevisionObservation(
        row["page_id"],
        row["namespace"],
        row["title"],
        row["revision_id"],
        stamp.strftime("%Y%m%d%H%M%S")
        if isinstance(stamp, dt.datetime)
        else stamp,
        frozenset(
            field
            for field, bit in (
                ("text", _HIDDEN_TEXT),
                ("comment", _HIDDEN_COMMENT),
                ("user", _HIDDEN_USER),
            )
            if row["hidden"] is None or row["hidden"] & bit
        ),
        row["size"],
        row["parent_id"],
    )


def project_revision_history(
    site: BaseSite,
    page_ids: list[int],
    *,
    after: tuple[str, int] | None = None,
) -> list[ProjectRevisionObservation]:
    """Enumerate a bounded history slice for sorted, scoped page IDs.

    Args:
        site: Wiki whose replica owns the selected revisions.
        page_ids: An ordered, unique slice of positive page IDs.
        after: Exclusive timestamp and revision key on the first page.

    Returns:
        Replica rows sorted by page ID, timestamp and revision ID.

    Raises:
        ValueError: The scoped page batch or keyset cursor is invalid.
    """
    if (
        not 0 < len(page_ids) <= PROJECT_HISTORY_PAGE_BATCH_SIZE
        or any(type(value) is not int or value <= 0 for value in page_ids)
        or page_ids != sorted(set(page_ids))
    ):
        message = "Project history requires a bounded ordered page batch."
        raise ValueError(message)
    revision = tables.Revision
    statement = _selection().where(revision.rev_page.in_(page_ids))
    if after is not None:
        timestamp, identifier = after
        if (
            len(timestamp) != _TIMESTAMP_WIDTH
            or not timestamp.isascii()
            or not timestamp.isdigit()
            or type(identifier) is not int
            or identifier <= 0
        ):
            message = "Project history requires a valid replica cursor."
            raise ValueError(message)
        statement = statement.where(
            (revision.rev_page > page_ids[0])
            | (revision.rev_timestamp > timestamp)
            | (
                (revision.rev_timestamp == timestamp)
                & (revision.rev_id > identifier)
            ),
        )
    return _project_revision_rows(
        site,
        statement.order_by(
            revision.rev_page,
            revision.rev_timestamp,
            revision.rev_id,
        ).limit(PROJECT_REVISION_BATCH_SIZE),
    )


def project_revision_observations(
    site: BaseSite,
    revision_ids: Iterable[int],
) -> dict[int, ProjectRevisionObservation]:
    """Look up current ownership and visibility for exact known IDs.

    Returns:
        Rows keyed by revision ID. Absence requires source confirmation
        before it can retire an existing record.

    Raises:
        ValueError: The requested exact revision batch is invalid.
    """
    identifiers = tuple(dict.fromkeys(revision_ids))
    if len(identifiers) > PROJECT_REVISION_BATCH_SIZE or any(
        type(value) is not int or value <= 0 for value in identifiers
    ):
        message = "The project revision observation batch is invalid."
        raise ValueError(message)
    result = {}
    heads = current_heads(site)
    if heads is not None:
        result = {
            row["revision_id"]: _project_observation(row)
            for row in heads.select("revision_id", identifiers).iter_rows(
                named=True
            )
        }
    missing = [key for key in identifiers if key not in result]
    if missing:
        rows = _project_revision_rows(
            site,
            _selection().where(tables.Revision.rev_id.in_(missing)),
        )
        result.update({row.revision_id: row for row in rows})
    return result


def source_revision(
    site: BaseSite,
    title: str,
    *,
    at: dt.datetime | None = None,
) -> dict | None:
    """Select current or historical metadata for an exact title.

    Returns:
        Latest metadata, including hidden status, or none for no match.
        Historical cutoffs are inclusive; redirects are not followed.
    """
    if at is None:
        row = current_title_revisions(site, [title]).get(title)
        if row is not None:
            del row["namespace"], row["redirect"]
        return row
    page = pywikibot.Page(site, title)
    statement = (
        _selection()
        .where(
            tables.Page.page_namespace == int(page.namespace()),
            tables.Page.page_title
            == page.title(with_ns=False).replace(" ", "_"),
            tables.Revision.rev_timestamp
            <= at.astimezone(dt.UTC).strftime("%Y%m%d%H%M%S"),
        )
        .order_by(
            tables.Revision.rev_timestamp.desc(),
            tables.Revision.rev_id.desc(),
        )
    )
    rows = _read(site, statement.limit(1))
    return rows[0] if rows else None


def source_revisions_at(
    site: BaseSite,
    windows: Iterable[tuple[str, dt.datetime]],
) -> dict[tuple[str, dt.datetime], dict]:
    """Find the last visible or restricted edit before each UTC cutoff.

    Keep the latest revision when it was already current at the cutoff.
    Resolve earlier snapshots with indexed per-title ranges in bounded
    statements. A missing title or range has no result.

    Returns:
        Exact revision metadata keyed by title and exclusive cutoff.
    """
    heads = current_heads(site)
    requests = dict.fromkeys(windows)
    pages = {title: pywikibot.Page(site, title) for title, _ in requests}
    keys = {title: title_key(page) for title, page in pages.items()}
    latest = {
        row["title"]: row
        for row in _pinned(site, "key", keys.values(), current=False)
    }
    result = {}
    missing = []
    for title, cutoff in requests:
        head = latest.get(pages[title].title(with_section=False))
        if head is not None and head["timestamp"] < cutoff:
            result[title, cutoff] = head
        elif head or heads is None or keys[title] not in heads.monitored:
            missing.append((title, cutoff))
    for batch in batched(missing, _BATCH_SIZE, strict=False):
        queries = []
        for index, (title, cutoff) in enumerate(batch):
            namespace, name = keys[title]
            end = cutoff.astimezone(dt.UTC) - dt.timedelta(microseconds=1)
            revision = tables.Revision
            last = (
                _selection()
                .where(
                    tables.Page.page_namespace == namespace,
                    tables.Page.page_title == name,
                    revision.rev_timestamp <= end.strftime("%Y%m%d%H%M%S"),
                )
                .order_by(
                    revision.rev_timestamp.desc(), revision.rev_id.desc()
                )
                .limit(1)
                .subquery()
            )
            queries.append(select(*last.c, literal(index).label("window_id")))
        for row in _read(site, select(union_all(*queries).subquery())):
            result[batch[row.pop("window_id")]] = row
    return result


def source_history(
    site: BaseSite,
    title: str,
    start: dt.datetime,
    end: dt.datetime,
) -> list[dict]:
    """Read a half-open revision interval and its carried-in state.

    Returns:
        Chronological metadata without downloading any source text.

    Raises:
        ValueError: The requested history exceeds its bounded contract.
    """
    previous = source_revision(site, title, at=start - dt.timedelta(seconds=1))
    page = pywikibot.Page(site, title)
    rows = _read(
        site,
        _selection()
        .where(
            tables.Page.page_namespace == int(page.namespace()),
            tables.Page.page_title
            == page.title(with_ns=False).replace(" ", "_"),
            tables.Revision.rev_timestamp >= start.strftime("%Y%m%d%H%M%S"),
            tables.Revision.rev_timestamp < end.strftime("%Y%m%d%H%M%S"),
        )
        .order_by(
            tables.Revision.rev_timestamp,
            tables.Revision.rev_id,
        )
        .limit(_MAX_HISTORY + 1),
    )
    if len(rows) > _MAX_HISTORY:
        message = "Source history exceeds its bounded revision interval."
        raise ValueError(message)
    return ([previous] if previous else []) + rows


def talk_revision_ids(
    site: BaseSite,
    page_ids: list[int],
    *,
    after: int,
    limit: int,
) -> list[tuple[int, int]]:
    """Read talk revision IDs after the first page's cursor.

    Returns:
        Page and revision pairs in ascending order, including IDs with
        hidden text. Missing pages and subject pages yield no rows.

    Raises:
        ValueError: The page, cursor or query limit is invalid.
    """  # ruff: ignore[docstring-extraneous-exception] - Selection validates arguments.
    return _talk_revision_pairs(site, _talk_selection(page_ids, after, limit))


def _talk_selection(page_ids: list[int], after: int, limit: int) -> Select:
    """Prepare one ordered slice of the selected talk-page histories.

    Returns:
        A replica query starting after the first page's cursor.

    Raises:
        ValueError: The page, cursor or query limit is invalid.
    """
    if not page_ids or after < 0 or not 0 < limit <= TALK_REVISION_BATCH_SIZE:
        message = "Talk revision batches require pages, a cursor and a limit."
        raise ValueError(message)
    revision, page = tables.Revision, tables.Page
    return (
        select(
            revision.rev_page.label("page_id"),
            revision.rev_id.label("revision_id"),
        )
        .join(page, page.page_id == revision.rev_page)
        .where(
            revision.rev_page.in_(page_ids),
            page.page_namespace % 2 == 1,
            (revision.rev_page > page_ids[0]) | (revision.rev_id > after),
        )
        .order_by(revision.rev_page, revision.rev_id)
        .limit(limit)
    )


def talk_revision_inventory(
    site: BaseSite,
    page_ids: list[int],
    *,
    after: int,
    limit: int,
) -> pl.DataFrame:
    """Read exact talk revision IDs and text visibility from replicas.

    Returns:
        Sorted page/revision pairs with their current text visibility.
        Parent links and the page head distinguish append-only history.
    """
    statement = _talk_selection(page_ids, after, limit).add_columns(
        (tables.Revision.rev_deleted.bitwise_and(_HIDDEN_TEXT) == 0).label(
            "text_visible",
        ),
        tables.Revision.rev_parent_id.label("parent_id"),
        tables.Page.page_latest.label("talk_head"),
    )
    return (
        _replica(site.dbName())
        .query(
            statement,
            schema_overrides={
                "page_id": pl.Int64,
                "revision_id": pl.Int64,
                "text_visible": pl.Boolean,
                "parent_id": pl.Int64,
                "talk_head": pl.Int64,
            },
        )
        .collect()
    )


def latest_talk_revision_ids(
    site: BaseSite,
    page_ids: list[int],
) -> list[tuple[int, int]]:
    """Read the current revision ID for each requested talk page.

    Returns:
        Page and latest revision pairs in ascending page-ID order.
    """
    heads = current_heads(site)
    requested = set(page_ids)
    known = []
    if heads is not None:
        selected = heads.select("page_id", page_ids)
        requested.difference_update(selected["page_id"])
        known = (
            selected
            .filter(pl.col("namespace") % 2 == 1)
            .select("page_id", "revision_id")
            .rows()
        )
    if requested:
        page = tables.Page
        statement = select(
            page.page_id, page.page_latest.label("revision_id")
        ).where(
            page.page_id.in_(requested),
            page.page_namespace % 2 == 1,
            page.page_latest > 0,
        )
        known.extend(_talk_revision_pairs(site, statement))
    return sorted(known)


def _talk_revision_pairs(
    site: BaseSite,
    statement: Select,
) -> list[tuple[int, int]]:
    """Execute a prepared talk revision query.

    Returns:
        Page and revision IDs in the statement's specified order.
    """
    return (
        _replica(site.dbName())
        .query(
            statement,
            schema_overrides={"page_id": pl.Int64, "revision_id": pl.Int64},
        )
        .collect()
        .rows()
    )


def archive_revisions(
    site: BaseSite,
    talk_title: str,
    *,
    after: str | None,
    limit: int,
) -> list[dict]:
    """Select own-talk archives using the database title index.

    Returns:
        Up to limit plus one current revisions in database title order.
        The extra row supplies continuation without a text download.
    """
    talk = pywikibot.Page(site, talk_title)
    prefix = talk.title(with_ns=False).replace(" ", "_") + "/"
    statement = _selection().where(
        tables.Page.page_namespace == int(talk.namespace()),
        tables.Page.page_title >= prefix,
        tables.Page.page_title < prefix[:-1] + "0",
        tables.Revision.rev_id == tables.Page.page_latest,
    )
    if after is not None:
        statement = statement.where(
            tables.Page.page_title
            > pywikibot
            .Page(
                site,
                after,
            )
            .title(with_ns=False)
            .replace(" ", "_"),
        )
    return _read(
        site,
        statement.order_by(tables.Page.page_title).limit(limit + 1),
    )


def page_info(site: BaseSite, titles: Iterable[str]) -> list[dict]:
    """Read title, revision and touch metadata in bounded batches.

    Returns:
        Input-ordered metadata, including explicit missing titles.
        Namespace normalization does not follow redirects.
    """
    requested = list(dict.fromkeys(titles))
    result = {}
    page = tables.Page
    schema = {
        "pageid": pl.Int64,
        "namespace": pl.Int64,
        "title": pl.String,
        "lastrevid": pl.Int64,
        "touched": pl.String,
        "redirect": pl.Int64,
    }
    heads = current_heads(site)
    for batch in batched(requested, _CURRENT_BATCH_SIZE, strict=False):
        keys = {
            title: title_key(pywikibot.Page(site, title)) for title in batch
        }
        if heads is not None:
            found = {
                (row["namespace"], row["title"]): {
                    "pageid": row["page_id"],
                    "lastrevid": row["revision_id"],
                    "touched": row["touched"].isoformat(),
                    "redirect": row["redirect"],
                }
                for row in heads.select("key", keys.values()).iter_rows(
                    named=True
                )
            }
            result.update({
                title: {**found[key], "title": title}
                for title, key in keys.items()
                if key in found
            })
            keys = {
                title: key
                for title, key in keys.items()
                if key not in found and key not in heads.monitored
            }
            if not keys:
                continue
        frame = (
            _replica(site.dbName())
            .query(
                select(
                    page.page_id.label("pageid"),
                    page.page_namespace.label("namespace"),
                    page.page_title.label("title"),
                    page.page_latest.label("lastrevid"),
                    page.page_touched.label("touched"),
                    page.page_is_redirect.label("redirect"),
                ).where(
                    tuple_(page.page_namespace, page.page_title).in_(
                        set(keys.values()),
                    ),
                ),
                schema_overrides=schema,
            )
            .collect()
        )
        found = {}
        for row in frame.to_dicts():
            key = row.pop("namespace"), row["title"]
            row["touched"] = (
                dt.datetime
                .strptime(
                    row["touched"],
                    "%Y%m%d%H%M%S",
                )
                .replace(tzinfo=dt.UTC)
                .isoformat()
            )
            found[key] = row
        result.update({
            title: {**found[key], "title": title}
            for title, key in keys.items()
            if key in found
        })
    return [
        result.get(title, {"title": title, "missing": True})
        for title in requested
    ]
