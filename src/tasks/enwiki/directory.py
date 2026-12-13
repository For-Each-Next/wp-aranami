"""Collect English directory facts from daily project membership."""

from __future__ import annotations

import datetime as dt
import logging
from functools import partial
from itertools import chain
from time import monotonic
from typing import TYPE_CHECKING, Literal
from urllib.error import HTTPError

import polars as pl
from pywikibot.exceptions import Error
from sqlalchemy.exc import SQLAlchemyError

from data.articles import assessment_comparison, enwiki_directory as store
from data.articles.authorship_store import SIGNIFICANT_SHARE_THRESHOLD
from data.revisions import RevisionStore
from shared.assessment_profiles import assessment_profile
from shared.config import ARTICLE_REFRESH_MINUTES
from shared.sources.assessment_history import HistoryBudget
from shared.sources.quarry.assessment import first_revisions
from shared.sources.quarry.enwp import chinese_counterparts
from shared.sources.quarry.projects import category_observations
from shared.sources.quarry.revisions import (
    ARTICLE_CREATOR_BATCH_SIZE,
    ARTICLE_TIMELINE_BATCH_SIZE,
    article_revision_creators,
    article_revision_editors,
    revision_text_visibility,
)
from shared.sources.quarry.users import fetch_user_activity
from shared.sources.revisions import read_revision_contents
from shared.support.timestamps import parse_utc_timestamp
from tasks.articles import local_authorship, revision_timeline
from tasks.articles.authorship_text import english_prose_words, score_tokens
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
_ATTRIBUTION_LIMIT = 8
_ATTRIBUTION_SECONDS = 25
_MAX_TEXT_BYTES = 4 * 1024 * 1024
_LEADING_TITLES = 10
_REVISION_KEY = ["page_id", "rev_id"]
_TOTAL_FIELDS = ("words", "raw_bytes", "bytes")


def _details(site: BaseSite, batch: pl.DataFrame) -> pl.DataFrame:
    """Observe counterparts and current public revision identities.

    Returns:
        One row per requested page, including confirmed missing links.
    """
    ids = batch["page_id"].to_list()
    links = chinese_counterparts(ids)
    first = first_revisions(site, ids)
    created = pl.DataFrame(
        [(page, stamp) for page, (_, stamp) in first.items()],
        schema={"page_id": pl.Int64, "created_at": store.STAMP},
        orient="row",
    )
    visible = revision_text_visibility(
        site, batch["rev_id"].drop_nulls()
    ).rename({"revision_id": "rev_id"})
    return (
        batch
        .select("page_id", "rev_id")
        .join(links, on="page_id", how="left", validate="1:1")
        .join(created, on="page_id", how="left", validate="1:1")
        .join(visible, on=["page_id", "rev_id"], how="left", validate="1:1")
    )


def _totals(counts: pl.DataFrame) -> dict:
    """Sum the attributed measurements in one editor group.

    Returns:
        Observed contributor count, words, and recorded byte quantities.
    """
    return counts.select(
        pl.len().alias("editors"), pl.col(*_TOTAL_FIELDS).cast(pl.UInt64).sum()
    ).row(0, named=True)


def _authorship(
    site: BaseSite, row: dict, local: local_authorship.LocalAuthorship
) -> dict:
    """Measure contributor proof for the exact English revision.

    Returns:
        Significant editors, assigned bytes, and editor summaries.

    Raises:
        ValueError: Token or prose coverage is incomplete.
    """
    if len(local.text.encode()) > _MAX_TEXT_BYTES:
        message = "English attribution target exceeds the source size bound."
        raise ValueError(message)
    scored = score_tokens(
        local.tokens,
        local.text,
        site=site,
        include_template_values=row["list_prose"],
        count_words=True,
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
        pl.col("bytes") > 0,
        pl.col("bytes") >= assigned * SIGNIFICANT_SHARE_THRESHOLD,
    ).sort("words", "editor", descending=[True, False])
    return {
        "contributors": significant.with_columns(
            pl
            .col("editor")
            .replace_strict(
                local.editors, default=None, return_dtype=pl.String
            )
            .alias("name"),
            (pl.col("bytes") / assigned).alias("share"),
        ).to_dicts(),
        "assigned_bytes": assigned,
        "total": total,
        "other": _totals(counts.join(significant, on="editor", how="anti")),
    }


