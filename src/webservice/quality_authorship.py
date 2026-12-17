"""Prepare the saved quality-author directory for localized HTML tables.

Use this adapter with validated, retained authorship and user activity
observations. It never reads files or contacts source services.
"""

from __future__ import annotations

import datetime as dt
from urllib.parse import quote, urlsplit

from webservice.presentation import (
    Interface,
    catalog,
    grouped_number,
    relative_units,
    timestamp,
    title_url,
    utc_time,
)
from webservice.quality_site import source_wiki

_DAY_SECONDS = 24 * 60 * 60


def article_count_label(count: int, interface: Interface) -> dict[str, str]:
    """Separate the article count from its localized unit.

    Returns:
        The formatted number and its localized unit.
    """
    label = interface.text("quality_authorship.articles", count=count)
    number = grouped_number(count)
    return {
        "article_count_label": number,
        "article_count_unit": label.removeprefix(number),
    }


def grade_label(code: str, interface: Interface) -> str:
    """Format a quality assessment for Article List.

    Returns:
        The localized short grade label.
    """
    if interface.message_locale == "en" and code in {"Unassessed", "Unknown"}:
        return "???"
    group = "short_class" if interface.locale.startswith("zh") else "class"
    key = f"assessment.{group}.{code}"
    return interface.text(key) if key in catalog() else code


def importance_label(code: str, interface: Interface) -> str:
    """Format an importance assessment for Article List.

    Returns:
        The localized importance label, with a compact unknown marker.
    """
    if interface.message_locale == "en" and code == "Unknown":
        return "???"
    return interface.text(f"assessment.importance.{code}")


def review_url(article: dict) -> str | None:
    """Link only retained, anchored Chinese Wikipedia review evidence.

    Returns:
        A current talk-section or revision-pinned review URL, or none
        when no verified review anchor was retained.
    """
    link = article.get("nomination_link")
    if not link or link.casefold() == "#top":
        return None
    if link.startswith("#") and len(link) > 1:
        return (
            title_url(f"Talk:{article['title']}")
            + "#"
            + quote(
                link[1:].replace(" ", "_"),
                safe="%:_-.",
            )
        )
    if any(character.isspace() for character in link):
        return None
    try:
        parsed = urlsplit(link)
    except ValueError:
        return None
    if (
        parsed.scheme == "https"
        and parsed.netloc == "zh.wikipedia.org"
        and parsed.fragment.casefold() not in {"", "top"}
        and (parsed.path.startswith("/wiki/") or parsed.path == "/w/index.php")
    ):
        return link
    return None


def _age(days: int, interface: Interface) -> str:
    """Describe a saved date in whole days, months or years.

    Args:
        days: UTC days since the saved date, negative for future dates.
        interface: Locale for the unparenthesized date annotation.

    Returns:
        A localized whole-unit annotation rounded down using the shared
        relative-time thresholds. Same-day dates use an explicit label.
    """
    if days == 0:
        return interface.text("quality_authorship.today")
    unit, count = relative_units(days * _DAY_SECONDS, include_weeks=False)
    direction = "ago" if days >= 0 else "ahead"
    return interface.text(
        f"quality_authorship.{unit}_{direction}",
        count=count,
    )


def quality_authorship_context(
    data: dict,
    interface: Interface,
    now: dt.datetime,
) -> dict:
    """Localize the author directory and preserve article identities.

    Args:
        data: Validated author directory with whole article counts.
        interface: Negotiated interface language.
        now: Aware render clock used for every date annotation.

    Returns:
        The quality_authorship context, preserving unavailable evidence
        separately from an observed empty directory.
    """
    today = now.astimezone(dt.UTC).date()
    wiki = source_wiki(interface)
    authors = []
    for index, source in enumerate(data.get("authors", []), 1):
        active = timestamp(source.get("last_active"))
        total = source["credit"]
        authors.append({
            "number": index,
            "name": source["name"],
            "user_id": source.get("user_id"),
            "url": title_url(f"User:{source['name']}", wiki),
            "talk_url": title_url(f"User talk:{source['name']}", wiki),
            "contributions_url": title_url(
                f"Special:Contributions/{source['name']}",
                wiki,
            ),
            "popup_id": f"quality-author-{index}",
            "dialog_title": interface.text(
                "quality_authorship.author_all_articles",
                name=source["name"],
            ),
            **article_count_label(total, interface),
            "credit": total,
            "last_active": (
                {
                    "value": active.isoformat(),
                    "label": interface.table_date(active.date().isoformat()),
                    "title": utc_time(active.isoformat(), seconds=True)
                    + " UTC",
                    "age": _age((today - active.date()).days, interface),
                }
                if active
                else None
            ),
            "articles": source["articles"],
            "contributions": source.get("contributions", []),
        })
    return {
        "quality_authorship": {
            "available": bool(data.get("available")),
            "authors": authors,
        },
    }
