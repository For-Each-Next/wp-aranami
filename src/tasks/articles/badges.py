"""Collect the Wikidata video game badge report."""

from __future__ import annotations

from typing import TYPE_CHECKING

import polars as pl

from data.articles.badges import LANGUAGE_SCHEMA, SITELINK_SCHEMA
from shared.sources import wikidata_badges

if TYPE_CHECKING:
    from polars import DataFrame

# The Wikidata video game data model and directly related subjects.
_SUBJECT_CLASSES = (
    "Q7889",  # Video game, including compilations
    "Q7058673",  # Video game series
    "Q209163",  # Expansion add-on, including downloadable content
    "Q865493",  # Video game mod
    "Q105492305",  # Video game platform, including consoles
    "Q865422",  # Video game controller
    "Q659563",  # Video game genre
    "Q42907216",  # Video game theme
    "Q55070019",  # Video game feature
    "Q107647829",  # Video game mechanic
    "Q193564",  # Game engine
    "Q1569167",  # Video game character
    "Q210167",  # Video game developer
    "Q1137109",  # Video game publisher
)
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
        _SCOPE_QUERY.format(subject=subject) for subject in _SUBJECT_CLASSES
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
        "pa_class",
    )
    links = articles.join(
        chinese, on=["edition", "title"], how="left", validate="m:1"
    )
    languages = pl.DataFrame(
        wikidata_badges.fetch_language_usage(),
        schema=LANGUAGE_SCHEMA,
        orient="row",
    )
    return links, languages
