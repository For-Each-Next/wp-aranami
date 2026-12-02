"""Read Wikidata IDs, Wikipedia sitelinks and language estimates."""

# Malformed source responses consistently raise ValueError.
# ruff: file-ignore[type-check-without-type-error]

from __future__ import annotations

import re
from itertools import batched
from typing import TYPE_CHECKING

import pywikibot
from pywikibot.data.sparql import SparqlQuery

from shared.wiki_badges import (
    ARTICLE_BADGES,
    EDITION_PATTERN,
    LINK_PATTERN,
    MAX_EDITION_LENGTH,
    QID_PATTERN,
    REDIRECT_BADGES,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

_BATCH_SIZE = 50
_QUERY_ENDPOINT = "https://query.wikidata.org/sparql"
_ITEM_BASE_URI = "http://www.wikidata.org/entity/"
_ITEM_URI = rf"{re.escape(_ITEM_BASE_URI)}({QID_PATTERN})"
_INVALID = "Invalid Wikidata article badge response."
_LANGUAGE_QUERY = f"""
SELECT ?edition (MAX(xsd:integer(?users)) AS ?speakers) WHERE {{
  ?language wdt:P424 ?edition; wdt:P1098 ?users.
  FILTER(REGEX(?edition, "^{EDITION_PATTERN}$") &&
         STRLEN(?edition) <= {MAX_EDITION_LENGTH} &&
         isNumeric(?users) && ?users >= 0)
}}
GROUP BY ?edition
"""

type SitelinkRow = tuple[str, str, str, str, list[str]]


def _query_service() -> SparqlQuery:
    """Open the main Wikidata graph through its public endpoint.

    Returns:
        A SPARQL client with Wikidata item identity support.
    """
    return SparqlQuery(endpoint=_QUERY_ENDPOINT, entity_url=_ITEM_BASE_URI)


def fetch_item_ids(queries: Iterable[str]) -> set[str]:
    """Resolve the union of item IDs from the supplied scope queries.

    Returns:
        Unique Wikidata item IDs.

    Raises:
        ValueError: Wikidata did not return valid item bindings.
    """
    client = _query_service()
    items = set()
    for query in queries:
        rows = client.select(query)
        if rows is None:
            raise ValueError(_INVALID)
        for row in rows:
            uri = row.get("item")
            item = (
                re.fullmatch(_ITEM_URI, uri) if isinstance(uri, str) else None
            )
            if item is None:
                raise ValueError(_INVALID)
            items.add(item[1])
    return items


def fetch_language_usage() -> list[tuple[str, int]]:
    """Read the largest estimate for each Wikimedia language code.

    Returns:
        Edition codes with their estimated number of language users.

    Raises:
        ValueError: Wikidata did not return valid language estimates.
    """
    rows = _query_service().select(_LANGUAGE_QUERY)
    if rows is None:
        raise ValueError(_INVALID)
    result = []
    for row in rows:
        edition, count = row.get("edition"), row.get("speakers")
        if (
            not isinstance(edition, str)
            or len(edition) > MAX_EDITION_LENGTH
            or re.fullmatch(EDITION_PATTERN, edition) is None
            or not isinstance(count, str)
            or re.fullmatch(r"[0-9]{1,18}", count) is None
        ):
            raise ValueError(_INVALID)
        result.append((edition, int(count)))
    return result


def _article_rows(qid: str, links: dict) -> Iterator[SitelinkRow]:
    """Normalize Wikipedia sitelinks with their recognition badges.

    Yields:
        One row per nonredirect Wikipedia sitelink.

    Raises:
        ValueError: A sitelink has invalid fields.
    """
    for link in links.values():
        if not isinstance(link, dict) or not isinstance(link.get("url"), str):
            raise ValueError(_INVALID)
        url = link["url"]
        edition = re.fullmatch(LINK_PATTERN, url)
        if edition is None:
            continue
        title, badge_ids = link.get("title"), link.get("badges")
        if (
            not isinstance(title, str)
            or not title
            or not isinstance(badge_ids, list)
            or any(
                not isinstance(badge, str)
                or re.fullmatch(QID_PATTERN, badge) is None
                for badge in badge_ids
            )
        ):
            raise ValueError(_INVALID)
        badges = set(badge_ids)
        if badges.isdisjoint(REDIRECT_BADGES):
            yield (
                qid,
                edition[1],
                title,
                url,
                sorted(badges & ARTICLE_BADGES.keys()),
            )


def _batch_rows(
    items: tuple[str, ...], entities: object
) -> Iterator[SitelinkRow]:
    """Require one result or explicit absence for each requested item.

    Yields:
        The Wikipedia sitelinks of the returned items.

    Raises:
        ValueError: The API omitted an item or returned invalid fields.
    """
    if not isinstance(entities, dict) or entities.keys() != set(items):
        raise ValueError(_INVALID)
    for qid, entity in entities.items():
        if not isinstance(entity, dict) or entity.get("id") != qid:
            raise ValueError(_INVALID)
        if "missing" in entity:
            continue
        links = entity.get("sitelinks")
        if links == []:
            continue
        if not isinstance(links, dict):
            raise ValueError(_INVALID)
        yield from _article_rows(qid, links)


def fetch_sitelinks(item_ids: Iterable[str]) -> list[SitelinkRow]:
    """Fetch current sitelinks and badges by Wikidata item ID.

    Returns:
        A row per item and Wikipedia edition, including unbadged links.

    Raises:
        ValueError: A Wikidata response is malformed or incomplete.
    """  # ruff: ignore[docstring-extraneous-exception]
    site = pywikibot.Site("wikidata", "wikidata")
    rows = []
    for items in batched(sorted(set(item_ids)), _BATCH_SIZE, strict=False):
        entities = site.loadcontent(
            {"ids": items, "redirects": "no"},
            "sitelinks/urls",
        )
        rows.extend(_batch_rows(items, entities))
    return rows
