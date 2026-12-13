"""Collect category annotations for recognized articles."""

from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

import polars as pl

from data.articles import quality_history_annotations as store
from shared.assessment_profiles import assessment_profile
from shared.sources.quarry.projects import query_tags

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from pywikibot.site import BaseSite

    from shared.sources.quarry.projects import TagSpec

_PROJECTS = {"zhwiki": "电子游戏", "enwiki": "Video games"}
_CATEGORIES = {
    "zhwiki": {
        "reassess": "请求重新评级的电子游戏条目",
        "needs-infobox": "需要信息框的电子游戏条目",
        "needs-cover": "需要辨识图像的电子游戏条目",
        "needs-screenshot": "需要截图的电子游戏条目",
    },
    "enwiki": {
        "vital": "All Wikipedia vital articles",
        "reassess": "Wikipedia video game articles for reassessment",
        "needs-infobox": "Video game articles needing infoboxes",
        "needs-cover": "Video game articles requesting identifying art",
        "needs-screenshot": "Video game articles requesting screenshots",
        "needs-photo": "Video game articles requesting photos",
        "esports": "Esports task force articles",
        "indie": "Indie video game task force articles",
        "nintendo": "Nintendo task force articles",
        "sega": "Sega task force articles",
        "characters": "Video game characters task force articles",
        "visual-novels": "Visual novels task force articles",
    },
}
_REFRESH_INTERVAL = dt.timedelta(hours=1)
_BATCH = 500


def refresh(
    site: BaseSite,
    members: pl.DataFrame,
    *,
    runtime: Path,
    should_yield: Callable[[], bool],
) -> None:
    """Refresh saved labels hourly within the article pass budget.

    Publish after every bounded replica query succeeds.

    Raises:
        ValueError: The site or recognized population is unsupported.
    """
    wiki = site.dbName()
    if wiki not in _PROJECTS:
        message = "Quality history annotations require a supported wiki."
        raise ValueError(message)
    previous = store.read(runtime, wiki)["observed_at"].max()
    if (
        previous is not None
        and dt.datetime.now(dt.UTC) - previous < _REFRESH_INTERVAL
    ):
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
    tags: list[TagSpec] = [
        (label, "talk", "cat", name)
        for label, name in _CATEGORIES[wiki].items()
    ]
    observed_at = dt.datetime.now(dt.UTC)
    rows = []
    for batch in subjects.iter_slices(_BATCH):
        if should_yield():
            return
        rows.append(query_tags(site, batch, tags).select("page_id", "tags"))
    store.save(
        runtime,
        wiki,
        pl
        .concat(rows)
        .with_columns(pl.lit(observed_at).alias("observed_at"))
        .select(*store.SCHEMA),
    )