def _measure_prose(
    site: BaseSite,
    batch: pl.DataFrame,
    should_yield: Callable[[], bool],
) -> list[dict]:
    """Count words in visible revision bodies.

    Returns:
        Attempted rows with counts where source text was available.
    """
    bodies = read_revision_contents(site, batch["rev_id"])
    rows = []
    deadline = monotonic() + 12
    for row in batch.iter_rows(named=True):
        if should_yield() or monotonic() >= deadline:
            break
        observed = {}
        body = bodies[row["rev_id"]]
        if (
            body is not None
            and body.page_id == row["page_id"]
            and body.revision_id == row["rev_id"]
            and len(body.text.encode()) <= _MAX_TEXT_BYTES
        ):
            try:
                observed["prose_words"] = english_prose_words(
                    body.text,
                    site,
                    include_template_values=row["list_prose"],
                )
            except (HTTPError, ValueError) as error:
                _LOG.info(
                    "English prose pending for revision %s: %s",
                    row["rev_id"],
                    error,
                )
            except OSError as error:
                _LOG.info("English prose source unavailable: %s", error)
                break
        rows.append({**{key: row[key] for key in store.KEY}, **observed})
    return rows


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
            observed = _authorship(site, row, local)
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
        rows.append({**{key: row[key] for key in store.KEY}, **observed})
    return rows


def _details_checkpoint(
    site: BaseSite, scope: pl.DataFrame, scope_at: dt.datetime, runtime: Path
) -> None:
    """Refresh due counterparts, creation dates, and text visibility."""
    pending = (
        scope
        .join(
            store.read(runtime, "details").select("page_id", "scope_at"),
            on="page_id",
            how="left",
        )
        .filter(pl.col("scope_at").is_null() | (pl.col("scope_at") < scope_at))
        .sort("scope_at", "priority", "page_id")
        .head(250)
    )
    if pending.height:
        store.checkpoint(
            runtime, "details", _with_clock(_details(site, pending), scope_at)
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
    limit: int,
) -> pl.DataFrame:
    """Pick new identities and due retries within their adapter budget.

    Returns:
        Bounded exact heads ordered by prior attempt and grade priority.
    """
    return (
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
        .head(limit)
    )


def _measure_checkpoint(  # ruff: ignore[too-many-arguments] - The source, cohort, and measurement have independent bounds.
    site: BaseSite,
    scope: pl.DataFrame,
    scope_at: dt.datetime,
    runtime: Path,
    kind: Literal["prose", "attribution"],
    *,
    should_yield: Callable[[], bool],
) -> None:
    """Measure counts for the exact public revision and prose policy."""
    visible = store.read(runtime, "details").filter(
        pl.col("text_visible"), pl.col("scope_at") <= scope_at
    )
    saved = store.read(runtime, kind)
    field = "prose_words" if kind == "prose" else "contributors"
    public = scope.join(
        visible.select(*_REVISION_KEY), on=_REVISION_KEY, how="semi"
    ).join(
        saved.filter(pl.col(field).is_not_null()).select(*store.KEY),
        on=store.KEY,
        how="anti",
    )
    pending = _read_due(
        public,
        saved,
        store.KEY,
        limit=50 if kind == "prose" else _ATTRIBUTION_LIMIT,
    )
    if not pending.height or should_yield():
        return
    measured = (
        _measure_prose(site, pending, should_yield)
        if kind == "prose"
        else _measure_attribution(site, pending, runtime, should_yield)
    )
    schema = {
        key: dtype
        for key, dtype in store.empty(kind).schema.items()
        if key not in {"scope_at", "checked_at"}
    }
    observed = _with_clock(pl.DataFrame(measured, schema=schema), scope_at)
    if kind == "attribution":
        legacy = observed.filter(pl.col("contributors").is_not_null()).select(
            *store.KEY,
            store.main_authors().alias("authors"),
            "scope_at",
            "checked_at",
        )
        store.checkpoint(runtime, "credits", legacy)
    store.checkpoint(runtime, kind, observed)


def _participation_checkpoint(
    site: BaseSite,
    scope: pl.DataFrame,
    scope_at: dt.datetime,
    runtime: Path,
    kind: Literal["creators", "editors"],
) -> None:
    """Retain a bounded replica observation through each exact head."""
    if kind == "creators":
        read, limit = article_revision_creators, ARTICLE_CREATOR_BATCH_SIZE
    else:
        read, limit = article_revision_editors, ARTICLE_TIMELINE_BATCH_SIZE
    pending = _read_due(
        scope.filter(pl.col("rev_id") > 0),
        store.read(runtime, kind),
        _REVISION_KEY,
        limit=limit,
    ).select(*_REVISION_KEY)
    if pending.height:
        rows = read(site, dict(pending.iter_rows())).rename({
            "revision_id": "rev_id"
        })
        store.checkpoint(
            runtime,
            kind,
            _with_clock(
                pending.join(
                    rows, on=_REVISION_KEY, how="left", validate="1:1"
                ),
                scope_at,
            ),
        )


