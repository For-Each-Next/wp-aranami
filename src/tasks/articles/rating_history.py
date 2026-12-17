"""Collect article/list rating dates from continuous talk ranges.

Paced exact-parent scans checkpoint the accumulated batch. Unchanged
talks reuse proof across article edits; unknown history stays pending.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
from dataclasses import asdict, replace
from functools import partial
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING

import polars as pl
from sqlalchemy.exc import SQLAlchemyError

from data.articles import rating_history as store
from data.articles.assessment_facts import BannerFacts
from data.revisions import RevisionStore
from shared.assessment_profiles import (
    ZHWIKI_WPBS_REFORM,
    assessment_profile,
    video_games_history_grade,
)
from shared.sources.assessment_history import (
    HistoryBudget,
    read_talk_revision_batches,
    read_talk_revisions,
)
from shared.sources.cycle import selected_base
from shared.sources.wiki import template_aliases
from tasks.articles.b_entry import (
    AssessmentRevision,
    EntryProgress,
    advance,
    begin,
)
from tasks.zhwiki.assessment_banner import (
    BANNER_TEMPLATE,
    CONTRACT,
    LIST_TITLE_PATTERN,
    SHELL_TEMPLATE,
    banner_class,
    parser_identity as _parser_identity,
    resolved_class,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from pywikibot.site import BaseSite

    from shared.sources.assessment_history import HistoricalRevision

_LOG = logging.getLogger(__name__)
_AUTOMATIC_CLASSES = {"列表", "小作品", "未评"}


def _members(
    membership: pl.DataFrame,
    parser: str,
    now: dt.datetime,
) -> pl.DataFrame:
    """Select unreviewed article/list grades with exact talk identities.

    Returns:
        Complete current consumer cohort in the owner's member schema.
    """
    profile = assessment_profile("zhwiki", "电子游戏")
    return (
        membership
        .with_columns(
            video_games_history_grade().alias("grade"),
        )
        .filter(
            (pl.col("page_namespace") == 0)
            & (pl.col("page_is_redirect") == 0)
            & pl.col("grade").is_in([
                "B",
                "BL",
                "C",
                "CL",
                "Start",
                "List",
                "Stub",
                "SL",
                "Unassessed",
            ]),
        )
        .select(
            "page_id",
            "talk_page_id",
            pl.col("talk_revision").alias("scanned_talk_rev_id"),
            pl
            .col("grade")
            .replace_strict({
                label.code: label.raw_value
                for label in profile.classes
                if label.is_article
            })
            .alias("class"),
            pl.lit(parser).alias("parser_version"),
            pl.lit(None, dtype=pl.String).alias("visibility_version"),
            pl.col("full_title").alias("title"),
            "talk_title",
            pl.lit(now).alias("observed_at"),
        )
        .cast(pl.Schema(store.MEMBER_SCHEMA))
    )


def _initial_progress(member: dict) -> EntryProgress:
    """Resume the exact parent after the parsed prefix.

    Returns:
        Existing contiguous progress or an unparsed selected head.
    """
    state = begin(member["class"], member["scanned_talk_rev_id"])
    if member["expected_revision"]:
        state = EntryProgress(
            state.target,
            state.selected_revision,
            entry_revision=member["banner_entry_talk_rev_id"],
            entry_timestamp=member["banner_entry_timestamp"],
            cursor_revision=member["cursor_revision"],
            cursor_timestamp=member["cursor_timestamp"],
            expected_revision=member["expected_revision"],
        )
    return state


def _advance_revision(
    state: EntryProgress,
    revision: HistoricalRevision,
    title: str,
    grade: str | None,
    *,
    observed_at: dt.datetime,
) -> EntryProgress:
    """Advance the proof while retaining uncertain automatic dates.

    Returns:
        The proof state after applying title-specific rules.
    """
    at_head = state.cursor_revision is None
    automatic = (
        state.target in _AUTOMATIC_CLASSES
        and grade is not None
        and not grade
        and (observed_at if at_head else revision.timestamp)
        >= ZHWIKI_WPBS_REFORM
    )
    state = advance(
        state,
        AssessmentRevision(
            revision.revision_id,
            revision.parent_id,
            revision.timestamp,
            None if automatic else resolved_class(grade),
        ),
    )
    if automatic and state.reason == "unknown_interval":
        if not at_head:
            return replace(state, reason="automatic_interval")
        return replace(
            state,
            status="unavailable",
            reason=(
                "automatic_grade"
                if state.target != "列表"
                else "automatic_list"
                if re.search(LIST_TITLE_PATTERN, title)
                else "cohort_mismatch"
            ),
        )
    if (
        state.reason == "cohort_mismatch"
        and state.target == "列表"
        and re.search(LIST_TITLE_PATTERN, title)
    ):
        return replace(state, reason="list_cohort_mismatch")
    return state


def _attempt(
    site: BaseSite,
    member: dict,
    budget: HistoryBudget,
    parse: Callable[[int, HistoricalRevision], str | None],
) -> dict:
    """Use the bounded SDK fallback when replica history is unavailable.

    Returns:
        One complete owner row with explicit proof coverage.
    """
    state = _initial_progress(member)
    for revision in read_talk_revisions(
        site,
        page_id=member["talk_page_id"],
        title=member["talk_title"],
        selected_revision=member["scanned_talk_rev_id"],
        start_revision=state.expected_revision,
        limit=50,
        budget=budget,
        stop_revision=member["anchor_talk_rev_id"],
    ):
        state = _advance_revision(
            state,
            revision,
            member["title"],
            parse(member["talk_page_id"], revision),
            observed_at=member["observed_at"],
        )
        if state.stopped:
            break
    return _progress_row(member, state)


def _progress_row(member: dict, state: EntryProgress) -> dict:
    """Apply a retained anchor and serialize one successful scan prefix.

    Returns:
        Complete checkpoint fields without retaining source bodies.
    """
    anchor = member["anchor_talk_rev_id"]
    if (
        not state.stopped
        and anchor is not None
        and state.expected_revision == anchor
    ):
        if member["anchor_class"] != state.target:
            state = replace(
                state,
                prior_revision=anchor,
                status="proven",
                reason="contiguous_transition",
                stopped=True,
            )
        else:
            state = replace(
                state,
                entry_revision=member["anchor_entry_talk_rev_id"],
                entry_timestamp=member["anchor_entry_timestamp"],
                prior_revision=member["anchor_prior_talk_rev_id"],
                status=member["anchor_transition_status"],
                reason="earliest_visible"
                if member["anchor_prior_talk_rev_id"] is None
                else "contiguous_transition",
                expected_revision=member["anchor_prior_talk_rev_id"] or 0,
                stopped=True,
            )
    return {
        **member,
        "banner_entry_talk_rev_id": state.entry_revision,
        "banner_entry_timestamp": state.entry_timestamp,
        "banner_prior_talk_rev_id": state.prior_revision,
        "banner_transition_status": state.status,
        "reason": state.reason,
        "cursor_revision": state.cursor_revision,
        "cursor_timestamp": state.cursor_timestamp,
        "expected_revision": state.expected_revision,
        "attempted_at": dt.datetime.now(dt.UTC),
    }


def _attempt_batch(  # ruff: ignore[too-many-arguments] - Keep source, proof scope and facts explicit.
    site: BaseSite,
    pending: pl.DataFrame,
    aliases: tuple[str, ...],
    budget: HistoryBudget,
    shell_aliases: tuple[str, ...],
    *,
    facts: BannerFacts | None = None,
) -> list[dict]:
    """Advance selected talks through shared fifty-content API requests.

    Returns:
        Independent checkpoint rows, including resumable partial scans.
        Replica failures use the existing bounded SDK fallback.
    """
    if pending.is_empty():
        return []
    extract = partial(
        banner_class,
        site=site,
        aliases=aliases,
        shell_aliases=shell_aliases,
        preserve_blank=True,
    )

    def parse(page: int, revision: HistoricalRevision) -> str | None:
        """Return the exact grade for a verified talk revision."""
        if facts is None:
            return extract(revision.text)
        return facts.grade(
            page,
            revision.revision_id,
            revision.text,
            extract,
        )

    return _scan(site, pending, budget, parse)


def _scan(
    site: BaseSite,
    pending: pl.DataFrame,
    budget: HistoryBudget,
    parse: Callable[[int, HistoricalRevision], str | None],
) -> list[dict]:
    """Return bounded progress for every admitted exact owner."""
    members = {
        row["talk_page_id"]: row for row in pending.iter_rows(named=True)
    }
    states = {page: _initial_progress(row) for page, row in members.items()}
    attempted = set()
    missing = set()
    try:
        for batch in read_talk_revision_batches(
            site,
            {
                page: state.expected_revision
                for page, state in states.items()
                if state.expected_revision is not None
            },
            budget=budget,
            stops={
                page: row["anchor_talk_rev_id"]
                for page, row in members.items()
            },
            active=lambda page: (
                not states[page].stopped
                and states[page].expected_revision
                != members[page]["anchor_talk_rev_id"]
            ),
            missing=missing,
        ):
            for page, revision in batch:
                state, member = states[page], members[page]
                if (
                    state.stopped
                    or state.expected_revision == member["anchor_talk_rev_id"]
                ):
                    continue
                attempted.add(page)
                states[page] = _advance_revision(
                    state,
                    revision,
                    member["title"],
                    parse(page, revision),
                    observed_at=member["observed_at"],
                )
    except OSError, ValueError, SQLAlchemyError:
        if attempted or selected_base(site.dbName()) is not None:
            _LOG.warning(
                "Rating-history batch failed. Retained valid progress.",
            )
        else:
            _LOG.warning(
                "Rating-history replica unavailable; using SDK history.",
            )
            rows = []
            for row in members.values():
                if not budget.admit():
                    break
                try:
                    rows.append(
                        _attempt(site, row, budget, parse),
                    )
                except Exception as error:  # ruff: ignore[blind-except] - Preserve independent source coverage.
                    _LOG.warning(
                        "Rating history unavailable for page %s (%s).",
                        row["page_id"],
                        type(error).__name__,
                    )
                    rows.append({
                        **row,
                        "attempted_at": dt.datetime.now(dt.UTC),
                    })
            return rows
    states.update({
        page: replace(
            states[page],
            reason="history_gap",
            stopped=True,
        )
        for page in missing
    })
    return [
        _progress_row(members[page], states[page])
        for page in members
        if page in attempted or page in missing
    ]


def refresh_rating_history(  # ruff: ignore[too-many-arguments] - Explicit source, runtime and admission bounds.
    site: BaseSite,
    membership: pl.DataFrame,
    *,
    runtime: Path = Path(),
    max_requests: int = 10,
    time_budget: float = 30,
    should_yield: Callable[[], bool] | None = None,
    observed_at: dt.datetime | None = None,
) -> None:
    """Refresh article/list ratings with bounded history checkpoints.

    Args:
        site: Existing Chinese Wikipedia client.
        membership: Complete current replica cohort with talk IDs.
        runtime: Runtime root for durable range facts.
        max_requests: Maximum article attempts per pass.
        time_budget: Seconds admitting further paced source operations.
        should_yield: Existing foreground-work priority callback.
        observed_at: Actual UTC observation of the supplied membership.

    Raises:
        ValueError: The site belongs to a different project.
    """
    if site.dbName() != "zhwiki":
        message = "Rating history requires Chinese Wikipedia."
        raise ValueError(message)
    budget = HistoryBudget(monotonic() + time_budget, should_yield)
    if max_requests <= 0 or not budget.admit(local=True):
        return
    try:  # ruff: ignore[too-many-statements-in-try-clause] - One optional pass preserves independent products.
        aliases = template_aliases(site, BANNER_TEMPLATE)
        shell_aliases = template_aliases(
            site,
            SHELL_TEMPLATE,
        )
        profile = assessment_profile("zhwiki", "电子游戏")
        metadata = (
            sorted(aliases),
            sorted(shell_aliases),
            asdict(profile),
        )
        parser = _parser_identity(CONTRACT, metadata, site=site)
        versions = RevisionStore.for_wiki(
            runtime,
            "zhwiki",
        ).talk_visibility_versions()
        members = (
            _members(
                membership,
                parser,
                observed_at or dt.datetime.now(dt.UTC),
            )
            .drop("visibility_version")
            .join(versions, on="talk_page_id", how="left", validate="m:1")
            .select(list(store.MEMBER_SCHEMA))
        )
        frame = store.checkpoint(
            runtime,
            members=members,
            persist=False,
        )
        pending = (
            frame
            .join(members.select("page_id"), on="page_id", how="semi")
            .filter(
                (pl.col("banner_transition_status") != "proven").fill_null(
                    value=True,
                )
                & (pl.col("reason") != "earliest_visible").fill_null(
                    value=True,
                )
                & (
                    ~pl.col("reason").is_in([
                        "unknown_interval",
                        "cohort_mismatch",
                        "list_cohort_mismatch",
                        "automatic_list",
                        "automatic_grade",
                        "automatic_interval",
                    ])
                ).fill_null(value=True)
                & pl.col("talk_page_id").is_not_null()
                & pl.col("scanned_talk_rev_id").is_not_null(),
            )
            .sort("attempted_at", "page_id", nulls_last=False)
            .head(max_requests)
        )
        with BannerFacts(runtime, "zhwiki", parser) as facts:
            rows = _attempt_batch(
                site,
                pending,
                aliases,
                budget,
                shell_aliases,
                facts=facts,
            )
        store.checkpoint(
            runtime,
            members=members,
            update=pl.DataFrame(rows, schema=store.INFERENCE_SCHEMA)
            if rows
            else None,
        )
    except Exception as error:  # ruff: ignore[blind-except] - Optional B history preserves newsletter collection.
        _LOG.warning(
            "Rating history collection unavailable (%s).",
            type(error).__name__,
            exc_info=True,
        )
