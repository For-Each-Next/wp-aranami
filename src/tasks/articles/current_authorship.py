"""Collect current article attribution and assessment cutoff metadata.

Current attribution replays public text through the exact article heads.
Assessment cutoff IDs use replica metadata independently of attribution.
"""

from __future__ import annotations

import datetime as dt
import logging
import math
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING
from urllib.error import HTTPError

import polars as pl
from sqlalchemy.exc import SQLAlchemyError

from data.articles import (
    authorship_store,
    current_authorship as store,
    quality_analysis,
    rating_history as assessment_inference,
)
from data.revisions import RevisionStore
from shared.assessment_profiles import assessment_profile
from shared.sources.assessment_history import HistoryBudget
from shared.sources.quarry.assessment import first_revisions, listing_revisions
from shared.sources.quarry.revisions import (
    ARTICLE_CREATOR_BATCH_SIZE,
    ARTICLE_TIMELINE_BATCH_SIZE,
    article_revision_creators,
    article_revision_editors,
)
from tasks.articles.authorship import revision_contributors
from tasks.articles.authorship_text import eligible_bytes, score_tokens
from tasks.articles.local_authorship import ReplayDeferredError, replay
from tasks.zhwiki.assessment_banner import CONTRACT as BANNER_CONTRACT

if TYPE_CHECKING:
    from collections.abc import Callable

    from pywikibot.site import BaseSite

    from shared.assessment_profiles import AssessmentProfile

_LOG = logging.getLogger(__name__)
_UNAVAILABLE_REVISION_HTTP = {400, 404, 410, 413, 422}
_CURRENT_RETRY = dt.timedelta(hours=1)
_CREATOR_RECHECK = dt.timedelta(days=1)
_CREATOR_BATCHES = 4
_EDITOR_BATCHES = 8


def collect_revision(
    member: dict,
    site: BaseSite,
    *,
    archive: RevisionStore,
    budget: HistoryBudget | None = None,
) -> pl.DataFrame:
    """Attribute the exact observed article revision from saved history.

    Args:
        member: Validated page ID, revision ID and title from the
            cohort.
        site: Existing Chinese Wikipedia source client.
        archive: Durable revision store for local replay.
        budget: The collection pass's deadline and yield callback.

    Returns:
        Complete current-revision provenance with all token
        contributors.

    Raises:
        ValueError: The exact revision could not be attributed.
        OSError: A source or the revision archive is unavailable.
    """  # ruff: ignore[docstring-extraneous-exception] - Replay and scoring errors propagate.
    local = replay(site, archive, member, budget or HistoryBudget())
    scored = score_tokens(
        local.tokens,
        local.text,
        site=site,
        include_template_values=member.get("grade") in {"FL", "AL", "BL"},
    )
    total = eligible_bytes(local.text)
    contributors = revision_contributors(scored, total, names=local.editors)
    return pl.DataFrame(
        [
            {
                **{key: member[key] for key in store.KEY},
                "contract": store.LOCAL_CONTRACT,
                "eligible_bytes": total,
                "revision_timestamp": local.target.timestamp,
                "creation_revision": local.creation.revision_id,
                "creation_timestamp": local.creation.timestamp,
                "fetched_at": dt.datetime.now(dt.UTC),
                "contributors": contributors.to_dicts(),
            },
        ],
        schema=store.EVIDENCE_SCHEMA,
    )


def refresh_rating_cutoffs(  # ruff: ignore[too-many-arguments]
    site: BaseSite,
    membership: pl.DataFrame,
    *,
    runtime: Path = Path(),
    max_requests: int = 2,
    time_budget: float = 30,
    should_yield: Callable[[], bool] | None = None,
    observed_at: dt.datetime | None = None,
) -> None:
    """Resolve article revision IDs at saved assessment timestamps.

    Args:
        site: Existing Chinese Wikipedia client.
        membership: Complete current replica project rows.
        runtime: Runtime root containing saved assessment cutoffs.
        max_requests: Maximum page identities in a replica lookup.
        time_budget: Seconds admitting the bounded replica lookup.
        should_yield: Optional signal to defer the next lookup.
        observed_at: Actual source-observation time. Supply this when
            reusing previously captured membership rows.

    Raises:
        ValueError: An attempt or elapsed-time bound is invalid.
    """
    if max_requests < 0 or not math.isfinite(time_budget) or time_budget < 0:
        message = "Rating cutoffs require nonnegative finite bounds."
        raise ValueError(message)
    try:
        _refresh_cutoffs(
            site,
            membership,
            runtime,
            max_requests,
            time_budget,
            should_yield=should_yield,
            observed_at=observed_at,
        )
    except OSError, SQLAlchemyError, ValueError, pl.exceptions.PolarsError:
        _LOG.warning(
            "Could not refresh article assessment cutoff revisions.",
            exc_info=True,
        )


