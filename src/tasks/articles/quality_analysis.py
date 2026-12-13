"""Measure changed quality articles for a saved Chinese project report.

Run bounded passes in a short-lived background worker. Existing article
revisions reuse measurements; saved Article history supplies listing
dates, including Bplus, without another talk-page content request.
"""

from __future__ import annotations

import datetime as dt
import gc
import hashlib
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from time import monotonic, sleep
from typing import TYPE_CHECKING

import polars as pl
from sqlalchemy.exc import SQLAlchemyError

from data.articles import (
    current_authorship,
    history_store,
    prose_measurements,
    quality_analysis as store,
)
from data.articles.storage import HISTORY_PATH
from data.revisions import RevisionStore
from shared.assessment_profiles import assessment_profile
from shared.sources.quarry.assessment import listing_revisions
from shared.sources.quarry.revisions import revision_text_visibility
from shared.sources.revisions import (
    mark_revision_hidden,
    read_revision_contents,
    retain_revision_content,
)
from shared.support.prose import extract_prose
from shared.support.words import count_chinese_units
from tasks.articles.quality_details import refresh_article_details
from tasks.prose import PROFILE

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping

    from pywikibot.site import BaseSite

    from shared.sources.revisions import RevisionContent

_LOG = logging.getLogger(__name__)
_BATCH_SIZE = 50
_MAX_TEXT_BYTES = 4 * 1024 * 1024
_CONTRACT = "zh-quality-prose:cjk1-western-word2-number2:3"
_SOURCE_KEY = ["page_id", "article_revision_id"]


@dataclass(frozen=True, slots=True)
class HeadVisibility:
    """Keep exact source validation and fallback bodies for one pass.

    Attributes:
        public: Public subject page and revision IDs.
        unavailable: Restricted subject and talk revision identities.
        contents: Subject bodies read when replica coverage was missing.
    """

    public: pl.DataFrame
    unavailable: pl.DataFrame
    contents: Mapping[int, RevisionContent]


def _contract(*, include_template_values: bool) -> str:
    """Bind saved metrics to prose rules and template-value policy.

    Returns:
        Deterministic extraction identity independent of article titles.
    """
    return hashlib.sha256(
        json.dumps(
            {
                "contract": _CONTRACT,
                "headings": sorted(PROFILE.non_prose_headings),
                "templates": sorted(PROFILE.prose_templates),
                "parameters": PROFILE.prose_parameters.pattern,
                "include_template_values": include_template_values,
            },
            sort_keys=True,
        ).encode(),
    ).hexdigest()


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
            .when(pl.col("grade").is_in(["FL", "AL", "BL"]))
            .then(pl.lit(_contract(include_template_values=True)))
            .otherwise(pl.lit(_contract(include_template_values=False)))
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
        .cast(store.ARTICLE_SCHEMA)
    )


