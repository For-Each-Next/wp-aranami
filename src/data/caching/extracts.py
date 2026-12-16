"""Cache revision-verified Chinese page previews for dashboard cards."""

from __future__ import annotations

import logging
import re
from itertools import batched
from time import monotonic
from typing import TYPE_CHECKING

import polars as pl

from shared.config import REFRESH_SECONDS
from shared.support.cache import ParquetCache
from shared.support.retries import RetryLaterError

if TYPE_CHECKING:
    import datetime as dt
    from collections.abc import Callable, Mapping, Sequence
    from pathlib import Path

_LOGGER = logging.getLogger(__name__)
_MAX_ROWS = 10_000
_MAX_BYTES = 8 * 1024 * 1024
_EXTRACT_CHARACTERS = 360
_EXTRACT_SENTENCES = 3
_DAY = 24 * 3600
_CHECKPOINT_ROWS = 10
_MAX_REQUESTS = 120
_MAX_SECONDS = 60
MAX_EXTRACT_BYTES = 1600
_HEAD = {
    "title": pl.String,
    "page_id": pl.Int64,
    "page_revision": pl.Int64,
    "page_touched": pl.Datetime("us", "UTC"),
}
_SCHEMA = {
    **_HEAD,
    "variant": pl.String,
    "extract": pl.String,
    "observed_at": pl.Int64,
    "attempted_at": pl.Int64,
    "used_at": pl.Int64,
    "retry_at": pl.Int64,
}
_CACHE = ParquetCache(
    schema=_SCHEMA,
    contract="article-extracts:4:zhwiki",
    observe=False,
    max_rows=_MAX_ROWS,
    max_bytes=_MAX_BYTES,
)
_KEYS = ["title", "variant"]
_FIELDS = {
    "zh-hans": "extract",
    "zh-hant": "extract_hant",
    "zh": "extract_zh",
    "zh-tw": "extract_tw",
    "zh-hk": "extract_hk",
}
_VARIANTS = pl.DataFrame(
    {"variant": list(_FIELDS)}, schema={"variant": pl.String}
)


def _intro(value: str | None) -> str | None:
    """Keep up to three introductory sentences within a compact bound.

    Returns:
        Whitespace-normalized plain text, or none for an empty lead.

    Raises:
        TypeError: A source returned a non-text extract.
        ValueError: An extract contains control characters.
    """
    if value is None:
        return None
    if not isinstance(value, str):
        message = "An article introduction must be plain text."
        raise TypeError(message)
    text = " ".join(value.split())
    endings = _sentence_ends(text)
    complete = [
        end
        for end in endings[:_EXTRACT_SENTENCES]
        if end <= _EXTRACT_CHARACTERS
    ]
    if complete:
        end = complete[-1]
        text = text[:end] + (
            "…"
            if end < len(text)
            and text[end:].strip()
            and len(endings) < _EXTRACT_SENTENCES
            else ""
        )
    elif len(text) > _EXTRACT_CHARACTERS:
        text = text[:_EXTRACT_CHARACTERS].rstrip() + "…"
    elif text and not endings:
        text = text.rstrip("…") + "…"
    if re.search(r"[\x00-\x1f\x7f]", text):
        message = "An article introduction contains control characters."
        raise ValueError(message)
    return text or None


def _sentence_ends(text: str) -> list[int]:
    """Find sentence boundaries outside quoted work titles and brackets.

    Args:
        text: Normalized introductory prose.

    Returns:
        Exclusive offsets of complete sentences, excluding punctuation
        inside titles such as BanG Dream! and parenthetical remarks.
    """
    pairs = {
        "《": "》",
        "〈": "〉",
        "「": "」",
        "『": "』",
        "\uff08": "\uff09",
        "(": ")",
        "[": "]",
    }
    stack = []
    ends = []
    for index, character in enumerate(text):
        if character in pairs:
            stack.append(pairs[character])
        elif stack and character == stack[-1]:
            stack.pop()
        elif not stack and (
            character in "。\uff01\uff1f"
            or (
                character in ".!?"
                and (index + 1 == len(text) or text[index + 1].isspace())
            )
        ):
            ends.append(index + 1)
    return ends


def _visible_articles(membership: pl.DataFrame | None) -> pl.DataFrame:
    """Return unambiguous article identities with public text."""
    required = {
        "full_title",
        "page_id",
        "page_namespace",
        "page_revision",
        "page_touched",
        "page_deleted",
        "page_is_redirect",
    }
    if membership is None or not required.issubset(membership.columns):
        return pl.DataFrame(schema=_HEAD)
    return (
        membership
        .filter(
            (pl.col("page_namespace") == 0)
            & (pl.col("page_is_redirect") == 0)
            & ((pl.col("page_deleted") & 1) == 0)
            & (pl.col("page_revision") > 0)
            & (pl.col("page_id") > 0)
        )
        .select(
            pl.col("full_title").alias("title"),
            "page_id",
            "page_revision",
            "page_touched",
        )
        .drop_nulls()
        .unique()
        .unique(subset="title", keep="none")
    )


