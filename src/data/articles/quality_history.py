"""Prepare a bounded directory of events from saved Article history."""

from __future__ import annotations

import datetime as dt
import re
from contextlib import suppress
from typing import TYPE_CHECKING, NotRequired, TypedDict, cast

import polars as pl

from data.articles import history_store
from data.articles.quality_analysis import QUALITY_GRADES
from data.articles.storage import (
    DEFAULT_ROOT,
    ENGLISH_HISTORY_PATH,
    HISTORY_PATH,
)
from data.paths import flat_path
from data.prepared import write_values
from shared.support.dates import parse_iso_date
from shared.support.files import (
    exclusive_file_lock,
    file_identity,
    read_json_object,
)

if TYPE_CHECKING:
    from pathlib import Path
    from typing import TypeGuard

COUNTS_PATH = DEFAULT_ROOT / "dashboard-article-counts.json"
DIRECTORY_PATH = DEFAULT_ROOT / "quality-history.json"
ENGLISH_DIRECTORY_PATH = DEFAULT_ROOT / "enwiki-quality-history.json"
ENGLISH_GRADES = ("FA", "FL", "GA")
_GRADES = {"zhwiki": QUALITY_GRADES, "enwiki": ENGLISH_GRADES}
_ARCHIVES = {"zhwiki": HISTORY_PATH, "enwiki": ENGLISH_HISTORY_PATH}
_DIRECTORIES = {"zhwiki": DIRECTORY_PATH, "enwiki": ENGLISH_DIRECTORY_PATH}
_COUNTS_SCHEMA = 1
_DIRECTORY_SCHEMA = 4
_RECOGNITIONS_SCHEMA = 3
_ANNUAL_SCHEMA = 2
_COUNT_BYTES = 1024
_DIRECTORY_BYTES = 4 * 1024 * 1024
_SOURCE_FIELDS = 6
_MAX_TITLE_LENGTH = 1000
_MAX_ID = (1 << 63) - 1
_FIRST_WIKIPEDIA_YEAR = 2001
_LAST_CALENDAR_YEAR = 9999
_MAX_CHART_YEARS = 200
_QUARTER_ENDS = ((3, 31), (6, 30), (9, 30), (12, 31))
_UNSAFE_TITLE = re.compile(r"[\[\]{}|<>\x00-\x1f\x7f\ud800-\udfff]")
STANDINGS = ("active", "withdrawn")
_ACTIONS = ("added", "removed")
_EVENT_COLUMNS = ("page_id", "title", "revision_id", "date", "grade", "action")


class HistoryEvent(TypedDict):
    """One literal high-quality event and its archived talk revision."""

    page_id: int
    title: str
    revision_id: int
    date: str | None
    grade: str
    action: str


class AnnualStanding(TypedDict):
    """Yearly standings and new recognition counts by grade."""

    year: int
    active: dict[str, int]
    withdrawn: dict[str, int]
    recognitions: NotRequired[dict[str, int]]


class QuarterStanding(TypedDict):
    """Active grades at a quarter end or the latest observation."""

    date: str
    active: dict[str, int]


class Directory(TypedDict):
    """Validated history prepared from one archived generation."""

    schema: int
    source: list[int]
    events: list[HistoryEvent]
    annual: list[AnnualStanding]
    quarterly: NotRequired[list[QuarterStanding]]


def save_counts(
    runtime: Path,
    *,
    total: int,
    high_quality: int,
    source: tuple[int, ...] = (),
) -> None:
    """Publish both article counts from one catalog generation."""
    write_values(
        runtime / COUNTS_PATH,
        {
            "schema": _COUNTS_SCHEMA,
            "source": list(source),
            "total": total,
            "high_quality": high_quality,
        },
        max_bytes=_COUNT_BYTES,
    )


def read_counts(runtime: Path) -> dict | None:
    """Read the two article counts for the dashboard.

    Returns:
        Valid counts from one catalog, or none before publication.

    Raises:
        ValueError: The saved counts are invalid.
    """
    try:
        data = read_json_object(runtime / COUNTS_PATH, _COUNT_BYTES)
    except FileNotFoundError:
        return None
    total, high_quality = data.get("total"), data.get("high_quality")
    if (
        data.get("schema") != _COUNTS_SCHEMA
        or type(total) is not int
        or type(high_quality) is not int
        or not 0 <= high_quality <= total
    ):
        message = "Invalid dashboard article counts."
        raise ValueError(message)
    return data


def _record(value: object, fields: set[str]) -> TypeGuard[dict]:
    """Return whether a JSON record has exactly the required fields."""
    return isinstance(value, dict) and value.keys() == fields


