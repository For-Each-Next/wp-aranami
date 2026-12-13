"""Retain the exact Chinese project cohort for background consumers.

Store measurements separately so a lost or superseded cohort can be
rebuilt from public source identities. The current-quality projection
owns the single set of chart summaries, counts and author tables.
"""

from __future__ import annotations

import datetime as dt
import logging
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

import polars as pl

from data import revision_invalidations
from data.articles import prose_measurements
from data.articles.prose_measurements import MEASURE_KEY
from data.articles.storage import DEFAULT_ROOT
from data.collection_leases import collection_lease as _collection_lease
from data.reports import ReportResult, ReportStore

if TYPE_CHECKING:
    from contextlib import AbstractContextManager

    from data.reports import ReportBundle

QUALITY_GRADES = ("FA", "FL", "A", "AL", "GA", "Bplus")
GRADES = (
    *QUALITY_GRADES,
    "B",
    "BL",
    "C",
    "CL",
    "Start",
    "List",
    "Stub",
    "SL",
    "Unassessed",
)
STAMP = pl.Datetime("us", "UTC")
ARTICLE_SCHEMA = {
    "page_id": pl.Int64,
    "title": pl.String,
    "grade": pl.String,
    "importance": pl.String,
    "article_revision_id": pl.Int64,
    "talk_page_id": pl.Int64,
    "talk_revision_id": pl.Int64,
    "source_bytes": pl.Int64,
    "listed_date": pl.Date,
    "listed_oldid": pl.Int64,
    "listed_review_link": pl.String,
    "observed_at": STAMP,
    "measurement_contract": pl.String,
    "prose_words": pl.Int64,
    "prose_characters": pl.Int64,
    "prose_bytes": pl.Int64,
    "measured_at": STAMP,
    "attempted_at": STAMP,
}
MEASURE_FIELDS = (
    "prose_words",
    "prose_characters",
    "prose_bytes",
    "source_bytes",
    "measured_at",
    "attempted_at",
)
UPDATE_FIELDS = (*MEASURE_FIELDS, "listed_oldid", "listed_review_link")
_KEY = "articles/quality-analysis/zhwiki-video-games"
_ROOT = DEFAULT_ROOT
_LOG = logging.getLogger(__name__)
_MAX_ROWS = 30_000
_MAX_BYTES = 64 * 1024 * 1024


def collection_lease(runtime: Path = Path()) -> AbstractContextManager[bool]:
    """Admit one complete analysis pass without blocking a rival.

    Args:
        runtime: Runtime owner of the source collection and report.

    Returns:
        A context yielding whether this collector owns the source lease.
    """
    return _collection_lease(runtime, "quality-analysis")


def _validate_articles(frame: pl.DataFrame) -> None:
    """Reject partial identities and contradictory measurements.

    Raises:
        ValueError: Saved article observations violate their contract.
    """
    if (
        frame.schema != pl.Schema(ARTICLE_SCHEMA)
        or frame.height > _MAX_ROWS
        or frame.estimated_size() > _MAX_BYTES
        or frame["page_id"].n_unique() != frame.height
        or frame["observed_at"].n_unique() > 1
    ):
        message = "Invalid quality-analysis article schema or size."
        raise ValueError(message)
    required = (
        "page_id",
        "title",
        "grade",
        "importance",
        "article_revision_id",
        "observed_at",
        "measurement_contract",
    )
    invalid = frame.filter(
        pl.any_horizontal(pl.col(*required).is_null())
        | pl.any_horizontal(pl.col("page_id", "article_revision_id") <= 0)
        | ~pl.col("grade").is_in(GRADES)
        | ~pl.col("title").str.len_bytes().is_between(1, 4096)
        | (pl.col("measurement_contract").str.len_bytes() == 0)
        | pl.any_horizontal(
            pl.col(
                "source_bytes",
                "prose_words",
                "prose_characters",
                "prose_bytes",
            )
            < 0,
        )
        | pl.any_horizontal(
            pl.col("talk_page_id", "talk_revision_id", "listed_oldid") <= 0,
        )
        | (pl.col("listed_date") > pl.col("observed_at").dt.date())
        | (
            pl.col("measured_at").is_null()
            != (
                pl.col("prose_words").is_null()
                & pl.col("prose_characters").is_null()
            )
        )
        | (pl.col("measured_at").is_null() != pl.col("prose_bytes").is_null()),
    )
    if invalid.height:
        message = "Invalid quality-analysis identity or measurement."
        raise ValueError(message)


