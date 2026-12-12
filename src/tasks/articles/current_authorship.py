"""Collect current article attribution and assessment cutoff metadata.

Current attribution uses exact article heads. Assessment cutoff IDs use
replica metadata and do not trigger an attribution request.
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
from shared.sources import wikiwho
from shared.sources.assessment_history import HistoryBudget
from shared.sources.quarry.assessment import first_revisions, listing_revisions
from shared.sources.quarry.revisions import (
    ARTICLE_TIMELINE_BATCH_SIZE,
    article_revision_editors,
)
from tasks.articles.authorship import (
    attribution_throttled,
    revision_contributors,
    score_revision_content,
)
from tasks.articles.authorship_text import eligible_bytes, score_tokens
from tasks.articles.local_authorship import replay
from tasks.zhwiki.assessment_banner import CONTRACT as BANNER_CONTRACT

if TYPE_CHECKING:
    from collections.abc import Callable

    from pywikibot.site import BaseSite

    from shared.sources.quarry.revisions import ArticleRevision

_LOG = logging.getLogger(__name__)
_UNAVAILABLE_REVISION_HTTP = {400, 404, 410, 413, 422}


def collect_revision(
    member: dict,
    site: BaseSite,
    *,
    archive: RevisionStore | None = None,
    budget: HistoryBudget | None = None,
) -> pl.DataFrame:
    """Attribute the exact observed article revision.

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
        DeferredError: API throttling with no configured replay store.
        OSError: A source or the revision archive is unavailable.
    """
    try:
        return _api_evidence(member, site)
    except (OSError, ValueError, wikiwho.DeferredError) as error:
        if archive is None:
            raise
        attribution_throttled(error)
        _LOG.info(
            "Replaying page %s revision %s after a WikiWho failure (%s).",
            member["page_id"],
            member["revision_id"],
            type(error).__name__,
        )
    local = replay(site, archive, member, budget or HistoryBudget())
    scored = score_tokens(
        local.tokens,
        local.text,
        site=site,
        include_template_values=member.get("grade") in {"FL", "AL", "BL"},
    )
    total = eligible_bytes(local.text)
    return _evidence(
        member,
        revision_contributors(scored, site, total, names=local.editors),
        total=total,
        contract=store.LOCAL_CONTRACT,
        revision_timestamp=local.target.timestamp,
        creation=local.creation,
    )


def _api_evidence(member: dict, site: BaseSite) -> pl.DataFrame:
    """Score a WikiWho API snapshot for an exact revision.

    Returns:
        Evidence for the current revision with its scoring contract.

    Raises:
        ValueError: The API did not supply usable attribution.
    """
    revisions = wikiwho.revisions(member["page_id"]).with_columns(
        pl.col("timestamp").str.to_datetime(time_zone="UTC"),
    )
    current = revisions.filter(pl.col("revision_id") == member["revision_id"])
    if (
        current.height != 1
        or revisions["revision_id"].n_unique() != revisions.height
        or revisions["timestamp"].null_count()
    ):
        message = "WikiWho has not processed the exact current revision."
        raise ValueError(message)
    revision_timestamp = current["timestamp"].item()
    tokens = wikiwho.range_tokens(
        member["title"],
        member["page_id"],
        member["revision_id"],
    ).join(
        revisions,
        left_on="origin",
        right_on="revision_id",
        how="left",
        validate="m:1",
    )
    if (
        tokens.is_empty()
        or tokens.filter(
            pl.col("timestamp").is_null()
            | (pl.col("timestamp") > pl.lit(revision_timestamp)),
        ).height
    ):
        message = "WikiWho token origins exceed the exact current revision."
        raise ValueError(message)
    scored, total, contract = score_revision_content(
        tokens,
        member,
        site,
        member["revision_id"],
    )
    if total <= 0:
        message = "The current revision has no attributable content bytes."
        raise ValueError(message)
    return _evidence(
        member,
        revision_contributors(scored, site, total),
        total=total,
        contract=store.CONTRACT
        if contract == authorship_store.CONTRACT
        else store.FALLBACK_CONTRACT,
        revision_timestamp=revision_timestamp,
    )


def _evidence(  # ruff: ignore[too-many-arguments] - Shared exact-revision record.
    member: dict,
    contributors: pl.DataFrame,
    *,
    total: int,
    contract: str,
    revision_timestamp: dt.datetime,
    creation: ArticleRevision | None = None,
) -> pl.DataFrame:
    """Bind scored evidence to its exact current revision.

    Returns:
        One row with contributors, scoring contract and source timing.
    """
    return pl.DataFrame(
        [
            {
                **{key: member[key] for key in store.KEY},
                "contract": contract,
                "eligible_bytes": total,
                "revision_timestamp": revision_timestamp,
                "creation_revision": creation.revision_id
                if creation
                else None,
                "creation_timestamp": creation.timestamp if creation else None,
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
        except Exception as error:  # ruff: ignore[blind-except] - Optional source errors retain durable retry progress.
            _LOG.warning(
                "Current authorship unavailable for page %s revision %s (%s).",
                member["page_id"],
                member["revision_id"],
                type(error).__name__,
            )
            if attribution_throttled(error) or not (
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
) -> None:
    """Collect only missing exact current revisions for the hourly view.

    First attempts start with the most recent saved assessments.
    Failed requests keep a fair retry position across process restarts.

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
    """
    profile = assessment_profile("zhwiki", "电子游戏")
    members = (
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
                label.code for label in profile.classes if label.is_article
            ]),
        )
        .select(
            "page_id",
            pl.col("page_revision").alias("revision_id"),
            pl.col("full_title").alias("title"),
            "grade",
            pl.lit(observed_at or dt.datetime.now(dt.UTC)).alias(
                "observed_at",
            ),
            *(
                (pl.col(name) if name in membership.columns else pl.lit(None))
                .cast(pl.Int64)
                .alias(name)
                for name in ("talk_page_id", "talk_revision")
            ),
        )
        .cast(store.TARGET_SCHEMA)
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
    editor_heads = (
        members
        .join(
            tables["editors"].select(store.KEY),
            on=store.KEY,
            how="anti",
        )
        .sort("page_id")
        .head(min(max_requests, ARTICLE_TIMELINE_BATCH_SIZE))
    )
    _refresh_public_editors(site, runtime, editor_heads, budget)
    identity = ["page_id", "grade", "talk_page_id", "talk_revision"]
    dates = quality_analysis.load_articles(runtime).select(
        "page_id",
        "grade",
        "talk_page_id",
        pl.col("talk_revision_id").alias("talk_revision"),
        pl.col("listed_date").cast(pl.Datetime("us", "UTC")),
    )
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
    selections = dict(pending.select("revision_id", "page_id").iter_rows())
    try:
        with wikiwho.preloaded_revision_sources(site, selections) as contents:
            if unavailable_revisions is not None:
                still_visible = [
                    revision
                    for revision, content in contents.items()
                    if content is not None
                ]
                pending = pending.filter(
                    pl.col("revision_id").is_in(still_visible),
                )
            evidence, attempts = _collect_pending(
                site,
                pending,
                RevisionStore.for_wiki(runtime, "zhwiki"),
                budget,
            )
    except OSError, SQLAlchemyError, ValueError:
        _LOG.warning(
            "Could not verify source text for current attribution.",
            exc_info=True,
        )
        return
    store.checkpoint(
        runtime,
        targets=targets,
        evidence=evidence,
        attempts=pl.DataFrame(attempts, schema=store.ATTEMPT_SCHEMA),
    )


def _refresh_public_editors(
    site: BaseSite,
    runtime: Path,
    heads: pl.DataFrame,
    budget: HistoryBudget,
) -> None:
    """Checkpoint public editor names independently of attribution."""
    if heads.is_empty() or not budget.admit():
        return
    try:
        editors = article_revision_editors(
            site,
            dict(heads.select(store.KEY).iter_rows()),
        )
        store.checkpoint(runtime, editors=editors)
    except OSError, SQLAlchemyError, ValueError, pl.exceptions.PolarsError:
        _LOG.warning("Could not retain public article editors.", exc_info=True)
