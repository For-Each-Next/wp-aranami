"""Read proven start dates for current English quality nominations.

GAN uses the GA nominee timestamp. FAC/FLC use the creation date of the
exact nomination subpage named by their active talk-page notice. Missing
dates stay unknown instead of borrowing an earlier promotion date.
"""

from __future__ import annotations

import logging
import re
from html import unescape
from typing import TYPE_CHECKING

import mwparserfromhell
import polars as pl
import pywikibot

from data import enwiki
from data.articles import enwiki_listing_dates as store
from shared.sources.quarry.projects import page_creation_metadata
from shared.sources.wiki import template_aliases
from shared.support.dates import parse_complete_date
from shared.support.templates import template_page
from tasks.enwiki.talks import parser_identity, read_talk_pages, talk_revisions

if TYPE_CHECKING:
    import datetime as dt
    from collections.abc import Mapping, Sequence

    from pywikibot.site import BaseSite

_LOGGER = logging.getLogger(__name__)
_PARSER = "enwiki-review-start:1"
_KEY = ["page_id", "talk_page_id", "oldid", "en_reviews", "aliases"]
_TEMPLATES = {
    "GAN": "Template:GA nominee",
    "FAC": "Template:Featured article candidates",
    "FLC": "Template:Featured list candidates",
}
_PREFIXES = {
    "FAC": "Wikipedia:Featured article candidates/",
    "FLC": "Wikipedia:Featured list candidates/",
}


def extract_review_start(
    text: str,
    kind: str,
    *,
    site: BaseSite,
    aliases: Mapping[str, Sequence[str]],
) -> tuple[dt.date | None, str | None]:
    """Extract a GAN timestamp or an exact FAC/FLC nomination identity.

    Returns:
        Proven start date and optional nomination page. Inert examples,
        malformed source and ambiguous active notices supply neither.
    """
    code = mwparserfromhell.parse(text)
    for comment in reversed(code.filter_comments(recursive=True)):
        code.remove(comment)
    for tag in reversed(code.filter_tags(recursive=True)):
        if str(tag.tag).strip().casefold() in {
            "nowiki",
            "pre",
            "source",
            "syntaxhighlight",
            "code",
            "ref",
        }:
            code.remove(tag)
    names = {
        page
        for alias in aliases.get(kind, ())
        if (page := template_page(alias, site)) is not None
    }
    templates = [
        node
        for node in code.filter_templates(recursive=True)
        if template_page(node.name, site) in names
    ]
    if len(templates) != 1 or not templates[0].has("1"):
        return None, None
    value = unescape(str(templates[0].get("1").value)).strip()
    if kind == "GAN":
        return parse_complete_date(value), None
    if kind in _PREFIXES and value and not re.search(r"[{}\[\]|<>\n]", value):
        return None, pywikibot.Page(site, _PREFIXES[kind] + value).title()
    return None, None


def _nominations(
    site: BaseSite,
    pages: pl.DataFrame,
    observations: pl.DataFrame,
    saved: pl.DataFrame,
) -> pl.DataFrame:
    """Reuse an active nomination only with its exact source and parser.

    Returns:
        Parsed public notices, including explicit unknown start dates.
    """
    kinds = pl.col("en_reviews").str.split(",")
    current = (
        pages
        .select(
            "page_id",
            "en_reviews",
            pl.coalesce(
                pl.when(kinds.list.contains(kind)).then(pl.lit(kind))
                for kind in _TEMPLATES
            ).alias("kind"),
        )
        .drop_nulls("kind")
        .join(
            talk_revisions(
                site, observations.join(pages, on="page_id", how="semi")
            ),
            on="page_id",
            validate="1:1",
        )
        .drop_nulls(["talk_page_id", "oldid"])
    )
    if current.is_empty():
        return saved.clear()
    aliases = {
        kind: template_aliases(site, _TEMPLATES[kind])
        for kind in current["kind"].unique()
    }
    identities = {
        kind: parser_identity(site, _PARSER, {kind: _TEMPLATES[kind]}, aliases)
        for kind in aliases
    }
    current = current.with_columns(
        pl.col("kind").replace_strict(identities).alias("aliases")
    )
    unchanged = saved.join(current, on=_KEY, how="semi")
    pending = {
        row["talk_page_id"]: row
        for row in current.join(unchanged, on="page_id", how="anti").iter_rows(
            named=True
        )
    }
    if not pending:
        return unchanged
    revisions = {page: row["oldid"] for page, row in pending.items()}
    rows = []
    for talk in read_talk_pages(site, revisions):
        row = pending[talk.page_id]
        day, source = extract_review_start(
            talk.text, row.pop("kind"), site=site, aliases=aliases
        )
        rows.append({**row, "review_date": day, "source": source})
    return pl.concat([
        unchanged,
        pl.DataFrame(rows, schema=enwiki.REVIEW_SCHEMA),
    ])


def _resolve_starts(
    site: BaseSite, current: pl.DataFrame, saved: pl.DataFrame
) -> pl.DataFrame:
    """Fill missing FAC/FLC dates from their exact nomination subpages.

    Returns:
        Observations with known dates and retryable missing subpages.
    """
    sources = current.filter(
        pl.col("source").is_not_null(), pl.col("review_date").is_null()
    )["source"].unique()
    if sources.is_empty():
        return current
    known = dict(
        saved.select("source", "review_date").drop_nulls().iter_rows()
    )
    missing = sorted(set(sources) - known.keys())
    if missing:
        dates = page_creation_metadata(site, missing).select(
            "full_title",
            pl.col("created_at").dt.date(),
        )
        known.update(dates.iter_rows())
    return current.with_columns(
        pl
        .col("source")
        .replace_strict(
            known, default=pl.col("review_date"), return_dtype=pl.Date
        )
        .alias("review_date")
    )


def review_dates(
    pages: pl.DataFrame,
    *,
    talk_observations: pl.DataFrame,
) -> pl.DataFrame:
    """Resolve active nomination dates against the English capture.

    Returns:
        Each requested article ID and its nullable review start date.
    """
    epoch = store.visibility_epoch()
    rebuild = False
    try:
        saved = enwiki.read_reviews()
    except ValueError:
        rebuild = True
        _LOGGER.warning(
            "Rebuilding invalid English nominations.", exc_info=True
        )
        saved = pl.DataFrame(schema=enwiki.REVIEW_SCHEMA)
    if pages.is_empty():
        result = saved.clear()
    else:
        site = pywikibot.Site("en", "wikipedia")
        current = _nominations(site, pages, talk_observations, saved)
        result = _resolve_starts(site, current, saved).sort("page_id")
    if rebuild or not saved.equals(result):
        with store.publish(epoch):
            enwiki.save_reviews(result)
    return pages.select("page_id").join(
        result.select("page_id", "review_date"),
        on="page_id",
        how="left",
        validate="1:1",
    )