def length_quantiles(column: str, median: str) -> list[pl.Expr]:
    """Build length summaries with the same linear interval endpoints.

    Args:
        column: Saved word or character measurement.
        median: Output column for the median in that measurement unit.

    Returns:
        Explicit median and central interval expressions.
    """
    return [
        pl.col(column).median().alias(median),
        *(
            pl
            .col(column)
            .quantile(quantile, interpolation="linear")
            .alias(name)
            for name, quantile in (
                ("central_68_low", 0.16),
                ("central_68_high", 0.84),
                ("central_95_low", 0.025),
                ("central_95_high", 0.975),
            )
        ),
    ]


def load_cohort(
    runtime: Path = Path(),
) -> tuple[dt.datetime | None, pl.DataFrame]:
    """Read one complete validated observation and its SQL clock.

    Returns:
        The source instant and cohort, or first-use absence.
    """
    bundle = _read_bundle(runtime)
    if bundle is None:
        return None, pl.DataFrame(schema=ARTICLE_SCHEMA)
    return _saved_clock(bundle), bundle.tables["articles"]


def load_articles(runtime: Path = Path()) -> pl.DataFrame:
    """Read current cached metrics for a background collector.

    Args:
        runtime: Runtime root containing immutable generations.

    Returns:
        Validated complete current cohort or typed first-use emptiness.
    """
    return load_cohort(runtime)[1]


def _read_bundle(runtime: Path) -> ReportBundle | None:
    """Retry one selector change without acquiring a writer lock.

    Returns:
        One immutable complete generation, or first-use absence.

    Raises:
        ValueError: The selected observation has no article table.
    """
    store = ReportStore(runtime / _ROOT)
    try:
        bundle = store.read(_KEY, locked=True)
    except FileNotFoundError:
        # A writer can prune the generation after its selector was read.
        bundle = store.read(_KEY, locked=True)
    if bundle is not None:
        if "articles" not in bundle.tables:
            message = "Quality observation is missing its article table."
            raise ValueError(message)
        _validate_articles(bundle.tables["articles"])
    return bundle


def _baseline(
    runtime: Path, members: pl.DataFrame | None
) -> tuple[dt.datetime | None, pl.DataFrame, bool]:
    """Recover a damaged projection only with a complete source cohort.

    Returns:
        Prior clock, rows and whether the selection is current.

    Raises:
        ValueError: Repair requires a complete source cohort.
    """
    try:
        saved = _read_bundle(runtime)
        if saved is not None:
            return (
                _saved_clock(saved),
                saved.tables["articles"],
                saved.tables.keys() == {"articles"},
            )
    except (
        FileNotFoundError,
        ValueError,
        KeyError,
        TypeError,
        pl.exceptions.PolarsError,
    ) as error:
        if members is None:
            message = "Repairing a quality cohort requires full membership."
            raise ValueError(message) from error
        _LOG.warning(
            "Rebuilding damaged quality cohort from verified sources."
        )
    return None, pl.DataFrame(schema=ARTICLE_SCHEMA), False


def _current_members(
    members: pl.DataFrame, frame: pl.DataFrame, observed_at: dt.datetime
) -> pl.DataFrame:
    """Reuse exact listing sources and measurements independently.

    Returns:
        A complete cohort with valid earlier observations attached.

    Raises:
        ValueError: Member clocks disagree with the source clock.
    """
    _validate_articles(members)
    member_clock = members["observed_at"].max()
    if member_clock is not None and member_clock != observed_at:
        message = "Quality membership has another observation clock."
        raise ValueError(message)
    listing_key = [
        "page_id",
        "grade",
        "talk_page_id",
        "talk_revision_id",
        "listed_date",
    ]
    listing_fields = ("listed_oldid", "listed_review_link")
    listing_cache = frame.filter(
        pl.all_horizontal(pl.col(listing_key).is_not_null()),
    ).select(
        *listing_key,
        *(pl.col(name).alias(f"saved_{name}") for name in listing_fields),
    )
    members = (
        members
        .join(
            listing_cache,
            on=listing_key,
            how="left",
            validate="1:1",
        )
        .with_columns(
            *(
                pl.coalesce(name, f"saved_{name}").alias(name)
                for name in listing_fields
            ),
        )
        .select(list(ARTICLE_SCHEMA))
    )
    cached = frame.select(
        *MEASURE_KEY,
        pl
        .when(pl.col("measured_at").is_not_null())
        .then(pl.col("source_bytes"))
        .alias("saved_source_bytes"),
        *(
            pl.col(name).alias(f"saved_{name}")
            for name in MEASURE_FIELDS
            if name != "source_bytes"
        ),
    )
    return (
        members
        .join(cached, on=MEASURE_KEY, how="left")
        .with_columns(
            pl.coalesce("saved_source_bytes", "source_bytes").alias(
                "source_bytes",
            ),
            *(
                pl.col(f"saved_{name}").alias(name)
                for name in MEASURE_FIELDS
                if name != "source_bytes"
            ),
        )
        .select(list(ARTICLE_SCHEMA))
    )


