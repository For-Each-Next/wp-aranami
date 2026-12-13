"""Read Wikidata IDs, Wikipedia sitelinks and language estimates."""

# Malformed source responses consistently raise ValueError.
# ruff: file-ignore[type-check-without-type-error]

from __future__ import annotations

import logging
import os
import re
import signal
from contextlib import contextmanager
from itertools import batched
from threading import current_thread, main_thread
from typing import TYPE_CHECKING

import pywikibot
from pywikibot.data.sparql import SparqlQuery
from pywikibot.exceptions import ApiTimeoutError, ServerError

from shared.support.retries import RetryLaterError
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
    from types import FrameType

_LOG = logging.getLogger(__name__)
_READ_SECONDS = 60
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
type EntityBatch = tuple[list[tuple[str, int | None]], list[SitelinkRow]]


class _InterruptedRead(BaseException):
    """Unwind a stalled client even when it retries ordinary errors."""


def _interrupt(_number: int, _frame: FrameType | None) -> None:
    """Stop a single blocking operation in the isolated worker.

    Raises:
        _InterruptedRead: The request budget expired.
    """
    raise _InterruptedRead


@contextmanager
def read_window(remaining: float) -> Iterator[None]:
    """Bound one client call on the isolated worker's main thread.

    Inactivity timeouts let trickling responses and internal retries
    outlive a slice. Keep the real timer off during checkpoint writes.

    Yields:
        While a single request can advance.

    Raises:
        RetryLaterError: The read exceeded its wall-clock allowance.
    """
    if remaining <= 0:
        raise RetryLaterError(None)
    if (
        os.name != "posix"
        or current_thread() is not main_thread()
        or signal.getitimer(signal.ITIMER_REAL)[0]
    ):
        # Only a dedicated POSIX worker owns the process timer.
        yield
        return
    previous = signal.signal(signal.SIGALRM, _interrupt)
    try:
        signal.setitimer(signal.ITIMER_REAL, min(_READ_SECONDS, remaining))
        yield
    except _InterruptedRead:
        raise RetryLaterError(None) from None
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def _select(query: str) -> list[dict]:
    """Run one sequential query and defer missing or throttled reads.

    Returns:
        Complete bindings, including an explicitly empty result.

    Raises:
        RetryLaterError: The service timed out or sent no result set.
    """
    client = SparqlQuery(
        endpoint=_QUERY_ENDPOINT, entity_url=_ITEM_BASE_URI, max_retries=0
    )
    try:
        rows = client.select(query)
    except ApiTimeoutError, ServerError:
        raise RetryLaterError(None) from None
    if rows is None:
        response = client.get_last_response()
        status = getattr(response, "status_code", None)
        delay = getattr(response, "headers", {}).get("Retry-After")
        _LOG.warning(
            "Wikidata query returned no results envelope (HTTP %s).", status
        )
        raise RetryLaterError(delay if isinstance(delay, str) else None)
    return rows


def fetch_revisions(query: str) -> dict[str, int]:
    """Read item identifiers and their graph revisions for one class.

    Returns:
        Latest indexed entity version for each item.

    Raises:
        ValueError: Wikidata did not return valid item bindings.
    """
    rows = _select(query)
    items = {}
    for row in rows:
        uri, version = row.get("item"), row.get("version")
        item = re.fullmatch(_ITEM_URI, uri) if isinstance(uri, str) else None
        if (
            item is None
            or not isinstance(version, str)
            or re.fullmatch(r"[1-9][0-9]{0,17}", version) is None
        ):
            raise ValueError(_INVALID)
        items[item[1]] = max(items.get(item[1], 0), int(version))
    return items


def fetch_language_usage() -> list[tuple[str, int]]:
    """Read the largest estimate for each Wikimedia language code.

    Returns:
        Edition codes with their estimated number of language users.

    Raises:
        ValueError: Wikidata did not return valid language estimates.
    """
    rows = _select(_LANGUAGE_QUERY)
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
                sorted(badge for badge in ARTICLE_BADGES if badge in badges),
            )


def _batch_rows(items: tuple[str, ...], entities: object) -> EntityBatch:
    """Require one result or explicit absence for each requested item.

    Returns:
        The actual API revision IDs and the published article links.

    Raises:
        ValueError: The API omitted an item or returned invalid fields.
    """
    if not isinstance(entities, dict) or entities.keys() != set(items):
        raise ValueError(_INVALID)
    revisions = []
    rows = []
    for qid, entity in entities.items():
        if (
            not isinstance(qid, str)
            or not isinstance(entity, dict)
            or entity.get("id") != qid
        ):
            raise ValueError(_INVALID)
        if "missing" in entity:
            revisions.append((qid, None))
            continue
        revision = entity.get("lastrevid")
        if type(revision) is not int or revision <= 0:
            raise ValueError(_INVALID)
        revisions.append((qid, revision))
        links = entity.get("sitelinks")
        if links == []:
            continue
        if not isinstance(links, dict):
            raise ValueError(_INVALID)
        rows.extend(_article_rows(qid, links))
    return revisions, rows


def entity_batches(item_ids: Iterable[str]) -> Iterator[EntityBatch]:
    """Fetch Wikidata item information in sequential read-only batches.

    Yields:
        Revision identities and all nonredirect Wikipedia links for
        each completed response, including items without article links.

    Raises:
        RetryLaterError: A timed-out call requires a later slice.
    """
    site = pywikibot.Site("wikidata", "wikidata")
    for items in batched(sorted(set(item_ids)), _BATCH_SIZE, strict=False):
        try:
            entities = site.loadcontent(
                {"ids": items, "redirects": "no"},
                "info",
                "sitelinks/urls",
            )
        except _InterruptedRead, ApiTimeoutError, ServerError:
            delay = site.throttle.retry_after
            raise RetryLaterError(str(delay)) from None
        yield _batch_rows(items, entities)
