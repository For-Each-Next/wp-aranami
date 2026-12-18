"""Project source prose and count it in the selected wiki's units."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import re
from typing import TYPE_CHECKING

import polars as pl
from pywikibot.exceptions import Error

from data import revision_invalidations
from data.articles import prose_measurements as store
from data.revisions import RevisionStore
from shared.sources.revisions import (
    read_revision_contents,
    revision_text_cache,
)
from shared.support.prose import (
    ProseProfile,
    extract_prose,
    prose_unit_positions,
)
from shared.support.words import count_chinese_units

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from pywikibot.site import BaseSite

_LOG = logging.getLogger(__name__)
_MAX_TEXT_BYTES = 4 * 1024 * 1024
_MAX_BATCH = 50
_SAMPLE_SCHEMA = {
    "page_id": pl.Int64,
    "revision_id": pl.Int64,
    "count": pl.Int64,
    "checked_at": pl.Datetime("us", "UTC"),
}


PROFILE = ProseProfile(
    non_prose_headings=frozenset({
        "bibliography",
        "citations",
        "external links",
        "footnotes",
        "further reading",
        "notes",
        "references",
        "see also",
        "sources",
        "works cited",
        "参考",
        "參考",
        "参考资料",
        "參考資料",
        "参考来源",
        "參考來源",
        "参考文献",
        "參考文獻",
        "注释",
        "註釋",
        "注解",
        "註解",
        "脚注",
        "腳註",
        "外部链接",
        "外部連結",
        "外部連接",
        "参见",
        "參見",
        "相关条目",
        "相關條目",
        "延伸阅读",
        "延伸閱讀",
        "来源",
        "來源",
    }),
    prose_templates=frozenset({
        "episode list",
        "episode list/sublist",
        "episode table/part",
        "剧集列表",
        "劇集列表",
        "分集列表",
    }),
    prose_parameters=re.compile(
        r"^(?:shortsummary|summary|episodesummary|description|plot|"
        r"简介|簡介|剧情|劇情|梗概|摘要)\d*$",
        flags=re.IGNORECASE,
    ),
    structured_templates=(
        ("vg titles", ("1",)),
        ("vg titles/item", ("notes", "release")),
        ("video game titles", ("1",)),
        ("video game titles/item", ("notes", "release")),
        ("video game table", ("1", "body")),
        ("video game table item", ("notes",)),
        ("episode table", ("episodes",)),
        ("episode table/part", ("1", "episodes")),
        ("plainlist", ("1",)),
        ("flatlist", ("1",)),
        ("hlist", ("*",)),
        ("ubl", ("*",)),
        ("bulleted list", ("*",)),
        ("unbulleted list", ("*",)),
        ("columns-list", ("1", "2")),
    ),
)


def contract(wiki: str) -> str:
    """Bind a revision count to its language and exact parsing policy.

    Returns:
        Stable digest of the algorithm, parser and extraction inputs.
    """
    parameters = PROFILE.prose_parameters
    return hashlib.sha256(
        json.dumps(
            {
                "wiki": wiki,
                "version": store.VERSION,
                "headings": sorted(PROFILE.non_prose_headings),
                "templates": sorted(PROFILE.prose_templates),
                "parameters": parameters.pattern if parameters else None,
                "flags": parameters.flags if parameters else None,
                "structured_templates": PROFILE.structured_templates,
            },
            sort_keys=True,
        ).encode(),
    ).hexdigest()


def measure(site: BaseSite, text: str) -> dict:
    """Measure one verified source with its project's units.

    Returns:
        Byte size and the applicable English or Chinese count.

    Raises:
        ValueError: Unsupported wiki or oversized source.
    """
    size = len(text.encode())
    if size > _MAX_TEXT_BYTES:
        message = "Prose input exceeds the bounded source size."
        raise ValueError(message)
    wiki = site.dbName()
    if wiki not in {"zhwiki", "enwiki"}:
        message = "Prose measurements require a supported project."
        raise ValueError(message)
    estimates = []
    prose = extract_prose(text, profile=PROFILE, estimates=estimates)
    if wiki == "enwiki":
        return {
            "source_bytes": size,
            "prose_words": sum(
                units
                for _, units in prose_unit_positions(
                    prose, estimates, count_words=True
                )
            ),
        }
    units = (
        sum(
            units
            for _, units in prose_unit_positions(
                prose, estimates, count_words=False
            )
        )
        if estimates
        else count_chinese_units(prose)
    )
    return {
        "source_bytes": size,
        "prose_characters": units,
        "prose_bytes": len(prose.encode()),
    }


def _public_bodies(
    site: BaseSite, runtime: Path, pending: pl.DataFrame
) -> dict[int, str]:
    """Read exact public bodies, acquiring only verified local misses.

    Returns:
        Text keyed by revision, after page and optional date checks.
    """
    archive = RevisionStore.for_wiki(runtime, site.dbName())
    owners = dict(pending.select("article_revision_id", "page_id").iter_rows())
    texts = {
        revision: text
        for revision, text in archive.mirrored_texts(owners).items()
        if text is not None
    }
    missing = [key for key in owners if key not in texts]
    if not missing:
        return texts
    stamps = (
        dict(pending.select("article_revision_id", "at").iter_rows())
        if "at" in pending.columns
        else {}
    )
    selected = {
        revision: {
            "page_id": owners[revision],
            "text_visible": True,
            **({"timestamp": stamps[revision]} if revision in stamps else {}),
        }
        for revision in missing
    }
    with revision_text_cache(None, factory=lambda _wiki: archive):
        fetched = read_revision_contents(
            site,
            missing,
            require_availability=True,
            metadata=selected,
        )
    for revision, body in fetched.items():
        if (
            body is not None
            and body.page_id == owners[revision]
            and body.revision_id == revision
            and (revision not in stamps or body.timestamp == stamps[revision])
        ):
            texts[revision] = body.text
    return texts


def collect(
    site: BaseSite,
    runtime: Path,
    samples: pl.DataFrame,
    *,
    stopped: Callable[[], bool],
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Reuse retained prose for previously verified public samples.

    Caller supplies a bounded batch of verified page and revision IDs.
    Each consumer checkpoints its new observations
    before publishing a directory or timeline.

    Returns:
        Requested rows with successful or attempted counts, and the
        subset of newly collected observations.

    Raises:
        ValueError: Unsupported identity or oversized source batch.
    """
    wiki = site.dbName()
    if (
        wiki not in {"zhwiki", "enwiki"}
        or samples.height > _MAX_BATCH
        or samples.n_unique(["page_id", "revision_id"])
        != samples["revision_id"].n_unique()
        or samples.filter(
            pl.any_horizontal(pl.col("page_id", "revision_id").is_null())
            | pl.any_horizontal(pl.col("page_id", "revision_id") <= 0)
        ).height
    ):
        message = "Invalid public revision batch for prose measurement."
        raise ValueError(message)
    now = dt.datetime.now(dt.UTC)
    selected = samples.select(
        "page_id",
        pl.col("revision_id").alias("article_revision_id"),
        pl.lit(contract(wiki)).alias("measurement_contract"),
        *(["at"] if "at" in samples.columns else []),
    ).unique(store.MEASURE_KEY, maintain_order=True)
    saved = store.matching(runtime, selected, wiki=wiki)
    pending = selected.join(
        saved, on=store.MEASURE_KEY, how="anti", maintain_order="left"
    )
    attempts = []
    if pending.height and not stopped():
        texts = _public_bodies(site, runtime, pending)
        for row in pending.iter_rows(named=True):
            if stopped():
                break
            value = {}
            if (text := texts.get(row["article_revision_id"])) is not None:
                try:
                    value = measure(site, text)
                except (Error, OSError, RecursionError, ValueError) as error:
                    _LOG.info(
                        "Prose unavailable for %s: %s",
                        row["article_revision_id"],
                        error,
                    )
            attempts.append({
                **row,
                **value,
                "measured_at": now if value else None,
                "attempted_at": now,
            })
    new = pl.DataFrame(attempts, schema=store.SCHEMA)
    _LOG.info(
        "Prose for %s reused %d measurements and attempted %d new ones.",
        wiki,
        saved.height,
        new.height,
    )
    measured = selected.join(
        pl.concat([saved, new]),
        on=store.MEASURE_KEY,
        how="inner",
        validate="1:1",
        maintain_order="left",
    )
    return measured, new


def measure_batch(
    site: BaseSite,
    runtime: Path,
    samples: pl.DataFrame,
    *,
    stopped: Callable[[], bool],
) -> pl.DataFrame:
    """Measure and retain exact public counts for chart samples.

    Returns:
        Attempted counts, including unavailable observations as null.
    """
    wiki = site.dbName()
    epoch = revision_invalidations.restriction_identity(runtime)
    measured, new = collect(site, runtime, samples, stopped=stopped)
    if new.height:
        store.retain(runtime, new, wiki=wiki, epoch=epoch)
    if epoch != revision_invalidations.restriction_identity(runtime):
        return pl.DataFrame(schema=_SAMPLE_SCHEMA)
    field = "prose_words" if wiki == "enwiki" else "prose_characters"
    return measured.select(
        "page_id",
        pl.col("article_revision_id").alias("revision_id"),
        pl.col(field).alias("count"),
        pl.lit(dt.datetime.now(dt.UTC)).alias("checked_at"),
    ).cast(pl.Schema(_SAMPLE_SCHEMA))
