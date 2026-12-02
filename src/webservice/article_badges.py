"""Prepare a directory and edition pages from saved Wikipedia badges."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import polars as pl

from shared.wiki_badges import (
    ARTICLE_BADGES,
    EDITION_PATTERN,
    MAX_EDITION_LENGTH,
)
from webservice.presentation import (
    grouped_number,
    local_url,
    maintenance_page,
    title_url,
)
from webservice.quality_analysis import ARTICLE_PAGE_SIZE, ARTICLE_PAGE_SIZES

if TYPE_CHECKING:
    from data.articles.badges import BadgeObservation
    from webservice.presentation import Interface, Record

ROUTE = "/article-list/badges/"


def valid_edition(edition: str) -> bool:
    """Check the edition path segment.

    Returns:
        Whether the value can name a Wikipedia edition.
    """
    return (
        len(edition) <= MAX_EDITION_LENGTH
        and re.fullmatch(EDITION_PATTERN, edition) is not None
    )


def selection(
    parameters: dict[str, list[str]],
    edition: str,
) -> dict[str, str]:
    """Validate the badge filter and native pager inputs.

    Returns:
        One value for each nonempty selection.

    Raises:
        ValueError: The route has an unknown or invalid query field.
    """
    patterns = (
        {
            "badge": "|".join((*ARTICLE_BADGES, "")),
            "page": r"[1-9][0-9]{0,8}",
            "size": "|".join(map(str, ARTICLE_PAGE_SIZES)),
        }
        if edition
        else {}
    )
    if any(
        name not in patterns
        or len(values) != 1
        or re.fullmatch(patterns[name], values[0]) is None
        for name, values in parameters.items()
    ):
        message = "Invalid article badge selection."
        raise ValueError(message)
    return {
        name: values[0] for name, values in parameters.items() if values[0]
    }


def _paging(
    rows: list[Record],
    selection: dict[str, str],
    url: str,
    fields: dict[str, str],
    interface: Interface,
) -> Record:
    """Build labels and links for the shared native pager.

    Returns:
        A page of rows with its normalized size and navigation targets.
    """
    size = int(selection.get("size", ARTICLE_PAGE_SIZE))
    page = maintenance_page(rows, selection.get("page", "1"), size)
    current, pages, offset = page["page"], page["pages"], page["offset"]
    return {
        **page,
        "page_count": pages,
        "total": len(rows),
        "size": size,
        "size_choices": ARTICLE_PAGE_SIZES,
        "label": interface.text(
            "reports.page_status",
            start=grouped_number(offset + bool(rows)),
            end=grouped_number(offset + len(page["items"])),
            total=grouped_number(len(rows)),
        ),
        **{
            key: local_url(url, page=target, size=size, **fields)
            if target is not None
            else None
            for key, target in (
                ("first", 1 if current > 1 else None),
                ("previous", current - 1 if current > 1 else None),
                ("next", current + 1 if current < pages else None),
                ("last", pages if current < pages else None),
            )
        },
    }


def badge_context(
    observation: BadgeObservation | None,
    edition: str,
    filters: dict[str, str],
    interface: Interface,
) -> Record:
    """Format saved observations for the edition index or a comparison.

    Returns:
        Localized page links, date, matching rows and controls.
    """
    locale = interface.message_locale
    context = {
        "edition": edition,
        "index_url": local_url(ROUTE, lang=locale),
        "article_list_url": local_url("/article-list/", lang=locale),
        "available": observation is not None,
    }
    if observation is None:
        return context

    frame = observation.badges
    context["observed_at"] = observation.observed_at.isoformat()
    context["observed_label"] = interface.text(
        "article_badges.observed",
        date=observation.observed_at.strftime("%Y-%m-%d %H:%M"),
    )
    if not edition:
        context["editions"] = [
            {
                "host": f"{code}.wikipedia.org",
                "url": local_url(f"{ROUTE}{code}/", lang=locale),
                "count": grouped_number(count),
            }
            for code, count in (
                frame
                .group_by("edition")
                .agg(pl.col("qid").n_unique().alias("count"))
                .sort(["count", "edition"], descending=[True, False])
                .iter_rows()
            )
        ]
        return context

    local = frame.filter(pl.col("edition") == edition)
    english = dict(
        frame
        .filter(pl.col("edition") == "en")
        .group_by("qid")
        .agg(pl.col("badge"))
        .iter_rows()
    )
    badge = filters.get("badge", "")
    selected = (
        local.join(
            local.filter(pl.col("badge") == badge).select("qid"),
            on="qid",
            how="semi",
        )
        if badge
        else local
    )
    rows = (
        selected
        .group_by("qid", "title", "url", "english_title")
        .agg(pl.col("badge"))
        .sort(pl.col("title").str.to_lowercase(), "title", "qid")
        .to_dicts()
    )
    labels = {
        key: interface.text(f"article_badges.{label}")
        for key, label in ARTICLE_BADGES.items()
    }
    url = f"{ROUTE}{edition}/"
    fields = {"lang": locale, **({"badge": badge} if badge else {})}
    paging = _paging(rows, filters, url, fields, interface)
    for entry in paging["items"]:
        entry["labels"] = [
            label for key, label in labels.items() if key in entry["badge"]
        ]
        entry["english_labels"] = [
            label
            for key, label in labels.items()
            if key in english.get(entry["qid"], ())
        ]
        entry["english_url"] = title_url(entry["english_title"], "enwiki")

    context.update(
        host=f"{edition}.wikipedia.org",
        has_edition=not local.is_empty(),
        lang="en" if edition == "simple" else edition,
        url=url,
        fields=fields,
        paging=paging,
        badge=badge,
        labels=labels,
    )
    return context