def _load(path: Path | None, now: int) -> pl.DataFrame:
    """Return unique title/script rows with valid UTC metadata."""
    frame = _CACHE.read(path)
    invalid = frame.filter(
        pl.any_horizontal(
            pl.col(*_HEAD, "variant", "attempted_at", "used_at").is_null()
        )
        | ~pl.col("variant").is_in(list(_FIELDS))
        | (pl.col("page_id") <= 0)
        | (pl.col("page_revision") <= 0)
        | pl.col("title").str.strip_chars().eq("")
        | pl.col("title").str.contains(r"[\x00-\x1f\x7f]")
        | (pl.col("extract").str.len_bytes() > MAX_EXTRACT_BYTES)
        | pl.col("extract").str.contains(r"[\x00-\x1f\x7f]")
        | pl.col("extract").str.strip_chars().eq("")
        | (pl.col("observed_at").is_null() & pl.col("extract").is_not_null())
        | (pl.col("observed_at") < 0)
        | (pl.col("attempted_at") < 0)
        | (pl.col("used_at") < 0)
        | (pl.col("observed_at") > pl.col("attempted_at"))
        | (pl.col("attempted_at") > now)
        | (pl.col("used_at") > now),
    )
    if not invalid.is_empty() or frame.n_unique(_KEYS) != frame.height:
        return pl.DataFrame(schema=_SCHEMA)
    return frame


def _titles(records: Sequence[Mapping[str, object]]) -> pl.DataFrame:
    """Return card titles in source order, including duplicates."""
    return pl.DataFrame(
        {"title": [row["title"] for row in records]},
        schema={"title": pl.String},
    )