def _refresh_cutoffs(  # ruff: ignore[too-many-arguments]
    site: BaseSite,
    membership: pl.DataFrame,
    runtime: Path,
    max_requests: int,
    time_budget: float,
    *,
    should_yield: Callable[[], bool] | None,
    observed_at: dt.datetime | None,
) -> None:
    """Checkpoint assessment cutoffs using only replica metadata."""
    now = observed_at or dt.datetime.now(dt.UTC)
    tables = store.checkpoint(
        runtime,
        members=store.prepare_membership(
            membership,
            now,
            assessment_inference.load(runtime)["inference"],
            banner_contract=BANNER_CONTRACT,
        ),
    )
    if max_requests == 0 or time_budget == 0:
        return
    budget = HistoryBudget(monotonic() + time_budget, should_yield)
    pending = store.pending_cutoffs(tables).head(max_requests)
    if pending.is_empty() or not budget.admit():
        return
    resolved = _resolve_cutoffs(site, pending)
    new_members = pl.concat([
        tables["members"].join(
            resolved.select("page_id"),
            on="page_id",
            how="anti",
        ),
        resolved,
    ]).sort("page_id")
    store.checkpoint(
        runtime,
        members=new_members,
        attempts=resolved
        .filter(pl.col("revision_id").is_null())
        .select(
            *store.KEY,
            pl.lit(dt.datetime.now(dt.UTC)).alias("attempted_at"),
        )
        .cast(store.ATTEMPT_SCHEMA),
    )


def _collect_pending(
    site: BaseSite,
    pending: pl.DataFrame,
    archive: RevisionStore,
    budget: HistoryBudget,
) -> tuple[pl.DataFrame, list[dict]]:
    """Accumulate bounded token evidence and retry times in memory.

    Returns:
        Successful exact revisions and actual attempt times.
    """
    successes = []
    attempts = []
    for member in pending.iter_rows(named=True):
        if not budget.admit():
            break
        try:
            evidence = collect_revision(
                member, site, archive=archive, budget=budget
            )
        except ReplayDeferredError:
            continue
        except Exception as error:  # ruff: ignore[blind-except] - Optional source errors retain durable retry progress.
            _LOG.warning(
                "Current authorship unavailable for page %s revision %s (%s).",
                member["page_id"],
                member["revision_id"],
                type(error).__name__,
            )
            if isinstance(error, HTTPError):
                error.close()
            if not (
                isinstance(error, ValueError)
                or (
                    isinstance(error, HTTPError)
                    and error.code in _UNAVAILABLE_REVISION_HTTP
                )
            ):
                # Transport failures leave this revision due.
                break
        else:
            successes.append(evidence)
        attempts.append({
            **{key: member[key] for key in store.KEY},
            "attempted_at": dt.datetime.now(dt.UTC),
        })
    return pl.concat([
        pl.DataFrame(schema=store.EVIDENCE_SCHEMA),
        *successes,
    ]), attempts


def _resolve_cutoffs(
    site: BaseSite,
    pending: pl.DataFrame,
) -> pl.DataFrame:
    """Resolve missing cutoffs while retaining successful facts.

    Returns:
        Selected pending rows with any cutoffs proved by the replica.
    """
    selected = listing_revisions(
        site,
        dict(pending.select("page_id", "listing_timestamp").iter_rows()),
    )
    resolved = [
        (page_id, cutoff[0], cutoff[1])
        for page_id, cutoff in selected.items()
        if cutoff is not None
    ]
    if not resolved:
        return pending
    updates = pl.DataFrame(
        resolved,
        schema={
            "page_id": pl.Int64,
            "_revision": pl.Int64,
            "_timestamp": pl.Datetime("us", "UTC"),
        },
        orient="row",
    )
    return (
        pending
        .join(updates, on="page_id", how="left", maintain_order="left")
        .with_columns(
            pl.coalesce("_revision", "revision_id").alias("revision_id"),
            pl.coalesce("_timestamp", "article_timestamp").alias(
                "article_timestamp",
            ),
        )
        .drop("_revision", "_timestamp")
    )


