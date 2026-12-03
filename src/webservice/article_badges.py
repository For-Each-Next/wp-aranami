"""Prepare the cross-language badge table and its native controls."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING

import polars as pl

from shared.assessment_profiles import assessment_profile
from shared.wiki_badges import (
    ARTICLE_BADGES,
    EDITION_PATTERN,
    MAX_EDITION_LENGTH,
    VIDEO_GAME_SUBJECT_CLASSES,
)
from webservice.presentation import grouped_number, local_url
from webservice.quality_analysis import ARTICLE_PAGE_SIZE, ARTICLE_PAGE_SIZES

if TYPE_CHECKING:
    from data.articles.badges import BadgeObservation
    from webservice.presentation import Interface, Record

ROUTE = "/badges/"
_ALL_BADGES = tuple(ARTICLE_BADGES)


@dataclass(frozen=True, slots=True)
class BadgeSelection:
    """Hold the badge types, qualifying editions and topic page."""

    badges: tuple[str, ...] = _ALL_BADGES
    editions: tuple[str, ...] = ()
    page: int = 1
    size: int = ARTICLE_PAGE_SIZE


def selection(parameters: dict[str, list[str]]) -> BadgeSelection:
    """Validate the badge checkboxes, edition codes and pagination.

    Returns:
        The selected codes and page. A missing or blank badge field
        selects all types. A lone none marker clears the selection.

    Raises:
        ValueError: The route has an unknown or invalid query field.
    """
    badges = parameters.get("badge", [""])
    editions = {
        code.strip()
        for value in parameters.get("edition", [])
        if value
        for code in value.split(",")
    }
    page = parameters.get("page", ["1"])
    size = parameters.get("size", [str(ARTICLE_PAGE_SIZE)])
    valid_badges = badges == [""] or (
        bool(badges)
        and len(badges) == len(set(badges))
        and set(badges) <= {*_ALL_BADGES, "none"}
    )
    valid_editions = all(
        len(code) <= MAX_EDITION_LENGTH and re.fullmatch(EDITION_PATTERN, code)
        for code in editions
    )
    valid_page = (
        len(page) == 1
        and re.fullmatch(r"[1-9][0-9]{0,8}", page[0]) is not None
    )
    valid_size = len(size) == 1 and size[0] in map(str, ARTICLE_PAGE_SIZES)
    if (
        parameters.keys() - {"badge", "edition", "page", "size"}
        or not valid_badges
        or not valid_editions
        or not valid_page
        or not valid_size
    ):
        message = "Invalid article badge selection."
        raise ValueError(message)
    return BadgeSelection(
        badges=_ALL_BADGES
        if badges == [""]
        else tuple(badge for badge in _ALL_BADGES if badge in badges),
        editions=tuple(sorted(editions)),
        page=int(page[0]),
        size=int(size[0]),
    )


def _topic_sitelinks(
    sitelinks: pl.DataFrame, filters: BadgeSelection
) -> pl.DataFrame:
    """Select topics by edition and mark their matching foreign links.

    Returns:
        All sitelinks for qualifying topics, including their titles.
        The matching foreign rows supply both the count and the links.
    """
    badges = pl.col("badges")
    has_badge = badges.list.len() > 0
    if filters.badges != _ALL_BADGES:
        has_badge = badges.list.eval(
            pl.element().is_in(filters.badges)
        ).list.any()
    if filters.editions:
        qualifying = sitelinks.filter(
            pl.col("edition").is_in(filters.editions) & has_badge
        )
        sitelinks = sitelinks.join(
            qualifying.select("qid"), on="qid", how="semi"
        )
    return sitelinks.with_columns(
        ((pl.col("edition") != "zh") & has_badge).alias("matching_foreign")
    )


def _paging(
    topics: pl.DataFrame,
    filters: BadgeSelection,
    fields: dict[str, str | tuple[str, ...]],
    interface: Interface,
) -> Record:
    """Select a topic page and format the shared native pager.

    Returns:
        The visible topics, page size options and navigation targets.
    """
    size = filters.size
    total = topics.height
    pages = max(1, (total + size - 1) // size)
    page = min(filters.page, pages)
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
    sitelinks: pl.DataFrame,
    languages: pl.DataFrame,
    labels: dict[str, str],
) -> None:
    """Attach ordered foreign links and the Chinese assessment."""
    qids = [row["qid"] for row in topics]
    links = (
        sitelinks
        .filter(pl.col("qid").is_in(qids))
        .join(languages, on="edition", how="left")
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
        chinese = versions.get("zh")
        row["subject"] = (
            chinese or versions.get("en") or next(iter(versions.values()))
        )
        row["grade"] = profile.class_label(
            chinese["pa_class"] if chinese else None
        )
        row["foreign"] = [
            link for link in versions.values() if link["matching_foreign"]
        ]


def badge_context(
    observation: BadgeObservation | None,
    filters: BadgeSelection,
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
    links = _topic_sitelinks(frame, filters)
    topics = links.group_by("qid").agg(
        pl.col("matching_foreign").sum().alias("edition_count")
    )
    if not filters.editions and filters.badges != _ALL_BADGES:
        topics = topics.filter(pl.col("edition_count") > 0)
    topics = topics.sort("edition_count", "qid", descending=[True, False])
    labels = {
        key: interface.text(f"article_badges.{label}")
        for key, label in ARTICLE_BADGES.items()
    }
    fields: dict[str, str | tuple[str, ...]] = {
        "lang": interface.message_locale
    }
    if filters.editions:
        fields["edition"] = ",".join(filters.editions)
    if filters.badges != _ALL_BADGES:
        fields["badge"] = filters.badges or ("none",)
    paging = _paging(topics, filters, fields, interface)
    _add_sitelinks(paging["items"], links, observation.languages, labels)
    recognized = frame.filter(pl.col("badges").list.len() > 0)[
        "edition"
    ].unique()
    return {
        **context,
        "fields": fields,
        "paging": paging,
        "selected_badges": filters.badges,
        "selected_editions": filters.editions,
        "editions": sorted(set(recognized) | set(filters.editions)),
        "labels": labels,
        "subject_classes": VIDEO_GAME_SUBJECT_CLASSES,
        "observed_at": observation.observed_at.isoformat(),
        "observed_label": interface.text(
            "article_badges.observed",
            date=observation.observed_at.strftime("%Y-%m-%d %H:%M"),
        ),
    }
