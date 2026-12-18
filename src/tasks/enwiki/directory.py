"""Collect English directory facts from the published project cohort."""

from __future__ import annotations

import datetime as dt
import logging
from functools import partial
from time import monotonic
from typing import TYPE_CHECKING, Literal

import polars as pl
from pywikibot.exceptions import Error
from sqlalchemy.exc import SQLAlchemyError

from data import revision_invalidations
from data.articles import (
    assessment_comparison,
    enwiki_directory as store,
    prose_measurements,
)
from data.articles.authorship_store import (
    HIDDEN_EDITOR,
    SIGNIFICANT_SHARE_THRESHOLD,
)
from data.revisions import RevisionStore
from shared.assessment_profiles import assessment_profile
from shared.config import ARTICLE_REFRESH_MINUTES
from shared.sources.assessment_history import HistoryBudget
from shared.sources.quarry.revisions import (
    ARTICLE_CREATOR_BATCH_SIZE,
    ARTICLE_TIMELINE_BATCH_SIZE,
)
from shared.support.timestamps import parse_utc_timestamp
from tasks import prose
from tasks.articles import local_authorship, revision_timeline
from tasks.articles.authorship import contribution_days, replay_batch
from tasks.articles.authorship_text import score_tokens
from tasks.articles.source_history import (
    creator_observations,
    editor_observations,
)
lazy from data.articles import project_links
lazy from tasks.articles.quality_history_annotations import (
    refresh as refresh_quality_annotations,
)
lazy from tasks.enwiki import assessment_dates, quality_history

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from pywikibot.site import BaseSite

_LOG = logging.getLogger(__name__)
_PROFILE = assessment_profile("enwiki", "Video games")
_ARTICLE_GRADES = _PROFILE.article_class_values
_RETRY = dt.timedelta(hours=6)
_PROSE_BATCH = 50
_PROSE_SECONDS = 12
_ATTRIBUTION_LIMIT = 8
_ATTRIBUTION_SECONDS = 25
_MAX_TEXT_BYTES = 4 * 1024 * 1024
_LEADING_TITLES = 10
_REVISION_KEY = ["page_id", "rev_id"]
_TOTAL_FIELDS = ("words", "raw_bytes", "bytes")


def _totals(counts: pl.DataFrame) -> dict:
    """Sum the attributed measurements in one editor group.

    Returns:
        Observed contributor count, words, and recorded byte quantities.
    """
    return counts.select(
        pl.col("editor").ne(HIDDEN_EDITOR).sum().alias("editors"),
        pl.col(*_TOTAL_FIELDS).cast(pl.UInt64).sum(),
    ).row(0, named=True)


def _authorship(
    site: BaseSite, local: local_authorship.LocalAuthorship
) -> dict:
    """Measure contributor proof for the exact English revision.

    Returns:
        Significant editors, daily contributions and editor summaries.

    Raises:
        ValueError: Token or prose coverage is incomplete.
    """
    if len(local.text.encode()) > _MAX_TEXT_BYTES:
        message = "English attribution target exceeds the source size bound."
        raise ValueError(message)
    scored, _ = score_tokens(
        local.tokens,
        local.text,
        site=site,
    )
    if (
        scored["prose_words"].null_count()
        or scored.filter(
            pl.col("editor").is_null(), pl.col("bytes") > 0
        ).height
    ):
        message = "English contributor prose could not be aligned."
        raise ValueError(message)
    counts = (
        scored
        .drop_nulls("editor")
        .group_by("editor")
        .agg(
            pl.col("raw_bytes", "bytes").sum(),
            pl.col("prose_words").sum().alias("words"),
        )
    )
    total = _totals(counts)
    assigned = total["bytes"]
    significant = counts.filter(
        pl.col("editor").ne(HIDDEN_EDITOR),
        pl.col("bytes") > 0,
        pl.col("bytes") >= assigned * SIGNIFICANT_SHARE_THRESHOLD,
    ).sort("words", "editor", descending=[True, False])
    contributors = significant.with_columns(
        pl
        .col("editor")
        .replace_strict(local.editors, default=None, return_dtype=pl.String)
        .alias("name"),
        (pl.col("bytes") / assigned).alias("share"),
    )
    return {
        "contributors": contributors.to_dicts(),
        "contribution_days": contribution_days(
            scored, contributors, english=True
        ),
        "assigned_bytes": assigned,
        "total": total,
        "other": _totals(counts.join(significant, on="editor", how="anti")),
    }


