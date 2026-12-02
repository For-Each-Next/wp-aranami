"""Read Wikipedia article and list badges from Wikidata sitelinks."""

# Malformed source responses consistently raise ValueError.
# ruff: file-ignore[type-check-without-type-error]

from __future__ import annotations

import re
from itertools import batched
from typing import TYPE_CHECKING

import pywikibot

from shared.wiki_badges import (
    ARTICLE_BADGES,
    LINK_PATTERN,
    QID_PATTERN,
    REDIRECT_BADGES,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

_BATCH_SIZE = 50
_INVALID = "Invalid Wikidata sitelink badge response."

type BadgeRow = tuple[str, str, str, str, str, str]


def _sitelink(link: object) -> tuple[str, str, set[str]]:
    """Read the title, canonical URL and badge IDs of one sitelink.

    Returns:
        Validated fields in the source title's original wording.

    Raises:
        ValueError: The source sitelink has invalid fields.
    """
    if not isinstance(link, dict):
        raise ValueError(_INVALID)
    title = link.get("title")
    url = link.get("url")
    badges = link.get("badges")
    if (
        not isinstance(title, str)
        or not title
        or not isinstance(url, str)
        or not isinstance(badges, list)
        or any(
            not isinstance(badge, str)
            or re.fullmatch(QID_PATTERN, badge) is None
            for badge in badges
        )
    ):
        raise ValueError(_INVALID)
    return title, url, set(badges)


def _article_rows(
    qid: str,
    links: dict,
    english_title: str,
) -> Iterator[BadgeRow]:
    """Keep recognized badges on their Wikipedia sitelink.

    Yields:
        One row per recognized badge, with its English counterpart.

    Raises:
        ValueError: A sitelink has invalid fields.
    """
    for link in links.values():
        if not isinstance(link, dict):
            raise ValueError(_INVALID)
        url = link.get("url")
        edition = (
            re.fullmatch(LINK_PATTERN, url) if isinstance(url, str) else None
        )
        if edition is None:
            continue
        title, url, badges = _sitelink(link)
        if badges.isdisjoint(REDIRECT_BADGES):
            for badge in sorted(badges & ARTICLE_BADGES.keys()):
                yield qid, edition[1], title, url, english_title, badge


def _batch_rows(
    titles: tuple[str, ...],
    entities: object,
) -> Iterator[BadgeRow]:
    """Match every requested title to an item or an explicit absence.

    Yields:
        One association per recognized badge on a Wikipedia sitelink.

    Raises:
        ValueError: The API omitted a title or returned invalid fields.
    """
    if not isinstance(entities, dict):
        raise ValueError(_INVALID)
    remaining = set(titles)
    for qid, entity in entities.items():
        if not isinstance(entity, dict):
            raise ValueError(_INVALID)
        if "missing" in entity:
            title = entity.get("title")
            if (
                entity.get("site") != "enwiki"
                or not isinstance(title, str)
                or title not in remaining
            ):
                raise ValueError(_INVALID)
            remaining.remove(title)
            continue
        links = entity.get("sitelinks")
        if (
            not isinstance(links, dict)
            or re.fullmatch(QID_PATTERN, qid) is None
            or entity.get("id") != qid
        ):
            raise ValueError(_INVALID)
        english_title, url, english_badges = _sitelink(links.get("enwiki"))
        if english_title not in remaining or not url.startswith(
            "https://en.wikipedia.org/wiki/"
        ):
            raise ValueError(_INVALID)
        remaining.remove(english_title)
        if english_badges.isdisjoint(REDIRECT_BADGES):
            yield from _article_rows(qid, links, english_title)
    if remaining:
        raise ValueError(_INVALID)


def fetch_badges(english_titles: Iterable[str]) -> list[BadgeRow]:
    """Fetch recognition badges for exact English Wikipedia titles.

    Args:
        english_titles: Canonical English article titles with spaces.

    Returns:
        A row per item, edition and recognized badge, possibly empty.

    Raises:
        ValueError: A Wikidata response is malformed or incomplete.
    """  # ruff: ignore[docstring-extraneous-exception]
    site = pywikibot.Site("wikidata", "wikidata")
    rows = []
    for titles in batched(
        sorted(set(english_titles)), _BATCH_SIZE, strict=False
    ):
        entities = site.loadcontent(
            {"sites": "enwiki", "titles": titles, "redirects": "no"},
            "sitelinks/urls",
        )
        rows.extend(_batch_rows(titles, entities))
    return rows
