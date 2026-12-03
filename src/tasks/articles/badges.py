"""Collect the Wikidata video game badge report."""

from __future__ import annotations

from typing import TYPE_CHECKING

import polars as pl

from data.articles.badges import LANGUAGE_SCHEMA, SITELINK_SCHEMA
from shared.sources import wikidata_badges
from shared.sources.quarry.enwp import fetch_zh_page_states
from shared.wiki_badges import VIDEO_GAME_SUBJECT_CLASSES

if TYPE_CHECKING:
    from polars import DataFrame

_SCOPE_QUERY = """
SELECT DISTINCT ?item WHERE {{
  wd:{subject} ^wdt:P279*/^wdt:P31?/^(wdt:P921|wdt:P360)? ?item.
  ?item wikibase:sitelinks ?links.
  FILTER(?links > 0)
}}
"""


def collect(members: DataFrame) -> tuple[DataFrame, DataFrame]:
    """Read global sitelinks and attach observed Chinese assessments.

    Args:
        members: Committed Chinese Video games project membership.

    Returns:
        Wikipedia sitelinks and the available language usage estimates.
    """
    items = wikidata_badges.fetch_item_ids(
        _SCOPE_QUERY.format(subject=subject)
        for subject in VIDEO_GAME_SUBJECT_CLASSES
    )
    articles = pl.DataFrame(
        wikidata_badges.fetch_sitelinks(items),
        schema={
            name: dtype
            for name, dtype in SITELINK_SCHEMA.items()
            if name != "pa_class"
        },
        orient="row",
    )
    chinese = members.filter(
        (pl.col("page_namespace") == 0) & (pl.col("page_is_redirect") == 0)
    ).select(
        pl.lit("zh").alias("edition"),
        pl
        .col("page_title")
        .str.replace_all("_", " ", literal=True)
        .alias("title"),
        pl.col("pa_class").cast(pl.String).fill_null("未评"),
    )
    zh_links = articles.filter(pl.col("edition") == "zh")
    outside = zh_links.join(chinese, on="title", how="anti")
    existing = fetch_zh_page_states(outside["title"].unique().to_list())
    existing = existing.filter(~pl.col("zh_is_redirect").cast(pl.Boolean))
    links = pl.concat([
        articles.filter(pl.col("edition") != "zh").with_columns(
            pl.lit(None, dtype=pl.String).alias("pa_class")
        ),
        zh_links.join(chinese, on=["edition", "title"], validate="m:1"),
        outside.join(
            existing, left_on="title", right_on="zh_title", how="semi"
        ).with_columns(pl.lit(None, dtype=pl.String).alias("pa_class")),
    ])
    languages = pl.DataFrame(
        wikidata_badges.fetch_language_usage(),
        schema=LANGUAGE_SCHEMA,
        orient="row",
    )
    return links, languages
