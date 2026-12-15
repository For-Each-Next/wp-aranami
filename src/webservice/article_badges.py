"""Prepare the cross-language badge table and its native controls."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

import polars as pl

from shared.assessment_profiles import assessment_profile
from shared.wiki_badges import (
    ARTICLE_BADGES,
    EDITION_PATTERN,
    MAX_EDITION_LENGTH,
    VIDEO_GAME_SUBJECT_CLASSES,
)
from webservice.presentation import local_url
from webservice.quality_analysis import (
    ARTICLE_PAGE_SIZE,
    ARTICLE_PAGE_SIZES,
    article_pager,
    assessment_color,
)
from webservice.quality_authorship import grade_label

if TYPE_CHECKING:
    from data.articles.badges import BadgeObservation
    from webservice.presentation import Interface, Record

ROUTE = "/badges/"
_ALL_BADGES = tuple(ARTICLE_BADGES)
_MARKET_EDITION_RANK = {
    code: rank
    for rank, code in enumerate((
        "en",
        "ja",
        "ko",
        "de",
        "fr",
        "es",
        "it",
        "pt",
        "ru",
        "tr",
        "nl",
        "hi",
        "pl",
    ))
}
_PROFILE = assessment_profile("zhwiki", "电子游戏")
_GRADE_CODES = {
    label.raw_value: label.code
    for label in _PROFILE.classes
    if label.is_article and label.rank is not None
}
_STATUS_MESSAGES = {
    code: f"assessment.description.class.{code}"
    for code in _GRADE_CODES.values()
} | {
    "Bplus": "assessment.short_class.Bplus",
    "Other": "article_badges.status_Other",
    "NoBanner": "article_badges.status_NoBanner",
    "Missing": "article_badges.status_Missing",
}
_ALL_STATUSES = tuple(_STATUS_MESSAGES)


@dataclass(frozen=True, slots=True)
class BadgeSelection:
    """Hold the badge, edition, assessment and pagination choices."""

    badges: tuple[str, ...] = _ALL_BADGES
    editions: tuple[str, ...] | None = None
    page: int = 1
    size: int = ARTICLE_PAGE_SIZE
    zh_status: tuple[str, ...] = _ALL_STATUSES


def selection(parameters: dict[str, list[str]]) -> BadgeSelection:
    """Validate badge, edition, assessment and pagination choices.

    Returns:
        The selected codes and page. Omitted groups select all choices.
        A lone none marker clears its group.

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
    statuses = parameters.get("zh_status", [])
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
    valid_status = len(set(statuses)) == len(statuses) and set(statuses) <= {
        *_ALL_STATUSES,
        "none",
    }
    unknown = parameters.keys() - {
        "badge",
        "edition",
        "page",
        "size",
        "zh_status",
    }
    if unknown or not all((
        valid_badges,
        valid_editions,
        valid_status,
        valid_page,
        valid_size,
    )):
        message = "Invalid article badge selection."
        raise ValueError(message)
    return BadgeSelection(
        badges=_ALL_BADGES
        if badges == [""]
        else tuple(badge for badge in _ALL_BADGES if badge in badges),
        editions=tuple(sorted(editions - {"none"})) if editions else None,
        page=int(page[0]),
        size=int(size[0]),
        zh_status=tuple(code for code in _ALL_STATUSES if code in statuses)
        if statuses
        else _ALL_STATUSES,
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
    if filters.editions is not None:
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
        "offset": offset,
        **article_pager(
            {"page": page, "pages": pages, "offset": offset, "items": items},
            total,
            size,
            lambda target: local_url(ROUTE, page=target, size=size, **fields),
            interface,
        ),
    }


def _edition_order(code: str) -> tuple[int, str]:
    """Sort the ranked game-market editions first.

    Returns:
        The market position followed by the edition code for ties.
    """
    return _MARKET_EDITION_RANK.get(code, len(_MARKET_EDITION_RANK)), code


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

    for row in topics:
        versions = by_item[row["qid"]]
        chinese = versions.get("zh")
        row["subject"] = (
            chinese or versions.get("en") or next(iter(versions.values()))
        )
        grade = _PROFILE.class_label(chinese["pa_class"] if chinese else None)
        row["grade"] = grade
        if row["zh_status"] not in {"NoBanner", "Missing"}:
            row["grade_color"] = (
                assessment_color(grade.code, "class") if grade else None
            ) or assessment_color("Unassessed", "class")
        row["foreign"] = [
            versions[code]
            for code in sorted(versions, key=_edition_order)
            if versions[code]["matching_foreign"]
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
    recognized = set(
        frame.filter(pl.col("badges").list.len() > 0)["edition"].unique()
    ) - {"zh"}
    if filters.editions and set(filters.editions) == recognized:
        filters = replace(filters, editions=None)
    editions = sorted(
        recognized | (set(filters.editions or ()) - {"zh"}), key=_edition_order
    )
    links = _topic_sitelinks(frame, filters)
    topics = links.group_by("qid").agg(
        pl.col("matching_foreign").sum().alias("edition_count"),
        pl
        .col("pa_class")
        .filter(pl.col("edition") == "zh")
        .replace_strict({**_GRADE_CODES, None: "NoBanner"}, default="Other")
        .first()
        .fill_null("Missing")
        .alias("zh_status"),
    )
    if filters.zh_status != _ALL_STATUSES:
        topics = topics.filter(pl.col("zh_status").is_in(filters.zh_status))
    if filters.editions is None and filters.badges != _ALL_BADGES:
        topics = topics.filter(pl.col("edition_count") > 0)
    topics = topics.sort("edition_count", "qid", descending=[True, False])
    labels = {
        key: interface.text(f"article_badges.{label}")
        for key, label in ARTICLE_BADGES.items()
    }
    fields: dict[str, str | tuple[str, ...]] = {
        "lang": interface.message_locale
    }
    if filters.editions is not None:
        fields["edition"] = ",".join(filters.editions) or "none"
    if filters.badges != _ALL_BADGES:
        fields["badge"] = filters.badges or ("none",)
    if filters.zh_status != _ALL_STATUSES:
        fields["zh_status"] = filters.zh_status or ("none",)
    paging = _paging(topics, filters, fields, interface)
    _add_sitelinks(paging["items"], links, observation.languages, labels)
    status_titles = {
        code: interface.text(message)
        for code, message in _STATUS_MESSAGES.items()
    }
    return {
        **context,
        "fields": fields,
        "paging": paging,
        "selected_badges": filters.badges,
        "selected_editions": editions
        if filters.editions is None
        else filters.editions,
        "editions": editions,
        "zh_status_labels": {
            code: grade_label(code, interface)
            if interface.locale.startswith("zh")
            and code in _GRADE_CODES.values()
            else title
            for code, title in status_titles.items()
        },
        "zh_status_titles": status_titles,
        "selected_statuses": filters.zh_status,
        "labels": labels,
        "subject_classes": VIDEO_GAME_SUBJECT_CLASSES,
        "observed_at": observation.observed_at.isoformat(),
        "observed_label": interface.text(
            "article_badges.observed",
            date=observation.observed_at.strftime("%Y-%m-%d %H:%M"),
        ),
    }
