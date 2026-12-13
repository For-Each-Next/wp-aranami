"""Read current quality cohorts and their directory annotations."""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from contextlib import suppress
from typing import TYPE_CHECKING, TypedDict

import polars as pl
from polars.exceptions import PolarsError

from data import project_data
from data.articles import (
    current_quality,
    enwiki_assessment_dates,
    enwiki_directory,
    quality_analysis,
    quality_history_annotations as annotations,
)
from data.articles.storage import DEFAULT_ROOT
from data.website import read_report_cache
from shared.assessment_profiles import assessment_profile
from shared.config import PROJECT_DATA_TASKFORCE_FLAGS
from shared.support.files import file_identity
from webservice import enwiki_articles

if TYPE_CHECKING:
    from pathlib import Path

GRADES = annotations.GRADES
_PROJECT_ALERTS = DEFAULT_ROOT / "project_alerts.json"
_ALERT_NOTES = ("notability", "substub", "merge", "split")
_ZHWIKI_WORKGROUPS = {
    name: column.removeprefix("pa_taskforce_").replace("_", "-")
    for name, column in PROJECT_DATA_TASKFORCE_FLAGS.items()
}


class QualityArticle(TypedDict):
    """Keep canonical titles and codes for localized presentation."""

    page_id: int
    title: str
    grade: str
    importance: str | None
    listed_date: str | None
    workgroups: list[str]
    notes: list[str]
    zh_title: str | None


def workgroups(wiki: str) -> tuple[str, ...]:
    """Return a wiki's ordered, stable task-force filter values."""
    if wiki == "zhwiki":
        return tuple(_ZHWIKI_WORKGROUPS.values())
    return annotations.ENGLISH_WORKGROUPS


def catalog_identity(runtime: Path, *, wiki: str, today: dt.date) -> tuple:
    """Identify saved directory inputs without decoding observations.

    Returns:
        Metadata that advances on publication or a UTC date change.
    """
    tags = file_identity(annotations.path_for(runtime, wiki))
    if wiki == "enwiki":
        return enwiki_articles.catalog_identity(runtime, today), tags
    daily = project_data.snapshot_path(
        "zhwiki", "电子游戏", today, runtime=runtime
    )
    return (
        today,
        current_quality.current_quality_identity(runtime),
        quality_analysis.quality_analysis_identity(runtime),
        file_identity(daily),
        file_identity(daily.parent),
        file_identity(runtime / _PROJECT_ALERTS),
        tags,
    )


def _read_tags(
    runtime: Path, wiki: str, today: dt.date
) -> dict[int, list[str]]:
    """Read independently collected annotations through this UTC date.

    Returns:
        Retained annotation labels by subject.
    """
    with suppress(OSError, ValueError, PolarsError):
        return dict(
            annotations
            .read(runtime, wiki)
            .filter(pl.col("observed_at").dt.date() <= today)
            .select("page_id", "tags")
            .iter_rows()
        )
    return {}


def _active_tags(runtime: Path, today: dt.date) -> dict[int, set[str]]:
    """Reuse active subject tags from the last saved maintenance pass.

    Returns:
        Supported active tag keys by page, excluding closed cases.
    """
    record = read_report_cache(
        runtime / _PROJECT_ALERTS,
        "project_alerts",
        1,
        dt.datetime.combine(today, dt.time.max, dt.UTC),
    )
    rows = (record or {}).get("data") or {}
    tagged = defaultdict(set)
    for row in rows.get("items", []):
        kind = row["kind"]
        if kind in {"notability", "substub"} or (
            kind in {"merge", "split"}
            and (row.get("opening_kind") == "tag" or row.get("tag_placement"))
        ):
            tagged[row["page_id"]].add(kind)
    return tagged


def _chinese_cohort(runtime: Path) -> list[dict] | None:
    """Select the same current cohort as the Chinese Article List.

    Returns:
        Recognized rows, or none before a complete cohort is available.
    """
    report = current_quality.read_current_quality(runtime)
    if report["available"]:
        return report["analysis"]["articles"]
    if quality_analysis.quality_analysis_identity(runtime) == (None,):
        return None
    return (
        quality_analysis
        .load_articles(runtime)
        .filter(pl.col("grade").is_in(GRADES["zhwiki"]))
        .with_columns(pl.col("listed_date").cast(pl.String))
        .to_dicts()
    )


