"""Collect badges for the saved English Video games scope."""

from __future__ import annotations

from typing import TYPE_CHECKING

import polars as pl

from data.articles.badges import SCHEMA
from shared.assessment_profiles import assessment_profile
from shared.sources.wikidata_badges import fetch_badges

if TYPE_CHECKING:
    from polars import DataFrame


def collect(members: DataFrame) -> DataFrame:
    """Read Wikidata badges for English project articles and lists.

    Args:
        members: Complete, decoded English Video games membership.

    Returns:
        The combined badge observations across all Wikipedia editions.
    """
    profile = assessment_profile("enwiki", "Video games")
    nonarticle = [
        label.raw_value for label in profile.classes if not label.is_article
    ]
    titles = (
        members
        .filter(
            pl.col("page_namespace") == 0,
            pl.col("page_is_redirect") == 0,
            ~pl.col("pa_class").is_in(nonarticle, nulls_equal=True),
        )
        .get_column("page_title")
        .str.replace_all("_", " ", literal=True)
    )
    return pl.DataFrame(fetch_badges(titles), schema=SCHEMA, orient="row")