def _valid_event(
    row: object, grades: tuple[str, ...]
) -> TypeGuard[HistoryEvent]:
    """Check the display fields and exact source of a retained event.

    Returns:
        Whether the event can be used without coercing its fields.
    """
    return (
        _record(row, set(_EVENT_COLUMNS))
        and all(
            type(row[key]) is int and 0 < row[key] <= _MAX_ID
            for key in ("page_id", "revision_id")
        )
        and isinstance(row["title"], str)
        and bool(row["title"].strip())
        and _UNSAFE_TITLE.search(row["title"]) is None
        and len(row["title"].encode()) <= _MAX_TITLE_LENGTH
        and row["grade"] in grades
        and row["action"] in _ACTIONS
        and (row["date"] is None or parse_iso_date(row["date"]) is not None)
    )


def _valid_events(
    events: object, grades: tuple[str, ...]
) -> TypeGuard[list[HistoryEvent]]:
    """Check that dated events are newest first and undated events last.

    Returns:
        Whether event rows are complete and in the expected date order.
    """
    if not isinstance(events, list):
        return False
    previous = "9999-12-31"
    for row in events:
        if (
            not _valid_event(row, grades)
            or (day := row["date"] or "") > previous
        ):
            return False
        previous = day
    return True


def _valid_counts(counts: object, grades: tuple[str, ...]) -> bool:
    """Check a complete distribution of counts by grade.

    Returns:
        Whether every grade has a nonnegative integer count.
    """
    return _record(counts, set(grades)) and all(
        type(count) is int and count >= 0 for count in counts.values()
    )


def _valid_annual(
    annual: object, limit: int, grades: tuple[str, ...], *, recognitions: bool
) -> TypeGuard[list[AnnualStanding]]:
    """Check yearly boundaries and counts of distinct articles.

    Returns:
        Whether all years account for distinct recorded articles.
    """
    if not isinstance(annual, list) or len(annual) > _MAX_CHART_YEARS:
        return False
    fields = {"year", *STANDINGS}
    if recognitions:
        fields.add("recognitions")
    previous = None
    for row in annual:
        if not _record(row, fields):
            return False
        year = row["year"]
        if (
            type(year) is not int
            or not _FIRST_WIKIPEDIA_YEAR <= year <= _LAST_CALENDAR_YEAR
            or (previous is not None and year != previous + 1)
        ):
            return False
        previous = year
        distributions = [row[standing] for standing in STANDINGS]
        if (
            not all(_valid_counts(counts, grades) for counts in distributions)
            or not 0
            < sum(sum(counts.values()) for counts in distributions)
            <= limit
        ):
            return False
        if recognitions and (
            not _valid_counts(row["recognitions"], grades)
            or any(
                row["recognitions"][grade] > row["active"][grade]
                for grade in grades
            )
        ):
            return False
    return True


def _sample_dates(first_year: int, through: dt.date) -> list[dt.date]:
    """Return each completed quarter followed by any partial quarter."""
    ends = (
        dt.date(year, month, day)
        for year in range(first_year, through.year + 1)
        for month, day in _QUARTER_ENDS
    )
    return [*(day for day in ends if day < through), through]


def _valid_quarterly(
    quarterly: object,
    annual: list[AnnualStanding],
    grades: tuple[str, ...],
) -> bool:
    """Check consecutive dates and agreement with annual counts.

    Returns:
        Whether the active series spans the saved observation period.
    """
    if not annual:
        return quarterly == []
    fields = {"date", "active"}
    if (
        not isinstance(quarterly, list)
        or not quarterly
        or not _record(quarterly[-1], fields)
        or (through := parse_iso_date(quarterly[-1]["date"])) is None
        or through.year != annual[-1]["year"]
    ):
        return False
    first_year = annual[0]["year"]
    dates = _sample_dates(first_year, through)
    if len(quarterly) != len(dates):
        return False
    for row, day in zip(quarterly, dates, strict=True):
        if not _record(row, fields) or row["date"] != day.isoformat():
            return False
        year = annual[day.year - first_year]
        closing = day == through or (day.month, day.day) == _QUARTER_ENDS[-1]
        active = row["active"]
        articles = sum(sum(year[side].values()) for side in STANDINGS)
        if (
            not _valid_counts(active, grades)
            or sum(active.values()) > articles
            or (closing and active != year["active"])
        ):
            return False
    return True


