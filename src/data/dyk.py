"""Describe DYK report inputs and their checked talk revisions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import polars as pl

from data.reports import ReportStore, report_key

if TYPE_CHECKING:
    from collections.abc import Mapping

    from data.reports import ReportBundle, ReportResult


@dataclass(frozen=True)
class DykChanges:
    """Keep totals, membership changes and nomination outcomes.

    A repeat pass does not necessarily add an article. The optional
    membership counts retain observed additions and nominee departures;
    none means an older caller did not supply those observations.
    Discussion entries retain the outcome field, article title and
    verified local section target.
    """

    articles: int
    nominees: int
    new: tuple[str, ...]
    passed: tuple[str, ...]
    failed: tuple[str, ...]
    removed: tuple[str, ...]
    added_articles: int | None = None
    removed_nominees: int | None = None
    discussions: tuple[tuple[str, str, str], ...] = ()
    discussion_revision: int | None = None


@dataclass(frozen=True)
class PreparedDyk:
    """Carry DYK facts, retained identities, and report changes."""

    completed: pl.DataFrame
    nominations: pl.DataFrame
    statistics: tuple[tuple[str, int], ...]
    members: Mapping[str, int | None]
    previous_members: Mapping[str, int | None]
    changes: DykChanges
    result: ReportResult
    content_unchanged: bool = False


TALK_SCHEMA = {
    "page_id": pl.Int64,
    "title": pl.String,
    "talk_page_id": pl.Int64,
    "talk_revision": pl.Int64,
    "parser": pl.String,
    "has_events": pl.Boolean,
}


def previous_report(
    wiki: str,
    title: str,
    project: str,
) -> ReportBundle | None:
    """Load the previous durable DYK source checkpoint.

    A failed save can still provide verified talk evidence. Callers
    compare the actual destination text before reusing output rows.

    Returns:
        Matching source evidence, or none on first collection.

    Raises:
        ValueError: Retained evidence belongs to another destination.
    """
    bundle = ReportStore().read_checkpoint(report_key("dyk", wiki, title))
    if bundle is None:
        return None
    manifest = bundle.manifest
    if (
        manifest["family"] != "dyk"
        or manifest["target"] != {"site": wiki, "title": title}
        or not isinstance(metadata := manifest["metadata"], dict)
        or metadata.get("project") != project
    ):
        message = "Retained DYK evidence has a different identity."
        raise ValueError(message)
    sources = bundle.tables.get("talk-sources")
    if sources is None or sources.schema != pl.Schema(TALK_SCHEMA):
        return None
    return bundle