class ExtractCache:
    """Reuse article introductions for a selected zhwiki observation."""

    def __init__(
        self,
        path: Path | None,
        now: dt.datetime,
        fetch: Callable[[str, str, int, int], str | None],
        *,
        membership: pl.DataFrame | None,
        should_yield: Callable[[], bool] | None = None,
    ) -> None:
        """Select unchanged introductions from local observations.

        Args:
            path: Parquet checkpoint destination, or none for memory.
            now: Completion of the selected Replica query.
            fetch: Verify a variant against its page and revision.
            membership: Article heads and transclusion times.
            should_yield: Signal a worker deadline before another read.
        """
        self.path = path
        self.now = int(now.timestamp())
        self.fetch = fetch
        self._should_yield = should_yield
        self._heads = _visible_articles(membership)
        saved = _load(path, self.now)
        self._frame = self._current(saved)
        self._dirty = self._frame.height != saved.height
        self._remaining = _MAX_REQUESTS
        self._seconds = float(_MAX_SECONDS)
        retry = saved["retry_at"].max()
        self._retry_at = retry if isinstance(retry, int) else 0

    def _current(self, frame: pl.DataFrame) -> pl.DataFrame:
        """Return unexpired rows matching a visible article head."""
        return frame.filter(pl.col("used_at") >= self.now - 30 * _DAY).join(
            self._heads, on=list(_HEAD), how="semi"
        )

    def use_ranking(self, path: Path) -> None:
        """Read matching observations from the hourly cache."""
        ranking = _load(path, self.now)
        retry = ranking["retry_at"].max()
        if isinstance(retry, int):
            self._retry_at = max(self._retry_at, retry)
        self._frame = (
            pl
            .concat([self._frame, self._current(ranking)])
            .sort(
                pl.col("extract").is_not_null(),
                "observed_at",
                "attempted_at",
                descending=True,
                nulls_last=True,
                maintain_order=True,
            )
            .unique(subset=_KEYS, keep="first")
        )

    def _ready(self) -> bool:
        """Return whether another read fits this pass."""
        return (
            self._remaining > 0
            and self._seconds > 0
            and self.now >= self._retry_at
            and not (self._should_yield and self._should_yield())
        )

    def _read(self, row: dict) -> None:
        """Attempt a missing introduction within the budget."""
        self._remaining -= 1
        start = monotonic()
        row.update(attempted_at=self.now, used_at=self.now, retry_at=None)
        try:
            text = self.fetch(
                row["title"],
                row["variant"],
                row["page_id"],
                row["page_revision"],
            )
            row.update(extract=_intro(text), observed_at=self.now)
        except RetryLaterError as error:
            self._retry_at = row["retry_at"] = error.retry_at
            _LOGGER.warning("Deferred article introductions after a throttle.")
        except Exception as error:  # ruff: ignore[blind-except]
            _LOGGER.warning(
                "Could not refresh introduction for %s [%s] (%s).",
                row["title"],
                row["variant"],
                type(error).__name__,
            )
        finally:
            self._seconds -= monotonic() - start

    def _refresh(self, pending: pl.DataFrame) -> None:
        """Checkpoint completed variants before each batch."""
        for batch in batched(
            pending.iter_rows(named=True), _CHECKPOINT_ROWS, strict=False
        ):
            updates = []
            for row in batch:
                if not self._ready():
                    break
                self._read(row)
                updates.append(row)
            if not updates:
                return
            additions = pl.DataFrame(updates, schema=_SCHEMA)
            self._frame = pl.concat([
                self._frame.join(
                    additions.select(_KEYS), on=_KEYS, how="anti"
                ),
                additions,
            ])
            self._dirty = True
            self.save()
            if len(updates) < len(batch):
                return

    def _visit(self, subjects: pl.DataFrame, ranked: Sequence[str]) -> None:
        """Refresh ranked originals ahead of other missing text."""
        used = pl.col("title").is_in(subjects["title"].implode()) & (
            pl.col("used_at") <= self.now - _DAY
        )
        if self._frame.filter(used).height:
            self._frame = self._frame.with_columns(
                used_at=pl
                .when(used)
                .then(pl.lit(self.now, dtype=pl.Int64))
                .otherwise("used_at")
            )
            self._dirty = True
        identities = subjects.join(
            self._heads, on="title", how="inner", maintain_order="left"
        ).join(_VARIANTS, how="cross")
        attempted = pl.col("attempted_at")
        original = pl.col("variant") == "zh"
        required = original & pl.col("title").is_in(ranked)
        retry = attempted.is_null() | (
            attempted // REFRESH_SECONDS < self.now // REFRESH_SECONDS
        )
        recheck = (attempted <= self.now - _DAY) & (
            original | pl.col("extract").is_not_null().any().over(*_HEAD)
        )
        pending = (
            identities
            .join(
                self._frame,
                on=[*_HEAD, "variant"],
                how="left",
                maintain_order="left",
            )
            .filter(
                pl.col("extract").is_null()
                & retry
                & (pl.col("observed_at").is_null() | required | recheck)
            )
            # One original per title can serve every display script.
            .sort(~required, ~original, "attempted_at", maintain_order=True)
        )
        if pending.height:
            self._refresh(pending)

    def enrich(
        self,
        records: Sequence[Mapping[str, object]],
        *,
        ranked: Sequence[str] = (),
    ) -> list[dict[str, object]]:
        """Refresh missing leads within the shared request budget.

        Args:
            records: Cards from the selected dashboard sections.
            ranked: Titles whose originals gate ranking publication.

        Returns:
            Updated cards in their original order.
        """
        if records:
            self._visit(_titles(records).unique(maintain_order=True), ranked)
        return self.cached(records)

    def cached(
        self,
        records: Sequence[Mapping[str, object]],
    ) -> list[dict[str, object]]:
        """Attach only verified cached text before any source reads.

        Returns:
            Records with nullable script-specific introductions.
            Each extract requires a matching public revision.
        """
        if not records:
            return []
        texts = self._frame.group_by("title").agg(
            pl
            .col("extract")
            .filter(pl.col("variant") == variant)
            .first()
            .alias(field)
            for variant, field in _FIELDS.items()
        )
        extracts = (
            _titles(records)
            .join(texts, on="title", how="left", maintain_order="left")
            .select(list(_FIELDS.values()))
            .to_dicts()
        )
        return [
            {**row, **text}
            for row, text in zip(records, extracts, strict=True)
        ]

    def pending_originals(
        self, records: Sequence[Mapping[str, object]]
    ) -> set[str]:
        """Identify public articles awaiting a verified original read.

        Returns:
            Titles with an eligible head and no successful Chinese
            observation. A confirmed empty lead counts as a success.
        """
        observed = self._frame.filter(
            pl.col("variant") == "zh", pl.col("observed_at").is_not_null()
        )
        return set(
            _titles(records)
            .join(self._heads, on="title", how="semi")
            .join(observed, on="title", how="anti")["title"]
        )

    def save(self) -> None:
        """Persist updates and retire old observations atomically."""
        if self.path is None or not self._dirty:
            return
        try:
            self._frame = self._frame.sort(
                ["used_at", "title"], descending=[True, False]
            ).head(_MAX_ROWS)
            _CACHE.write(self.path, self._frame)
            self._dirty = False
        except OSError, ValueError, pl.exceptions.PolarsError:
            _LOGGER.warning("Could not save the article-introduction cache.")
