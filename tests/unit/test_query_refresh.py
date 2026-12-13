"""Exercise Article List joins on saved project queries."""

# Integers are page or revision identities in the offline fixture.
# ruff: file-ignore[magic-value-comparison]

from __future__ import annotations

import datetime as dt
from contextlib import chdir, nullcontext
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import polars as pl
from sqlalchemy import union_all
from sqlalchemy.dialects.mysql import dialect

from data.articles import query_index
from data.articles.article_query import ArticleQuery, QueryOptions
from runtime.fetch import article_query as refresh
from shared.article_query import (
    PROJECTS,
    RELATION_BATCH_SIZE,
    RELATION_LIMITS,
    parse,
)
from shared.project_base import (
    CATEGORY_SCHEMA,
    MEMBER_SCHEMA,
    RELATIONSHIP_SCHEMA,
    TEMPLATES_SCHEMA,
    ProjectBase,
)
from shared.sources.quarry.article_query import refresh_relationships

_NOW = dt.datetime(2026, 12, 12, 9, 0, 27, 120, tzinfo=dt.UTC)
_CYCLE = dt.timedelta(minutes=15)


def _base(
    site: str,
    cycle: int,
    *,
    head: int = 10,
    deleted: int = 0,
    include_edges: bool = False,
) -> ProjectBase:
    members = pl.DataFrame(
        [
            {
                "page_id": 1,
                "page_namespace": 0,
                "page_is_redirect": 0,
                "page_title": site,
                "page_revision": head,
                "page_deleted": deleted,
                "page_touched": _NOW,
                "qid": "Q1",
                "membership_project": PROJECTS[site],
                "pa_class": "B",
                "pa_importance": "Low",
            }
        ],
        schema=MEMBER_SCHEMA,
    )
    relations = [{"kind": "projects", "title": PROJECTS[site]}]
    if include_edges:
        relations.extend([
            {
                "kind": "head",
                "page_id": 1,
                "namespace": 0,
                "title": site,
                "target_id": head,
            },
            {
                "kind": "link",
                "page_id": 1,
                "namespace": 0,
                "title": "Target",
                "target_id": 55,
            },
            {
                "kind": "cat",
                "page_id": 1,
                "namespace": 14,
                "title": "First",
                "target_id": 72,
            },
            {
                "kind": "alias",
                "page_id": 1,
                "namespace": 0,
                "title": "Indirect",
                "target_id": 99,
            },
            {
                "kind": "tl",
                "page_id": 1,
                "namespace": 10,
                "title": "Test",
                "target_id": 100,
            },
        ])
    if cycle == 1:
        relations.extend([
            {
                "kind": "head",
                "page_id": 72,
                "namespace": 14,
                "title": "First",
                "target_id": 440,
            },
            {
                "kind": "cat",
                "page_id": 72,
                "namespace": 14,
                "title": "Second",
                "target_id": 73,
            },
            {
                "kind": "head",
                "page_id": 73,
                "namespace": 14,
                "title": "Second",
                "target_id": 441,
            },
            {
                "kind": "cat",
                "page_id": 73,
                "namespace": 14,
                "title": "First",
                "target_id": 72,
            },
        ])
    return ProjectBase(
        observed_at=_NOW
        + cycle * _CYCLE
        + dt.timedelta(seconds=5 if site == "en" else 0),
        members=members,
        categories=pl.DataFrame(schema=CATEGORY_SCHEMA),
        relationships=pl.DataFrame(relations, schema=RELATIONSHIP_SCHEMA),
        templates=pl.DataFrame(
            [(1, "DYKtalk")] if site == "zh" and cycle == 0 else [],
            schema=TEMPLATES_SCHEMA,
            orient="row",
        ),
    )