def _validated_directory(data: dict, wiki: str) -> Directory:
    """Validate the saved event list and chart at the storage boundary.

    Returns:
        The complete directory with validated display fields.

    Raises:
        ValueError: Part of the saved projection is missing or invalid.
    """
    source, events, annual = (
        data.get(key) for key in ("source", "events", "annual")
    )
    schema = data.get("schema")
    grades = _GRADES[wiki]
    valid_schema = type(schema) is int and schema in {
        _ANNUAL_SCHEMA,
        _RECOGNITIONS_SCHEMA,
        _DIRECTORY_SCHEMA,
    }
    valid_source = (
        isinstance(source, list)
        and len(source) == _SOURCE_FIELDS
        and all(type(value) is int for value in source)
    )
    if (
        not valid_schema
        or not valid_source
        or not _valid_events(events, grades)
        or not _valid_annual(
            annual,
            len({row["page_id"] for row in events}),
            grades,
            recognitions=schema >= _RECOGNITIONS_SCHEMA,
        )
        or (
            not _valid_quarterly(data.get("quarterly"), annual, grades)
            if schema == _DIRECTORY_SCHEMA
            else "quarterly" in data
        )
    ):
        message = "Invalid quality history directory."
        raise ValueError(message)
    return cast("Directory", data)


def read_directory(runtime: Path, *, wiki: str = "zhwiki") -> Directory | None:
    """Read the directory from one wiki's retained talk snapshots.

    Returns:
        Saved events and standings, or none before publication.
    """
    try:
        data = read_json_object(
            flat_path(runtime / _DIRECTORIES[wiki]), _DIRECTORY_BYTES
        )
    except FileNotFoundError:
        return None
    return _validated_directory(data, wiki)


def _quarterly_states(
    events: pl.DataFrame, grades: tuple[str, ...]
) -> pl.DataFrame:
    """Select each article's standing in quarters with a dated event.

    The latest recognition picks one grade. Withdrawals of that grade
    clear it, and the latest recorded withdrawal can then stand alone.

    Returns:
        One state per article and quarter where its evidence changed.
    """
    added = pl.col("action") == "added"
    removed = pl.col("action") == "removed"
    grade = pl.col("grade")
    day = pl.col("date")
    identity = ("page_id", "quarter")
    rank = {code: index for index, code in enumerate(reversed(grades))}
    return (
        events
        .with_columns(
            day.dt.truncate("1q").alias("quarter"),
            grade.replace_strict(rank).alias("rank"),
        )
        .sort("date", "rank")
        .group_by(*identity)
        .agg(
            grade.filter(added).last().alias("recognized"),
            day.filter(added).max().alias("recognized_on"),
            grade.filter(removed).last().alias("withdrawn"),
            *(
                day.filter(removed & grade.eq(code)).max().alias(code)
                for code in grades
            ),
        )
        .with_columns(
            pl
            .exclude(*identity)
            .forward_fill()
            .over("page_id", order_by="quarter")
        )
        .with_columns(
            pl.coalesce(
                pl.when(pl.col("recognized") == code).then(pl.col(code))
                for code in grades
            ).alias("withdrawn_on"),
        )
        .with_columns(
            (
                pl.col("recognized").is_not_null()
                & (
                    pl.col("withdrawn_on").is_null()
                    | (pl.col("recognized_on") > pl.col("withdrawn_on"))
                )
            ).alias("active"),
        )
        .select(
            *identity,
            (
                pl.col("active")
                & pl
                .col("recognized_on")
                .dt.year()
                .eq(pl.col("quarter").dt.year())
            ).alias("recognized_this_year"),
            pl
            .when("active")
            .then(pl.col("recognized"))
            .otherwise(pl.col("withdrawn"))
            .alias("grade"),
            pl
            .when("active")
            .then(pl.lit("active"))
            .otherwise(pl.lit("withdrawn"))
            .alias("standing"),
        )
    )


