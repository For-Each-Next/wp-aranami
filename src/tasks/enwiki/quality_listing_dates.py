"""Derive promotion dates for the exact captured English talk heads."""

from __future__ import annotations

import logging
from datetime import date
from typing import TYPE_CHECKING

import polars as pl
import pywikibot

from data.articles import enwiki_listing_dates as store
from shared.sources.wiki import template_aliases
from tasks.enwiki.quality_dates import QUALITY_TARGETS, extract_milestone
from tasks.enwiki.talks import parser_identity, read_talk_pages, talk_revisions

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from pywikibot.site import BaseSite

_LOGGER = logging.getLogger(__name__)
_RESULT_SCHEMA = {"page_id": pl.Int64, "quality_date": pl.Date}
_TEMPLATES = {"history": "Template:Article history", "ga": "Template:GA"}
_KEY = ["page_id", "en_class", "talk_page_id", "oldid", "aliases"]
_PARSER = "enwiki-quality-milestone:1"


def _refresh_dates(
    site: BaseSite,
    refresh: pl.DataFrame,
    aliases: Mapping[str, Sequence[str]],
) -> pl.DataFrame:
    """Parse changed public talks in bounded batches.

    Returns:
        One exact measurement per readable head, including unknowns.
        Unavailable revisions stay eligible for a subsequent attempt.
    """
    pending = {
        row["talk_page_id"]: row
        for row in refresh.drop_nulls("oldid").iter_rows(named=True)
    }
    if not pending:
        return pl.DataFrame(schema=store.SCHEMA)
    revisions = {page: row["oldid"] for page, row in pending.items()}
    rows = []
    for talk in read_talk_pages(site, revisions):
        row = pending[talk.page_id]
        milestone = extract_milestone(
            talk.text,
            row["en_class"],
            site=site,
            most_recent=True,
            aliases=aliases,
        )
        row["quality_date"] = (
            date.fromisoformat(milestone.date)
            if milestone is not None
            else None
        )
        rows.append(row)
    return pl.DataFrame(rows, schema=store.SCHEMA)


def listing_dates(
    pages: pl.DataFrame,
    *,
    talk_observations: pl.DataFrame,
    site: BaseSite | None = None,
) -> pl.DataFrame:
    """Supply the latest proven listing date for each quality article.

    Args:
        pages: English articles with page identity and current class.
        talk_observations: Captured talk identities and visibility.
        site: English Wikipedia site for template title resolution.

    Returns:
        Unique article IDs and nullable quality listing dates.

    Raises:
        ValueError: The supplied site is outside English Wikipedia.
    """
    selected = (
        pages
        .filter(pl.col("en_class").is_in(list(QUALITY_TARGETS)))
        .select(
            pl.col("page_id").cast(pl.Int64),
            pl.col("en_class").cast(pl.String),
        )
        .unique(subset="page_id", keep="first")
    )
    if selected.is_empty():
        return pl.DataFrame(schema=_RESULT_SCHEMA)
    site = site or pywikibot.Site("en", "wikipedia")
    if site.dbName() != "enwiki":
        message = "Quality listing dates require English Wikipedia."
        raise ValueError(message)
    aliases = {
        role: template_aliases(site, title)
        for role, title in _TEMPLATES.items()
    }
    alias_key = parser_identity(site, _PARSER, _TEMPLATES, aliases)
    current = selected.join(
        talk_revisions(
            site, talk_observations.join(selected, on="page_id", how="semi")
        ),
        on="page_id",
        how="inner",
        validate="1:1",
    ).with_columns(pl.lit(alias_key).alias("aliases"))
    epoch = store.visibility_epoch()
    try:
        saved = store.load()
    except ValueError:
        _LOGGER.warning(
            "Rebuilding invalid English listing metadata.", exc_info=True
        )
        saved = pl.DataFrame(schema=store.SCHEMA)
    unchanged = saved.join(current, on=_KEY, how="semi", nulls_equal=True)
    refresh = current.join(
        unchanged.select("page_id"),
        on="page_id",
        how="anti",
    ).sort("talk_page_id")
    refreshed = _refresh_dates(site, refresh, aliases)
    missing_talks = (
        refresh
        .filter(pl.col("talk_page_id").is_null())
        .with_columns(pl.lit(None, dtype=pl.Date).alias("quality_date"))
        .select(*store.SCHEMA)
    )
    result = pl.concat([unchanged, refreshed, missing_talks]).sort("page_id")
    if not saved.equals(result):
        with store.publish(epoch):
            store.save(result)
    return (
        selected
        .select("page_id")
        .join(
            result.select(*_RESULT_SCHEMA),
            on="page_id",
            how="left",
        )
        .sort("page_id")
    )
