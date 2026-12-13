"""Derive Chinese project history from pinned public talk revisions.

Complete batches checkpoint independently. Each successful extraction
can be reused across scope changes, restoration and later refreshes.
"""

# Public collection propagates durable filesystem failures.
# ruff: file-ignore[docstring-extraneous-exception]

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
from typing import TYPE_CHECKING

import polars as pl

from data import project_base
from data.articles.history_store import (
    EVENT_SCHEMA,
    SCHEMA,
    current_with_versions,
    invalidate,
    merge_save,
)
from data.articles.storage import HISTORY_PATH
from shared.assessment_profiles import (
    HISTORY_CATEGORY_CANDIDATES,
    ZHWIKI_VIDEO_GAMES,
)
from shared.sources.quarry.projects import (
    history_redirects,
    query_tags,
)
from shared.sources.revisions import read_revision_contents
from shared.sources.template_aliases import canonical_revision
from shared.sources.wiki import template_aliases
from tasks.zhwiki.article_history import extract_events

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from pywikibot.site import BaseSite

    from shared.sources.quarry.projects import TagSpec

DEFAULT_PATH = HISTORY_PATH
_PARSER_CONTRACT = (
    "zh-article-history:92259335:83226002:76273693:94343077:88772603:"
    "reviews:explicit-talk-anchors:dyk-questions:multiple-history-templates:2"
)
_HISTORY_BATCH_SIZE = 200
_LOGGER = logging.getLogger(__name__)
_FLAT_SCHEMA = {
    key: value
    for key, value in SCHEMA.items()
    if key not in {"events", "contract"}
} | EVENT_SCHEMA


_TEMPLATES = ("Article history", "DYKtalk", "ITNtalk")
_IDENTITY = ["page_id", "title", "talk_page_id", "revision_id", "contract"]


def parser_contract(
    aliases: tuple[tuple[str, ...], ...], *, site: BaseSite
) -> str:
    """Bind events to parser rules, assessment profile and alias sets.

    Returns:
        A stable digest for the Article history, DYK and ITN inputs.
        Page title and exact source revision are matched separately.
    """
    context = [
        _PARSER_CONTRACT,
        ZHWIKI_VIDEO_GAMES.identifier,
        *(canonical_revision(site, title) for title in _TEMPLATES),
        *(sorted(set(names)) for names in aliases),
    ]
    return hashlib.sha256(json.dumps(context).encode()).hexdigest()


def history_membership(
    site: BaseSite,
    membership: pl.DataFrame,
    *,
    cycle: dt.datetime | None = None,
) -> pl.DataFrame:
    """Include retired redirect articles in observed history scope.

    Redirect subjects keep their own page and talk IDs. Their historical
    recognition therefore stays distinct from their current target's
    recognition, while a verified project association keeps them active.

    Args:
        site: Wiki whose replica supplies redirect associations.
        membership: Complete current project membership observation.
        cycle: UTC quarter selecting the matching daily redirect table.

    Returns:
        Current members plus local mainspace redirects with talk pages.

    Raises:
        ValueError: The selected daily capture is unavailable.
    """
    daily = project_base.observed_table(
        site.dbName(), "redirects", cycle=cycle, daily=True
    )
    if daily is None:
        message = "Recognition history requires the daily redirect table."
        raise ValueError(message)
    observed_at, rows = daily
    redirects = history_redirects(site, membership, rows).with_columns(
        pl.lit(observed_at).alias("redirect_observed_at"),
    )
    return pl.concat([membership, redirects], how="diagonal_relaxed")


def prepared_news(
    events: pl.DataFrame,
    start: dt.date,
    end: dt.date,
    *,
    url: Callable[[str], str],
) -> list[dict[str, str]]:
    """Project dated talk-page notices into homepage news records.

    Args:
        events: Retained, extracted project article histories.
        start: Inclusive reporting date.
        end: Exclusive reporting date.
        url: URL builder bound to the collector's existing wiki client.

    Returns:
        Unique article/date appearances, newest first. Unknown dates
        remain in the archive and do not enter dated report windows.
    """
    if events.is_empty():
        return []
    rows = (
        events
        .filter(
            (pl.col("kind") == "news")
            & pl.col("date").is_between(start, end, closed="left"),
        )
        .select("title", pl.col("date").dt.to_string("%Y-%m-%d"))
        .unique()
        .sort("date", "title", descending=[True, False])
        .to_dicts()
    )
    return [
        {
            **row,
            "url": url(row["title"]),
            "date_kind": "appearance",
        }
        for row in rows
    ]