def _chinese_articles(
    runtime: Path, today: dt.date
) -> list[QualityArticle] | None:
    """Join Chinese recognitions to task forces and maintenance notes.

    Returns:
        A complete membership list with available annotations.
    """
    rows = _chinese_cohort(runtime)
    if rows is None or not rows:
        return rows
    tags = _read_tags(runtime, "zhwiki", today)
    active = _active_tags(runtime, today)
    groups = {}
    with suppress(OSError, ValueError, PolarsError):
        snapshot = project_data.latest_snapshot(
            "zhwiki", "电子游戏", today, runtime=runtime
        )
        if snapshot is not None:
            groups = dict(
                snapshot
                .tables["members"]
                .select("page_id", "taskforces")
                .iter_rows()
            )
    articles = []
    for row in rows:
        page = row["page_id"]
        force_names = groups.get(page) or ()
        notes = ["vital"] if row["importance"] in {"Top", "High"} else []
        notes.extend(tags.get(page, ()))
        alert_tags = active.get(page, ())
        notes.extend(key for key in _ALERT_NOTES if key in alert_tags)
        articles.append(
            QualityArticle(
                page_id=page,
                title=row["title"],
                grade=row["grade"],
                importance=row["importance"],
                listed_date=row["listed_date"],
                workgroups=[
                    key
                    for name, key in _ZHWIKI_WORKGROUPS.items()
                    if name in force_names
                ],
                notes=notes,
                zh_title=None,
            ),
        )
    return articles


def _english_cohort(runtime: Path, today: dt.date) -> pl.DataFrame | None:
    """Join English membership to exact talk dates and saved sitelinks.

    Returns:
        Main-namespace current English recognitions, or unavailable.
    """
    project = "Video games"
    snapshot = project_data.latest_snapshot(
        "enwiki", project, today, runtime=runtime
    )
    if snapshot is None:
        return None
    profile = assessment_profile("enwiki", project)
    stamp = dt.datetime.fromisoformat(snapshot.manifest["calculated_at"])
    rows = (
        snapshot
        .tables["members"]
        .with_columns(
            profile.expression(
                "pa_class", "class", preserve_unknown=False
            ).alias("grade"),
            profile.expression(
                "pa_importance", "importance", preserve_unknown=False
            ).alias("importance"),
        )
        .filter(
            (pl.col("page_namespace") == 0)
            & (pl.col("page_is_redirect") == 0)
            & pl.col("grade").is_in(GRADES["enwiki"])
        )
        .select(
            *enwiki_assessment_dates.KEY,
            pl.col("page_title").alias("title"),
            "grade",
            "importance",
        )
    )
    with suppress(OSError, ValueError, PolarsError):
        dates = (
            enwiki_assessment_dates
            .read(runtime)
            .filter(pl.col("milestone_date") <= stamp.date())
            .select(
                *enwiki_assessment_dates.KEY,
                pl.col("milestone_date").cast(pl.String).alias("listed_date"),
            )
        )
        rows = rows.join(
            dates, on=enwiki_assessment_dates.KEY, how="left", validate="1:1"
        )
    with suppress(OSError, ValueError, PolarsError):
        links = (
            enwiki_directory
            .read(runtime, "details")
            .filter(pl.col("scope_at") <= stamp)
            .select("page_id", "zh_title")
        )
        rows = rows.join(links, on="page_id", how="left", validate="1:1")
    return rows


def _english_articles(
    runtime: Path, today: dt.date
) -> list[QualityArticle] | None:
    """Build directory rows with the available saved evidence.

    Returns:
        English recognized articles and lists with their optional notes.
    """
    rows = _english_cohort(runtime, today)
    if rows is None:
        return None
    tags = _read_tags(runtime, "enwiki", today)
    groups = annotations.ENGLISH_WORKGROUPS
    articles = []
    for row in rows.iter_rows(named=True):
        page = row["page_id"]
        labels = tags.get(page, ())
        articles.append(
            QualityArticle(
                page_id=page,
                title=row["title"],
                grade=row["grade"],
                importance=row["importance"],
                listed_date=row.get("listed_date"),
                workgroups=[key for key in groups if key in labels],
                notes=[key for key in labels if key not in groups],
                zh_title=row.get("zh_title"),
            ),
        )
    return articles


def read_articles(
    runtime: Path, *, wiki: str, today: dt.date
) -> list[QualityArticle] | None:
    """Read one saved WikiProject Video games cohort.

    Returns:
        Available article rows, or none before a complete observation.
    """
    read = _chinese_articles if wiki == "zhwiki" else _english_articles
    return read(runtime, today)