def _author_activity_checkpoint(
    site: BaseSite, scope: pl.DataFrame, runtime: Path
) -> None:
    """Save the latest public edit for a bounded set of due accounts."""
    editor = pl.col("authors").struct
    accounts = (
        store
        .read(runtime, "credits")
        .join(scope.select(*store.KEY), on=store.KEY, how="semi")
        .select("authors")
        .explode("authors", empty_as_null=False)
        .filter(editor.field("editor").str.contains(r"^[1-9][0-9]*$"))
        .select(editor.field("name"))
        .drop_nulls()
        .unique()
    )
    now = dt.datetime.now(dt.UTC)
    due = (
        accounts
        .join(
            store.read_author_activity(runtime).select("name", "observed_at"),
            on="name",
            how="left",
            validate="1:1",
        )
        .filter(
            pl.col("observed_at").is_null()
            | (
                pl.col("observed_at")
                < now.replace(minute=0, second=0, microsecond=0)
            )
        )
        .sort("observed_at", "name")
        .head(50)
        .select("name")
    )
    if due.height:
        observed = fetch_user_activity(site, due["name"].to_list())
        store.checkpoint_author_activity(
            runtime,
            due.join(
                observed, on="name", how="left", validate="1:1"
            ).with_columns(
                pl.lit(dt.datetime.now(dt.UTC)).alias("observed_at")
            ),
        )


def _comparison_checkpoint(
    site: BaseSite, members: pl.DataFrame, scope_at: dt.datetime, runtime: Path
) -> None:
    """Compare one English snapshot to current grade categories."""
    if members.is_empty():
        return
    current = assessment_comparison.read(runtime, wiki="enwiki")
    observed = parse_utc_timestamp(current.get("pageassessments_observed_at"))
    if observed is not None and observed >= scope_at:
        return
    categories = category_observations(
        site, assessment_comparison.ENGLISH_ARTICLE_GRADE_CATEGORIES
    )
    assessment_comparison.save(
        members,
        categories,
        category_observed_at=dt.datetime.now(dt.UTC),
        pageassessments_observed_at=scope_at,
        runtime=runtime,
        wiki="enwiki",
    )


def refresh(
    site: BaseSite,
    members: pl.DataFrame,
    scope_at: dt.datetime,
    runtime: Path,
    *,
    should_yield: Callable[[], bool],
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
        store.list_prose().alias("list_prose"),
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
    details = (
        "details",
        partial(_details_checkpoint, site, scope, scope_at, runtime),
    )
    groups = (
        (("creators", partial(participation, "creators")),),
        (("editors", partial(participation, "editors")),),
        (("prose", partial(measure, "prose")),),
        (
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
        ),
        (
            (
                "assessment dates",
                partial(
                    _assessment_dates_checkpoint,
                    site,
                    members,
                    scope_at,
                    runtime,
                    should_yield,
                ),
            ),
        ),
        (
            (
                "quality history",
                partial(
                    quality_history.refresh,
                    site,
                    members,
                    scope_at,
                    runtime,
                    should_yield=should_yield,
                ),
            ),
        ),
        (
            ("attribution", partial(measure, "attribution")),
            (
                "author activity",
                partial(_author_activity_checkpoint, site, scope, runtime),
            ),
        ),
        (
            (
                "assessment comparison",
                partial(
                    _comparison_checkpoint, site, members, scope_at, runtime
                ),
            ),
        ),
    )
    # Rotate independent groups after checking revision visibility.
    now = dt.datetime.now(dt.UTC)
    slot = int(now.timestamp()) // (60 * ARTICLE_REFRESH_MINUTES)
    first = slot % len(groups)
    annotations = (
        "quality history annotations",
        partial(
            refresh_quality_annotations,
            site,
            scope,
            runtime=runtime,
            should_yield=should_yield,
        ),
    )
    stages = chain((details, annotations), *groups[first:], *groups[:first])
    for name, collect in stages:
        if should_yield():
            return
        try:
            collect()
        except OSError, SQLAlchemyError, ValueError, pl.exceptions.PolarsError:
            _LOG.warning(
                "Could not retain English directory %s.", name, exc_info=True
            )


def _assessment_dates_checkpoint(
    site: BaseSite,
    members: pl.DataFrame,
    scope_at: dt.datetime,
    runtime: Path,
    should_yield: Callable[[], bool],
) -> None:
    """Refresh verified English talk assessment dates."""
    assessment_dates.refresh(
        site, members, scope_at, runtime, should_yield=should_yield
    )
