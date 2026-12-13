"""Collect category annotations for recognized articles."""

from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

import polars as pl

from data import project_base
from data.articles import quality_history_annotations as store
from shared.assessment_profiles import (
    ANNOTATION_CATEGORIES,
    assessment_profile,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from pywikibot.site import BaseSite


_PROJECTS = {"zhwiki": "电子游戏", "enwiki": "Video games"}


def refresh(
    site: BaseSite,
    members: pl.DataFrame,
    *,
    runtime: Path,
    should_yield: Callable[[], bool],
    observed_at: dt.datetime | None = None,
) -> None:
    """Project category labels from the matching shared observation.

    Raises:
        ValueError: The site or recognized population is unsupported.
    """
    wiki = site.dbName()
    if wiki not in _PROJECTS:
        message = "Quality history annotations require a supported wiki."
        raise ValueError(message)
    if should_yield():
        return
    selected = project_base.observed_table(wiki, "categories", runtime=runtime)
    if selected is None:
        return
    stamp, categories = selected
    if observed_at is not None and stamp != observed_at:
        return
    previous = store.read(runtime, wiki)["observed_at"].max()
    if isinstance(previous, dt.datetime) and previous >= stamp:
        return
    grade = assessment_profile(wiki, _PROJECTS[wiki]).expression(
        "pa_class", "class", preserve_unknown=False
    )
    subjects = members.filter(
        (pl.col("page_namespace") == 0)
        & (pl.col("page_is_redirect") == 0)
        & grade.is_in(store.GRADES[wiki])
    ).select("page_id", "talk_page_id")
    if subjects.is_empty():
        return
    if subjects.height > store.MAX_ROWS:
        message = "The quality annotation population exceeds its bound."
        raise ValueError(message)
    labels = {
        name.replace(" ", "_"): label
        for label, name in ANNOTATION_CATEGORIES[wiki].items()
    }
    tags = (
        categories
        .filter(pl.col("name").is_in(labels.keys()))
        .select(
            pl.col("page_id").alias("talk_page_id"),
            pl.col("name").replace_strict(labels).alias("tag"),
        )
        .group_by("talk_page_id")
        .agg(pl.col("tag").unique().sort().alias("tags"))
    )
    rows = subjects.join(
        tags, on="talk_page_id", how="left", validate="m:1"
    ).select(
        "page_id",
        pl.lit(stamp).alias("observed_at"),
        pl.col("tags").fill_null(pl.lit([], dtype=pl.List(pl.String))),
    )
    if not should_yield():
        store.save(runtime, wiki, rows)