def _complete_creation_metadata(
    site: BaseSite,
    tables: dict[str, pl.DataFrame],
    limit: int,
) -> pl.DataFrame:
    """Fill missing saved range starts without token rereads.

    Returns:
        Existing evidence rows with newly proved creation metadata.
    """
    missing = (
        tables["evidence"]
        .join(tables["targets"].select(store.KEY), on=store.KEY, how="semi")
        .filter(pl.col("creation_revision").is_null())
        .head(limit)
    )
    if missing.is_empty():
        return missing
    first = first_revisions(site, missing["page_id"].to_list())
    updates = []
    for row in missing.iter_rows(named=True):
        birth = first.get(row["page_id"])
        if birth is not None and birth[1] <= row["revision_timestamp"]:
            updates.append({
                **row,
                "creation_revision": birth[0],
                "creation_timestamp": birth[1],
            })
    return pl.DataFrame(updates, schema=store.EVIDENCE_SCHEMA)


def _current_articles(
    membership: pl.DataFrame, profile: AssessmentProfile
) -> pl.DataFrame:
    """Select the graded subject pages eligible for current evidence.

    Returns:
        Mainspace, nonredirect members with canonical article grades.
    """
    return membership.with_columns(
        profile.expression("pa_class", "class", preserve_unknown=False).alias(
            "grade",
        ),
    ).filter(
        (pl.col("page_namespace") == 0)
        & (pl.col("page_is_redirect") == 0)
        & pl.col("grade").is_in([
            label.code for label in profile.classes if label.is_article
        ]),
    )


def _current_members(
    membership: pl.DataFrame,
    profile: AssessmentProfile,
    observed_at: dt.datetime,
) -> pl.DataFrame:
    """Bind current targets and their optional talk metadata.

    Returns:
        Exact article heads and the matching assessment identities.
    """
    return (
        _current_articles(membership, profile)
        .select(
            "page_id",
            pl.col("page_revision").alias("revision_id"),
            pl.col("full_title").alias("title"),
            "grade",
            pl.lit(observed_at).alias("observed_at"),
            *(
                (pl.col(name) if name in membership.columns else pl.lit(None))
                .cast(pl.Int64)
                .alias(name)
                for name in ("talk_page_id", "talk_revision")
            ),
        )
        .cast(store.TARGET_SCHEMA)
    )


def refresh_article_creators(
    site: BaseSite,
    membership: pl.DataFrame,
    *,
    runtime: Path,
    time_budget: float,
    should_yield: Callable[[], bool],
) -> None:
    """Checkpoint public creators directly from observed article heads.

    Args:
        site: Existing Chinese Wikipedia source client.
        membership: Current project membership and exact article heads.
        runtime: Runtime root for the creator observations.
        time_budget: Seconds admitting bounded creator reads.
        should_yield: Check for cancellation or higher-priority work.
    """
    if time_budget <= 0 or should_yield():
        return
    deadline = monotonic() + time_budget
    heads = (
        _current_articles(membership, assessment_profile("zhwiki", "电子游戏"))
        .select("page_id", pl.col("page_revision").alias("revision_id"))
        .cast({name: store.TARGET_SCHEMA[name] for name in store.KEY})
        .filter(pl.all_horizontal(pl.col(store.KEY) > 0))
    )
    _refresh_creators(
        site, runtime, heads, HistoryBudget(deadline, should_yield)
    )


