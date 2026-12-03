"""Collect English directory facts from daily project membership."""

from __future__ import annotations

import datetime as dt
import logging
from time import monotonic
from typing import TYPE_CHECKING
from urllib.error import HTTPError

import polars as pl

from data.articles import enwiki_directory as store
from data.articles.authorship_store import (
    MAIN_MIN_PROSE_CHARACTERS,
    MAIN_SHARE_THRESHOLD,
)
from shared.assessment_profiles import assessment_profile
from shared.sources import wikiwho
from shared.sources.quarry.assessment import first_revisions
from shared.sources.quarry.enwp import chinese_counterparts
from shared.sources.quarry.revisions import revision_text_visibility
from shared.sources.revisions import read_revision_contents
from tasks.articles.authorship_text import english_prose_words, score_tokens

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from pywikibot.site import BaseSite

_LOG = logging.getLogger(__name__)
_PROFILE = assessment_profile("enwiki", "Video games")
_ARTICLE_GRADES = _PROFILE.article_class_values
_RETRY = dt.timedelta(hours=6)
_MIN_WORDS = MAIN_MIN_PROSE_CHARACTERS // 2
_MAX_TEXT_BYTES = 4 * 1024 * 1024
_LEADING_TITLES = 10


def _details(site: BaseSite, batch: pl.DataFrame) -> pl.DataFrame:
    """Observe counterparts and current public revision identities.

    Returns:
        One row per requested page, including confirmed missing links.
    """
    ids = batch["page_id"].to_list()
    links = chinese_counterparts(ids)
    first = first_revisions(site, ids)
    created = pl.DataFrame(
        [(page, stamp) for page, (_, stamp) in first.items()],
        schema={"page_id": pl.Int64, "created_at": store.STAMP},
        orient="row",
    )
    visible = revision_text_visibility(
        site, batch["rev_id"].drop_nulls()
    ).rename({"revision_id": "rev_id"})
    return (
        batch
        .select("page_id", "rev_id")
        .join(links, on="page_id", how="left", validate="1:1")
        .join(created, on="page_id", how="left", validate="1:1")
        .join(visible, on=["page_id", "rev_id"], how="left", validate="1:1")
    )


def _authors(site: BaseSite, row: dict, text: str) -> list[dict]:
    """Credit the main contributors to the exact English revision.

    Returns:
        Every qualifying editor with their surviving prose word count.

    Raises:
        ValueError: Token or prose coverage is incomplete.
    """
    tokens = wikiwho.range_tokens(
        row["page_title"], row["page_id"], row["rev_id"], language="en"
    )
    scored = score_tokens(
        tokens,
        text,
        site=site,
        include_template_values=row["list_prose"],
        count_words=True,
    )
    if (
        scored["prose_words"].null_count()
        or scored.filter(
            pl.col("editor").is_null(), pl.col("bytes") > 0
        ).height
    ):
        message = "English contributor prose could not be aligned."
        raise ValueError(message)
    counts = (
        scored
        .drop_nulls("editor")
        .group_by("editor")
        .agg(pl.col("bytes").sum(), pl.col("prose_words").sum().alias("words"))
    )
    qualified = counts.filter(
        pl.col("bytes") > counts["bytes"].sum() * MAIN_SHARE_THRESHOLD,
        pl.col("words") >= _MIN_WORDS,
    ).sort("words", "editor", descending=[True, False])
    names = wikiwho.usernames(site, qualified["editor"].to_list())
    return qualified.select(
        "editor",
        pl
        .col("editor")
        .replace_strict(names, default=None, return_dtype=pl.String)
        .alias("name"),
        "words",
    ).to_dicts()