def _project_members(
    membership: pl.DataFrame, now: dt.datetime
) -> pl.DataFrame:
    """Select canonical subject, talk and revision identities.

    Returns:
        Current main-namespace members with existing talk pages.

    Raises:
        ValueError: A selected talk revision is missing or ambiguous.
    """
    observed = (
        pl.col("redirect_observed_at").fill_null(now)
        if "redirect_observed_at" in membership.columns
        else pl.lit(now)
    )
    members = (
        membership
        .filter(
            (pl.col("page_namespace") == 0)
            & pl.col("talk_page_id").is_not_null(),
        )
        .select(
            "page_id",
            pl.col("full_title").alias("title"),
            "talk_page_id",
            "talk_title",
            pl.col("talk_revision").alias("revision_id"),
            "talk_rev_timestamp",
            "talk_parent_id",
            ((pl.col("talk_deleted") & 1) == 0)
            .fill_null(value=False)
            .alias("visible"),
            (pl.col("page_is_redirect") == 1).alias("redirect_source"),
            observed.alias("observed_at"),
        )
        .unique()
    )
    if (
        members["talk_page_id"].n_unique() != members.height
        or members["revision_id"].n_unique() != members.height
        or members.filter(
            pl.col("revision_id").is_null() | (pl.col("revision_id") <= 0)
        ).height
    ):
        message = (
            "Newsletter history revision query omitted or duplicated pages."
        )
        raise ValueError(message)
    return members


def _candidates(
    site: BaseSite,
    members: pl.DataFrame,
    saved: pl.DataFrame,
) -> pl.DataFrame:
    """Identify retained sources, redirects and newly tagged talks.

    Returns:
        Exact candidate identities in deterministic acquisition order.
    """
    known = members.filter(
        pl.col("redirect_source")
        | pl.col("talk_page_id").is_in(saved["talk_page_id"].implode())
    )
    remaining = members.join(known, on="talk_page_id", how="anti")
    if remaining.is_empty():
        return known.sort("talk_page_id")
    tags: list[TagSpec] = [
        ("history", "talk", "cat", title)
        for title in HISTORY_CATEGORY_CANDIDATES
    ]
    tags.extend(
        ("history", "talk", "tl", f"Template:{title}") for title in _TEMPLATES
    )
    tagged = query_tags(site, remaining, tags).filter(
        pl.col("tags").list.len() > 0,
    )
    return pl.concat([known, tagged.select(members.columns)]).sort(
        "talk_page_id"
    )


def _refresh(
    site: BaseSite,
    members: pl.DataFrame,
    aliases: tuple[tuple[str, ...], ...],
) -> pl.DataFrame:
    """Parse the exact revision bodies selected by the fresh query.

    Returns:
        Refreshed snapshots suitable for atomic durable storage.

    Raises:
        ValueError: A known revision is unavailable or belongs to
            another talk page.
    """
    metadata = {
        row["revision_id"]: row
        for row in members.select(
            pl.col("talk_page_id").alias("page_id"),
            "revision_id",
            pl.col("talk_title").alias("title"),
            pl.col("talk_rev_timestamp").alias("timestamp"),
            pl.col("talk_parent_id").alias("parent_id"),
            pl.col("visible").alias("text_visible"),
        ).iter_rows(named=True)
    }
    pages = read_revision_contents(
        site, list(metadata), metadata=metadata, require_availability=True
    )
    titles = dict(members.select("talk_page_id", "title").iter_rows())
    verified = [
        page
        for revision, page in pages.items()
        if page is not None
        and revision in metadata
        and page.page_id == metadata[revision]["page_id"]
        and page.revision_id == revision
    ]
    if len(verified) != len(metadata) or len(verified) != len(pages):
        message = (
            "Newsletter history revision content omitted or mismatched "
            "talk pages."
        )
        raise ValueError(message)
    parsed = pl.DataFrame(
        [
            {
                "talk_page_id": page.page_id,
                "revision_id": page.revision_id,
                "events": extract_events(
                    page.text,
                    site,
                    *aliases,
                    article_title=titles[page.page_id],
                    include_reviews=True,
                ),
            }
            for page in verified
        ],
        schema={
            key: SCHEMA[key]
            for key in ("talk_page_id", "revision_id", "events")
        },
    )
    return parsed.join(
        members.drop("revision_id"),
        on="talk_page_id",
        how="inner",
        validate="1:1",
    ).select(*SCHEMA)


