"""Prepare bounded relation and title indexes for the Article List."""

from __future__ import annotations

import datetime as dt
from functools import lru_cache
from itertools import batched
from typing import TYPE_CHECKING

import polars as pl
from opencc import OpenCC

from data.articles.query_index import (
    MAX_EDGE_ROWS,
    MAX_TITLE_ROWS,
    SCHEMAS,
    LiveQueryIndex,
)
from shared.article_query import (
    ASSESSMENT_PREDICATES,
    MAX_CATEGORY_DEPTH,
    PAGE_PREDICATES,
    key_parts,
    predicate_site,
    title_key,
    values,
    wiki_predicates,
)
from shared.config import ARTICLE_GRADE_CATEGORIES
from shared.sources.quarry import article_query as replica
from shared.sources.quarry.enwp import chinese_sitelinks, english_sitelinks

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    from shared.article_query import Expression, Predicate

REDIRECT_DEPTH = 8
_REDIRECT_ROWS = 80_000
_ANCESTOR_ROWS = 150_000
_VARIANT_TITLES = 45_000
_SITELINK_BATCH = 1000
_EN_CATEGORY = "14:B-Class_video_game_articles"


@lru_cache(maxsize=2)
def _converter(direction: str) -> OpenCC:
    """Reuse the worker's two Chinese script dictionaries.

    Returns:
        The converter for the selected direction.
    """
    return OpenCC(direction)


def script_alternatives(key: str) -> tuple[str, ...]:
    """Generate Chinese script alternatives for an exact title.

    Returns:
        Unique candidates in the same namespace as the input.
    """
    namespace, title = key_parts(key)
    return tuple(
        dict.fromkeys(
            f"{namespace}:{converted}"
            for direction in ("t2s", "s2t")
            if (converted := _converter(direction).convert(title)) != title
        ),
    )


def title_facts(wiki: str, keys: Iterable[str]) -> pl.DataFrame:
    """Read exact titles and follow their local redirect chains.

    Returns:
        Title facts for the submitted keys and reached destinations.
    """
    frame = replica.titles(wiki, keys)
    frontier = frame
    for _ in range(REDIRECT_DEPTH):
        unseen = (
            frontier
            .select(pl.col("redirect").alias("key"))
            .drop_nulls()
            .unique()
            .join(frame.select("key"), on="key", how="anti")
        )
        if unseen.is_empty() or frame.height + unseen.height > MAX_TITLE_ROWS:
            break
        frontier = replica.titles(wiki, unseen["key"])
        frame = pl.concat([frame, frontier])
    return frame


def _canonical_pages(titles: pl.DataFrame) -> pl.DataFrame:
    """Find main-page identities through complete redirect chains.

    Returns:
        Original title keys mapped to observed final subject IDs.
    """
    current = titles.select(
        pl.col("key").alias("original"),
        "key",
        "page_id",
        "redirect",
    )
    resolved = []
    for _ in range(REDIRECT_DEPTH + 1):
        resolved.append(
            current.filter(
                pl.col("redirect").is_null()
                & pl.col("page_id").is_not_null()
                & pl.col("key").str.starts_with("0:"),
            ).select("original", "page_id"),
        )
        current = (
            current
            .filter(pl.col("redirect").is_not_null())
            .select(
                "original",
                pl.col("redirect").alias("key"),
            )
            .join(titles, on="key", how="inner", validate="m:1")
        )
        if current.is_empty():
            break
    return pl.concat(resolved)