def _apply_measurements(
    frame: pl.DataFrame, updates: pl.DataFrame
) -> pl.DataFrame:
    """Merge a batch into its matching selected cohort.

    Returns:
        Current members with successful and attempted measurements.

    Raises:
        ValueError: The cohort no longer contains the exact sources.
    """
    if updates.join(
        frame.select(MEASURE_KEY),
        on=MEASURE_KEY,
        how="anti",
    ).height:
        message = "Quality measurement no longer matches its cohort."
        raise ValueError(message)
    return (
        frame
        .join(
            updates.select(
                *MEASURE_KEY,
                *(pl.col(name).alias(f"new_{name}") for name in UPDATE_FIELDS),
            ),
            on=MEASURE_KEY,
            how="left",
            validate="1:1",
        )
        .with_columns(
            *(
                pl.coalesce(f"new_{name}", name).alias(name)
                for name in UPDATE_FIELDS
            ),
        )
        .select(list(ARTICLE_SCHEMA))
    )


def checkpoint(  # ruff: ignore[too-many-arguments] - Keep source and visibility observations explicit.
    runtime: Path,
    *,
    members: pl.DataFrame | None = None,
    updates: pl.DataFrame | None = None,
    observed_at: dt.datetime,
    unavailable_revisions: pl.DataFrame | None = None,
    epoch: tuple[int, ...] | None = None,
) -> pl.DataFrame:
    """Atomically retain complete membership or bounded measurements.

    Args:
        runtime: Runtime owner of the separate analysis bundle.
        members: Full current quality cohort, or none to retain it.
        updates: Attempted measurements bound to exact source revisions.
        observed_at: Actual aware UTC time of the cohort observation.
        unavailable_revisions: Exact owner and revision IDs confirmed
            deleted or text-hidden.
        epoch: Restriction identity when acquisition began.

    Returns:
        Current complete article table after atomic selection.

    Raises:
        ValueError: A measurement belongs to another selected cohort.
    """
    if observed_at.utcoffset() != dt.timedelta(0):
        message = "Quality-analysis observations require aware UTC time."
        raise ValueError(message)
    restricted = (
        unavailable_revisions is not None
        and not unavailable_revisions.is_empty()
    )
    store = ReportStore(runtime / _ROOT, keep_previous=not restricted)
    with store.locked(_KEY):
        previous, baseline, current = _baseline(runtime, members)
        frame = baseline
        if (
            epoch is not None
            and epoch != revision_invalidations.restriction_identity(runtime)
        ):
            return frame
        if previous is not None and observed_at < previous:
            return frame
        if members is not None:
            frame = _current_members(members, frame, observed_at)
        if updates is not None:
            frame = _apply_measurements(frame, updates)
        if restricted and unavailable_revisions is not None:
            frame = _clear_restricted(frame, unavailable_revisions)
            prose_measurements.invalidate(
                runtime, "zhwiki", unavailable_revisions
            )
        _validate_articles(frame)
        if updates is not None:
            observations = frame.join(
                updates.select(MEASURE_KEY), on=MEASURE_KEY, how="semi"
            )
            prose_measurements.retain(runtime, observations, epoch=epoch)
        cohort_clock = (
            observed_at if members is not None else previous or observed_at
        )
        if (
            epoch is not None
            and epoch != revision_invalidations.restriction_identity(runtime)
        ):
            return baseline
        frame = frame.sort("page_id")
        if current and cohort_clock == previous and frame.equals(baseline):
            return baseline
        _write(store, frame, cohort_clock, repair=not current)
        return frame