def _flatten(saved: pl.DataFrame, candidates: pl.DataFrame) -> pl.DataFrame:
    """Require the selected source versions after concurrent writes.

    Returns:
        Dated and undated events under the exact observed page titles.

    Raises:
        ValueError: The archive selection differs from this observation.
    """
    selected = saved.join(candidates, on=_IDENTITY, how="semi")
    if selected.height != candidates.height:
        message = "A history snapshot superseded this source observation."
        raise ValueError(message)
    return (
        selected
        .explode("events", empty_as_null=False)
        .filter(pl.col("events").is_not_null())
        .unnest("events")
        .select(*_FLAT_SCHEMA)
        .sort("title", "date", "kind", "parameter", nulls_last=True)
    )


def _refresh_batches(
    site: BaseSite,
    candidates: pl.DataFrame,
    aliases: tuple[tuple[str, ...], ...],
    observations: tuple[pl.DataFrame, pl.DataFrame],
    *,
    path: Path | None,
) -> pl.DataFrame:
    """Resume exact heads and retain completed batches independently.

    Returns:
        Selected archive rows after reading only unprocessed revisions.
    """
    retained, versions = observations
    pending = candidates.join(retained, on=_IDENTITY, how="anti")
    if path is not None and not pending.is_empty():
        restored = pending.select(*_IDENTITY, "observed_at").join(
            versions.select(*_IDENTITY, "events"),
            on=_IDENTITY,
            how="inner",
            validate="1:1",
        )
        if not restored.is_empty():
            retained = merge_save(path, restored.select(*SCHEMA))
            pending = pending.join(restored, on=_IDENTITY, how="anti")
    _LOGGER.info(
        "Newsletter article histories: %d reused, %d to refresh.",
        candidates.height - pending.height,
        pending.height,
    )
    completed = []
    for batch in pending.iter_slices(n_rows=_HISTORY_BATCH_SIZE):
        fresh = _refresh(site, batch, aliases)
        if path is None:
            completed.append(fresh)
        else:
            retained = merge_save(path, fresh)
    return pl.concat(completed) if completed else retained


def collect_article_history(
    site: BaseSite,
    membership: pl.DataFrame,
    *,
    now: dt.datetime,
    path: Path | None = None,
) -> pl.DataFrame:
    """Backfill milestones and refresh SQL-observed talk revisions.

    Args:
        site: Configured Chinese Wikipedia read-only source.
        membership: Complete project membership from Wiki Replicas.
        now: Aware source-observation timestamp.
        path: Durable Parquet destination, or none for in-memory use.

    Returns:
        Supplied history scope's complete recorded events. Unknown dates
        remain null. Removed project members remain retained on disk.
        Use ``history_membership`` to include associated redirects.
        Reuse requires the same subject and talk identities, title,
        source revision, parser and template dependencies.

    Raises:
        ValueError: Site, clock, identities, or coverage are invalid.
        OSError: Durable observations cannot be read or safely stored.
    """
    if (
        site.dbName() != "zhwiki"
        or now.tzinfo is None
        or now.utcoffset() is None
    ):
        message = "Newsletter history requires zhwiki and an aware clock."
        raise ValueError(message)
    now = now.astimezone(dt.UTC)
    members = _project_members(membership, now)
    if path is not None:
        hidden = members.filter(~pl.col("visible"))
        for (stamp,), rows in hidden.group_by("observed_at"):
            invalidate(
                path,
                rows.select(
                    pl.col("talk_page_id").alias("page_id"), "revision_id"
                ),
                observed_at=stamp,
            )
    public = members.filter(pl.col("visible"))
    if public.is_empty():
        return pl.DataFrame(schema=_FLAT_SCHEMA)
    aliases = tuple(
        template_aliases(site, f"Template:{title}") for title in _TEMPLATES
    )
    contract = parser_contract(aliases, site=site)
    observations = (
        current_with_versions(path)
        if path is not None
        else (pl.DataFrame(schema=SCHEMA), pl.DataFrame(schema=SCHEMA))
    )
    candidates = _candidates(site, public, observations[1]).with_columns(
        pl.lit(contract).alias("contract")
    )
    retained = _refresh_batches(
        site, candidates, aliases, observations, path=path
    )
    return _flatten(retained, candidates)