def _measure(
    site: BaseSite,
    batch: pl.DataFrame,
    kind: store.Kind,
    should_yield: Callable[[], bool],
) -> pl.DataFrame:
    """Measure visible revision bodies without substituting page size.

    Returns:
        Attempted rows with nullable prose or attributions.
    """
    bodies = read_revision_contents(site, batch["rev_id"])
    column = "prose_words" if kind == "prose" else "authors"
    rows = []
    prose_deadline = monotonic() + 12
    for row in batch.iter_rows(named=True):
        if should_yield() or (
            kind == "prose" and monotonic() >= prose_deadline
        ):
            break
        value = None
        body = bodies[row["rev_id"]]
        if (
            body is not None
            and body.page_id == row["page_id"]
            and body.revision_id == row["rev_id"]
            and len(body.text.encode()) <= _MAX_TEXT_BYTES
        ):
            try:
                if kind == "prose":
                    value = english_prose_words(
                        body.text,
                        site,
                        include_template_values=row["list_prose"],
                    )
                else:
                    value = _authors(site, row, body.text)
            except wikiwho.DeferredError:
                break
            except (HTTPError, ValueError) as error:
                _LOG.info(
                    "English %s pending for revision %s: %s",
                    kind,
                    row["rev_id"],
                    error,
                )
            except OSError as error:
                _LOG.info("English %s source unavailable: %s", kind, error)
                break
        rows.append({**{key: row[key] for key in store.KEY}, column: value})
    schema = {
        key: store.empty(kind).schema[key] for key in (*store.KEY, column)
    }
    return pl.DataFrame(rows, schema=schema)


def refresh(
    site: BaseSite,
    members: pl.DataFrame,
    scope_at: dt.datetime,
    runtime: Path,
    *,
    should_yield: Callable[[], bool],
) -> None:
    """Advance counterpart, prose and authorship coverage independently.

    Raises:
        ValueError: The source client does not own the English project.
    """
    if site.dbName() != "enwiki":
        message = "English article observations require enwiki."
        raise ValueError(message)
    scope = members.filter(
        pl.col("page_namespace") == 0,
        pl.col("page_is_redirect") == 0,
        ~pl
        .col("pa_class")
        .is_in([
            label.raw_value
            for label in _PROFILE.classes
            if not label.is_article
        ])
        .fill_null(value=False),
    ).with_columns(
        store.list_prose().alias("list_prose"),
        pl
        .when(
            pl
            .col("page_title")
            .str.replace_all("_", " ", literal=True)
            .str.to_uppercase()
            .rank("ordinal")
            <= _LEADING_TITLES
        )
        .then(-1)
        .otherwise(
            pl.col("pa_class").replace_strict(
                {grade: index for index, grade in enumerate(_ARTICLE_GRADES)},
                default=len(_ARTICLE_GRADES),
                return_dtype=pl.Int64,
            )
        )
        .alias("priority"),
    )
    details = store.read(runtime, "details")
    pending = (
        scope
        .join(details.select("page_id", "scope_at"), on="page_id", how="left")
        .filter(pl.col("scope_at").is_null() | (pl.col("scope_at") < scope_at))
        .sort("scope_at", "priority", "page_id")
        .head(500)
    )
    if pending.height and not should_yield():
        updates = _details(site, pending).with_columns(
            pl.lit(scope_at).alias("scope_at"),
            pl.lit(dt.datetime.now(dt.UTC)).alias("checked_at"),
        )
        store.checkpoint(runtime, "details", updates)
        details = store.read(runtime, "details")
    public = scope.join(
        details.filter(pl.col("text_visible")).select("page_id", "rev_id"),
        on=["page_id", "rev_id"],
        how="semi",
    )
    for kind, column, limit in (
        ("prose", "prose_words", 50),
        ("credits", "authors", 15),
    ):
        if should_yield():
            break
        saved = store.read(runtime, kind)
        pending = (
            public
            .join(saved, on=store.KEY, how="left")
            .filter(
                pl.col(column).is_null(),
                pl.col("checked_at").is_null()
                | (pl.col("checked_at") < dt.datetime.now(dt.UTC) - _RETRY),
            )
            .sort("checked_at", "priority", "page_id")
            .head(limit)
        )
        if pending.height:
            rows = _measure(site, pending, kind, should_yield)
            store.checkpoint(
                runtime,
                kind,
                rows.with_columns(
                    pl.lit(scope_at).alias("scope_at"),
                    pl.lit(dt.datetime.now(dt.UTC)).alias("checked_at"),
                ),
            )
