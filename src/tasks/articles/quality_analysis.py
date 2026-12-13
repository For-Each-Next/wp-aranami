"""Measure changed quality articles for a saved Chinese project report.

Run bounded passes in a short-lived background worker. Existing article
revisions reuse measurements; saved Article history supplies listing
dates, including Bplus, without another talk-page content request.
"""

from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING

import polars as pl
from pywikibot.exceptions import Error

from data import revision_invalidations
from data.articles import (
    current_authorship,
    history_store,
    prose_measurements,
    quality_analysis as store,
)
from data.articles.storage import HISTORY_PATH
from shared.assessment_profiles import assessment_profile
from tasks import prose
lazy from tasks.articles.source_history import listing_observations

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from pywikibot.site import BaseSite


_LOG = logging.getLogger(__name__)
_BATCH_SIZE = 50
_SOURCE_KEY = ["page_id", "article_revision_id"]


@dataclass(frozen=True, slots=True)
class HeadVisibility:
    """Bind public and restricted heads to the supplied base rows.

    Attributes:
        public: Public subject page and revision IDs.
        unavailable: Restricted subject and talk revision identities.
    """

    public: pl.DataFrame
    unavailable: pl.DataFrame


def _listing_dates(
    members: pl.DataFrame,
    history: pl.DataFrame,
) -> pl.DataFrame:
    """Join local action order and independent histories' dated tails.

    Returns:
        Successful current-grade dates, with ambiguous order omitted.
        Action indices order one template only. Independent templates
        require dated, consistent tails; conflicting same-day outcomes
        remain unknown, and conflicting oldids never choose a version.
    """
    profile = assessment_profile("zhwiki", "电子游戏")
    # WAR stores the article group A for both article and list passes.
    selected = members.with_columns(
        pl
        .when(pl.col("grade") == "AL")
        .then(profile.expression("grade", "class", field="article_group"))
        .otherwise(pl.col("grade"))
        .alias("_current_grade"),
    )
    return (
        history
        .select(
            "page_id",
            "talk_page_id",
            pl.col("revision_id").alias("talk_revision_id"),
            "events",
        )
        .join(
            selected.select(
                "page_id",
                "talk_page_id",
                "talk_revision_id",
                "_current_grade",
            ),
            on=["page_id", "talk_page_id", "talk_revision_id"],
            how="inner",
            validate="1:1",
        )
        .explode("events", empty_as_null=False)
        .unnest("events")
        .filter(
            (pl.col("kind") == "quality")
            & (pl.col("grade") == pl.col("_current_grade")),
        )
        .with_columns(
            pl
            .col("parameter")
            .str.extract(
                r"^(?:history([1-9]\d*)_)?action([1-9]\d*)$",
                1,
            )
            .fill_null("1")
            .cast(pl.Int64)
            .alias("_history"),
            pl
            .col("parameter")
            .str.extract(
                r"^(?:history([1-9]\d*)_)?action([1-9]\d*)$",
                2,
            )
            .cast(pl.Int64)
            .alias("_action"),
        )
        .sort("page_id", "_history", "_action", maintain_order=True)
        .with_columns(
            (pl.col("date").forward_fill().diff().dt.total_days() < 0)
            .fill_null(value=False)
            .over("page_id", "_history")
            .alias("_reversed_date"),
            pl.col("_history").n_unique().over("page_id").alias("_histories"),
        )
        .with_columns(
            pl
            .col("_reversed_date")
            .any()
            .over("page_id")
            .alias("_contradiction"),
            pl
            .col("_action")
            .is_null()
            .any()
            .over("page_id")
            .alias("_unknown_order"),
        )
        .unique(
            subset=["page_id", "_history"],
            keep="last",
            maintain_order=True,
        )
        .filter(
            ~pl.col("_unknown_order")
            & ~((pl.col("_histories") > 1) & pl.col("_contradiction")),
        )
        .with_columns(
            pl.col("date").max().over("page_id").alias("_latest_date"),
            (
                pl.col("date").count().over("page_id")
                == pl.len().over("page_id")
            ).alias("_known_dates"),
        )
        .filter(
            pl.col("_known_dates")
            & (pl.col("date") == pl.col("_latest_date")),
        )
        .group_by("page_id")
        .agg(
            pl.col("date").first().alias("listed_date"),
            pl.col("action").n_unique().alias("_outcomes"),
            pl.col("action").first(),
            pl.col("oldid").drop_nulls().n_unique().alias("_oldids"),
            pl.col("oldid").drop_nulls().first().alias("listed_oldid"),
            pl.col("nomination_link").drop_nulls().n_unique().alias("_links"),
            pl
            .col("nomination_link")
            .drop_nulls()
            .first()
            .alias("listed_review_link"),
        )
        .filter((pl.col("_outcomes") == 1) & (pl.col("action") == "added"))
        .select(
            "page_id",
            "listed_date",
            pl
            .when(pl.col("_oldids") == 1)
            .then(pl.col("listed_oldid"))
            .otherwise(None)
            .alias("listed_oldid"),
            pl
            .when(pl.col("_links") == 1)
            .then(pl.col("listed_review_link"))
            .otherwise(None)
            .alias("listed_review_link"),
        )
    )