def _measure_attribution(
    site: BaseSite,
    batch: pl.DataFrame,
    runtime: Path,
    should_yield: Callable[[], bool],
) -> list[dict]:
    """Replay exact public histories for bounded attribution candidates.

    Returns:
        Completed measurements and definitive failed attempts.
    """
    deadline = monotonic() + _ATTRIBUTION_SECONDS
    budget = HistoryBudget(deadline, should_yield)
    archive = RevisionStore.for_wiki(runtime, "enwiki")
    rows = []
    for row in batch.iter_rows(named=True):
        if should_yield() or monotonic() >= deadline:
            break
        member = {
            "page_id": row["page_id"],
            "revision_id": row["rev_id"],
            "title": row["page_title"],
        }
        try:
            local = local_authorship.replay(site, archive, member, budget)
            observed = _authorship(site, local)
        except local_authorship.ReplayDeferredError:
            continue
        except ValueError as error:
            _LOG.info(
                "English attribution pending for revision %s: %s",
                row["rev_id"],
                error,
            )
            observed = {}
        except (OSError, SQLAlchemyError, Error) as error:
            _LOG.info("English attribution source unavailable: %s", error)
            break
        rows.append({
            **{key: row[key] for key in store.KEY},
            "list_prose": False,
            **observed,
        })
    return rows


def _details_checkpoint(
    scope: pl.DataFrame, scope_at: dt.datetime, runtime: Path
) -> None:
    """Save project heads, public visibility and counterparts."""
    previous = store.read(runtime, "details")
    links = project_links.counterparts(runtime, "enwiki", observed_at=scope_at)
    rows = (
        scope
        .select(
            *_REVISION_KEY,
            ((pl.col("page_deleted") & 1) == 0).alias("text_visible"),
        )
        .join(links, on="page_id", how="left", validate="1:1")
        .join(
            previous.select("page_id", "created_at"), on="page_id", how="left"
        )
        .select(
            "page_id",
            "rev_id",
            "zh_title",
            "zh_class",
            "created_at",
            "text_visible",
        )
    )
    changed = rows.join(
        previous, on=rows.columns, how="anti", nulls_equal=True
    )
    if changed.height:
        store.checkpoint(runtime, "details", _with_clock(changed, scope_at))


def _restrict(scope: pl.DataFrame, runtime: Path) -> pl.DataFrame:
    """Withdraw hidden heads before any collector can reuse them.

    Returns:
        The subset with confirmed public text and a positive revision.
    """
    hidden = scope.filter((pl.col("page_deleted") & 1) != 0)
    if hidden.height:
        store.invalidate_text(runtime, set(hidden["page_id"]))
        prose_measurements.invalidate(
            runtime,
            "enwiki",
            hidden.select(
                "page_id", pl.col("rev_id").alias("revision_id")
            ).drop_nulls(),
        )
    return scope.filter(
        pl.col("rev_id") > 0, (pl.col("page_deleted") & 1) == 0
    )


def _with_clock(rows: pl.DataFrame, scope_at: dt.datetime) -> pl.DataFrame:
    """Attach the cohort time and the independent acquisition time.

    Returns:
        Observations with both clocks for exact snapshot reuse.
    """
    return rows.with_columns(
        pl.lit(scope_at).alias("scope_at"),
        pl.lit(dt.datetime.now(dt.UTC)).alias("checked_at"),
    )


def _read_due(
    scope: pl.DataFrame,
    saved: pl.DataFrame,
    keys: list[str],
    *,
    limit: int | None = None,
) -> pl.DataFrame:
    """Pick new identities and due retries within their adapter budget.

    Returns:
        Exact heads ordered by prior attempt and grade priority.
    """
    pending = (
        scope
        .join(
            saved.select(*keys, "checked_at"),
            on=keys,
            how="left",
            validate="1:1",
        )
        .filter(
            pl.col("checked_at").is_null()
            | (pl.col("checked_at") < dt.datetime.now(dt.UTC) - _RETRY),
        )
        .sort("checked_at", "priority", "page_id")
    )
    return pending if limit is None else pending.head(limit)


def _measure_prose_checkpoint(
    site: BaseSite,
    pending: pl.DataFrame,
    scope_at: dt.datetime,
    runtime: Path,
    *,
    should_yield: Callable[[], bool],
) -> None:
    """Checkpoint queued prose attempts within the caller's window."""
    epoch = revision_invalidations.restriction_identity(runtime)

    def stopped() -> bool:
        """Check priority, source visibility and the prose time window.

        Returns:
            Whether more requests or measurements should wait.
        """
        return (
            should_yield()
            or epoch != revision_invalidations.restriction_identity(runtime)
        )

    for batch in pending.iter_slices(_PROSE_BATCH):
        if stopped():
            break
        samples = batch.select(
            "page_id",
            pl.col("rev_id").alias("revision_id"),
            pl.col("page_rev_timestamp").alias("at"),
        )
        measured = prose.measure_batch(site, runtime, samples, stopped=stopped)
        if (
            measured.is_empty()
            or epoch != revision_invalidations.restriction_identity(runtime)
        ):
            break
        observed = measured.select(
            "page_id",
            pl.col("revision_id").alias("rev_id"),
            pl.lit(value=False).alias("list_prose"),
            pl.col("count").cast(pl.UInt32).alias("prose_words"),
            pl.lit(scope_at).alias("scope_at"),
            "checked_at",
        )
        store.checkpoint(runtime, "prose", observed)


