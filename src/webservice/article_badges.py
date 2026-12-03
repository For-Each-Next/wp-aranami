"""Prepare the cross-language badge table and its native controls."""

from __future__ import annotations

import re
from collections import defaultdict
from typing import TYPE_CHECKING

import polars as pl

from shared.assessment_profiles import assessment_profile
from shared.wiki_badges import (
    ARTICLE_BADGES,
    EDITION_PATTERN,
    MAX_EDITION_LENGTH,
)
from webservice.presentation import grouped_number, local_url
from webservice.quality_analysis import ARTICLE_PAGE_SIZE, ARTICLE_PAGE_SIZES

if TYPE_CHECKING:
    from data.articles.badges import BadgeObservation
    from webservice.presentation import Interface, Record

ROUTE = "/badges/"
LEGACY_ROUTE = "/article-list/badges/"


def valid_edition(edition: str) -> bool:
    """Check the Wikipedia edition path or query field.

    Returns:
        Whether the value is a supported form for an edition code.
    """
    return (
        len(edition) <= MAX_EDITION_LENGTH
        and re.fullmatch(EDITION_PATTERN, edition) is not None
    )


def selection(parameters: dict[str, list[str]]) -> dict[str, str]:
    """Validate one badge, edition and pagination value per field.

    Returns:
        The selected nonempty values.

    Raises:
        ValueError: The route has an unknown or invalid query field.
    """
    patterns = {
        "badge": "|".join((*ARTICLE_BADGES, "")),
        "edition": f"{EDITION_PATTERN}|",
        "page": r"[1-9][0-9]{0,8}",
        "size": "|".join(map(str, ARTICLE_PAGE_SIZES)),
    }
    if any(
        name not in patterns
        or len(values) != 1
        or re.fullmatch(patterns[name], values[0]) is None
        for name, values in parameters.items()
    ) or (
        (edition := parameters.get("edition", [""])[0])
        and not valid_edition(edition)
    ):
        message = "Invalid article badge selection."
        raise ValueError(message)
    return {
        name: values[0] for name, values in parameters.items() if values[0]
    }


def _paging(
    topics: pl.DataFrame,
    filters: dict[str, str],
    fields: dict[str, str],
    interface: Interface,
) -> Record:
    """Select a topic page and format the shared native pager.

    Returns:
        The visible topics, page size options and navigation targets.
    """
    size = int(filters.get("size", ARTICLE_PAGE_SIZE))
    total = topics.height
    pages = max(1, (total + size - 1) // size)
    page = min(int(filters.get("page", "1")), pages)
    offset = (page - 1) * size
    items = topics.slice(offset, size).to_dicts()
    return {
        "items": items,
        "page": page,
        "page_count": pages,
        "total": total,
        "size": size,
        "size_choices": ARTICLE_PAGE_SIZES,
        "label": interface.text(
            "reports.page_status",
            start=grouped_number(offset + bool(total)),
            end=grouped_number(offset + len(items)),
            total=grouped_number(total),
        ),
        **{
            key: local_url(ROUTE, page=target, size=size, **fields)
            if target is not None
            else None
            for key, target in (
                ("first", 1 if page > 1 else None),
                ("previous", page - 1 if page > 1 else None),
                ("next", page + 1 if page < pages else None),
                ("last", pages if page < pages else None),
            )
        },
    }


def _add_sitelinks(
    topics: list[Record],
    observation: BadgeObservation,
    labels: dict[str, str],
) -> None:
    """Attach ordered foreign links and the Chinese assessment."""
    qids = [row["qid"] for row in topics]
    links = (
        observation.sitelinks
        .filter(pl.col("qid").is_in(qids))
        .join(observation.languages, on="edition", how="left")
        .sort("speakers", "edition", descending=[True, False], nulls_last=True)
    )
    by_item = defaultdict(dict)
    for link in links.iter_rows(named=True):
        edition = link["edition"]
        link["lang"] = "en" if edition == "simple" else edition
        link["label"] = " · ".join([
            link["title"],
            *(labels[badge] for badge in link["badges"]),
        ])
        by_item[link["qid"]][edition] = link

    profile = assessment_profile("zhwiki", "电子游戏")
    for row in topics:
        versions = by_item[row["qid"]]
        chinese = versions.pop("zh", None)
        row["subject"] = (
            chinese or versions.get("en") or next(iter(versions.values()))
        )
        row["grade"] = profile.class_label(
            chinese["pa_class"] if chinese else None
        )
        row["foreign"] = list(versions.values())


def badge_context(
    observation: BadgeObservation | None,
    filters: dict[str, str],
    interface: Interface,
) -> Record:
    """Build the topic table from the most recent complete read.

    Returns:
        Saved timestamp, localized links and selected topics.
    """
    context = {"available": observation is not None, "url": ROUTE}
    if observation is None:
        return context

    frame = observation.sitelinks
    badge = filters.get("badge", "")
    edition = filters.get("edition", "")
    recognized = frame.filter(pl.col("badges").list.len() > 0)
    if edition or badge:
        matching = recognized
        if edition:
            matching = matching.filter(pl.col("edition") == edition)
        if badge:
            matching = matching.filter(pl.col("badges").list.contains(badge))
        frame = frame.join(matching.select("qid"), on="qid", how="semi")

    topics = (
        frame
        .group_by("qid")
        .agg(pl.col("badges").list.len().sum().alias("badge_count"))
        .sort("badge_count", "qid", descending=[True, False])
    )
    labels = {
        key: interface.text(f"article_badges.{label}")
        for key, label in ARTICLE_BADGES.items()
    }
    fields = {
        "lang": interface.message_locale,
        **{
            key: filters[key] for key in ("badge", "edition") if key in filters
        },
    }
    paging = _paging(topics, filters, fields, interface)
    _add_sitelinks(paging["items"], observation, labels)
    return {
        **context,
        "fields": fields,
        "paging": paging,
        "badge": badge,
        "edition": edition,
        "editions": sorted(
            set(recognized["edition"]) | ({edition} if edition else set())
        ),
        "labels": labels,
        "observed_at": observation.observed_at.isoformat(),
        "observed_label": interface.text(
            "article_badges.observed",
            date=observation.observed_at.strftime("%Y-%m-%d %H:%M"),
        ),
    }
