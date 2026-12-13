"""Value types shared by public revision history readers and stores."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import datetime as dt


@dataclass(frozen=True, slots=True)
class ArticleRevision:
    """Carry public revision metadata for an authorship replay."""

    revision_id: int
    timestamp: dt.datetime
    parent_id: int
    text_visible: bool
    user_id: int | None
    user: str | None
    comment: str | None
    minor: bool
    source_bytes: int | None = None
