"""Collect article/list rating dates from continuous talk ranges.

Paced exact-parent scans checkpoint the accumulated batch. Unchanged
talks reuse proof across article edits; unknown history stays pending.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import re
from copy import deepcopy
from dataclasses import asdict, replace
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING

import polars as pl
from sqlalchemy.exc import SQLAlchemyError

from data.articles import rating_history as store
from data.revisions import RevisionStore
from shared.assessment_profiles import assessment_profile
from shared.sources.assessment_history import (
    HistoryBudget,
    read_talk_revision_batches,
    read_talk_revisions,
)
from shared.sources.wiki import template_aliases
from tasks.articles.b_entry import (
    AssessmentRevision,
    EntryProgress,
    advance,
    begin,
)
from tasks.zhwiki.assessment_banner import (
    CONTRACT,
    LIST_TITLE_PATTERN,
    banner_class,
    has_blank_banner_class,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from pywikibot.site import BaseSite

    from shared.sources.assessment_history import HistoricalRevision

_LOG = logging.getLogger(__name__)
# Preserve completed proofs for grades unaffected by parser updates.
_CONTRACT_PREFIX = (
    "zh-vg-b-listing:92848131:92848137:95173241:91444890:"
    "95284439:95173400:95173398:"
)
_COMPLETED_PROOF_PREVIOUS_CONTRACT = _CONTRACT_PREFIX + "2"
_COMPLETED_PROOF_CURRENT_CONTRACT = _CONTRACT_PREFIX + "3"
_PREVIOUS_CLASS_PRECEDENCE_CONTRACT = _CONTRACT_PREFIX + "4"
_PREVIOUS_CHECKLIST_CONTRACT = _CONTRACT_PREFIX + "5"
_COMPLETED_PROOF_MIGRATIONS = {
    _COMPLETED_PROOF_CURRENT_CONTRACT: (
        _COMPLETED_PROOF_PREVIOUS_CONTRACT,
        (),
    ),
    _PREVIOUS_CHECKLIST_CONTRACT: (
        _PREVIOUS_CLASS_PRECEDENCE_CONTRACT,
        ("B", "C"),
    ),
    _CONTRACT_PREFIX + "6": (
        _PREVIOUS_CHECKLIST_CONTRACT,
        ("B", "Unassessed"),
    ),
}


def _parser_identity(
    contract: str,
    metadata: tuple,
) -> str:
    """Bind parser semantics while ignoring importance display colors.

    Returns:
        The complete identity used for current and compatible old facts.
        Importance colors retain their pre-theme defaults in the key,
        preserving existing completed and partial history evidence.
    """
    metadata = deepcopy(metadata)
    for dimension in ("importance", "compatibility_importance"):
        for label in metadata[2].get(dimension, ()):
            label["color"] = None
            label["color_variants"] = ()
    return hashlib.sha256(
        json.dumps([contract, *metadata]).encode(),
    ).hexdigest()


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
            profile.expression(
                "pa_class",
                "class",
                preserve_unknown=False,
            ).alias("grade"),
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
        .cast(store.MEMBER_SCHEMA)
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


def _advance_revision(  # ruff: ignore[too-many-arguments] - Keep the exact revision and its wiki context together.
    state: EntryProgress,
    revision: HistoricalRevision,
    title: str,
    site: BaseSite,
    aliases: tuple[str, ...],
    *,
    shell_aliases: tuple[str, ...],
) -> EntryProgress:
    """Advance the proof and explain an automatic List mismatch.

    Returns:
        The new proof state, with a reason when the observed List grade
        comes from the title and the banner grade is blank.
    """
    grade = banner_class(
        revision.text,
        site,
        aliases,
        shell_aliases=shell_aliases,
    )
    state = advance(
        state,
        AssessmentRevision(
            revision.revision_id,
            revision.parent_id,
            revision.timestamp,
            grade,
        ),
    )
    if (
        state.reason != "cohort_mismatch"
        or state.target != "列表"
        or not re.search(LIST_TITLE_PATTERN, title)
    ):
        return state
    blank = has_blank_banner_class(
        revision.text,
        site,
        aliases,
        shell_aliases=shell_aliases,
    )
    return replace(
        state,
        reason="automatic_list" if blank else "list_cohort_mismatch",
    )


def _legacy_list_mismatch() -> pl.Expr:
    """Find List mismatches from before automatic grade detection.

    Returns:
        A filter for unresolved title-based candidates.
    """
    return (
        (pl.col("reason") == "cohort_mismatch")
        & (pl.col("class") == "列表")
        & pl.col("title").str.contains(LIST_TITLE_PATTERN)
    )


def _attempt(
    site: BaseSite,
    member: dict,
    aliases: tuple[str, ...],
    budget: HistoryBudget,
    shell_aliases: tuple[str, ...],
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
            site,
            aliases,
            shell_aliases=shell_aliases,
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


def _attempt_batch(
    site: BaseSite,
    pending: pl.DataFrame,
    aliases: tuple[str, ...],
    budget: HistoryBudget,
    shell_aliases: tuple[str, ...],
) -> list[dict]:
    """Advance selected talks through shared fifty-content API requests.

    Returns:
        Independent checkpoint rows, including resumable partial scans.
        Replica failures use the existing bounded SDK fallback.
    """
    if pending.is_empty():
        return []
    members = {
        row["talk_page_id"]: row for row in pending.iter_rows(named=True)
    }
    states = {page: _initial_progress(row) for page, row in members.items()}
    attempted = set()
    missing = set()
    try:
        for batch in read_talk_revision_batches(
            site,
            {page: state.expected_revision for page, state in states.items()},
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
                    site,
                    aliases,
                    shell_aliases=shell_aliases,
                )
    except OSError, ValueError, SQLAlchemyError:
        if attempted:
            _LOG.warning(
                "Rating-history batch failed; retained parsed progress.",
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
                        _attempt(site, row, aliases, budget, shell_aliases),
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
    """
    budget = HistoryBudget(monotonic() + time_budget, should_yield)
    if max_requests <= 0 or not budget.admit():
        return
    try:  # ruff: ignore[too-many-statements-in-try-clause] - One optional pass preserves independent products.
        aliases = template_aliases(site, "Template:WikiProject Video games")
        shell_aliases = template_aliases(
            site,
            "Template:WikiProject banner shell",
        )
        profile = assessment_profile("zhwiki", "电子游戏")
        metadata = (
            sorted(aliases),
            sorted(shell_aliases),
            asdict(profile),
        )
        parser = _parser_identity(CONTRACT, metadata)
        migration = None
        if previous := _COMPLETED_PROOF_MIGRATIONS.get(CONTRACT):
            previous_contract, changed_grades = previous
            migration = (
                _parser_identity(previous_contract, metadata),
                parser,
                tuple(
                    label.raw_value
                    for label in profile.classes
                    if label.code in changed_grades
                ),
            )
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
            completed_parser_migration=migration,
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
                    ])
                    | _legacy_list_mismatch()
                ).fill_null(value=True)
                & pl.col("talk_page_id").is_not_null()
                & pl.col("scanned_talk_rev_id").is_not_null(),
            )
            .sort("attempted_at", "page_id", nulls_last=False)
            .head(max_requests)
        )
        rows = _attempt_batch(
            site,
            pending,
            aliases,
            budget,
            shell_aliases,
        )
        store.checkpoint(
            runtime,
            members=members,
            completed_parser_migration=migration,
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