def _quarterly_totals(
    states: pl.DataFrame, dates: list[dt.date], grades: tuple[str, ...]
) -> pl.DataFrame:
    """Accumulate the changes in each page's standing.

    Returns:
        Active and withdrawn counts at every sample date.
    """
    deltas = pl.concat([
        states.select(
            "quarter", "grade", "standing", pl.lit(1).alias("delta")
        ),
        states
        .with_columns(
            pl.col("quarter").shift(-1).over("page_id", order_by="quarter")
        )
        .filter(pl.col("quarter").is_not_null())
        .select("quarter", "grade", "standing", pl.lit(-1).alias("delta")),
    ])
    counts = deltas.group_by("quarter").agg(
        pl
        .col("delta")
        .filter((pl.col("standing") == standing) & (pl.col("grade") == grade))
        .sum()
        .alias(f"{standing}_{grade}")
        for standing in STANDINGS
        for grade in grades
    )
    return (
        pl
        .DataFrame({"date": dates})
        .with_columns(pl.col("date").dt.truncate("1q").alias("quarter"))
        .join(counts, on="quarter", how="left", maintain_order="left")
        .with_columns(pl.exclude("quarter", "date").fill_null(0).cum_sum())
        .select(
            pl.col("date").dt.year().alias("year"),
            pl.col("date").cast(pl.String),
            *(
                pl.struct(
                    pl.col(f"{standing}_{grade}").alias(grade)
                    for grade in grades
                ).alias(standing)
                for standing in STANDINGS
            ),
        )
    )


def _history_series(
    events: pl.DataFrame, through: dt.date | None, grades: tuple[str, ...]
) -> tuple[list[dict], list[dict]]:
    """Count quarterly standings and surviving recognitions by year.

    Returns:
        Annual totals and quarterly samples through the observation.

    Raises:
        ValueError: The chart's year range exceeds its bound.
    """
    dated = events.filter(
        (pl.col("date").dt.year() >= _FIRST_WIKIPEDIA_YEAR)
        & (pl.col("date") <= pl.col("observed_at").dt.date()),
    ).select("page_id", "date", "grade", "action")
    if dated.is_empty() or through is None:
        return [], []
    first_year = dated.select(pl.col("date").dt.year().min()).item()
    if through.year - first_year >= _MAX_CHART_YEARS:
        message = "Quality history exceeds the chart's year bound."
        raise ValueError(message)
    states = _quarterly_states(dated, grades)
    totals = _quarterly_totals(
        states, _sample_dates(first_year, through), grades
    )
    recognitions = (
        states
        .with_columns(pl.col("quarter").dt.year().alias("year"))
        .sort("quarter")
        .unique(["page_id", "year"], keep="last")
        .group_by("year")
        .agg(
            (pl.col("recognized_this_year") & pl.col("grade").eq(grade))
            .sum()
            .alias(grade)
            for grade in grades
        )
    )
    annual = (
        totals
        .group_by("year", maintain_order=True)
        .agg(pl.col(*STANDINGS).last())
        .join(recognitions, on="year", how="left", maintain_order="left")
        .select(
            "year",
            *STANDINGS,
            pl.struct(pl.col(*grades).fill_null(0)).alias("recognitions"),
        )
    )
    return annual.to_dicts(), totals.select("date", "active").to_dicts()


def prepare_directory(runtime: Path, *, wiki: str = "zhwiki") -> None:
    """Publish one wiki's recorded Article history and grade counts."""
    source = flat_path(runtime / _ARCHIVES[wiki])
    if file_identity(source) is None:
        return
    target = flat_path(runtime / _DIRECTORIES[wiki])
    grades = _GRADES[wiki]
    with exclusive_file_lock(target.with_suffix(".lock")):
        identity = file_identity(source)
        if identity is None:
            return
        with suppress(ValueError):
            saved = read_directory(runtime, wiki=wiki)
            if (
                saved is not None
                and saved["schema"] == _DIRECTORY_SCHEMA
                and saved["source"] == list(identity)
            ):
                return
        history = (
            history_store
            .load(source)
            .sort("observed_at", "revision_id", maintain_order=True)
            .unique(subset="page_id", keep="last", maintain_order=True)
        )
        events = (
            history
            .select("page_id", "title", "revision_id", "observed_at", "events")
            .explode("events", empty_as_null=False)
            .unnest("events")
            .filter(
                (pl.col("kind") == "quality")
                & pl.col("grade").is_in(grades)
                & pl.col("action").is_in(_ACTIONS),
            )
        )
        annual, quarterly = _history_series(
            events,
            history.select(pl.col("observed_at").max().dt.date()).item(),
            grades,
        )
        directory = _validated_directory(
            {
                "schema": _DIRECTORY_SCHEMA,
                "source": list(identity),
                "annual": annual,
                "quarterly": quarterly,
                "events": events
                .select(*_EVENT_COLUMNS)
                .sort(
                    "date",
                    "page_id",
                    "grade",
                    "action",
                    descending=[True, False, False, False],
                    nulls_last=True,
                )
                .with_columns(pl.col("date").cast(pl.String))
                .to_dicts(),
            },
            wiki,
        )
        if file_identity(source) == identity:
            write_values(target, dict(directory), max_bytes=_DIRECTORY_BYTES)
