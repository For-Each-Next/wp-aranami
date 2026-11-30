"""Read current talk-page snapshots for DYK date extraction.

The selected revision ID always travels with the body. Saved wikitext
and newly downloaded text both retain their exact source identities.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from shared.sources.wiki import read_current_page_ids

if TYPE_CHECKING:
    from collections.abc import Iterable

    from pywikibot.site import BaseSite


@dataclass(frozen=True)
class TalkPage:
    """Carry preloaded talk-page text and its revision identifier."""

    page_id: int
    revision_id: int
    text: str


def read_talk_pages(site: BaseSite, page_ids: Iterable[int]) -> list[TalkPage]:
    """Read current talk text with its exact revision identity.

    Args:
        site: Authenticated wiki providing page contents.
        page_ids: Talk-page identifiers selected by replica queries.

    Returns:
        Current snapshots for the pages returned by the wiki.
    """
    return [
        TalkPage(revision.page_id, revision.revision_id, revision.text)
        for page in read_current_page_ids(site, page_ids)
        if (revision := page.revision) is not None
    ]
