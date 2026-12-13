"""Select public English talk revisions from the project capture."""

from __future__ import annotations

import hashlib
import json
from itertools import batched
from typing import TYPE_CHECKING

import polars as pl

from shared.sources.dyk import TalkPage
from shared.sources.quarry.heads import current_heads
from shared.sources.revisions import read_revision_contents
from shared.sources.template_aliases import canonical_revision

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

    from pywikibot.site import BaseSite

_BATCH_SIZE = 50


def parser_identity(
    site: BaseSite,
    version: str,
    templates: Mapping[str, str],
    aliases: Mapping[str, Sequence[str]],
) -> str:
    """Identify the parser, selected templates and recognized aliases.

    Returns:
        A digest that changes with each applicable source dependency.
    """
    inputs = [
        (name, title, canonical_revision(site, title), sorted(aliases[name]))
        for name, title in sorted(templates.items())
    ]
    return hashlib.sha256(json.dumps([version, inputs]).encode()).hexdigest()


def talk_revisions(site: BaseSite, pages: pl.DataFrame) -> pl.DataFrame:
    """Keep exact, public talk heads in the selected Replica capture.

    A missing talk is an explicit observation. A talk with restricted
    text or uncertain visibility keeps its page ID and has no usable
    revision, so it cannot match a saved measurement.

    Returns:
        Article ID, talk page ID and nullable exact public revision.
    """
    revision = pl.col("talk_page_rev")
    if "talk_deleted" in pages.columns:
        revision = pl.when((pl.col("talk_deleted") & 1) == 0).then(revision)
    captured = pages.select("page_id", "talk_page_id", revision.alias("oldid"))
    heads = current_heads(site)
    if heads is None:
        return captured
    current = heads.select(
        "revision_id", captured["oldid"].drop_nulls()
    ).select(
        pl.col("revision_id").alias("oldid"),
        pl.col("page_id").alias("owner"),
        "text_visible",
    )
    return captured.join(
        current, on="oldid", how="left", validate="m:1"
    ).select(
        "page_id",
        "talk_page_id",
        pl
        .when(
            pl.col("owner").is_null()
            | (
                (pl.col("owner") == pl.col("talk_page_id"))
                & pl.col("text_visible")
            )
        )
        .then(pl.col("oldid"))
        .alias("oldid"),
    )


def read_talk_pages(
    site: BaseSite, revisions: Mapping[int, int]
) -> Iterator[TalkPage]:
    """Share verified revision bodies across the English collectors.

    Yields:
        Exact matching talk bodies, holding one API batch at a time.

    Raises:
        ValueError: A body differs from its captured source identity.
    """
    for batch in batched(revisions.items(), _BATCH_SIZE, strict=False):
        contents = read_revision_contents(
            site,
            [revision for _, revision in batch],
            require_availability=True,
        )
        for page, revision in batch:
            body = contents[revision]
            if body is None:
                continue
            if body.page_id != page or body.revision_id != revision:
                message = "English talk content differs from its Replica head."
                raise ValueError(message)
            yield TalkPage(page, revision, body.text)
