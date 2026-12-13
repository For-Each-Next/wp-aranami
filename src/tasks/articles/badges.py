"""Reuse Wikidata item revisions and project current Chinese grades."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from time import monotonic
from typing import TYPE_CHECKING

import polars as pl

from data.articles import badge_progress, badges
from shared.sources import wikidata_badges
from shared.wiki_badges import VIDEO_GAME_SUBJECT_CLASSES

if TYPE_CHECKING:
    import datetime as dt
    from pathlib import Path

_LOG = logging.getLogger(__name__)
_SCOPE_QUERY = """
SELECT DISTINCT ?item ?version WHERE {{
  wd:{subject} ^wdt:P279*/^wdt:P31?/^(wdt:P921|wdt:P360)? ?item.
  ?item wikibase:sitelinks ?links; schema:version ?version.
  FILTER(?links > 0)
}}
"""


@dataclass(frozen=True, slots=True)
class Coverage:
    """Bind all public Wikidata rows to their acquisition scope."""

    day: dt.date
    items: pl.DataFrame
    links: pl.DataFrame
    languages: pl.DataFrame


@dataclass(frozen=True, slots=True)
class Project:
    """Carry only tables from a single Chinese Replica capture."""

    observed_at: dt.datetime
    members: pl.DataFrame
    pages: pl.DataFrame
    requested: pl.DataFrame


def _discover(progress: badge_progress.Progress, deadline: float) -> None:
    """Advance completed classes, retaining only the newest revision."""
    for subject in VIDEO_GAME_SUBJECT_CLASSES[progress.classes :]:
        if monotonic() >= deadline:
            return
        rows = wikidata_badges.fetch_revisions(
            _SCOPE_QUERY.format(subject=subject)
        )
        found = pl.DataFrame(
            list(rows.items()), schema=badges.ITEM_SCHEMA, orient="row"
        )
        progress.scope = (
            pl
            .concat([progress.scope, found])
            .group_by("qid")
            .agg(pl.col("revision").max())
        )
        progress.classes += 1
    if progress.languages is None and monotonic() < deadline:
        languages = pl.DataFrame(
            wikidata_badges.fetch_language_usage(),
            schema=badges.LANGUAGE_SCHEMA,
            orient="row",
        )
        badges.validate_languages(languages)
        # Yesterday's interrupted responses need today's version proof.
        progress.items = progress.items.join(
            progress.scope, on=["qid", "revision"], how="semi"
        )
        progress.links = progress.links.join(
            progress.items, on="qid", how="semi"
        )
        progress.languages = languages


def _download(
    progress: badge_progress.Progress, pending: pl.DataFrame, deadline: float
) -> None:
    """Checkpoint every complete response even if a later one fails."""
    if pending.is_empty() or monotonic() >= deadline:
        return
    items = []
    links = []
    try:
        for identities, rows in wikidata_badges.entity_batches(pending["qid"]):
            items.extend(identities)
            links.extend(rows)
            if monotonic() >= deadline:
                break
    finally:
        if items:
            checked = pl.DataFrame(
                items, schema=badges.ITEM_SCHEMA, orient="row"
            )
            responses = pl.DataFrame(
                links, schema=badges.RAW_SCHEMA, orient="row"
            )
            badges.validate_batch(checked, responses)
            progress.items = pl.concat([progress.items, checked])
            progress.links = pl.concat([progress.links, responses])


def _cursor(progress: badge_progress.Progress) -> tuple[int, bool, int]:
    return (
        progress.classes,
        progress.languages is not None,
        progress.items.height,
    )


def collect(
    runtime: Path,
    day: dt.date,
    previous: badges.BadgeObservation | None,
    deadline: float,
) -> Coverage | None:
    """Read only changed entities and assemble the complete daily scope.

    Returns:
        Verified daily coverage or none when the slice must continue.
    """
    progress = badge_progress.resume(runtime, day)
    if progress.day != day:
        return None
    before = _cursor(progress)
    try:
        _discover(progress, deadline)
        if progress.languages is None:
            return None
        retained = (
            previous.items.join(
                progress.scope, on=["qid", "revision"], how="semi"
            ).join(progress.items, on="qid", how="anti")
            if previous is not None
            else pl.DataFrame(schema=badges.ITEM_SCHEMA)
        )
        pending = progress.scope.join(retained, on="qid", how="anti").join(
            progress.items, on="qid", how="anti"
        )
        _download(progress, pending, deadline)
    finally:
        if _cursor(progress) != before:
            progress.save(runtime)
    _LOG.info(
        "Wikidata badge coverage: %d reused, %d responses, %d required.",
        retained.height,
        progress.items.height,
        progress.scope.height,
    )
    if retained.height + progress.items.height != progress.scope.height:
        return None
    links = progress.links
    if previous is not None and retained.height:
        active = previous.raw_links().join(retained, on="qid", how="semi")
        links = pl.concat([active, links])
    return Coverage(
        day, pl.concat([retained, progress.items]), links, progress.languages
    )


def _external(
    runtime: Path, titles: pl.DataFrame, project: Project
) -> pl.DataFrame:
    """Distinguish unqueried external names from verified omissions.

    Returns:
        Verification flags or null for a queued name. When the title
        budget fills, prioritize pending names then the oldest checks.
    """
    known = badges.candidates(runtime)
    pages = project.pages.filter(pl.col("page_namespace") == 0).select(
        "page_title",
        (
            (pl.col("page_is_redirect") == 0) & ((pl.col("deleted") & 1) == 0)
        ).alias("available"),
    )
    checked = (
        pl
        .concat([project.requested, pages.select("page_title")])
        .unique()
        .join(pages, on="page_title", how="left", validate="1:1")
        .select(
            "page_title",
            pl.lit(project.observed_at, dtype=pl.Datetime("us", "UTC")).alias(
                "checked_at"
            ),
            pl.col("available").fill_null(value=False),
        )
    )
    rows = pl.concat([
        checked,
        known.join(checked, on="page_title", how="anti"),
    ])
    current = titles.unique().join(
        rows, on="page_title", how="left", validate="1:1"
    )
    if not known.equals(current):
        badges.request_titles(runtime, current)
    return current


def project_observation(
    runtime: Path, coverage: Coverage, project: Project
) -> badges.BadgeObservation | None:
    """Apply Chinese mainspace and assessment rules to daily links.

    Returns:
        The exact project clock and visible links, or none before the
        base capture has checked every new nonmember title.
    """
    articles = coverage.links
    members = project.members.filter(pl.col("page_namespace") == 0)
    chinese = articles.filter(pl.col("edition") == "zh").with_columns(
        pl
        .col("title")
        .str.replace_all(" ", "_", literal=True)
        .alias("page_title")
    )
    outside = chinese.select("page_title").join(
        members, on="page_title", how="anti"
    )
    verified = _external(runtime, outside, project)
    if verified["available"].null_count():
        return None
    states = pl.concat([
        members.filter(
            (pl.col("page_is_redirect") == 0)
            & ((pl.col("page_deleted") & 1) == 0)
        ).select(
            "page_title",
            pl.col("pa_class").cast(pl.String).fill_null("未评"),
        ),
        verified.filter(pl.col("available")).select(
            "page_title", pl.lit(None, pl.String).alias("pa_class")
        ),
    ])
    selected = chinese.join(states, on="page_title", validate="m:1").drop(
        "page_title"
    )
    omitted = chinese.join(states, on="page_title", how="anti").drop(
        "page_title"
    )
    foreign = articles.filter(pl.col("edition") != "zh").with_columns(
        pl.lit(None, pl.String).alias("pa_class")
    )
    return badges.BadgeObservation(
        coverage.day,
        project.observed_at,
        pl.concat([foreign, selected]),
        coverage.languages,
        coverage.items,
        omitted,
    )
