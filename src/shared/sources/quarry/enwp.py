"""Read shared Wikidata sitelinks and daily display labels."""

from __future__ import annotations

from typing import TYPE_CHECKING

import polars as pl
from sqlalchemy import Integer, column, select, table

from shared.sources.quarry import Replica, tables

if TYPE_CHECKING:
    import datetime as dt
    from collections.abc import Sequence

LABEL_LANG_PRIORITY = (
    "zh-tw",
    "zh-cn",
    "zh-hk",
    "zh-sg",
    "zh-my",
    "zh-mo",
    "zh-hant",
    "zh-hans",
    "zh",
    "yue",
)
_MAX_ITEMS = 150_000
_MAX_LABELS = 25_000
_LINK_SCHEMA = {"item_id": pl.Int64, "wiki": pl.String, "title": pl.String}
_LABEL_SCHEMA = {"item_id": pl.Int64, "lang": pl.String, "label": pl.String}
_TERM_TYPE = table(
    "wbt_type",
    column("wby_id", Integer),
    column("wby_name", tables.BinaryDecoder(45)),
)


def _identities(item_ids: Sequence[int], maximum: int) -> list[int]:
    """Validate each positive numeric item ID before querying.

    Returns:
        A stable, deduplicated selection.

    Raises:
        ValueError: The selection is malformed or exceeds its bound.
    """
    items = sorted(set(item_ids))
    if len(items) > maximum or any(
        type(i) is not int or i <= 0 for i in items
    ):
        message = "Invalid Wikidata project item selection."
        raise ValueError(message)
    return items


def fetch_project_links(
    item_ids: Sequence[int],
) -> tuple[dt.datetime, pl.DataFrame]:
    """Read both projects' links together using indexed item IDs.

    Returns:
        Query completion and unique Wikidata item, site and title rows.

    Raises:
        ValueError: No item IDs or malformed links were supplied.
    """
    items = _identities(item_ids, _MAX_ITEMS)
    if not items:
        message = "No item IDs in project membership."
        raise ValueError(message)
    link = tables.WbItemsPerSite.__table__.c
    sites = ("zhwiki", "enwiki")
    limit = len(items) * len(sites)
    statement = (
        select(
            link.ips_item_id.label("item_id"),
            link.ips_site_id.label("wiki"),
            link.ips_site_page.label("title"),
        )
        .where(link.ips_item_id.in_(items), link.ips_site_id.in_(sites))
        .limit(limit + 1)
    )
    observed_at, frame = (
        Replica("wikidatawiki")
        .query(statement, schema_overrides=_LINK_SCHEMA)
        .collect_timed()
    )
    if (
        frame.height > limit
        or frame.filter(
            pl.any_horizontal(pl.all().is_null())
            | ~pl.col("item_id").is_in(items)
            | ~pl.col("wiki").is_in(sites)
            | (pl.col("title").str.len_bytes() == 0)
            | pl.struct("item_id", "wiki").is_duplicated()
        ).height
    ):
        message = "Conflicting project sitelink identities."
        raise ValueError(message)
    return observed_at, frame


def fetch_wikidata_labels(
    item_ids: Sequence[int],
) -> tuple[dt.datetime, pl.DataFrame]:
    """Query the termstore for English articles without Chinese links.

    Returns:
        UTC query completion and the preferred label for each item.

    Raises:
        ValueError: No items or too many term rows were supplied.
    """
    items = _identities(item_ids, _MAX_LABELS)
    if not items:
        message = "No Wikidata items selected for labels."
        raise ValueError(message)
    item = tables.WbtItemTerms.__table__
    term = tables.WbtTermInLang.__table__
    language = tables.WbtTextInLang.__table__
    value = tables.WbtText.__table__
    relation = (
        item
        .join(term, item.c.wbit_term_in_lang_id == term.c.wbtl_id)
        .join(language, term.c.wbtl_text_in_lang_id == language.c.wbxl_id)
        .join(value, language.c.wbxl_text_id == value.c.wbx_id)
        .join(_TERM_TYPE, term.c.wbtl_type_id == _TERM_TYPE.c.wby_id)
    )
    limit = len(items) * len(LABEL_LANG_PRIORITY)
    statement = (
        select(
            item.c.wbit_item_id.label("item_id"),
            language.c.wbxl_language.label("lang"),
            value.c.wbx_text.label("label"),
        )
        .select_from(relation)
        .where(
            _TERM_TYPE.c.wby_name == "label",
            language.c.wbxl_language.in_(LABEL_LANG_PRIORITY),
            item.c.wbit_item_id.in_(items),
        )
        .limit(limit + 1)
    )
    observed_at, frame = (
        Replica
        .wikidata_terms()
        .query(statement, schema_overrides=_LABEL_SCHEMA)
        .collect_timed()
    )
    if (
        frame.height > limit
        or frame.filter(
            pl.any_horizontal(pl.all().is_null())
            | ~pl.col("item_id").is_in(items)
            | pl.struct("item_id", "lang").is_duplicated()
        ).height
    ):
        message = "Conflicting Wikidata labels."
        raise ValueError(message)
    return observed_at, (
        frame
        .with_columns(
            pl
            .col("lang")
            .replace_strict(
                {
                    language: rank
                    for rank, language in enumerate(LABEL_LANG_PRIORITY)
                },
                return_dtype=pl.Int64,
            )
            .alias("rank"),
        )
        .sort("item_id", "rank")
        .unique("item_id", keep="first", maintain_order=True)
        .select("item_id", "label")
    )
