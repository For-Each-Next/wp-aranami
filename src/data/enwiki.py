"""Retain English sources and revision-keyed review facts."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import datetime as dt
    from collections.abc import Iterator


import polars as pl

from data import project_base, project_data
from data.reports import ReportBundle
from shared.project_base import REVIEW_CATEGORIES, select_members
from shared.support.cache import ParquetCache

_PREVIEW = ContextVar("english_source_preview", default=False)


@contextmanager
def source_scope(*, dry: bool = False) -> Iterator[None]:
    """Isolate preview facts from production source and parsed stores.

    Yields:
        Control with the caller's storage mode selected.
    """
    token = _PREVIEW.set(dry)
    try:
        yield
    finally:
        _PREVIEW.reset(token)


def data_path(relative: str) -> Path:
    """Locate English evidence in production or isolated preview data.

    Returns:
        A path beneath the selected runtime data owner.
    """
    return runtime_path() / "data" / relative


def read(cache: ParquetCache, path: Path) -> pl.DataFrame:
    """Reuse production facts for previews without writing them.

    Returns:
        The preview observation, or a production baseline if absent.
    """
    if _PREVIEW.get() and not path.exists():
        path = Path.cwd() / path.relative_to(Path.cwd() / "dry-run")
    try:
        return cache.read_required(path)
    except FileNotFoundError:
        return pl.DataFrame(schema=cache.schema)


REVIEW_SCHEMA = {
    "page_id": pl.Int64,
    "talk_page_id": pl.Int64,
    "oldid": pl.Int64,
    "en_reviews": pl.String,
    "aliases": pl.String,
    "review_date": pl.Date,
    "source": pl.String,
}
REVIEWS = ParquetCache(
    schema=REVIEW_SCHEMA,
    contract="enwiki-reviews:1",
    max_rows=100_000,
    max_bytes=64 * 1024 * 1024,
)


def review_path(*, runtime: Path | None = None) -> Path:
    """Locate parsed active-nomination dates and revision evidence.

    Returns:
        The parsed review metadata Parquet path.
    """
    return (runtime or runtime_path()) / "data/parsed/enwiki-reviews.parquet"


def _validate_reviews(rows: pl.DataFrame) -> None:
    """Check one nomination source and parser per English article.

    Raises:
        ValueError: An observation has inconsistent source identity.
    """
    if (
        rows.schema != pl.Schema(REVIEW_SCHEMA)
        or rows["page_id"].n_unique() != rows.height
        or rows.filter(
            pl.any_horizontal(
                pl.col(
                    "page_id", "talk_page_id", "oldid", "en_reviews", "aliases"
                ).is_null()
            )
            | pl.any_horizontal(
                pl.col("page_id", "talk_page_id", "oldid") <= 0
            )
            | ~pl.col("aliases").str.contains(r"^[0-9a-f]{64}$")
            | ~pl.col("en_reviews").str.contains(
                r"(?:^|,)(?:FAC|FLC|GAN)(?:,|$)"
            )
            | ~pl.col("source").str.contains(
                r"^Wikipedia:Featured (?:article|list) candidates/.+"
            )
        ).height
    ):
        message = "Invalid English nomination observations."
        raise ValueError(message)


def read_reviews() -> pl.DataFrame:
    """Read validated English nomination evidence.

    Returns:
        One observation per article, or typed absence on first use.
    """
    rows = read(REVIEWS, review_path())
    _validate_reviews(rows)
    return rows


def save_reviews(rows: pl.DataFrame) -> None:
    """Publish complete validated English nomination evidence."""
    _validate_reviews(rows)
    REVIEWS.write(review_path(), rows)


def current_snapshot(
    runtime: Path, through: dt.date, *, cycle: dt.datetime | None = None
) -> ReportBundle | None:
    """Select the English cohort and its source clock together.

    A scheduled pass requires the exact published cycle. A reader can
    serve the last complete daily capture before the first live cycle.

    Returns:
        Named directory inputs with normalized revision identifiers.
    """
    selected = project_base.project_members(
        "enwiki", "Video games", runtime=runtime, cycle=cycle
    )
    if selected is None or selected[0].date() > through:
        if cycle is not None:
            return None
        return project_data.latest_snapshot(
            "enwiki", "Video games", through, runtime=runtime
        )
    observed_at, rows = selected
    tables = {"members": _directory_members(rows)}
    if cycle is not None:
        tables["categories"] = project_base.table(
            "enwiki", "categories", runtime=runtime, cycle=cycle
        )
    return ReportBundle(
        path=project_base.selector_path("enwiki", runtime=runtime),
        manifest={"calculated_at": observed_at.isoformat()},
        tables=tables,
        wikitext="",
    )


def _directory_members(rows: pl.DataFrame) -> pl.DataFrame:
    """Normalize the two public revision identities for directory reads.

    Returns:
        Members retaining all observed source columns.
    """
    return rows.rename({
        "page_revision": "rev_id",
        "talk_revision": "talk_page_rev",
    })


def key_pages(members: pl.DataFrame, categories: pl.DataFrame) -> pl.DataFrame:
    """Select English key articles and active nominations together.

    Returns:
        English page properties, stable IDs, reviews and assessments.
    """
    reviews = (
        categories
        .filter(
            pl.col("page_namespace") == 1,
            pl.col("name").is_in(list(REVIEW_CATEGORIES)),
        )
        .select(
            pl.col("article_page_id").alias("page_id"),
            pl.col("name").replace_strict(REVIEW_CATEGORIES).alias("kind"),
        )
        .group_by("page_id")
        .agg(pl.col("kind").unique().sort().str.join(",").alias("en_reviews"))
    )
    return (
        members
        .filter(
            pl.col("page_namespace") == 0,
            pl.col("page_is_redirect") == 0,
            pl.col("qid").str.contains(r"^Q[1-9][0-9]*$"),
        )
        .join(reviews, on="page_id", how="left", validate="1:1")
        .filter(
            pl.col("pa_importance").is_in(["Top", "High"])
            | pl.col("pa_class").is_in(["FA", "FL", "GA"])
            | pl.col("en_reviews").is_not_null()
        )
        .select(
            "page_id",
            pl.col("page_title").alias("en_title"),
            "qid",
            "en_defaultsort",
            "en_displaytitle",
            pl.col("pa_class").alias("en_class"),
            pl.col("pa_importance").alias("en_importance"),
            "en_reviews",
        )
    )


def comparison_inputs(
    observed_at: dt.datetime, snapshot: pl.DataFrame
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Bind daily identities and page properties to their source clock.

    Returns:
        Key articles and exact talk heads including visibility flags.

    Raises:
        ValueError: The daily source no longer matches its snapshot.
    """
    base = project_base.read("enwiki", cycle=observed_at, daily=True)
    message = "The daily English project inputs differ from their capture."
    if base is None or base.observed_at != observed_at:
        raise ValueError(message)
    members = _directory_members(
        select_members(base.members, "enwiki", "Video games")
    )
    keys = (
        "page_id",
        "rev_id",
        "talk_page_id",
        "talk_page_rev",
        "pa_class",
        "pa_importance",
    )
    if (
        not members
        .select(*keys)
        .sort("page_id")
        .equals(snapshot.select(*keys).sort("page_id"))
    ):
        raise ValueError(message)
    return key_pages(members, base.categories), members


def runtime_path() -> Path:
    """Locate the English daily and live projection root.

    Returns:
        The current production or isolated preview runtime directory.
    """
    return Path.cwd() / "dry-run" if _PREVIEW.get() else Path.cwd()