class TestRelationshipRefresh(TestCase):
    """Build both indexes from two observations."""

    def setUp(self) -> None:
        """Create a fresh shared data directory."""
        self.runtime = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(chdir(self.runtime))
        self.enterContext(
            patch.object(
                refresh,
                "collection_run",
                side_effect=lambda *_a, **_kw: nullcontext(),
            )
        )
        self.read = self.enterContext(
            patch.object(refresh.project_base, "read")
        )
        self.links = self.enterContext(
            patch.object(refresh.project_links, "counterparts")
        )
        self.links.side_effect = lambda _path, wiki, **_kw: pl.DataFrame({
            "page_id": [1],
            ("zh_title" if wiki == "enwiki" else "english_title"): [
                "zh" if wiki == "enwiki" else "en"
            ],
        })
        self.sql = self.enterContext(
            patch(
                "shared.sources.quarry.Replica.query",
                side_effect=AssertionError,
            )
        )

    def _run(
        self,
        cycle: int,
        *,
        head: int = 10,
        deleted: int = 0,
        include_edges: bool = False,
    ) -> None:
        self.read.side_effect = lambda wiki, **_kw: _base(
            wiki[:2],
            cycle,
            head=head,
            deleted=deleted,
            include_edges=include_edges,
        )
        refresh.run((_NOW + cycle * _CYCLE).replace(second=0, microsecond=0))
        self.sql.assert_not_called()

    def _index(self) -> query_index.QueryIndex:
        index = query_index.load(self.runtime)
        assert index is not None
        return index

    def _select(
        self, source: str, site: str = "zh", *, redirects: bool = True
    ) -> tuple[set[int], int]:
        index = query_index.load(self.runtime, subject_site=site)
        return ArticleQuery(
            parse(source, subject_site=site),
            index,
            QueryOptions(redirects=redirects),
            subject_site=site,
        ).select([1])

    def test_reuse_and_category_cycle(self) -> None:
        """Expand a category cycle using only saved edges."""
        self._run(0, include_edges=True)
        assert self._select('link("Target")') == ({1}, 0)
        assert self._select(
            'has_wiki("zh") & tl("Test", site="zh")', "en"
        ) == ({1}, 0)
        assert self._select('backlink("Indirect")') == ({1}, 0)
        assert self._select('backlink("Indirect")', redirects=False) == (
            set(),
            0,
        )
        assert 72 in query_index.relation_scope(self.runtime, "zhwiki")
        first = self._index()
        self._run(1)
        second = self._index()
        assert second.observed_at == (_NOW + _CYCLE).isoformat()
        assert second.generation != first.generation
        assert self._select('link("Target")') == ({1}, 0)
        assert self._select('cat("Second",depth=5)') == ({1}, 0)
        assert self._select('cat("Second")') == (set(), 0)
        assert all(
            path.stat().st_ino == (second.directory / path.name).stat().st_ino
            for path in first.directory.glob("zh-link-*.parquet")
        )

    def test_complete_project_facts_without_a_relationship_batch(self) -> None:
        """Always refresh known grade and central template evidence."""
        self._run(0)
        assert self._select('tl("DYKtalk")') == ({1}, 0)
        assert self._select('~tl("ITNtalk")') == ({1}, 0)
        assert self._select('~class("FA")', "en") == ({1}, 0)
        self._run(1)
        assert self._select('tl("DYKtalk")') == (set(), 0)

    def test_invalidation_and_restoration(self) -> None:
        """Reject stale and hidden links and recover on restore."""
        self._run(0, include_edges=True)
        self._run(1, head=11)
        assert self._select('link("Target")') == (set(), 1)
        assert self._select('~link("Target")') == (set(), 1)
        assert query_index.relation_scope(self.runtime, "zhwiki")[0] == 1
        prior = self._index()
        self._run(2, head=11, deleted=1, include_edges=True)
        assert not prior.directory.exists()
        with self.assertRaises(LookupError):  # ruff: ignore[pytest-unittest-raises-assertion]
            query_index.load(self.runtime, prior.generation)
        assert self._select('link("Target")') == (set(), 1)
        assert 1 not in query_index.relation_scope(self.runtime, "zhwiki")
        self._run(3, head=11, include_edges=True)
        assert self._select('link("Target")') == ({1}, 0)

    def test_partial_facts_and_failed_publication(self) -> None:
        """Preserve unknowns and the prior generation after failure."""
        with patch.dict(RELATION_LIMITS, link=0):
            self._run(0, include_edges=True)
        assert self._select('link("Target")') == ({1}, 0)
        assert self._select('link("Indirect")') == (set(), 1)
        prior = self._index()
        self.read.side_effect = [_base("zh", 1), None]
        with self.assertRaises(LookupError):  # ruff: ignore[pytest-unittest-raises-assertion]
            refresh.run(_NOW + _CYCLE)
        assert self._index().generation == prior.generation

    def test_overflow_retries_smaller_group(self) -> None:
        """Bisect a truncated first slice before the next broad scan."""

        def first_slice(wiki: str, **_kw: object) -> ProjectBase:
            base = _base(wiki[:2], 0, include_edges=True)
            size = RELATION_BATCH_SIZE
            members = base.members[[0] * size].with_columns(
                pl.int_range(1, size + 1).alias("page_id"),
                pl.concat_str(
                    pl.lit("Game_"), pl.int_range(1, size + 1)
                ).alias("page_title"),
            )
            heads = base.relationships.filter(pl.col("kind") == "head")[
                [0] * size
            ].with_columns(
                members["page_id"], members["page_title"].alias("title")
            )
            return replace(
                base,
                members=members,
                relationships=base.relationships.filter(
                    pl.col("kind") != "head"
                ).vstack(heads),
            )

        self.read.side_effect = first_slice
        with patch.dict(RELATION_LIMITS, link=0):
            refresh.run(_NOW)
        pending = query_index.relation_scope(self.runtime, "zhwiki")
        assert len(pending) == RELATION_BATCH_SIZE // 2
        assert len(set(pending)) == len(pending)

    def test_recover_damaged_index(self) -> None:
        """Rebuild from the saved quarter when a shard is damaged."""
        self._run(0, include_edges=True)
        current = self._index()
        (current.directory / "zh-plan.parquet").write_bytes(b"broken")
        with self.assertLogs("data.articles.query_index", level="ERROR"):
            self._run(1, include_edges=True)
        assert self._select('link("Target")') == ({1}, 0)
        assert not current.directory.exists()

    def test_unknown_counterpart(self) -> None:
        """Keep shared item IDs usable when sitelinks are missing."""
        self.links.side_effect = FileNotFoundError
        with self.assertLogs("runtime.fetch.article_query", level="WARNING"):
            self._run(0, include_edges=True)
        assert self._select('has_wiki("en")') == ({1}, 0)

    @staticmethod
    def test_single_statement_and_limits() -> None:
        """Compile bounded joins within the owning Replica statement."""
        for wiki, ids in (("zhwiki", ()), ("enwiki", (1, 2, 3))):
            branches = refresh_relationships(wiki, ids)
            statement = str(union_all(*branches).compile(dialect=dialect()))
            assert statement.count(" LIMIT ") >= len(branches)
            assert statement.count("UNION ALL") == len(branches) - 1
            assert "article_relationship_scope" in statement
            assert "pagelinks" in statement
            assert "categorylinks" in statement
            assert "templatelinks" in statement