def _measure_checkpoint(  # ruff: ignore[too-many-arguments] - The source, cohort, and measurement have independent bounds.
    site: BaseSite,
    scope: pl.DataFrame,
    scope_at: dt.datetime,
    runtime: Path,
    kind: Literal["prose", "attribution"],
    *,
    should_yield: Callable[[], bool],
) -> None:
    """Measure counts for the exact public revision."""
    saved = store.read(runtime, kind)
    field = "prose_words" if kind == "prose" else "contribution_days"
    public = scope.join(
        saved.filter(pl.col(field).is_not_null()).select(*store.KEY),
        on=store.KEY,
        how="anti",
    )
    pending = _read_due(public, saved, store.KEY)
    if kind == "attribution":
        pending = replay_batch(
            pending,
            saved.filter(
                pl.col("contributors").is_not_null(),
                pl.col("contribution_days").is_null(),
            ).select(store.KEY),
            limit=_ATTRIBUTION_LIMIT,
            now=dt.datetime.now(dt.UTC),
        )
    if not pending.height or should_yield():
        return
    if kind == "prose":
        deadline = monotonic() + _PROSE_SECONDS
        initial = pending.filter(pl.col("checked_at").is_null())
        _measure_prose_checkpoint(
            site,
            initial if initial.height else pending.head(_PROSE_BATCH),
            scope_at,
            runtime,
            should_yield=lambda: monotonic() >= deadline or should_yield(),
        )
        return
    rows = _measure_attribution(site, pending, runtime, should_yield)
    schema = {
        key: dtype
        for key, dtype in store.empty(kind).schema.items()
        if key not in {"scope_at", "checked_at"}
    }
    observed = _with_clock(pl.DataFrame(rows, schema=schema), scope_at)
    authors = observed.filter(pl.col("contributors").is_not_null()).select(
        *store.KEY,
        "list_prose",
        store.main_authors().alias("authors"),
        "scope_at",
        "checked_at",
    )
    store.checkpoint(runtime, "credits", authors)
    store.checkpoint(runtime, kind, observed)


def _participation_checkpoint(
    site: BaseSite,
    scope: pl.DataFrame,
    scope_at: dt.datetime,
    runtime: Path,
    kind: Literal["creators", "editors"],
) -> None:
    """Retain a bounded replica observation through each exact head."""
    limit = (
        ARTICLE_CREATOR_BATCH_SIZE
        if kind == "creators"
        else ARTICLE_TIMELINE_BATCH_SIZE
    )
    saved = store.read(runtime, kind)
    field = "creator" if kind == "creators" else "public_editors"
    pending = _read_due(
        scope.join(
            saved.filter(pl.col(field).is_not_null()),
            on=_REVISION_KEY,
            how="anti",
        ),
        saved,
        _REVISION_KEY,
        limit=limit,
    ).select(*_REVISION_KEY)
    if pending.is_empty():
        return
    if kind == "creators":
        pending = pending.join(
            store.read(runtime, "details"),
            on=_REVISION_KEY,
            how="semi",
        )
        if pending.is_empty():
            return
    heads = dict(pending.iter_rows())
    if kind == "creators":
        rows = creator_observations(
            site, heads, runtime=runtime, include_created_at=True
        ).rename({"revision_id": "rev_id"})
        created = (
            store
            .read(runtime, "details")
            .join(rows, on=_REVISION_KEY, validate="1:1")
            .filter(pl.col("created_at_right").is_not_null())
            .select(
                *_REVISION_KEY,
                "zh_title",
                "zh_class",
                pl.col("created_at_right").alias("created_at"),
                "text_visible",
            )
        )
        store.checkpoint(runtime, "details", _with_clock(created, scope_at))
        rows = rows.drop("created_at")
    else:
        rows = editor_observations(site, heads, runtime=runtime).rename({
            "revision_id": "rev_id"
        })
    store.checkpoint(
        runtime,
        kind,
        _with_clock(
            pending.join(rows, on=_REVISION_KEY, how="left", validate="1:1"),
            scope_at,
        ),
    )