def subjects(
    ids: list[int],
    *,
    include_counterpart: bool = True,
    subject_site: str = "zh",
) -> dict[str, pl.DataFrame]:
    """Join a directory's subjects to their cross-wiki counterparts.

    Args:
        ids: Current article identities on the subject wiki.
        include_counterpart: Resolve the other wiki's counterpart pages.
        subject_site: The wiki that owns the candidate IDs.

    Returns:
        Site-specific subject and talk identities, including absence.

    Raises:
        ValueError: The observed subject scope is empty.
    """
    wiki = f"{subject_site}wiki"
    primary = (
        replica
        .subject_pages(wiki, ids)
        .with_columns(
            pl.col("page_id").alias("article_id"),
            pl.lit(value=True).alias("known"),
        )
        .select(*SCHEMAS["subjects"])
    )
    if primary.is_empty():
        message = "The Article List query requires observed subjects."
        raise ValueError(message)
    if not include_counterpart:
        return {subject_site: primary}
    counterpart_site, target_column, read_links = (
        ("zh", "zh_title", chinese_sitelinks)
        if subject_site == "en"
        else ("en", "english_title", english_sitelinks)
    )
    counterpart_wiki = f"{counterpart_site}wiki"
    sitelinks = pl.concat([
        read_links(list(batch))
        for batch in batched(
            primary["article_id"], _SITELINK_BATCH, strict=False
        )
    ]).select(
        pl.col("page_id").alias("article_id"),
        pl.concat_str(
            pl.lit("0:"),
            pl.col(target_column).str.replace_all(" ", "_", literal=True),
        ).alias("original"),
    )
    targets = title_facts(counterpart_wiki, sitelinks["original"].unique())
    canonical = _canonical_pages(targets)
    counterparts = replica.subject_pages(
        counterpart_wiki, canonical["page_id"].unique()
    )
    return {
        subject_site: primary,
        counterpart_site: primary
        .select("article_id")
        .join(sitelinks, on="article_id", how="left", validate="1:1")
        .join(canonical, on="original", how="left", validate="m:1")
        .join(counterparts, on="page_id", how="left", validate="m:1")
        .with_columns(
            (
                pl.col("original").is_null() | pl.col("title").is_not_null()
            ).alias("known"),
        )
        .select(*SCHEMAS["subjects"]),
    }


def _coverage(ids: Iterable[int], kind: str, depth: int = 0) -> pl.DataFrame:
    """Record the evidence from a scoped relationship read.

    Returns:
        The pages covered at the supplied kind and depth.
    """
    return pl.DataFrame(
        {"page_id": list(ids)},
        schema={"page_id": pl.Int64},
    ).with_columns(
        pl.lit(kind).alias("kind"),
        pl.lit(depth, dtype=pl.UInt8).alias("depth"),
    )