def _resolve_listing_versions(
    site: BaseSite,
    current: pl.DataFrame,
) -> pl.DataFrame:
    """Fill only missing high-quality article cutoffs from SQL metadata.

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
    selected = listing_revisions(site, cutoffs)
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


def _measure(
    body: str | RevisionContent, member: dict, site: BaseSite
) -> dict:
    """Measure a verified visible article revision.

    Returns:
        Complete member row with current exact-revision prose evidence.

    Raises:
        ValueError: The body has another identity or exceeds its bound.
    """
    if isinstance(body, str):
        text = body
    elif (
        body.page_id == member["page_id"]
        and body.revision_id == member["article_revision_id"]
    ):
        text = body.text
    else:
        message = "Quality analysis source differs from selected revision."
        raise ValueError(message)
    size = len(text.encode())
    if size > _MAX_TEXT_BYTES:
        message = "Quality analysis text exceeds its bounded source size."
        raise ValueError(message)
    prose = extract_prose(
        text,
        site=site,
        profile=PROFILE,
        include_template_values=member["grade"] in {"FL", "AL", "BL"},
    )
    return {
        **member,
        "source_bytes": size,
        "prose_characters": count_chinese_units(prose),
        "prose_bytes": len(prose.encode()),
        "measured_at": dt.datetime.now(dt.UTC),
    }


def _attempt(
    body: str | RevisionContent | None,
    member: dict,
    site: BaseSite,
) -> dict:
    """Isolate one unavailable body while retaining the full cohort.

    Returns:
        New measurements or the unchanged pending member and retry time.
    """
    row = member
    if body is not None:
        try:
            row = _measure(body, member, site)
        except Exception as error:  # ruff: ignore[blind-except] - Preserve independent source coverage.
            _LOG.warning(
                "Quality measurement unavailable for page %s (%s).",
                member["page_id"],
                type(error).__name__,
            )
    return {**row, "attempted_at": dt.datetime.now(dt.UTC)}


def _fetch_bodies(
    site: BaseSite,
    pending: dict[int, int],
    *,
    checked_retained: bool,
) -> dict[int, RevisionContent | None]:
    """Acquire exact revision bodies without rereading probed storage.

    Returns:
        Each requested body or an explicit unavailable result.
    """
    if not checked_retained:
        fetched = read_revision_contents(site, list(pending))
        return {key: fetched.get(key) for key in pending}
    fetched = read_revision_contents(
        site,
        pending,
        require_availability=True,
        use_cache=False,
    )
    for key, content in fetched.items():
        if content is None:
            mark_revision_hidden(site, key)
        elif content.page_id == pending[key] and content.revision_id == key:
            fetched[key] = retain_revision_content(site, content)
    return fetched


def _batch_measurements(
    site: BaseSite,
    batch: tuple[dict, ...],
    should_yield: Callable[[], bool] | None = None,
    *,
    retained: Mapping[int, str | RevisionContent] | None = None,
) -> list[dict]:
    """Preload only one small batch and release its source references.

    Returns:
        Scalar measurement updates without retained wiki page objects.
    """
    bodies: dict[int, str | RevisionContent | None] = dict(retained or {})
    pending = {
        row["article_revision_id"]: row["page_id"]
        for row in batch
        if row["article_revision_id"] not in bodies
    }
    if pending:
        try:
            bodies.update(
                _fetch_bodies(
                    site,
                    pending,
                    checked_retained=retained is not None,
                )
            )
        except Exception as error:  # ruff: ignore[blind-except] - Defer the failed source batch.
            _LOG.warning(
                "Quality-analysis source batch unavailable (%s).",
                type(error).__name__,
            )
    updates = []
    for row in batch:
        if should_yield and should_yield():
            break
        if (revision := row["article_revision_id"]) in bodies:
            updates.append(_attempt(bodies[revision], row, site))
    return updates


def observe_heads(
    site: BaseSite,
    membership: pl.DataFrame,
) -> HeadVisibility:
    """Check exact heads and keep fallback bodies for the current pass.

    Args:
        site: Wiki owning the selected project revisions.
        membership: Complete source-native cohort with its head IDs.

    Returns:
        Public subject and restricted subject/talk identities, together
        with any bodies returned when confirming unread replica rows.
    """
    scope = membership.filter(
        (pl.col("page_namespace") == 0) & (pl.col("page_is_redirect") == 0),
    )
    subjects = scope.select(
        "page_id",
        pl.col("page_revision").alias("revision_id"),
    )
    heads = (
        pl
        .concat([
            subjects,
            scope.select(
                pl.col("talk_page_id").alias("page_id"),
                pl.col("talk_revision").alias("revision_id"),
            ),
        ])
        .filter((pl.col("page_id") > 0) & (pl.col("revision_id") > 0))
        .unique()
    )
    key = ["page_id", "revision_id"]
    visibility = revision_text_visibility(site, heads["revision_id"])
    restricted = heads.join(
        visibility.filter(~pl.col("text_visible")),
        on=key,
        how="semi",
    )
    public = subjects.join(
        visibility.filter(pl.col("text_visible")),
        on=key,
        how="semi",
    )
    unconfirmed = heads.join(visibility, on=key, how="anti")
    if unconfirmed.is_empty():
        return HeadVisibility(
            public.rename({"revision_id": "article_revision_id"}),
            restricted,
            {},
        )
    # Confirm omitted and moved revisions through the exact API read.
    contents = read_revision_contents(
        site,
        unconfirmed["revision_id"],
        require_availability=True,
    )
    verified = {
        revision: body
        for page_id, revision in unconfirmed.iter_rows()
        if (body := contents[revision]) is not None
        and body.page_id == page_id
        and body.revision_id == revision
    }
    confirmed = pl.DataFrame(
        [(body.page_id, revision) for revision, body in verified.items()],
        schema=heads.schema,
        orient="row",
    )
    articles = subjects.join(confirmed, on=key, how="semi")
    return HeadVisibility(
        pl.concat([public, articles]).rename({
            "revision_id": "article_revision_id",
        }),
        pl.concat([
            restricted,
            unconfirmed.join(confirmed, on=key, how="anti"),
        ]),
        {
            revision: verified[revision]
            for revision in articles["revision_id"].head(_BATCH_SIZE)
        },
    )


def unavailable_heads(
    site: BaseSite,
    membership: pl.DataFrame,
) -> pl.DataFrame:
    """Check exact heads for source restrictions.

    Returns:
        Exact page and revision IDs confirmed unavailable.
    """
    return observe_heads(site, membership).unavailable


def _saved_measurements(
    runtime: Path,
    site: BaseSite,
    batch: pl.DataFrame,
    visibility: HeadVisibility | None,
) -> pl.DataFrame:
    """Select archived counts for exact revisions still public.

    Returns:
        Retained measurements authorized for the current cohort.
    """
    saved = prose_measurements.matching(runtime, batch)
    if saved.is_empty():
        return saved
    if visibility is None:
        try:
            visible = revision_text_visibility(
                site,
                saved["article_revision_id"],
            )
        except OSError, SQLAlchemyError:
            return saved.head(0)
        public = visible.filter(pl.col("text_visible")).rename({
            "revision_id": "article_revision_id",
        })
    else:
        public = visibility.public
    return saved.join(public, on=_SOURCE_KEY, how="semi")


def _retained_bodies(
    runtime: Path,
    site: BaseSite,
    pending: pl.DataFrame,
    visibility: HeadVisibility,
) -> dict[int, str | RevisionContent]:
    """Read retained public bodies that still need parsing.

    Returns:
        Public API fallback bodies and verified local text.
    """
    revision_store = RevisionStore.for_wiki(runtime, site.dbName())
    result = {}
    for page_id, revision in (
        pending
        .select(_SOURCE_KEY)
        .join(
            visibility.public,
            on=_SOURCE_KEY,
            how="semi",
        )
        .iter_rows()
    ):
        content = visibility.contents.get(revision)
        if content is not None:
            result[revision] = content
        elif (
            text := revision_store.verified_text(revision, page_id=page_id)
        ) is not None:
            result[revision] = text
    return result


def _measurement_updates(
    runtime: Path,
    site: BaseSite,
    batch: pl.DataFrame,
    visibility: HeadVisibility | None,
    should_yield: Callable[[], bool] | None,
) -> tuple[pl.DataFrame, bool]:
    """Resolve one bounded set of saved and newly measured counts.

    Returns:
        Complete row updates and whether source bodies were attempted.
    """
    saved = _saved_measurements(runtime, site, batch, visibility)
    fresh = batch.join(
        saved,
        on=store.MEASURE_KEY,
        how="anti",
        maintain_order="left",
    )
    bodies = (
        _retained_bodies(runtime, site, fresh, visibility)
        if visibility is not None and not fresh.is_empty()
        else None
    )
    new = _batch_measurements(
        site,
        tuple(fresh.iter_rows(named=True)),
        should_yield,
        retained=bodies,
    )
    reused = batch.drop(store.MEASURE_FIELDS).join(
        saved,
        on=store.MEASURE_KEY,
        how="inner",
        validate="1:1",
    )
    return pl.concat([
        reused.select(list(store.ARTICLE_SCHEMA)),
        pl.DataFrame(new, schema=store.ARTICLE_SCHEMA),
    ]), bool(new)


def _measure_pending(
    runtime: Path,
    site: BaseSite,
    pending: pl.DataFrame,
    visibility: HeadVisibility | None,
    should_pause: Callable[[], bool],
) -> Iterator[pl.DataFrame]:
    """Admit one bounded measurement batch at a time.

    Yields:
        Saved and measured updates ready for an atomic checkpoint.
    """
    for batch in pending.iter_slices(_BATCH_SIZE):
        if should_pause():
            break
        updates, attempted = _measurement_updates(
            runtime,
            site,
            batch,
            visibility,
            should_pause,
        )
        if updates.is_empty():
            break
        yield updates
        if attempted:
            # Release parser and SDK cycles after each checkpoint.
            gc.collect()
            sleep(0.2)


def refresh_quality_analysis(  # ruff: ignore[too-many-arguments] - Source, runtime and bounded admission are explicit.
    site: BaseSite,
    membership: pl.DataFrame,
    *,
    runtime: Path = Path(),
    max_pages: int = 50,
    time_budget: float = 60,
    should_yield: Callable[[], bool] | None = None,
    observed_at: dt.datetime | None = None,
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
        observed = observed_at or dt.datetime.now(dt.UTC)
        deadline = monotonic() + time_budget

        def should_pause() -> bool:
            """Check whether to pause at the next safe boundary.

            Returns:
                Whether the deadline or caller requests a pause.
            """
            return monotonic() >= deadline or (
                should_yield is not None and should_yield()
            )

        unavailable_revisions = visibility.unavailable if visibility else None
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
            observed_at=observed,
            unavailable_revisions=unavailable_revisions,
        )
        if current.is_empty() or current["observed_at"].item(0) > observed:
            return
        pending = current.filter(pl.col("prose_characters").is_null())
        if unavailable_revisions is not None:
            pending = pending.join(
                unavailable_revisions.rename({
                    "revision_id": "article_revision_id",
                }),
                on=["page_id", "article_revision_id"],
                how="anti",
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
            visibility,
            should_pause,
        ):
            current = store.checkpoint(
                runtime,
                updates=updates,
                observed_at=observed,
            )
        if should_pause():
            return
        resolved = _resolve_listing_versions(site, current)
        if resolved is not current:
            store.checkpoint(
                runtime,
                members=resolved,
                observed_at=observed,
                unavailable_revisions=unavailable_revisions,
            )
        if max_pages > 0 and not should_pause():
            refresh_article_details(
                site,
                runtime,
                resolved,
                min(max_pages, 50),
            )