def prepare_membership(
    membership: pl.DataFrame,
    history: pl.DataFrame,
    observed_at: dt.datetime,
    b_members: pl.DataFrame | None = None,
) -> pl.DataFrame:
    """Prepare all current quality members with exact source identities.

    Args:
        membership: Shared complete project observation from replicas.
        history: Validated latest retained Article history snapshots.
        observed_at: Actual aware UTC time of this cohort observation.
        b_members: Saved B/BL cutoffs bound to current talk identities.

    Returns:
        Complete current quality rows with nullable prose and dates.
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
            profile
            .expression("pa_importance", "importance", preserve_unknown=False)
            .fill_null("Unknown")
            .alias("importance"),
        )
        .filter(
            (pl.col("page_namespace") == 0)
            & (pl.col("page_is_redirect") == 0)
            & pl.col("grade").is_in(store.GRADES),
        )
        .select(
            "page_id",
            pl.col("full_title").alias("title"),
            "grade",
            "importance",
            pl.col("page_revision").alias("article_revision_id"),
            "talk_page_id",
            pl.col("talk_revision").alias("talk_revision_id"),
            pl.col("page_length").alias("source_bytes"),
        )
    )
    dates = _listing_dates(members, history)
    if b_members is not None and b_members.height:
        b_dates = b_members.filter(
            pl.col("listing_timestamp").is_not_null(),
        ).select(
            "page_id",
            "grade",
            "talk_page_id",
            pl.col("talk_revision").alias("talk_revision_id"),
            pl.col("listing_timestamp").dt.date().alias("_b_date"),
            pl.col("revision_id").alias("_b_oldid"),
        )
        members = members.join(
            b_dates,
            on=["page_id", "grade", "talk_page_id", "talk_revision_id"],
            how="left",
            validate="1:1",
        )
    else:
        members = members.with_columns(
            pl.lit(None, dtype=pl.Date).alias("_b_date"),
            pl.lit(None, dtype=pl.Int64).alias("_b_oldid"),
        )
    return (
        members
        .join(dates, on="page_id", how="left", validate="1:1")
        .with_columns(
            pl.coalesce("listed_date", "_b_date").alias("listed_date"),
            pl.coalesce("listed_oldid", "_b_oldid").alias("listed_oldid"),
        )
        .with_columns(
            *(
                pl
                .when(pl.col("listed_date") <= pl.lit(observed_at.date()))
                .then(pl.col(name))
                .otherwise(None)
                .alias(name)
                for name in ("listed_date", "listed_oldid")
            ),
            pl.lit(observed_at).alias("observed_at"),
            pl
            .when(pl.col("grade").is_in(prose_measurements.ZH_LIST_GRADES))
            .then(
                pl.lit(prose.contract("zhwiki", include_template_values=True))
            )
            .otherwise(
                pl.lit(prose.contract("zhwiki", include_template_values=False))
            )
            .alias("measurement_contract"),
            *(
                pl.lit(None, dtype=store.ARTICLE_SCHEMA[name]).alias(name)
                for name in (
                    "prose_words",
                    "prose_characters",
                    "prose_bytes",
                    "measured_at",
                    "attempted_at",
                )
            ),
        )
        .select(list(store.ARTICLE_SCHEMA))
        .cast(pl.Schema(store.ARTICLE_SCHEMA))
    )


def _resolve_listing_versions(
    site: BaseSite,
    current: pl.DataFrame,
    runtime: Path,
) -> pl.DataFrame:
    """Fill missing article cutoffs from retained revision histories.

    Returns:
        Current rows with successful exact listing versions retained.
        Existing cutoffs and B/BL timestamp-owned cutoffs are untouched.
    """
    pending = current.filter(
        pl.col("listed_date").is_not_null()
        & pl.col("listed_oldid").is_null()
        & ~pl.col("grade").is_in(current_authorship.GRADES),
    )
    if pending.is_empty():
        return current
    cutoffs = {
        row["page_id"]: dt.datetime.combine(
            row["listed_date"] + dt.timedelta(days=1),
            dt.time(),
            dt.UTC,
        )
        - dt.timedelta(microseconds=1)
        for row in pending.iter_rows(named=True)
    }
    selected = listing_observations(
        site,
        cutoffs,
        runtime=runtime,
        heads=dict(
            pending.select("page_id", "article_revision_id").iter_rows()
        ),
    )
    resolved = pl.DataFrame(
        [
            {"page_id": key, "_listed_oldid": value[0]}
            for key, value in selected.items()
            if value is not None
        ],
        schema={"page_id": pl.Int64, "_listed_oldid": pl.Int64},
    )
    if resolved.is_empty():
        return current
    updates = (
        current
        .join(resolved, on="page_id", how="left")
        .with_columns(
            pl.coalesce("listed_oldid", "_listed_oldid").alias("listed_oldid"),
        )
        .drop("_listed_oldid")
    )
    return updates


def observe_heads(
    site: BaseSite,
    membership: pl.DataFrame,
) -> HeadVisibility:
    """Read exact visibility from the shared Replica observation.

    Returns:
        Public subject and restricted subject/talk identities. Missing
        visibility for a selected revision withholds its content.

    Raises:
        ValueError: The supplied base lacks its visibility contract.
    """
    if site.dbName() != "zhwiki" or not {
        "page_deleted",
        "talk_deleted",
    } <= set(membership.columns):
        message = "Quality analysis requires Chinese project visibility."
        raise ValueError(message)
    scope = membership.filter(
        (pl.col("page_namespace") == 0) & (pl.col("page_is_redirect") == 0),
    )
    visible = ((pl.col("page_deleted") & 1) == 0).fill_null(value=False)
    public = scope.filter(visible).select(
        "page_id",
        pl.col("page_revision").alias("article_revision_id"),
    )
    unavailable = (
        pl
        .concat([
            scope.filter(~visible).select(
                "page_id",
                pl.col("page_revision").alias("revision_id"),
            ),
            scope.filter(
                ((pl.col("talk_deleted") & 1) != 0).fill_null(value=True)
            ).select(
                pl.col("talk_page_id").alias("page_id"),
                pl.col("talk_revision").alias("revision_id"),
            ),
        ])
        .drop_nulls()
        .unique()
    )
    return HeadVisibility(public, unavailable)


def unavailable_heads(
    site: BaseSite,
    membership: pl.DataFrame,
) -> pl.DataFrame:
    """Check exact heads for source restrictions.

    Returns:
        Exact page and revision IDs confirmed unavailable.
    """
    return observe_heads(site, membership).unavailable


def _measure_pending(
    runtime: Path,
    site: BaseSite,
    pending: pl.DataFrame,
    should_pause: Callable[[], bool],
) -> Iterator[pl.DataFrame]:
    """Admit one bounded measurement batch at a time.

    Yields:
        Saved and measured updates ready for an atomic checkpoint.
    """
    for batch in pending.iter_slices(_BATCH_SIZE):
        if should_pause():
            break
        samples = batch.select(
            "page_id",
            pl.col("article_revision_id").alias("revision_id"),
            pl
            .col("grade")
            .is_in(prose_measurements.ZH_LIST_GRADES)
            .alias("list_prose"),
        )
        try:
            measured, _ = prose.collect(
                site,
                runtime,
                samples,
                stopped=should_pause,
            )
        except Error, OSError, ValueError:
            _LOG.warning(
                "Quality measurement batch unavailable.", exc_info=True
            )
            break
        if measured.is_empty():
            break
        yield (
            batch
            .drop(store.MEASURE_FIELDS)
            .join(
                measured.select(*prose_measurements.SCHEMA),
                on=store.MEASURE_KEY,
                how="inner",
                validate="1:1",
            )
            .select(*store.ARTICLE_SCHEMA)
        )


def refresh_quality_analysis(  # ruff: ignore[too-many-arguments] - Source, runtime and bounded admission are explicit.
    site: BaseSite,
    membership: pl.DataFrame,
    *,
    runtime: Path = Path(),
    max_pages: int = 50,
    time_budget: float = 60,
    should_yield: Callable[[], bool] | None = None,
    observed_at: dt.datetime,
    visibility: HeadVisibility | None = None,
) -> None:
    """Refresh current membership and a bounded set of missing metrics.

    Args:
        site: Existing Chinese Wikipedia client supplied by runtime.
        membership: Complete shared current project observation.
        runtime: Owner of saved Parquet; the worker runs there so the
            tokenizer's disposable cache remains outside source files.
        max_pages: Maximum current article measurements attempted.
        time_budget: Seconds admitting additional preloaded batches.
        should_yield: Foreground priority or cancellation callback.
        observed_at: Actual UTC observation of the supplied membership.
        visibility: Public and unavailable heads checked in this pass.

    Raises:
        ValueError: Scope or saved history violates its source contract.
    """
    if site.dbName() != "zhwiki":
        message = "Quality analysis requires the Chinese Wikipedia project."
        raise ValueError(message)
    with store.collection_lease(runtime) as acquired:
        if not acquired:
            _LOG.info(
                "Quality-analysis collector already active; pass deferred.",
            )
            return
        epoch = revision_invalidations.restriction_identity(runtime)
        observed = observed_at
        if visibility is None:
            visibility = observe_heads(site, membership)
        deadline = monotonic() + time_budget

        def should_pause() -> bool:
            """Check whether to pause at the next safe boundary.

            Returns:
                Whether the deadline or caller requests a pause.
            """
            return monotonic() >= deadline or (
                should_yield is not None and should_yield()
            )

        unavailable_revisions = visibility.unavailable
        history = history_store.load(runtime / HISTORY_PATH)
        members = prepare_membership(
            membership,
            history,
            observed,
            current_authorship.load(runtime)["members"],
        )
        del history
        current = store.checkpoint(
            runtime,
            members=members,
            epoch=epoch,
            observed_at=observed,
            unavailable_revisions=unavailable_revisions,
        )
        if current.is_empty() or current["observed_at"].item(0) > observed:
            return
        pending = current.filter(pl.col("prose_characters").is_null()).join(
            visibility.public,
            on=_SOURCE_KEY,
            how="semi",
        )
        pending = pending.sort(
            "attempted_at",
            "page_id",
            nulls_last=False,
        ).head(max(0, max_pages))
        for updates in _measure_pending(
            runtime,
            site,
            pending,
            should_pause,
        ):
            current = store.checkpoint(
                runtime,
                updates=updates,
                epoch=epoch,
                observed_at=observed,
            )
        if (
            should_pause()
            or epoch != revision_invalidations.restriction_identity(runtime)
        ):
            return
        resolved = _resolve_listing_versions(site, current, runtime)
        if resolved is not current:
            store.checkpoint(
                runtime,
                members=resolved,
                epoch=epoch,
                observed_at=observed,
                unavailable_revisions=unavailable_revisions,
            )