def _comparison_checkpoint(
    categories: pl.DataFrame,
    members: pl.DataFrame,
    scope_at: dt.datetime,
    runtime: Path,
) -> None:
    """Compare one English snapshot to current grade categories."""
    if members.is_empty():
        return
    current = assessment_comparison.read(runtime, wiki="enwiki")
    observed = parse_utc_timestamp(current.get("pageassessments_observed_at"))
    if observed is not None and observed >= scope_at:
        return
    assessment_comparison.save(
        members,
        categories,
        category_observed_at=scope_at,
        pageassessments_observed_at=scope_at,
        runtime=runtime,
        wiki="enwiki",
    )


def refresh(  # ruff: ignore[too-many-arguments] - Keep source frames and deadline explicit.
    site: BaseSite,
    members: pl.DataFrame,
    scope_at: dt.datetime,
    runtime: Path,
    *,
    should_yield: Callable[[], bool],
    categories: pl.DataFrame,
) -> None:
    """Advance English directory observations within the article pass.

    Raises:
        ValueError: The source client does not own the English project.
    """
    if site.dbName() != "enwiki":
        message = "English article observations require enwiki."
        raise ValueError(message)
    scope = members.filter(
        pl.col("page_namespace") == 0,
        pl.col("page_is_redirect") == 0,
        ~pl
        .col("pa_class")
        .is_in([
            label.raw_value
            for label in _PROFILE.classes
            if not label.is_article
        ])
        .fill_null(value=False),
    ).with_columns(
        pl
        .when(
            pl
            .col("page_title")
            .str.replace_all("_", " ", literal=True)
            .str.to_uppercase()
            .rank("ordinal")
            <= _LEADING_TITLES
        )
        .then(-1)
        .otherwise(
            pl.col("pa_class").replace_strict(
                {grade: index for index, grade in enumerate(_ARTICLE_GRADES)},
                default=len(_ARTICLE_GRADES),
                return_dtype=pl.Int64,
            )
        )
        .alias("priority"),
    )
    epoch = revision_invalidations.restriction_identity(runtime)
    scope = _restrict(scope, runtime)
    measure = partial(
        _measure_checkpoint,
        site,
        scope,
        scope_at,
        runtime,
        should_yield=should_yield,
    )
    participation = partial(
        _participation_checkpoint, site, scope, scope_at, runtime
    )
    groups = (
        ("creators", partial(participation, "creators")),
        ("editors", partial(participation, "editors")),
        ("prose", partial(measure, "prose")),
        (
            "timeline",
            partial(
                revision_timeline.refresh,
                site,
                members,
                runtime=runtime,
                should_yield=should_yield,
                batch_limit=1,
            ),
        ),
        (
            "assessment dates",
            partial(
                assessment_dates.refresh,
                site,
                members,
                scope_at,
                runtime,
                should_yield=should_yield,
            ),
        ),
        (
            "quality history",
            partial(
                quality_history.refresh,
                site,
                members,
                scope_at,
                runtime,
                categories=categories,
                should_yield=should_yield,
            ),
        ),
        ("attribution", partial(measure, "attribution")),
    )
    # Compute inexpensive local tables before rotating bounded scans.
    slot = int(scope_at.timestamp()) // (60 * ARTICLE_REFRESH_MINUTES)
    first = slot % len(groups)
    stages = (
        ("details", partial(_details_checkpoint, scope, scope_at, runtime)),
        (
            "assessment comparison",
            partial(
                _comparison_checkpoint,
                categories,
                members,
                scope_at,
                runtime,
            ),
        ),
        (
            "quality history annotations",
            partial(
                refresh_quality_annotations,
                site,
                scope,
                observed_at=scope_at,
                runtime=runtime,
                should_yield=should_yield,
            ),
        ),
        *groups[first:],
        *groups[:first],
    )
    prose_failed = False
    for name, collect in stages:
        if should_yield():
            return
        try:
            collect()
        except OSError, SQLAlchemyError, ValueError, pl.exceptions.PolarsError:
            if name == "prose":
                prose_failed = True
            _LOG.warning(
                "Could not retain English directory %s.", name, exc_info=True
            )

    def spare_stopped() -> bool:
        """Check the pass budget and cohort visibility.

        Returns:
            Whether spare time collection should stop.
        """
        return (
            should_yield()
            or epoch != revision_invalidations.restriction_identity(runtime)
        )

    if prose_failed or spare_stopped():
        return
    try:
        pending = scope.join(
            store.read(runtime, "prose").select(store.KEY),
            on=store.KEY,
            how="anti",
        ).sort("priority", "page_id")
        _measure_prose_checkpoint(
            site, pending, scope_at, runtime, should_yield=spare_stopped
        )
    except OSError, SQLAlchemyError, ValueError, pl.exceptions.PolarsError:
        _LOG.warning(
            "Could not retain English directory remaining prose attempts.",
            exc_info=True,
        )