def refresh_article_editor_histories(  # ruff: ignore[too-many-arguments] - Bind the exact observations and the caller's budget.
    site: BaseSite,
    membership: pl.DataFrame,
    *,
    runtime: Path,
    time_budget: float,
    should_yield: Callable[[], bool],
    observed_at: dt.datetime | None = None,
    unavailable_revisions: pl.DataFrame,
) -> None:
    """Collect exact public editor evidence before token credit.

    Args:
        site: Existing Chinese Wikipedia source client.
        membership: Current project membership and exact article heads.
        runtime: Runtime root owning public editor histories.
        time_budget: Seconds admitting bounded editor batches.
        should_yield: Check for cancellation or higher-priority work.
        observed_at: Actual UTC time of the supplied membership.
        unavailable_revisions: Exact deleted or text-hidden heads.
    """
    if time_budget <= 0 or should_yield():
        return
    budget = HistoryBudget(monotonic() + time_budget, should_yield)
    now = dt.datetime.now(dt.UTC)
    targets = _current_members(
        membership,
        assessment_profile("zhwiki", "电子游戏"),
        observed_at or now,
    ).select(list(store.TARGET_SCHEMA))
    tables = store.checkpoint(
        runtime,
        targets=targets,
        unavailable_revisions=unavailable_revisions,
    )
    pending = (
        targets
        .filter(pl.col("grade").is_in(quality_analysis.GRADES))
        .select(store.KEY)
        .join(tables["targets"].select(store.KEY), on=store.KEY, how="semi")
        .join(tables["editors"].select(store.KEY), on=store.KEY, how="anti")
        .join(
            store.load_editor_attempts(runtime),
            on=store.KEY,
            how="left",
            validate="1:1",
        )
    )
    unavailable = unavailable_revisions.select(store.KEY)
    checked = pending.filter(
        ~pl.col("unavailable").fill_null(value=False)
    ).join(unavailable, on=store.KEY, how="semi")
    eligible = (
        pending
        .join(unavailable, on=store.KEY, how="anti")
        .filter(
            pl.col("attempted_at").is_null()
            | (pl.col("attempted_at") <= now - _CURRENT_RETRY),
        )
        .sort("attempted_at", "page_id")
        .head(_EDITOR_BATCHES * ARTICLE_TIMELINE_BATCH_SIZE)
        .select(store.KEY)
    )
    editors, attempts = _collect_public_editors(
        site, eligible, checked, budget
    )
    if editors is not None:
        tables = store.checkpoint(runtime, editors=editors)
    if editors is not None or attempts is not None:
        store.save_editor_attempts(
            runtime,
            attempts,
            targets=tables["targets"],
            editors=tables["editors"],
        )


def refresh_current_versions(  # ruff: ignore[too-many-arguments]
    site: BaseSite,
    membership: pl.DataFrame,
    *,
    runtime: Path = Path(),
    max_requests: int = 20,
    time_budget: float = 60,
    should_yield: Callable[[], bool] | None = None,
    observed_at: dt.datetime | None = None,
    unavailable_revisions: pl.DataFrame | None = None,
    collect_creators: bool = True,
) -> None:
    """Collect only missing exact current revisions for the hourly view.

    First attempts start with the most recent saved assessments.
    Recorded failures become eligible after a delay and retain their
    retry position across process restarts.

    Args:
        site: Existing Chinese Wikipedia source client.
        membership: Complete project rows with current article heads.
        runtime: Runtime root for targets, evidence and retry state.
        max_requests: Maximum exact-revision attempts in this pass.
        time_budget: Seconds admitting new attribution requests.
        should_yield: Check for cancellation or higher-priority work.
        observed_at: Actual UTC observation of the supplied membership.
        unavailable_revisions: Exact deleted or text-hidden revisions.
            When supplied, attribution requires readable source text.
        collect_creators: Admit creator reads when current attribution
            owns this pass's creator checkpoint.
    """
    profile = assessment_profile("zhwiki", "电子游戏")
    members = _current_members(
        membership, profile, observed_at or dt.datetime.now(dt.UTC)
    )
    targets = members.select(list(store.TARGET_SCHEMA))
    tables = store.checkpoint(
        runtime,
        targets=targets,
        unavailable_revisions=unavailable_revisions,
    )
    if (
        max_requests <= 0
        or time_budget <= 0
        or (should_yield is not None and should_yield())
    ):
        return
    deadline = monotonic() + time_budget
    try:
        creation = _complete_creation_metadata(site, tables, max_requests)
        if not creation.is_empty():
            store.checkpoint(runtime, evidence=creation)
    except OSError, SQLAlchemyError, ValueError, pl.exceptions.PolarsError:
        _LOG.warning(
            "Could not verify current article creation metadata.",
            exc_info=True,
        )
    if unavailable_revisions is not None:
        members = members.join(unavailable_revisions, on=store.KEY, how="anti")
    members = members.join(
        tables["targets"].select(store.KEY), on=store.KEY, how="semi"
    )
    budget = HistoryBudget(deadline, should_yield)
    if collect_creators:
        try:
            _refresh_creators(site, runtime, members.select(store.KEY), budget)
        except OSError, SQLAlchemyError, ValueError, pl.exceptions.PolarsError:
            _LOG.warning("Could not retain article creators.", exc_info=True)
    identity = ["page_id", "grade", "talk_page_id", "talk_revision"]
    dates = quality_analysis.load_articles(runtime).select(
        "page_id",
        "grade",
        "talk_page_id",
        pl.col("talk_revision_id").alias("talk_revision"),
        pl.col("listed_date").cast(pl.Datetime("us", "UTC")),
    )
    retry_before = dt.datetime.now(dt.UTC) - _CURRENT_RETRY
    pending = (
        members
        .join(
            authorship_store.complete_contributor_evidence(
                tables["evidence"],
            ).select(store.KEY),
            on=store.KEY,
            how="anti",
        )
        .join(tables["attempts"], on=store.KEY, how="left", validate="1:1")
        .filter(
            pl.col("attempted_at").is_null()
            | (pl.col("attempted_at") <= retry_before),
        )
        .join(dates, on=identity, how="left", validate="1:1")
        .join(
            tables["members"].select(*identity, "listing_timestamp"),
            on=identity,
            how="left",
            validate="1:1",
        )
        .sort(
            "attempted_at",
            pl.coalesce("listing_timestamp", "listed_date"),
            profile.expression(
                "grade",
                "class",
                field="order",
                preserve_unknown=False,
            ),
            "page_id",
            descending=[False, True, False, False],
            nulls_last=[False, True, False, False],
        )
        .head(max_requests)
        .select(list(store.TARGET_SCHEMA))
    )
    if pending.is_empty() or not budget.admit():
        return
    evidence, attempts = _collect_pending(
        site,
        pending,
        RevisionStore.for_wiki(runtime, "zhwiki"),
        budget,
    )
    store.checkpoint(
        runtime,
        targets=targets,
        evidence=evidence,
        attempts=pl.DataFrame(attempts, schema=store.ATTEMPT_SCHEMA),
    )


