"""Project saved base tables into local directory filters."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from functools import lru_cache
from typing import TYPE_CHECKING

import polars as pl
from opencc import OpenCC

from data.articles.query_index import SCHEMAS, RelationChanges
from shared.article_query import (
    MAX_CATEGORY_DEPTH,
    PROJECTS,
    RELATION_LIMITS,
    key_parts,
)
from shared.project_base import category_names, template_names

if TYPE_CHECKING:
    from collections.abc import Iterator
    from datetime import datetime

    from data.articles.query_index import Partition, QueryIndex
    from shared.project_base import ProjectBase


_CATEGORY = 14
_LOGGER = logging.getLogger(__name__)


def _key(namespace: str, title: str) -> pl.Expr:
    return pl.concat_str(namespace, title, separator=":")


def _subject_rows(base: ProjectBase, site: str) -> pl.DataFrame:
    """Select current, public directory entries in the owning project.

    Returns:
        Article and talk identities with current head dependencies.
    """
    return base.members.filter(
        (pl.col("membership_project") == PROJECTS[site])
        & (pl.col("page_namespace") == 0)
        & (pl.col("page_is_redirect") == 0)
    )


def _subjects(members: pl.DataFrame) -> pl.DataFrame:
    return members.select(
        pl.col("page_id").alias("article_id"),
        "page_id",
        pl.col("talk_page_id").alias("talk_id"),
        pl.col("page_title").alias("title"),
        pl.lit(value=True).alias("known"),
    )


def _counterparts(
    members: pl.DataFrame,
    subjects: pl.DataFrame,
    links: pl.DataFrame,
) -> pl.DataFrame:
    """Resolve cross-wiki identities without conflating local page IDs.

    Returns:
        Distinct absent, unresolved and observed foreign subjects.
    """
    return (
        subjects
        .select(pl.col("page_id").alias("article_id"), "qid")
        .join(
            links.select(
                pl.col("page_id").alias("article_id"),
                pl.col("title").str.replace_all(" ", "_", literal=True),
                pl.lit(value=True).alias("linked"),
            ),
            on="article_id",
            how="left",
            validate="1:1",
        )
        .join(
            members
            .select(
                "qid",
                "page_id",
                pl.col("talk_page_id").alias("talk_id"),
                "page_title",
            )
            .drop_nulls("qid")
            .filter(pl.col("qid").is_unique()),
            on="qid",
            how="left",
            validate="m:1",
        )
        .select(
            "article_id",
            "page_id",
            "talk_id",
            pl.coalesce("page_title", "title").alias("title"),
            (
                pl.col("linked").is_not_null()
                | pl.col("page_id").is_not_null()
                | pl.col("qid").is_null()
            ).alias("known"),
        )
    )


def _public_heads(members: pl.DataFrame) -> pl.DataFrame:
    """Require visible text for both new and reused page relationships.

    Returns:
        A dependency for each current public article or talk page.
    """
    return pl.concat([
        members.filter(
            pl.col(identity).is_not_null()
            & ((pl.col(f"{prefix}_deleted") & 1) == 0)
        ).select(
            pl.col(identity).alias("page_id"),
            pl.col(f"{prefix}_revision").alias("revision"),
            pl.col("talk_revision").alias("assessment_revision"),
            pl.concat_str(pl.lit(namespace), "page_title").alias("key"),
            pl.col(f"{prefix}_touched").alias("touched"),
        )
        for prefix, identity, namespace in (
            ("page", "page_id", "0:"),
            ("talk", "talk_page_id", "1:"),
        )
    ])


def _pages(
    members: pl.DataFrame,
    previous: pl.DataFrame,
    markers: pl.DataFrame,
    stamp: datetime,
) -> pl.DataFrame:
    """Invalidate changed heads and schedule their next refresh first.

    Returns:
        Public page IDs with revision, link and reconciliation clocks.
    """
    pages = _public_heads(members).join(
        previous.select(
            "page_id",
            "revision",
            "assessment_revision",
            "key",
            "touched",
            "checked_at",
            "changed",
            "retry_size",
        ),
        on=["page_id", "revision", "assessment_revision", "key", "touched"],
        how="left",
        nulls_equal=True,
    )
    heads = markers.select(
        "page_id",
        pl.col("target_id").alias("revision"),
        "key",
    )
    refreshed = pages.join(
        heads, on=["page_id", "revision", "key"], how="semi"
    ).with_columns(
        pl.lit(stamp).alias("checked_at"),
        pl.lit(value=False).alias("changed"),
    )
    unchanged = pages.join(
        refreshed.select("page_id"), on="page_id", how="anti"
    ).with_columns(
        pl.col("changed").fill_null(
            pl.col("page_id").is_in(previous["page_id"].implode())
        ),
    )
    return pl.concat([refreshed, unchanged]).select(*SCHEMAS["plan"])


def _coverage(pages: pl.DataFrame, kind: str, depth: int = 0) -> pl.DataFrame:
    return pages.select(
        "page_id",
        pl.lit(kind).alias("kind"),
        pl.lit(depth, dtype=pl.UInt8).alias("depth"),
    )


@lru_cache(maxsize=2)
def _converter(direction: str) -> OpenCC:
    return OpenCC(direction)


def _variants(
    site: str, titles: pl.DataFrame, prior: pl.DataFrame
) -> pl.DataFrame:
    """Extend verified Chinese script mappings for new title evidence.

    Returns:
        Candidates whose literal title is known to be absent.
    """
    if site != "zh":
        return prior
    known = titles.filter(pl.col("page_id").is_not_null()).select("key")
    missing = titles.filter(pl.col("page_id").is_null()).select("key")
    pairs = []
    for original in missing["key"]:
        namespace, text = key_parts(original)
        pairs.extend(
            (original, f"{namespace}:{converted}")
            for direction in ("t2s", "s2t")
            if (converted := _converter(direction).convert(text)) != text
        )
    new = pl.DataFrame(pairs, schema=SCHEMAS["variants"], orient="row").join(
        known, left_on="target", right_on="key", how="semi"
    )
    return (
        prior
        .join(known, on="key", how="anti")
        .join(missing, left_on="target", right_on="key", how="anti")
        .vstack(new)
        .unique()
    )


@dataclass(slots=True)
class _Batch:
    """Merge a Replica slice with previous observations."""

    site: str
    base: ProjectBase
    current: QueryIndex | None
    rows: pl.DataFrame
    pages: pl.DataFrame
    retained: pl.DataFrame
    partial: frozenset[str]

    def prior(self, name: str) -> pl.DataFrame:
        """Return the typed partition or an empty initial table."""
        if self.current is None:
            return pl.DataFrame(schema=SCHEMAS[name])
        return self.current.read(self.site, name)

    def selected(self, kind: str) -> pl.DataFrame:
        """Return one kind of newly observed relations."""
        return self.rows.filter(pl.col("kind") == kind)

    def complete(self, kind: str) -> bool:
        """Return whether the branch is complete."""
        return kind not in self.partial

    def merge(self, name: str, rows: pl.DataFrame) -> pl.DataFrame:
        """Retain reusable evidence and replace the collected subset.

        Returns:
            Observations merged on the active unmodified source IDs.
        """
        return (
            self
            .prior(name)
            .join(self.retained, on="page_id", how="semi")
            .vstack(rows)
        )


def _batch(
    site: str,
    base: ProjectBase,
    members: pl.DataFrame,
    current: QueryIndex | None,
) -> _Batch:
    stamp = base.observed_at
    previous = (
        current.read(site, "plan")
        if current
        else pl.DataFrame(schema=SCHEMAS["plan"])
    )
    rows = base.relationships.with_columns(
        _key("namespace", "title").alias("key")
    )
    markers = rows.filter(pl.col("kind") == "head")
    pages = _pages(members, previous, markers, stamp)
    allowed = pl.concat([
        pages.filter(pl.col("checked_at") == stamp).select("page_id"),
        markers.filter(pl.col("namespace") == _CATEGORY).select("page_id"),
    ])
    active = rows.filter(
        (pl.col("kind") == "projects")
        | pl.col("page_id").is_in(allowed["page_id"].implode())
    )
    retained = pages.filter(pl.col("checked_at") < stamp).select("page_id")
    partial = frozenset(
        kind
        for kind, count in rows.group_by("kind").len().iter_rows()
        if count > RELATION_LIMITS[kind]
    )
    refreshed = pages.filter(pl.col("checked_at") == stamp).height
    pages = pages.with_columns(
        pl
        .when(pl.col("checked_at") == stamp)
        .then(pl.lit(refreshed // 2 if partial else 0, dtype=pl.UInt16))
        .otherwise(pl.col("retry_size"))
        .alias("retry_size")
    )
    _LOGGER.info(
        "%s relationships: %d active, %d reused, %d checked, "
        "%d pending, truncated branches %s.",
        site,
        pages.height,
        retained.height,
        refreshed,
        pages.height - retained.height - refreshed,
        sorted(partial),
    )
    return _Batch(site, base, current, active, pages, retained, partial)


def _assessment(batch: _Batch, members: pl.DataFrame) -> pl.DataFrame:
    """Take configured assessment labels from complete project rows.

    Returns:
        The directory's current grades joined with other project facts.
    """
    official = batch.base.members.join(
        members.select("page_id"), on="page_id", how="semi"
    ).select(
        "page_id",
        pl.col("membership_project").alias("project"),
        pl.col("pa_class").alias("grade"),
        pl.col("pa_importance").alias("importance"),
    )
    extras = batch.merge(
        "assessment",
        batch.selected("assessment").select(
            "page_id", pl.col("title").alias("project"), "grade", "importance"
        ),
    ).filter(~pl.col("project").is_in(official["project"].unique().implode()))
    return official.vstack(extras)


def _titles(batch: _Batch) -> pl.DataFrame:
    """Combine explicit target lookups and public source titles.

    Returns:
        A bounded delta of known titles, redirects and missing pages.
    """
    observed = batch.rows.filter(
        pl.col("kind").is_in(["backlink", "alias", "tl", "cat", "link"])
    ).select(
        "key",
        pl.col("target_id").alias("page_id"),
        _key("redirect_ns", "redirect_title").alias("redirect"),
    )
    subjects = batch.pages.select(
        "key", "page_id", pl.lit(None, dtype=pl.String).alias("redirect")
    )
    templates = batch.base.aliases.select(
        pl.concat_str(pl.lit("10:"), "alias").alias("key"),
        pl.col("alias_id").alias("page_id"),
        pl
        .when(pl.col("alias") != pl.col("canonical"))
        .then(pl.concat_str(pl.lit("10:"), "canonical"))
        .alias("redirect"),
    )
    return pl.concat([observed, subjects, templates]).unique(
        "key", keep="last", maintain_order=True
    )


def _category_rows(batch: _Batch) -> pl.DataFrame:
    """Refresh configured categories every pass for the entire cohort.

    Returns:
        Direct links for active main and talk pages.
    """
    direct = batch.merge(
        "cat",
        batch
        .selected("cat")
        .join(batch.pages.select("page_id"), on="page_id", how="semi")
        .select("page_id", "key", pl.lit(0, dtype=pl.UInt8).alias("depth")),
    )
    central = batch.base.categories.join(
        batch.pages.select("page_id"), on="page_id", how="semi"
    ).select(
        "page_id",
        pl.concat_str(pl.lit("14:"), "name").alias("key"),
        pl.lit(0, dtype=pl.UInt8).alias("depth"),
    )
    names = [f"14:{name}" for name in category_names(f"{batch.site}wiki")]
    return direct.filter(~pl.col("key").is_in(names)).vstack(central).unique()


def _parents(
    batch: _Batch, direct: pl.DataFrame
) -> tuple[pl.DataFrame, pl.DataFrame, pl.DataFrame]:
    """Track only reachable ancestor categories and their last check.

    Returns:
        Active category IDs, parent edges and dependency markers.
    """
    current = batch.selected("head").filter(pl.col("namespace") == _CATEGORY)
    observed = batch.selected("cat").select(
        "key", pl.col("target_id").alias("page_id")
    )
    ids = (
        batch.prior("category_ids").vstack(observed).unique("key", keep="last")
    )
    fresh = current.select("page_id", pl.col("key").alias("child"))
    parents = (
        batch
        .prior("parents")
        .join(fresh, on="child", how="anti")
        .vstack(
            batch
            .selected("cat")
            .join(fresh, on="page_id")
            .select("child", "key")
        )
        .unique()
    )
    active = direct.select("key").unique()
    for _ in range(MAX_CATEGORY_DEPTH):
        new = (
            parents
            .join(active, left_on="child", right_on="key", how="semi")
            .select("key")
            .unique()
            .join(active, on="key", how="anti")
        )
        if new.is_empty():
            break
        active = active.vstack(new)
    parents = parents.join(
        active, left_on="child", right_on="key", how="semi"
    ).join(active, on="key", how="semi")
    ids = ids.join(active, on="key", how="semi")
    checked = current.select(
        "page_id",
        pl.col("target_id").alias("revision"),
        pl.lit(None, dtype=pl.Int64).alias("assessment_revision"),
        pl.lit(None, dtype=pl.Datetime("us", "UTC")).alias("touched"),
        "key",
        pl.lit(
            batch.base.observed_at if batch.complete("cat") else None,
            dtype=pl.Datetime("us", "UTC"),
        ).alias("checked_at"),
        pl.lit(value=False).alias("changed"),
        pl.lit(0, dtype=pl.UInt16).alias("retry_size"),
    )
    plan = (
        ids
        .drop_nulls("page_id")
        .join(
            batch.prior("plan").vstack(checked).unique("page_id", keep="last"),
            on=["key", "page_id"],
            how="left",
        )
        .with_columns(pl.col("changed").fill_null(value=False))
        .select(*SCHEMAS["plan"])
    )
    return ids, parents, plan


def _category_coverage(
    covered: pl.DataFrame,
    direct: pl.DataFrame,
    parents: pl.DataFrame,
    plan: pl.DataFrame,
) -> pl.DataFrame:
    """Propagate incomplete observations through the category graph.

    Returns:
        Maximum fully observed category depth per source page.
    """
    result = _coverage(covered, "cat", MAX_CATEGORY_DEPTH)
    incomplete = plan.filter(pl.col("checked_at").is_null()).select("key")
    for depth in range(MAX_CATEGORY_DEPTH):
        if incomplete.is_empty():
            break
        missing = direct.join(incomplete, on="key", how="semi")
        result = result.with_columns(
            pl
            .when(pl.col("page_id").is_in(missing["page_id"].implode()))
            .then(pl.min_horizontal("depth", pl.lit(depth, dtype=pl.UInt8)))
            .otherwise(pl.col("depth"))
            .alias("depth")
        )
        incomplete = (
            parents
            .join(incomplete, on="key", how="semi")
            .select(pl.col("child").alias("key"))
            .unique()
        )
    return result


def _relations(batch: _Batch) -> Iterator[Partition]:
    current = batch.pages.filter(
        pl.col("checked_at") == batch.base.observed_at
    )
    coverage = [
        batch.prior("coverage").join(batch.retained, on="page_id", how="semi")
    ]
    retained_categories = (
        coverage[0].filter(pl.col("kind") == "cat").select("page_id")
    )
    coverage[0] = coverage[0].filter(pl.col("kind") != "cat")
    for name in ("assessment", "link", "tl", "backlink"):
        if batch.complete(name):
            depth = int(name == "backlink" and batch.complete("alias"))
            coverage.append(_coverage(current, name, depth))
        if name == "assessment":
            continue
        fresh = batch.selected(name).select("page_id", "key")
        if name == "backlink":
            fresh = pl.concat([
                fresh.with_columns(pl.lit(value=False).alias("via_redirect")),
                batch.selected("alias").select(
                    "page_id", "key", pl.lit(value=True).alias("via_redirect")
                ),
            ]).unique()
        replaced = ()
        if name == "tl":
            replaced = tuple(
                f"10:{key}" for key in template_names(f"{batch.site}wiki")
            )
            central = batch.base.templates.join(
                batch.pages, on="page_id", how="semi"
            ).select(
                "page_id", pl.concat_str(pl.lit("10:"), "name").alias("key")
            )
            fresh = fresh.filter(~pl.col("key").is_in(replaced)).vstack(
                central
            )
        yield (
            batch.site,
            name,
            RelationChanges(fresh, batch.retained, replaced),
        )
    categories = _category_rows(batch)
    ids, parents, plan = _parents(batch, categories)
    if batch.complete("cat"):
        retained_categories = retained_categories.vstack(
            current.select("page_id")
        )
    coverage.append(
        _category_coverage(retained_categories, categories, parents, plan)
    )
    yield batch.site, "cat", categories
    yield batch.site, "parents", parents
    yield batch.site, "category_ids", ids
    yield batch.site, "plan", batch.pages.vstack(plan)
    yield batch.site, "coverage", pl.concat(coverage)
    titles = _titles(batch)
    retained = pl.concat([
        categories.select("key"),
        parents.select("key"),
    ]).unique()
    yield batch.site, "titles", RelationChanges(titles, retained)
    yield (
        batch.site,
        "variants",
        _variants(batch.site, titles, batch.prior("variants")),
    )


def partitions(
    bases: dict[str, ProjectBase],
    links: dict[str, pl.DataFrame],
    current: QueryIndex | None,
) -> Iterator[Partition]:
    """Derive query partitions from current SQL results and saved state.

    Yields:
        Tables for one atomic generation serving both directories.

    Raises:
        ValueError: A directory or project list is incomplete.
    """
    members = {site: _subject_rows(base, site) for site, base in bases.items()}
    for site, base in bases.items():
        batch = _batch(site, base, members[site], current)
        other = "zh" if site == "en" else "en"
        projects = (
            batch
            .selected("projects")
            .select(pl.col("title").alias("project"))
            .drop_nulls()
            .unique()
        )
        if (
            members[site].is_empty()
            or projects.is_empty()
            or not batch.complete("projects")
        ):
            message = f"Incomplete directory relationships for {site}wiki."
            raise ValueError(message)
        yield site, "subjects", _subjects(members[site])
        yield (
            site,
            "counterparts",
            _counterparts(members[site], members[other], links[other]),
        )
        yield site, "projects", projects
        wiki = f"{site}wiki"
        yield (
            site,
            "complete_keys",
            pl.DataFrame(
                [
                    *(("cat", f"14:{key}") for key in category_names(wiki)),
                    *(("tl", f"10:{key}") for key in template_names(wiki)),
                ],
                schema=SCHEMAS["complete_keys"],
                orient="row",
            ),
        )
        yield site, "assessment", _assessment(batch, members[site])
        yield from _relations(batch)
