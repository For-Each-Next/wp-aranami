"""Index the current Replica heads once per wiki and source pass."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import polars as pl
import pywikibot

from shared.project_base import PAGES_SCHEMA
from shared.report_sources import report_titles
from shared.review_sources import source_titles

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

    from pywikibot.site import BaseSite

    from shared.project_base import ProjectBase


def _members(rows: pl.DataFrame, *, talk: bool) -> pl.DataFrame:
    """Project either half of the membership join to the page schema.

    Returns:
        Existing subjects or their corresponding talk pages.
    """
    prefix = "talk" if talk else "page"
    namespace = pl.col("page_namespace")
    if talk:
        namespace = namespace + 1 - namespace % 2
    return rows.select(
        page_id=pl.col("talk_page_id" if talk else "page_id"),
        page_namespace=namespace,
        page_title=pl.col("page_title"),
        page_latest=pl.col(f"{prefix}_revision"),
        deleted=pl.col(f"{prefix}_deleted"),
        touched=pl.col(f"{prefix}_touched"),
        page_rev_timestamp=pl.col(f"{prefix}_rev_timestamp"),
        page_parent_id=pl.col(f"{prefix}_parent_id"),
        page_is_redirect=pl.col(f"{prefix}_is_redirect"),
        page_length=pl.col(f"{prefix}_length"),
    ).drop_nulls("page_id")


def title_key(page: pywikibot.Page) -> tuple[int, str]:
    """Return the exact namespace and database key of a source title."""
    return (
        int(page.namespace()),
        page.title(with_ns=False, with_section=False, underscore=True),
    )


class RevisionHeads:
    """Index the pinned observation along requested access paths."""

    def __init__(self, wiki: str, base: ProjectBase | pl.DataFrame) -> None:
        """Share source identity and visibility across page selectors.

        Raises:
            ValueError: A page or revision has conflicting rows.
        """
        members = base if isinstance(base, pl.DataFrame) else base.members
        frames = [_members(members, talk=False), _members(members, talk=True)]
        monitored = set()
        if not isinstance(base, pl.DataFrame):
            frames.extend([
                base.pages,
                base.categories.select(list(PAGES_SCHEMA)),
            ])
            monitored.update(source_titles(wiki, base.observed_at.date()))
            monitored.update(report_titles(wiki))
        self.rows = (
            pl
            .concat(frames)
            .filter(pl.col("page_latest") > 0)
            .rename({
                "page_namespace": "namespace",
                "page_title": "title",
                "page_latest": "revision_id",
                "page_rev_timestamp": "timestamp",
                "page_parent_id": "parent_id",
                "page_is_redirect": "redirect",
                "page_length": "size",
                "deleted": "hidden",
            })
            .with_columns(pl.col("title").str.replace_all(" ", "_"))
            .unique()
            .with_columns(
                key=pl.struct("namespace", "title"),
                text_visible=((pl.col("hidden") & 1) == 0).fill_null(
                    value=False
                ),
            )
        )
        if any(
            self.rows[column].n_unique() != self.rows.height
            for column in ("page_id", "revision_id", "key")
        ):
            message = "Conflicting current Replica page identities."
            raise ValueError(message)
        self._indexes: dict[str, tuple[pl.Series, pl.Series]] = {}
        self.monitored = monitored

    def select(self, column: str, keys: Iterable) -> pl.DataFrame:
        """Look up a batch by revision ID, page ID or namespace/title.

        A sorted array of row offsets avoids building per-page Python
        objects or scanning the entire inventory for every small batch.

        Returns:
            Selected rows in request order, excluding unmatched keys.
        """
        keys = list(dict.fromkeys(keys))
        if not keys or self.rows.is_empty():
            return self.rows.clear()
        if column not in self._indexes:
            values = self.rows[column]
            order = values.arg_sort()
            self._indexes[column] = (values.gather(order).set_sorted(), order)
        sorted_keys, order = self._indexes[column]
        requested = pl.Series(keys, dtype=sorted_keys.dtype)
        positions = sorted_keys.search_sorted(requested).clip(
            upper_bound=self.rows.height - 1
        )
        found = sorted_keys.gather(positions) == requested
        return self.rows[order.gather(positions.filter(found))]

    def missing(self, site: BaseSite, titles: Iterable[str]) -> dict[str, int]:
        """Find explicit absences among monitored source titles.

        Returns:
            Requested titles and their namespaces when known absent.
        """
        candidates = {
            title: key
            for title in titles
            if (key := title_key(pywikibot.Page(site, title)))
            in self.monitored
        }
        found = set(
            self
            .select("key", candidates.values())
            .select("namespace", "title")
            .iter_rows()
        )
        return {
            title: key[0]
            for title, key in candidates.items()
            if key not in found
        }


@dataclass(slots=True)
class _Scope:
    """Lazily load each participating database in this worker."""

    reader: Callable[[str], ProjectBase | pl.DataFrame | None]
    indexes: dict[str, RevisionHeads | None] = field(default_factory=dict)
    active: bool = True


_SCOPE: ContextVar[_Scope | None] = ContextVar("revision_heads", default=None)


@contextmanager
def revision_heads(
    reader: Callable[[str], ProjectBase | pl.DataFrame | None],
) -> Iterator[None]:
    """Pin current identities independently of the report date.

    Yields:
        Control with a separate lazy index for each database.
    """
    scope = _Scope(reader)
    token = _SCOPE.set(scope)
    try:
        yield
    finally:
        scope.active = False
        scope.indexes.clear()
        _SCOPE.reset(token)


def current_heads(site: BaseSite) -> RevisionHeads | None:
    """Return the pinned heads for this wiki or none outside a pass."""
    scope = _SCOPE.get()
    if scope is None or not scope.active:
        return None
    wiki = site.dbName()
    if wiki not in scope.indexes:
        source = scope.reader(wiki)
        scope.indexes[wiki] = (
            RevisionHeads(wiki, source) if source is not None else None
        )
    return scope.indexes[wiki]
