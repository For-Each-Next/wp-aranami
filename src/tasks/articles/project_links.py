"""Prepare directory links and daily bilingual comparisons."""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

import polars as pl

from data import enwiki, project_base
from data.articles import project_links
from shared.sources.quarry.enwp import (
    fetch_project_links,
    fetch_wikidata_labels,
)

if TYPE_CHECKING:
    import datetime as dt

    from data.reports import ReportBundle


@dataclass(frozen=True, slots=True)
class _Scope:
    """Bind source members to their project query times."""

    clocks: dict[str, dt.datetime]
    english: pl.DataFrame
    chinese: pl.DataFrame
    states: pl.DataFrame


def _scope(runtime: Path, cycle: dt.datetime, *, daily: bool) -> _Scope:
    """Read only the base tables needed for Wikidata joins.

    Returns:
        Mainspace members and the available Chinese page states.

    Raises:
        FileNotFoundError: One of the two captures is unavailable.
    """
    clocks = {}
    members = {}
    for wiki, project in (("enwiki", "Video games"), ("zhwiki", "电子游戏")):
        selected = project_base.project_members(
            wiki, project, cycle=cycle, runtime=runtime, daily=daily
        )
        if selected is None:
            raise FileNotFoundError(
                project_base.selector_path(wiki, runtime=runtime)
            )
        clocks[wiki], frame = selected
        members[wiki] = (
            frame
            .select(
                "page_id",
                "page_title",
                "page_namespace",
                "page_is_redirect",
                "pa_class",
                "pa_importance",
                "qid",
                "en_defaultsort",
                "en_displaytitle",
            )
            .filter(pl.col("page_namespace") == 0)
            .with_columns(
                pl
                .col("qid")
                .str.extract(r"^Q([1-9][0-9]*)$")
                .cast(pl.Int64)
                .alias("item_id")
            )
        )
    external = project_base.table(
        "zhwiki", "pages", cycle=cycle, runtime=runtime, daily=daily
    ).filter(pl.col("page_namespace") == 0)
    columns = (
        pl
        .col("page_title")
        .str.replace_all("_", " ", literal=True)
        .alias("zh_title"),
        pl.col("page_is_redirect").alias("zh_is_redirect"),
    )
    states = pl.concat([
        members["zhwiki"].select(
            *columns,
            pl.col("pa_class").alias("zh_class"),
            pl.col("pa_importance").alias("zh_importance"),
        ),
        external.select(
            *columns,
            pl.lit(None, pl.String).alias("zh_class"),
            pl.lit(None, pl.String).alias("zh_importance"),
        ),
    ]).unique("zh_title", keep="first")
    return _Scope(clocks, members["enwiki"], members["zhwiki"], states)


def _external(scope: _Scope, links: pl.DataFrame) -> pl.DataFrame:
    """Prepare the next Replica lookup for external sitelink targets.

    Returns:
        Chinese database titles outside current project assessments.
    """
    return (
        links
        .select(
            pl
            .col("zh_title")
            .str.replace_all(" ", "_", literal=True)
            .alias("page_title")
        )
        .join(scope.chinese, on="page_title", how="anti")
        .unique()
    )


def _live(
    scope: _Scope, extra: set[int]
) -> tuple[dt.datetime, dict[str, pl.DataFrame]]:
    """Read current sitelinks once and attach local project assessments.

    Returns:
        Wikidata completion and the two directed joins by local page ID.
    """
    items = extra.union(
        scope.english["item_id"].drop_nulls(),
        scope.chinese["item_id"].drop_nulls(),
    )
    stamp, source = fetch_project_links(sorted(items))
    chinese = source.filter(pl.col("wiki") == "zhwiki").select(
        "item_id",
        pl
        .col("title")
        .str.replace_all("_", " ", literal=True)
        .alias("zh_title"),
    )
    english = source.filter(pl.col("wiki") == "enwiki").select(
        "item_id",
        pl
        .col("title")
        .str.replace_all(" ", "_", literal=True)
        .alias("english_title"),
    )
    grades = scope.english.select(
        pl.col("page_title").alias("english_title"),
        pl.col("pa_class").alias("english_grade"),
    )
    enwiki_links = (
        scope.english
        .select("page_id", "item_id")
        .join(chinese, on="item_id", how="left", validate="m:1")
        .join(scope.states, on="zh_title", how="left", validate="m:1")
        .select("page_id", "zh_title", "zh_class", "zh_is_redirect")
    )
    zhwiki_links = (
        scope.chinese
        .select("page_id", "item_id")
        .join(english, on="item_id", how="left", validate="m:1")
        .join(grades, on="english_title", how="left", validate="m:1")
        .select("page_id", "english_title", "english_grade")
    )
    return stamp, {
        "links": chinese,
        "external": _external(scope, chinese),
        "enwiki": enwiki_links,
        "zhwiki": zhwiki_links,
    }


def _comparison(
    scope: _Scope,
    live: ReportBundle,
    current: pl.DataFrame,
    required: set[int],
) -> tuple[dt.datetime, dict[str, pl.DataFrame]]:
    """Complete the daily comparison with only missing display labels.

    Returns:
        Latest source completion and retained daily comparison inputs.
    """
    links = live.tables["links"].filter(
        pl.col("item_id").is_in(sorted(required))
    )
    missing = current.join(links, on="item_id", how="anti")
    if missing.height:
        stamp, labels = fetch_wikidata_labels(missing["item_id"].to_list())
    else:
        stamp = project_links.source_time(live)
        labels = pl.DataFrame(schema={"item_id": pl.Int64, "label": pl.String})
    states = scope.states.join(links, on="zh_title", how="semi")
    return stamp, {
        "items": current,
        "links": links,
        "labels": labels,
        "states": states,
        "external": _external(scope, links),
    }


def refresh(
    cycle: dt.datetime, *, runtime: Path | None = None, dry: bool = False
) -> None:
    """Refresh shared links once and pin the day's first comparison.

    The two quarter-hour cohorts can advance while an incomplete daily
    lookup retries. Preserve the original daily project membership.
    """
    root = runtime or Path.cwd()
    if dry:
        root /= "dry-run"
    current = _scope(root, cycle, daily=False)
    previous = project_links.latest_comparison(root)
    clocks = {
        wiki: project_base.observed_at(
            wiki, cycle=cycle, runtime=root, daily=True
        )
        for wiki in current.clocks
    }
    if previous is not None and all(
        project_links.source_time(previous, wiki) == stamp
        for wiki, stamp in clocks.items()
    ):
        project_links.capture(
            root, current.clocks, partial(_live, current, set())
        )
        return
    daily = (
        current
        if current.clocks == clocks
        else _scope(root, cycle, daily=True)
    )
    key_pages = enwiki.key_pages(
        daily.english,
        project_base.table(
            "enwiki", "categories", cycle=cycle, runtime=root, daily=True
        ),
    )
    items = key_pages.select(
        pl.col("qid").str.strip_prefix("Q").cast(pl.Int64).alias("item_id")
    ).unique()
    needed = project_links.prior_ids(root, previous).union(items["item_id"])
    live = project_links.capture(
        root, current.clocks, partial(_live, current, needed)
    )
    project_links.capture(
        root,
        {
            **daily.clocks,
            "wikidatawiki": project_links.source_time(live),
        },
        partial(_comparison, daily, live, items, needed),
        daily=True,
    )