def _refresh_creators(
    site: BaseSite,
    runtime: Path,
    heads: pl.DataFrame,
    budget: HistoryBudget,
) -> None:
    """Verify missing and due creator names in indexed head batches."""
    if heads.is_empty():
        return
    checked_at = dt.datetime.now(dt.UTC)
    checked = store.load_creators(runtime).select(*store.KEY, "observed_at")
    pending = (
        heads
        .join(checked, on=store.KEY, how="left", validate="1:1")
        .filter(
            pl.col("observed_at").is_null()
            | (pl.col("observed_at") <= checked_at - _CREATOR_RECHECK),
        )
        .sort("observed_at", "page_id")
        .head(_CREATOR_BATCHES * ARTICLE_CREATOR_BATCH_SIZE)
        .select(store.KEY)
    )
    updates = []
    try:
        for batch in pending.iter_slices(ARTICLE_CREATOR_BATCH_SIZE):
            if not budget.admit():
                break
            names = article_revision_creators(site, dict(batch.iter_rows()))
            updates.append(
                batch.join(
                    names, on=store.KEY, how="left", validate="1:1"
                ).with_columns(pl.lit(checked_at).alias("observed_at")),
            )
    finally:
        if updates:
            store.save_creators(runtime, pl.concat(updates))


def _collect_public_editors(
    site: BaseSite,
    heads: pl.DataFrame,
    unavailable: pl.DataFrame,
    budget: HistoryBudget,
) -> tuple[pl.DataFrame | None, pl.DataFrame | None]:
    """Read bounded public histories and retain unresolved checks.

    Returns:
        Confirmed editor histories and unresolved attempts.
    """
    successes = []
    attempts = []
    if unavailable.height:
        attempts.append(_editor_attempt(unavailable, unavailable=True))
    for batch in heads.iter_slices(ARTICLE_TIMELINE_BATCH_SIZE):
        if not budget.admit():
            break
        try:
            editors = article_revision_editors(site, dict(batch.iter_rows()))
        except OSError, SQLAlchemyError, ValueError, pl.exceptions.PolarsError:
            _LOG.warning(
                "Could not read public article editors.", exc_info=True
            )
            attempts.append(_editor_attempt(batch, unavailable=False))
            break
        successes.append(editors)
        missing = batch.join(
            editors.select(store.KEY), on=store.KEY, how="anti"
        )
        if missing.height:
            attempts.append(_editor_attempt(missing, unavailable=True))
    return (
        pl.concat(successes) if successes else None,
        pl.concat(attempts) if attempts else None,
    )


def _editor_attempt(heads: pl.DataFrame, *, unavailable: bool) -> pl.DataFrame:
    """Describe exact heads that still lack a saved public editor list.

    Returns:
        A timestamped retry for each unresolved public history.
    """
    return heads.select(
        *store.KEY,
        pl.lit(dt.datetime.now(dt.UTC)).alias("attempted_at"),
        pl.lit(unavailable).alias("unavailable"),
    )
