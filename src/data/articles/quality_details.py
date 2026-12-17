"""Project Article List details from saved article and talk history."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import polars as pl

from data import project_base
from data.articles import assessment_history, project_links, revision_timeline
from data.revisions import RevisionStore
from shared.assessment_profiles import (
    ZHWIKI_WPBS_REFORM,
    video_games_history_class,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime
    from pathlib import Path

_HIDDEN_TEXT = 1
_HIDDEN_USER = 4
_LOG = logging.getLogger(__name__)


def last_editor(members: pl.DataFrame) -> pl.Expr:
    """Select only a verified, public editor of the article revision.

    Returns:
        A nullable name. Daily fallback snapshots lack actor evidence.
    """
    if not {"page_user", "page_deleted"}.issubset(members.columns):
        return pl.lit(None, dtype=pl.String).alias("last_editor")
    visible = (pl.col("page_deleted") & (_HIDDEN_TEXT | _HIDDEN_USER)) == 0
    name = pl.col("page_user")
    return (
        pl
        .when(visible & name.str.strip_chars().ne(""))
        .then(name)
        .alias("last_editor")
    )


def assessment_trend(
    history: assessment_history.AssessmentHistory,
    observations: Sequence[assessment_history.GradeObservation] = (),
    *,
    observed_at: datetime | None = None,
) -> dict:
    """Prepare the observed grade series without localized strings.

    Returns:
        Chronological grade codes, exact banner periods and sampled
        grades during spans with a blank effective class.
    """
    at = observed_at or history.observed_at
    spans: list[dict[str, str | bool]] = []
    for index, span in enumerate(history.spans):
        latest = index == len(history.spans) - 1
        start_at = span.started_at
        end_at = at if latest else span.ended_at
        if span.status == "blank":
            if start_at < ZHWIKI_WPBS_REFORM:
                spans.append({
                    "start": start_at.isoformat(),
                    "end": min(end_at, ZHWIKI_WPBS_REFORM).isoformat(),
                    "grade": "Unassessed",
                })
            previous_grade = None
            earliest = max(start_at, ZHWIKI_WPBS_REFORM)
            for captured, head, code in observations:
                in_span = earliest <= captured < end_at or (
                    latest and earliest <= captured == end_at
                )
                if (
                    code != previous_grade
                    and in_span
                    and span.source_revision_id is not None
                    and span.source_revision_id <= head <= history.checked_head
                ):
                    stamp = captured.isoformat()
                    spans.append({
                        "start": stamp,
                        "end": stamp,
                        "grade": code,
                        "observation": True,
                    })
                    previous_grade = code
            continue
        if span.status == "not-listed":
            code = span.status
        elif span.status == "listed" and span.raw_class is not None:
            code = video_games_history_class(span.raw_class).code
        else:
            continue
        start = start_at.isoformat()
        end = end_at.isoformat()
        if (
            spans
            and spans[-1]["grade"] == code
            and spans[-1]["end"] == start
            and not spans[-1].get("observation")
        ):
            spans[-1]["end"] = end
        else:
            spans.append({"start": start, "end": end, "grade": code})
    return {"spans": spans, "observed_at": at.isoformat()}


def assessment_trends(
    runtime: Path,
    histories: dict[int, assessment_history.AssessmentHistory],
    articles: pl.DataFrame,
    *,
    observed_at: datetime,
) -> dict[int, dict]:
    """Join saved automatic grades during preparation of Article List.

    Returns:
        Trends for the complete, visibility-matched talk histories.
    """
    observations = assessment_history.grade_observations(
        runtime,
        {
            page_id: history.talk_page_id
            for page_id, history in histories.items()
            if any(span.status == "blank" for span in history.spans)
        },
        observed_at,
    )
    current = (
        dict(articles.select("page_id", "grade").iter_rows())
        if "grade" in articles.columns
        else {}
    )
    trends = {}
    for page_id, history in histories.items():
        if history.head_timestamp > observed_at:
            continue
        points = observations.get(page_id, [])
        if history.spans[-1].status == "blank" and page_id in current:
            grade = current[page_id]
            if grade:
                points = [*points, (observed_at, history.checked_head, grade)]
        chart = assessment_trend(history, points, observed_at=observed_at)
        if chart["spans"]:
            trends[page_id] = chart
    return trends


def current_assessments(
    runtime: Path, articles: pl.DataFrame
) -> dict[int, assessment_history.AssessmentHistory]:
    """Read visible talk history once for both dates and charts.

    Returns:
        Histories matching each selected subject, talk page and head.
    """
    fields = ("page_id", "talk_page_id", "talk_revision_id")
    if not set(fields).issubset(articles.columns):
        return {}
    candidates = articles.select(*fields).drop_nulls()
    if candidates.is_empty():
        return {}
    versions = dict(
        RevisionStore
        .for_wiki(runtime, "zhwiki")
        .talk_visibility_versions()
        .iter_rows(),
    )
    histories = {}
    for page_id, talk, head in candidates.iter_rows():
        try:
            history = assessment_history.load_current(
                runtime, page_id, visibility_versions=versions
            )
        except OSError, ValueError:
            _LOG.warning(
                "Could not prepare assessment trend for article %d.",
                page_id,
                exc_info=True,
            )
            continue
        if history and (
            history.page_id,
            history.talk_page_id,
            history.checked_head,
        ) == (page_id, talk, head):
            histories[page_id] = history
    return histories


def presentation(
    runtime: Path,
    articles: pl.DataFrame,
    *,
    observed_at: datetime,
    histories: dict[int, assessment_history.AssessmentHistory] | None = None,
) -> tuple[dict, pl.DataFrame]:
    """Prepare current Article List dialogs and creation-year summaries.

    Bind annual counts and prose to the exact subject heads. A missing
    timeline leaves the creation year unknown. English links and
    assessment trends use the same project observation.

    Returns:
        Detail records keyed by page ID and current creation years.
    """
    pages = articles.select(
        "page_id",
        pl.col("article_revision_id").alias("head"),
    )
    years, prose = revision_timeline.edit_trends(
        runtime, pages.drop_nulls("head")
    )
    annual = (
        years
        .sort("page_id", "year")
        .group_by("page_id", maintain_order=True)
        .agg(
            pl.col("first_edit").min().dt.to_string("%+").alias("created_at"),
            pl.col("first_edit").min().dt.year().alias("creation_year"),
            pl.col("last_edit").max().dt.to_string("%+").alias("latest_at"),
            pl.struct("year", "edits").alias("years"),
        )
    )
    try:
        links = project_links.counterparts(
            runtime,
            "zhwiki",
            observed_at=observed_at,
        )
    except FileNotFoundError:
        details = annual
    else:
        details = annual.join(
            links.drop_nulls("english_title").join(
                pages, on="page_id", how="semi"
            ),
            on="page_id",
            how="full",
            coalesce=True,
            validate="1:1",
            maintain_order="left_right",
        )
    records = {
        str(row.pop("page_id")): row for row in details.iter_rows(named=True)
    }
    for page_id, points in (
        prose
        .group_by("page_id")
        .agg(pl.struct(pl.col("at").dt.to_string("%+"), "count"))
        .iter_rows()
    ):
        records[str(page_id)]["prose"] = points
    if histories is None:
        histories = current_assessments(runtime, articles)
    for page_id, chart in assessment_trends(
        runtime, histories, articles, observed_at=observed_at
    ).items():
        records.setdefault(str(page_id), {})["assessment_trend"] = chart
    selected = project_base.project_members(
        "zhwiki", "电子游戏", runtime=runtime
    )
    if selected is not None and selected[0] == observed_at:
        members = selected[1]
        heads = (
            members
            .filter((pl.col("page_deleted") & _HIDDEN_TEXT) == 0)
            .select(
                "page_id",
                pl.col("page_revision").alias("head"),
                pl.col("page_rev_timestamp").dt.to_string("%+"),
                last_editor(members),
            )
            .join(pages, on=["page_id", "head"], how="semi")
        )
        for page_id, _, latest, editor in heads.iter_rows():
            record = records.setdefault(str(page_id), {})
            if latest:
                record["latest_at"] = latest
            if editor:
                record["last_editor"] = editor
    return records, annual.select("page_id", "creation_year")