def _category_paths(
    wiki: str,
    ids: list[int],
    depth_limit: int = MAX_CATEGORY_DEPTH,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Walk parent categories upward from the scoped members.

    Returns:
        Each member's minimum discovered distance and coverage depth.
    """
    frontier, complete = replica.edges(wiki, "cat", ids, MAX_EDGE_ROWS)
    found = frontier.with_columns(pl.lit(0, dtype=pl.UInt8).alias("depth"))
    deepest = 0
    for depth in range(1, depth_limit + 1):
        if frontier.is_empty():
            deepest = depth_limit
            break
        categories = replica.titles(wiki, frontier["key"].unique()).drop_nulls(
            "page_id",
        )
        parent_ids = categories["page_id"].to_list()
        parents, covered = replica.edges(
            wiki,
            "cat",
            parent_ids,
            _ANCESTOR_ROWS,
        )
        if len(parent_ids) != len(covered):
            break
        parents = parents.join(
            categories.select("key", "page_id").rename({"key": "child"}),
            on="page_id",
            how="inner",
        ).select("child", "key")
        leaves = frontier.rename({"key": "child"})
        # Bound the join before materializing broad category paths.
        fanout = (
            leaves
            .group_by("child")
            .len(name="leaves")
            .join(parents.group_by("child").len(name="parents"), on="child")
            .select((pl.col("leaves").cast(pl.Int64) * "parents").sum())
            .item()
        )
        if fanout > MAX_EDGE_ROWS - found.height:
            break
        frontier = (
            leaves
            .join(parents, on="child")
            .select("page_id", "key")
            .unique()
            .join(
                found.select("page_id", "key"),
                on=["page_id", "key"],
                how="anti",
            )
        )
        found = found.vstack(
            frontier.with_columns(
                pl.lit(depth, dtype=pl.UInt8).alias("depth"),
            ),
        )
        deepest = depth
    return found, _coverage(complete, "cat", deepest)


def _scope_keys(scope: pl.DataFrame) -> pl.DataFrame:
    """Find exact targets for incoming links.

    Returns:
        The scope's unique subject and discussion IDs and titles.
    """
    frames = [
        scope
        .select(
            pl.col(column).alias("page_id"),
            pl.concat_str(pl.lit(prefix), "title").alias("target"),
        )
        .drop_nulls()
        .unique()
        for prefix, column in (("0:", "page_id"), ("1:", "talk_id"))
    ]
    return pl.concat(frames)


def _alias_targets(
    wiki: str,
    direct: pl.DataFrame,
) -> tuple[pl.DataFrame, set[int]]:
    """Follow reverse redirects with bounded, cycle-safe traversal.

    Returns:
        Alias targets and subject IDs with incomplete alias coverage.
    """
    seen = direct
    frontier = direct
    incomplete: set[int] = set()
    for _ in range(REDIRECT_DEPTH):
        keys = frontier["target"].unique()
        edges, complete = replica.incoming_redirects(
            wiki,
            keys,
            _REDIRECT_ROWS,
        )
        if len(keys) != len(complete):
            incomplete.update(
                frontier.filter(~pl.col("target").is_in(list(complete)))[
                    "page_id"
                ],
            )
        frontier = (
            frontier
            .join(edges, on="target")
            .select("page_id", pl.col("key").alias("target"))
            .unique()
            .join(seen, on=["page_id", "target"], how="anti")
        )
        if frontier.is_empty():
            break
        seen = seen.vstack(frontier)
    else:
        incomplete.update(frontier["page_id"])
    return seen.join(direct, on=["page_id", "target"], how="anti"), incomplete


def _incoming(
    wiki: str,
    scope: pl.DataFrame,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Read literal and redirect-target backlinks.

    Returns:
        Incoming relationships and their independent coverage.
    """
    targets = _scope_keys(scope)
    direct, complete = replica.backlinks(
        wiki,
        targets["target"],
        MAX_EDGE_ROWS,
    )
    direct_ids = set(
        targets.filter(pl.col("target").is_in(list(complete)))["page_id"],
    )
    aliases, incomplete = _alias_targets(wiki, targets)
    redirected, alias_complete = replica.backlinks(
        wiki,
        aliases["target"],
        MAX_EDGE_ROWS - direct.height,
    )
    incomplete.update(
        aliases.filter(~pl.col("target").is_in(list(alias_complete)))[
            "page_id"
        ],
    )
    edges = pl.concat([
        relation.join(names, on="target").select(
            "page_id",
            "key",
            pl.lit(via).alias("via_redirect"),
        )
        for relation, names, via in (
            (direct, targets, False),
            (redirected, aliases, True),
        )
    ]).unique()
    followed = direct_ids - incomplete
    return edges, pl.concat([
        _coverage(direct_ids - followed, "backlink"),
        _coverage(followed, "backlink", 1),
    ])


def _variants(
    wiki: str,
    facts: pl.DataFrame,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Verify generated Chinese aliases using exact replica titles.

    Returns:
        The extended title facts and aliases with absent exact titles.
    """
    if wiki != "zhwiki":
        return facts, pl.DataFrame(schema=SCHEMAS["variants"])
    known = facts.filter(pl.col("page_id").is_not_null())["key"]
    pairs = [
        (alias, title)
        for title in known.head(_VARIANT_TITLES)
        for alias in script_alternatives(title)
    ]
    variants = pl.DataFrame(pairs, schema=SCHEMAS["variants"], orient="row")
    new = (
        variants
        .select("key")
        .unique()
        .join(
            facts.select("key"),
            on="key",
            how="anti",
        )
    )
    extra = replica.titles(wiki, new["key"])
    facts = facts.vstack(extra)
    variants = variants.join(
        facts.filter(pl.col("page_id").is_null()).select("key"),
        on="key",
        how="semi",
    ).unique()
    return facts, variants


def partitions(
    scopes: dict[str, pl.DataFrame],
) -> Iterator[tuple[str, str, pl.DataFrame]]:
    """Prepare typed query tables by site.

    Yields:
        Complete named partitions for an atomic cache publish.
    """
    for site, scope in scopes.items():
        wiki = f"{site}wiki"
        subjects_only = scope["page_id"].drop_nulls().unique().sort().to_list()
        ids = sorted(set(subjects_only).union(scope["talk_id"].drop_nulls()))
        yield site, "subjects", scope
        yield site, "projects", replica.project_names(wiki)
        assessed, complete = replica.assessments(
            wiki,
            subjects_only,
            MAX_EDGE_ROWS,
        )
        yield site, "assessment", assessed
        coverage = [_coverage(complete, "assessment")]
        keys = dict.fromkeys(
            [f"14:{name}" for name in ARTICLE_GRADE_CATEGORIES]
            if site == "zh"
            else [_EN_CATEGORY],
        )
        keys.update(dict.fromkeys(_scope_keys(scope)["target"]))
        categories, observed = _category_paths(wiki, ids)
        yield site, "cat", categories
        keys.update(dict.fromkeys(categories["key"].unique()))
        coverage.append(observed)
        for kind in ("tl", "link"):
            edges, complete = replica.edges(wiki, kind, ids, MAX_EDGE_ROWS)
            yield site, kind, edges
            keys.update(dict.fromkeys(edges["key"].unique()))
            coverage.append(_coverage(complete, kind))
        incoming, observed = _incoming(wiki, scope)
        yield site, "backlink", incoming
        keys.update(dict.fromkeys(incoming["key"].unique()))
        coverage.append(observed)
        yield site, "coverage", pl.concat(coverage)
        facts = title_facts(wiki, list(keys)[:MAX_TITLE_ROWS])
        facts, variants = _variants(wiki, facts)
        yield site, "titles", facts
        yield site, "variants", variants


def _requested_relations(
    wiki: str,
    scope: pl.DataFrame,
    names: set[str],
    depth: int,
) -> dict[str, pl.DataFrame]:
    """Read the relationships used in one expression.

    Returns:
        Subject identities and queried relationships with coverage.
    """
    tables = {"subjects": scope}
    coverage = []
    page_ids = scope["page_id"].drop_nulls().unique().to_list()
    ids = sorted(set(page_ids).union(scope["talk_id"].drop_nulls()))
    if names & ASSESSMENT_PREDICATES:
        tables["assessment"], complete = replica.assessments(
            wiki,
            page_ids,
            MAX_EDGE_ROWS,
        )
        coverage.append(_coverage(complete, "assessment"))
    if "cat" in names:
        tables["cat"], observed = _category_paths(wiki, ids, depth)
        coverage.append(observed)
    for kind in names & {"tl", "link"}:
        tables[kind], complete = replica.edges(wiki, kind, ids, MAX_EDGE_ROWS)
        coverage.append(_coverage(complete, kind))
    if "backlink" in names:
        tables["backlink"], observed = _incoming(wiki, scope)
        coverage.append(observed)
    if coverage:
        tables["coverage"] = pl.concat(coverage)
    return tables


def _request_site(
    site: str,
    terms: list[Predicate],
    scope: pl.DataFrame | None,
) -> dict[str, pl.DataFrame]:
    """Read title and relationship facts for one wiki.

    Returns:
        Tables needed for a request's preview or filtering.
    """
    wiki = f"{site}wiki"
    names = {term["name"] for term in terms}
    keys = dict.fromkeys(
        title_key(site, term["name"], value)
        for term in terms
        if term["name"] in PAGE_PREDICATES
        for value in values(term["value"])
    )
    if site == "zh":
        alternatives = dict.fromkeys(
            alias for key in keys for alias in script_alternatives(key)
        )
        keys.update(alternatives)
    if scope is None:
        tables = {}
        if names & ASSESSMENT_PREDICATES:
            tables["projects"] = replica.project_names(wiki)
    else:
        depth = max(
            (int(term["options"].get("depth", 0)) for term in terms),
            default=0,
        )
        tables = _requested_relations(wiki, scope, names, depth)
        for kind in names & (PAGE_PREDICATES - {"backlink"}):
            keys.update(dict.fromkeys(tables[kind]["key"].unique()))
    if keys:
        facts = title_facts(wiki, list(keys)[:MAX_TITLE_ROWS])
        tables["titles"], tables["variants"] = _variants(wiki, facts)
    return tables


def live_index(
    tree: Expression | None,
    ids: list[int] | None,
    *,
    subject_site: str = "zh",
) -> LiveQueryIndex:
    """Read a request's current replica facts into temporary memory.

    An omitted cohort checks titles and project names for the editor.
    An empty cohort skips relation collection.

    Args:
        tree: Parsed and validated expression.
        ids: Selected article identities, or none for a preview.
        subject_site: The wiki that owns the selected article IDs.

    Returns:
        Typed observations scoped to the current request.
    """
    terms: dict[str, list[Predicate]] = {}
    for term in wiki_predicates(tree):
        terms.setdefault(predicate_site(term), []).append(term)
    counterpart = "zh" if subject_site == "en" else "en"
    scopes = (
        subjects(
            ids,
            include_counterpart=counterpart in terms,
            subject_site=subject_site,
        )
        if ids and terms
        else {}
    )
    return LiveQueryIndex(
        {
            (site, name): frame
            for site, selected in terms.items()
            for name, frame in _request_site(
                site,
                selected,
                scopes.get(site),
            ).items()
        },
        dt.datetime.now(dt.UTC).isoformat(),
    )
