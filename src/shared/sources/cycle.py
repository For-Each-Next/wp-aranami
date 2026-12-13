"""Reuse successful source observations during one update pass.

Wrap a sequential runtime pass in :func:`source_cycle` to share exact
WikiProject membership reads and Wikimedia top-pageviews payloads across
its consumers. Each pass starts empty and discards its observations on
exit. Membership requires a selected saved observation.
"""

from __future__ import annotations

__all__ = (
    "category_snapshot",
    "read_category_members",
    "read_membership",
    "read_top_pageviews",
    "selected_base",
    "source_cycle",
)

from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from threading import Lock
from time import monotonic
from typing import TYPE_CHECKING

import polars as pl

from shared.alert_sources import SPLIT_CATEGORY, SUBSTUB_CATEGORY
from shared.project_base import category_names

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from pywikibot.site import BaseSite

    from shared.project_base import ProjectBase
    from shared.sources.pageviews import TopPageviews


@dataclass(slots=True)
class _SourceCycle:
    """Hold observations belonging to one active sequential pass."""

    memberships: dict[tuple[str, str], pl.DataFrame] = field(
        default_factory=dict,
    )
    top_pageviews: dict[tuple[str, ...], TopPageviews] = field(
        default_factory=dict,
    )
    shared_top: TopPageviewsCache | None = None
    active: bool = True
    membership_reader: Callable[[BaseSite, str], pl.DataFrame] | None = None
    base_reader: Callable[[str], ProjectBase | None] | None = None
    categories: dict[str, tuple[pl.DataFrame, frozenset[str]] | None] = field(
        default_factory=dict,
    )


_CYCLE: ContextVar[_SourceCycle | None] = ContextVar(
    "source_cycle",
    default=None,
)


_MAX_TOP_LISTS = 24
_CATEGORY_NAMESPACE = 14


class TopPageviewsCache:
    """Share recent site top lists between independent passes."""

    def __init__(self) -> None:
        """Start a bounded cache for one collection mode."""
        self._values: OrderedDict[
            tuple[str, ...],
            tuple[float, TopPageviews],
        ] = OrderedDict()
        self._lock = Lock()

    def read(
        self,
        key: tuple[str, ...],
        load: Callable[[], TopPageviews | None],
    ) -> TopPageviews | None:
        """Retain each complete list once for up to an hour.

        Returns:
            A detached list, or none for a missing observation.
        """
        with self._lock:
            existing = self._values.pop(key, None)
            if existing is not None and existing[0] > monotonic():
                self._values[key] = existing
                return existing[1].clone()
            value = load()
            if value is not None:
                if len(self._values) >= _MAX_TOP_LISTS:
                    self._values.popitem(last=False)
                self._values[key] = (monotonic() + 3600, value.clone())
            return value


@contextmanager
def source_cycle(
    *,
    membership_reader: Callable[[BaseSite, str], pl.DataFrame] | None = None,
    base_reader: Callable[[str], ProjectBase | None] | None = None,
    top_pageviews: TopPageviewsCache | None = None,
) -> Iterator[None]:
    """Share exact successful source reads until this update pass ends.

    Nested passes have independent observations and restore the outer
    pass afterward. Reads use the caller's current execution context.
    Closing a pass also invalidates copies of its context, preventing
    later work from retaining its observations.

    Args:
        membership_reader: Optional runtime-selected durable observation
            reader. Source adapters supplying a Site use this instead
            of querying current membership.
        base_reader: Runtime-selected project observations from one
            quarter, shared by all covered source readers.
        top_pageviews: Optional cache shared with other runtime passes.

    Yields:
        Control to the caller's sequential update work.
    """
    cycle = _SourceCycle(
        membership_reader=membership_reader,
        base_reader=base_reader,
        shared_top=top_pageviews,
    )
    token = _CYCLE.set(cycle)
    try:
        yield
    finally:
        cycle.active = False
        cycle.base_reader = None
        cycle.membership_reader = None
        cycle.memberships.clear()
        cycle.top_pageviews.clear()
        cycle.categories.clear()
        _CYCLE.reset(token)


def read_membership(site: BaseSite, project_name: str) -> pl.DataFrame:
    """Reuse committed membership inside one active source cycle.

    Returns:
        A detached frame, with one successful load per wiki and project.

    Raises:
        RuntimeError: The caller has no selected observation.
    """
    cycle = _CYCLE.get()
    if cycle is None or not cycle.active or cycle.membership_reader is None:
        message = "Project membership requires a selected source cycle."
        raise RuntimeError(message)
    key = site.dbName(), project_name
    if key not in cycle.memberships:
        cycle.memberships[key] = cycle.membership_reader(site, project_name)
    return cycle.memberships[key].clone()


def selected_base(database: str) -> ProjectBase | None:
    """Access the read-only generation pinned by the active pass.

    Returns:
        The selected Replica observation, or none outside a pass.
    """
    cycle = _CYCLE.get()
    if cycle is None or not cycle.active or cycle.base_reader is None:
        return None
    return cycle.base_reader(database)


def category_snapshot(
    database: str,
) -> tuple[pl.DataFrame, frozenset[str]] | None:
    """Read an optional central category table once per source pass.

    Returns:
        Complete observations and global category coverage, or none.
    """
    cycle = _CYCLE.get()
    if cycle is None or not cycle.active or cycle.base_reader is None:
        return None
    if database not in cycle.categories:
        base = selected_base(database)
        if base is None:
            return None
        rows = base.categories
        covered = frozenset(category_names(database)).union(
            base.extra_categories
        )
        if database == "zhwiki":
            children = rows.filter(
                (pl.col("page_namespace") == _CATEGORY_NAMESPACE)
                & pl.col("name").is_in([SPLIT_CATEGORY, SUBSTUB_CATEGORY])
            )
            covered = covered.union(children["page_title"].drop_nulls())
        cycle.categories[database] = rows, covered
    return cycle.categories[database]


def read_category_members(
    database: str,
    category: str,
    namespace: int | None,
) -> pl.DataFrame | None:
    """Select a globally covered category without another SQL query.

    Returns:
        Central page identities, including an observed empty category,
        or none when the caller must query an uncovered category.
    """
    saved = category_snapshot(database)
    if saved is None or category not in saved[1]:
        return None
    frame = saved[0].filter(pl.col("name") == category)
    if namespace is not None:
        frame = frame.filter(pl.col("page_namespace") == namespace)
    columns = ["page_id", "page_namespace", "page_title"]
    if namespace == 1:
        columns.append("article_page_id")
    return frame.select(columns).unique().sort("page_title")


def read_top_pageviews(
    project: str,
    period: tuple[str, str, str],
    read: Callable[[], TopPageviews | None],
) -> TopPageviews | None:
    """Reuse one complete parsed top-list observation during this pass.

    The source adapter validates the entire observation before returning
    it. Missing results and failed reads are never cached. Each consumer
    receives a cloned frame, preserving independent selection policies.

    Args:
        project: Normalized Wikimedia project hostname.
        period: Exact API year, month, and day or all-days selectors.
        read: Fetch, decode, and validate the complete source result.

    Returns:
        Complete observation, or none when the source is absent.
    """
    cycle = _CYCLE.get()
    if cycle is None or not cycle.active:
        return read()
    key = project, "all-access", *period
    if key not in cycle.top_pageviews:
        observation = (
            cycle.shared_top.read(key, read)
            if cycle.shared_top is not None
            else read()
        )
        if observation is None:
            return None
        cycle.top_pageviews[key] = observation.clone()
        return observation
    return cycle.top_pageviews[key].clone()
