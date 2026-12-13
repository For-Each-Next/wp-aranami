"""Observe revision heads used by the dashboard's review report."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pywikibot import Page

from data.website import read_timestamp
from shared.config import PROJECT_TALK_PAGES
from shared.sources.quarry.revisions import (
    page_info,
    recent_project_talk_heads,
)
from tasks.zhwiki.discussions import activity_start
from tasks.zhwiki.reviews import COMMUNITY_SOURCES

if TYPE_CHECKING:
    import datetime as dt

    from pywikibot.site import BaseSite


@dataclass(frozen=True, slots=True)
class ReviewSources:
    """Carry checked review and discussion heads into collection."""

    site: BaseSite
    community: dict[str, int]
    discussions: dict[str, int]

    @property
    def signature(self) -> str:
        """Identify the selected revisions and parser version."""
        content = json.dumps(
            (
                "proposal-subpages-and-signed-closures",
                self.community,
                self.discussions,
            ),
            sort_keys=True,
        )
        return hashlib.sha256(content.encode()).hexdigest()


def observe_review_sources(site: BaseSite, now: dt.datetime) -> ReviewSources:
    """Check nomination and talk revision heads without bodies.

    Returns:
        Revision heads of the fixed nominations and recent discussions.

    Raises:
        ValueError: A required page or revision identity is missing.
    """
    community = tuple(
        Page(site, title).title() for title in COMMUNITY_SOURCES.values()
    )
    central = Page(site, PROJECT_TALK_PAGES["zhwiki"]).title()
    fixed = {
        row["title"]: row for row in page_info(site, (*community, central))
    }
    heads = {
        title: fixed.get(title, {}).get("lastrevid") for title in community
    }
    if any(type(head) is not int or head <= 0 for head in heads.values()):
        message = "A required community review source is unavailable."
        raise ValueError(message)
    boundary = activity_start(now)
    main = fixed.get(central, {})
    touched = read_timestamp(main.get("touched"))
    revision = main.get("lastrevid")
    if main.get("missing") is not True and (
        touched is None or type(revision) is not int or revision <= 0
    ):
        message = "The project talk revision check is incomplete."
        raise ValueError(message)
    discussions = recent_project_talk_heads(site, "电子游戏", boundary)
    discussions.pop(central, None)
    if touched is not None and touched >= boundary:
        discussions[central] = revision
    return ReviewSources(site, heads, discussions)
