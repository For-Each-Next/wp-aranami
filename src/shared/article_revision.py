"""Value types shared by public revision history readers and stores."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import polars as pl

if TYPE_CHECKING:
    import datetime as dt


def public_actor(name: str, *related: str) -> pl.Expr:
    """Keep actor fields only when a public name is available.

    Returns:
        The original name and associated values, or typed nulls.
    """
    return pl.when(pl.col(name).str.strip_chars().str.len_bytes() > 0).then(
        pl.col(name, *related)
    )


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
    user_hidden: bool | None = False

    def __post_init__(self) -> None:
        """Keep anonymous names and clear unidentified actor fields."""
        if self.user_hidden or self.user is None or not self.user.strip():
            object.__setattr__(self, "user", None)
            object.__setattr__(self, "user_id", None)