def _write(
    store: ReportStore,
    frame: pl.DataFrame,
    cohort_clock: dt.datetime,
    *,
    repair: bool = False,
) -> None:
    """Publish an article cohort under its held writer lock."""
    store.write(
        _KEY,
        ReportResult(
            family="quality-analysis",
            tables={"articles": frame},
            metadata={"observed_at": cohort_clock.isoformat()},
        ),
        "",
        run_id=uuid4().hex,
        started_at=dt.datetime.now(dt.UTC),
        target={"site": "zhwiki", "title": "Video games quality analysis"},
        repair_invalid=repair,
        locked=True,
    )


def invalidate_history(
    runtime: Path,
    page_ids: set[int],
    *,
    restricted: dict[int, int] | None = None,
) -> None:
    """Retire affected listing evidence and withdrawn observations.

    A changed history can move the last visible revision at a given
    historical listing date. Keep unrelated measurements and facts.
    """
    if quality_analysis_identity(runtime) == (None,):
        return
    store = ReportStore(runtime / _ROOT, keep_previous=False)
    with store.locked(_KEY):
        clock, baseline = load_cohort(runtime)
        if clock is None:
            return
        frame = baseline
        if page_ids:
            frame = frame.with_columns(
                pl
                .when(~pl.col("page_id").is_in(page_ids))
                .then(pl.col("listed_oldid"))
                .alias("listed_oldid"),
            )
        if restricted:
            hidden = pl.DataFrame(
                list(restricted.items()),
                schema={"revision_id": pl.Int64, "page_id": pl.Int64},
                orient="row",
            )
            frame = _clear_restricted(frame, hidden)
        if not frame.equals(baseline):
            _validate_articles(frame)
            _write(store, frame, clock)


def _clear_restricted(
    frame: pl.DataFrame,
    unavailable: pl.DataFrame,
) -> pl.DataFrame:
    """Discard derived values for a newly hidden or removed source.

    Returns:
        Complete cohort with affected measurements left unknown.
    """
    subjects = unavailable.select(
        "page_id",
        pl.col("revision_id").alias("article_revision_id"),
        pl.lit(value=True).alias("_hidden_article"),
    )
    talks = unavailable.select(
        pl.col("page_id").alias("talk_page_id"),
        pl.col("revision_id").alias("talk_revision_id"),
        pl.lit(value=True).alias("_hidden_talk"),
    )
    return (
        frame
        .join(
            subjects,
            on=["page_id", "article_revision_id"],
            how="left",
            validate="m:1",
        )
        .join(
            talks,
            on=["talk_page_id", "talk_revision_id"],
            how="left",
            validate="m:1",
        )
        .with_columns(
            *(
                pl
                .when(pl.col("_hidden_article"))
                .then(None)
                .otherwise(pl.col(name))
                .alias(name)
                for name in MEASURE_FIELDS
            ),
            *(
                pl
                .when(pl.col("_hidden_talk"))
                .then(None)
                .otherwise(pl.col(name))
                .alias(name)
                for name in (
                    "listed_date",
                    "listed_oldid",
                    "listed_review_link",
                )
            ),
        )
        .select(list(ARTICLE_SCHEMA))
    )


def quality_analysis_identity(runtime: Path = Path()) -> tuple:
    """Observe the selector identity without data reads or writes.

    Args:
        runtime: Toolforge runtime root containing the analysis bundle.

    Returns:
        Bounded selector file metadata, or a missing first-use identity.
    """
    path = ReportStore(runtime / _ROOT).selection_path(_KEY)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return (None,)
    return (
        info.st_ino,
        info.st_mode,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _saved_clock(bundle: ReportBundle) -> dt.datetime:
    """Validate the manifest clock against member observations.

    Returns:
        Actual UTC clock shared by the manifest and current members.

    Raises:
        ValueError: A source clock is invalid or inconsistent.
    """
    metadata = bundle.manifest.get("metadata")
    observed = (
        metadata.get("observed_at") if isinstance(metadata, dict) else None
    )
    if not isinstance(observed, str) or not observed:
        message = "Missing quality-analysis source observation clock."
        raise ValueError(message)
    try:
        clock = dt.datetime.fromisoformat(observed)
    except ValueError:
        message = "Invalid quality-analysis source observation clock."
        raise ValueError(message) from None
    expected = bundle.tables["articles"]["observed_at"].max()
    if clock.utcoffset() != dt.timedelta(0) or (
        expected is not None and clock != expected
    ):
        message = "Quality-analysis cohort clocks are inconsistent."
        raise ValueError(message)
    return clock
