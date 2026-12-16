"""Verify cross-wiki filters against published Article List data."""

# Fixture IDs and threshold values are literal.
# ruff: file-ignore[magic-value-comparison]

from __future__ import annotations

import datetime as dt
import json
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from http import HTTPStatus
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore, Event
from typing import TYPE_CHECKING
from unittest import TestCase
from unittest.mock import patch

import polars as pl
from starlette.testclient import TestClient

from data import project_data
from data.articles import quality_pages, query_index
from data.articles.article_query import ArticleQuery, QueryOptions
from shared.article_query import (
    MAX_QUERY_TERMS,
    QuerySyntaxError,
    Truth,
    date_bounds,
    parse,
    predicate_site,
    predicates,
    title_key,
    uses_wiki,
)
from webservice.quality_directory import encode_directory_query
from webservice.server import create_app

if TYPE_CHECKING:
    from collections.abc import Iterator

    from httpx2 import Response

_ZH_CATEGORY = "14:小作品级电子游戏条目"
_ZH_TRADITIONAL = "14:小作品級電子遊戲條目"
_EN_CATEGORY = "14:B-Class_video_game_articles"
_CANDIDATES = [1, 2, 3, 4]
_NOW = dt.datetime(2026, 11, 21, 14, 30, 7, 123456, tzinfo=dt.UTC)
_EN_NOW = _NOW + dt.timedelta(seconds=6)
_QUARTER = dt.timedelta(minutes=15)
_DEFAULT_OPTIONS = QueryOptions()


def _partitions() -> list[tuple[str, str, pl.DataFrame]]:
    """Build a small saved corpus with partial relationship coverage.

    Returns:
        Typed partitions for both sites and every relationship.
    """
    extra = range(5, 17)
    zh = {
        "subjects": [
            (1, 1, 11, "甲", True),
            (2, 2, 22, "乙", True),
            (3, 3, None, "丙", True),
            (4, 4, None, "丁", True),
            *((i, i, None, f"Game_{i:02d}", True) for i in extra),
        ],
        "counterparts": [
            (1, None, None, None, True),
            (2, None, None, None, False),
            (1001, 1, 11, "甲", True),
            (1002, 2, 22, "乙", True),
            *((1000 + i, i, None, f"Game_{i:02d}", True) for i in extra),
        ],
        "assessment": [
            (1, "电子游戏", "小作品", "低"),
            (2, "电子游戏", "小列表", "高"),
        ],
        "projects": [("电子游戏",)],
        "cat": [(11, _ZH_CATEGORY, 0), (22, "14:Uncreated", 0)],
        "link": [(1, "0:Alias"), (2, "0:Redlink")],
        "tl": [(2, "10:Missing_template")],
        "backlink": [(1, "0:Source", True)],
        "coverage": [
            *[(page, "cat", 5) for page in (1, 2, 3, 4, 11, 22)],
            *[(page, "link", 0) for page in _CANDIDATES],
            *[(page, "tl", 0) for page in _CANDIDATES],
            *[(page, "backlink", 1) for page in _CANDIDATES],
            *[(page, "assessment", 0) for page in _CANDIDATES],
        ],
        "titles": [
            (_ZH_CATEGORY, 80, None),
            (_ZH_TRADITIONAL, None, None),
            ("14:Uncreated", None, None),
            ("0:Alias", 90, "0:Target"),
            ("0:Target", 91, None),
            ("0:Redlink", None, None),
            ("0:Source", 92, None),
            ("10:Missing_template", None, None),
        ],
        "variants": [(_ZH_TRADITIONAL, _ZH_CATEGORY)],
    }
    en = {
        "subjects": [
            (1, 1, None, "Unlinked", True),
            (2, 2, None, "Unverified", True),
            (1001, 1001, 1011, "First_game", True),
            (1002, 1002, None, "Second_game", True),
            *((1000 + i, 1000 + i, None, f"English_{i}", True) for i in extra),
        ],
        "counterparts": [
            (1, 1001, 1011, "First_game", True),
            (2, 1002, None, "Second_game", True),
            (3, None, None, None, True),
            (4, None, None, None, False),
            *((i, 1000 + i, None, f"English_{i}", True) for i in extra),
        ],
        "assessment": [
            (1, "Video games", "B", "Low"),
            (2, "Video games", "B", "Low"),
            (1001, "Video games", "B", "High"),
            (1002, "Video games", "Start", "Low"),
            (1002, "Software", "B", "High"),
        ],
        "projects": [("Video games",), ("Software",)],
        "cat": [(1011, _EN_CATEGORY, 0), (1011, "14:Video_games", 2)],
        "coverage": [
            (1011, "cat", 5),
            (1, "assessment", 0),
            (2, "assessment", 0),
            (1001, "assessment", 0),
            (1002, "assessment", 0),
        ],
        "titles": [(_EN_CATEGORY, 180, None), ("14:Video_games", 181, None)],
    }
    return [
        (
            site,
            name,
            pl.DataFrame(tables.get(name, []), schema=schema, orient="row"),
        )
        for site, tables in (("zh", zh), ("en", en))
        for name, schema in query_index.SCHEMAS.items()
    ]


class TestArticleQuery(TestCase):
    """Evaluate the same saved generation in preview and execution."""

    def setUp(self) -> None:
        """Publish a complete offline generation."""
        self.runtime = Path(self.enterContext(TemporaryDirectory())).resolve()
        query_index.publish(
            self.runtime, _NOW, _partitions(), english_observed_at=_EN_NOW
        )
        self.index = query_index.load(self.runtime)

    def query(
        self,
        source: str,
        options: QueryOptions = _DEFAULT_OPTIONS,
    ) -> ArticleQuery:
        """Build an expression against the retained fixture.

        Returns:
            The scoped expression and saved title observations.
        """
        return ArticleQuery(parse(source), self.index, options)

    def test_precedence_and_keyword_errors(self) -> None:
        """Check operator precedence and invalid options."""
        tree = parse('link("A") | ~tl("B") & cat({"C", "D"}, depth=2)')
        assert tree["op"] == "or"
        right = tree["children"][1]
        assert right["op"] == "and"
        assert right["children"][0]["op"] == "not"
        for source in (
            'cat("x", depth=6)',
            'class("x", on="talk")',
            'cat("x", site="de")',
            'cat("x", on="talk", on="main")',
            'link("x") &',
            "cat({})",
            'exec("x")',
        ):
            with (
                self.subTest(source=source),
                self.assertRaises(QuerySyntaxError),  # ruff: ignore[pytest-unittest-raises-assertion]
            ):
                parse(source)

    def test_english_defaults_and_saved_index_identity(self) -> None:
        """Keep English defaults and saved Chinese IDs separate."""
        source = (
            'class("B") & tl("Example", site="zh")'
            ' & has_wiki("zh") & created("2026-01-01")'
        )
        english = parse(source, subject_site="en")
        grade, template, counterpart, created = predicates(english)
        assert [
            predicate_site(term) for term in (grade, template, counterpart)
        ] == [
            "en",
            "zh",
            "zh",
        ]
        assert grade["options"] == {"site": "en"}
        assert created["options"] == {}
        assert [term["start"] for term in predicates(english)] == [
            term["start"] for term in predicates(parse(source))
        ]
        assert next(predicates(parse(source)))["options"] == {}
        with self.assertRaises(ValueError):  # ruff: ignore[pytest-unittest-raises-assertion]
            ArticleQuery(
                english, self.index, _DEFAULT_OPTIONS, subject_site="en"
            )

    def test_english_query_maps_overlapping_ids_and_unknowns(self) -> None:
        """Scope overlapping page IDs by their subject wiki."""
        index = query_index.load(self.runtime, subject_site="en")
        assert index.generation == self.index.generation
        assert index.observed_at == _EN_NOW.isoformat()
        ids = [1, 2, 1001, 1002]

        def expression(source: str) -> ArticleQuery:
            return ArticleQuery(
                parse(source, subject_site="en"),
                index,
                _DEFAULT_OPTIONS,
                subject_site="en",
            )

        linked = expression('class("B") & has_wiki("zh")')
        assert linked.select(ids) == ({1001}, 1)
        assert linked.counterparts([1001]) == {1001: "甲"}
        assert expression('class("B") & ~has_wiki("zh")').select(ids) == (
            {1},
            1,
        )
        assert expression('class("小列表", site="zh") & imp("Low")').select(
            ids
        ) == ({1002}, 1)
        assert expression(
            'cat("小作品級電子遊戲條目", site="zh", on="talk")'
        ).select(ids) == ({1001}, 1)

    def test_talk_is_explicit_and_variant_is_reversible(self) -> None:
        """Apply the Traditional alias locally only when selected."""
        literal = '"小作品級電子遊戲條目"'
        talk = self.query(f'cat({literal}, on="talk")')
        assert talk.preview()[0]["status"] == "variant"
        assert talk.preview()[0]["resolved"] == "Category:小作品级电子游戏条目"
        assert talk.select(_CANDIDATES) == ({1}, 0)
        assert self.query(f"cat({literal})").select(_CANDIDATES) == (set(), 0)
        exact = self.query(
            f'cat({literal}, on="talk")',
            QueryOptions(variants=False),
        )
        assert exact.preview()[0]["status"] == "missing"
        assert exact.select(_CANDIDATES) == (set(), 0)
        assert (
            title_key("zh", "cat", "分類:小作品級電子遊戲條目")
            == _ZH_TRADITIONAL
        )

    def test_article_assessments_join_counterparts_by_site_and_project(
        self,
    ) -> None:
        """Read English grades and importance from one project row."""
        query = self.query(
            'class("B", project="Video games", site="en") '
            '& imp("High", site="en") & class({"小作品", "小列表"})',
        )
        assert query.select(_CANDIDATES) == ({1}, 0)
        assert query.counterparts([1]) == {1: "First_game"}
        assert self.query(
            'wp("Software", class="B", importance="High", site="en")',
        ).select(_CANDIDATES) == ({2}, 1)

    def test_true_missing_and_unknown_are_distinct(self) -> None:
        """Keep unverified counterparts out of the complement."""
        assert self.query('~has_wiki("en")').select(_CANDIDATES) == ({3}, 1)
        assert self.query(
            '~has_wiki("en") | class("B", site="en")',
        ).select(_CANDIDATES) == ({1, 3}, 1)

    def test_metadata_and_wiki_terms_share_three_valued_logic(self) -> None:
        """Combine a confirmed contributor with unknown counterparts."""
        tree = parse('author("Alice") | ~has_wiki("en")')
        metadata = {0: Truth({4, 99}, {1, 2})}
        saved = ArticleQuery(
            tree, self.index, _DEFAULT_OPTIONS, metadata=metadata
        )
        assert saved.select(_CANDIDATES) == ({3, 4}, 0)
        assert saved.select([1, 3]) == ({3}, 0)
        assert saved.preview() == []
        assert uses_wiki(tree)

        unavailable = ArticleQuery(
            tree, None, _DEFAULT_OPTIONS, metadata=metadata
        )
        assert unavailable.select(_CANDIDATES) == ({4}, 3)

    def test_missing_title_warnings_preserve_recorded_relationships(
        self,
    ) -> None:
        """Match links and categories with missing target pages."""
        query = self.query(
            'link("Redlink") & tl("Missing template") '
            '& cat("Uncreated", on="talk")',
        )
        assert [entry["status"] for entry in query.preview()] == [
            "missing",
        ] * 3
        assert query.select(_CANDIDATES) == ({2}, 0)

    def test_unobserved_titles_and_missing_coverage_are_unknown(self) -> None:
        """Avoid inferring absence when observations are incomplete."""
        pending = self.query('~link("Unchecked title")')
        assert pending.preview()[0]["status"] == "unverified"
        assert pending.select(_CANDIDATES) == (set(), len(_CANDIDATES))
        assert self.query('~link("Target")').select([1, 2, 5]) == ({2}, 1)
        assert self.query('~has_wiki("en")').select([3, 4, 99]) == ({3}, 2)

    def test_directions_depth_and_redirects(self) -> None:
        """Check direction, category ancestry and redirect policy."""
        query = self.query('link("Target") & backlink("Source")')
        assert query.select(_CANDIDATES) == ({1}, 0)
        literal = self.query('link("Target")', QueryOptions(redirects=False))
        assert literal.select(_CANDIDATES) == (set(), 0)
        ancestor = 'cat("Video games", on="talk", site="en", depth='
        assert self.query(ancestor + "2)").select(_CANDIDATES) == ({1}, 1)
        assert self.query(ancestor + "1)").select(_CANDIDATES) == (set(), 1)

    def test_snapshot_replacement_retains_previous_and_failed_write(
        self,
    ) -> None:
        """Preserve source times across failures and retries."""
        first = self.index.generation
        later = _NOW + _QUARTER
        parts = _partitions()
        for label, partitions, en in (
            ("missing", parts[:-1], _EN_NOW + _QUARTER),
            ("duplicate", [parts[0], *parts], _EN_NOW + _QUARTER),
            ("naive clock", parts, _EN_NOW.replace(tzinfo=None)),
        ):
            with (
                self.subTest(label=label),
                self.assertRaises(ValueError),  # ruff: ignore[pytest-unittest-raises-assertion]
            ):
                query_index.publish(
                    self.runtime, later, partitions, english_observed_at=en
                )
            assert query_index.load(self.runtime).generation == first
        assert (
            query_index.load(self.runtime, subject_site="en").observed_at
            == _EN_NOW.isoformat()
        )
        query_index.publish(
            self.runtime,
            later,
            _partitions(),
            english_observed_at=_EN_NOW + _QUARTER,
        )
        assert (
            query_index.load(self.runtime, first).observed_at
            == _NOW.isoformat()
        )
        assert (
            query_index.load(
                self.runtime, first, subject_site="en"
            ).observed_at
            == _EN_NOW.isoformat()
        )
        current = query_index.load(self.runtime)
        assert current.generation != first
        assert current.observed_at == later.isoformat()
        for zh, en in (
            (_NOW, _EN_NOW + 2 * _QUARTER),
            (_NOW + 2 * _QUARTER, _EN_NOW),
            (_NOW + _QUARTER, _EN_NOW + _QUARTER),
        ):
            query_index.publish(
                self.runtime, zh, _partitions(), english_observed_at=en
            )
            assert (
                query_index.load(self.runtime).generation == current.generation
            )


class TestMetadataPredicates(TestCase):
    """Exercise UTC ranges and bounded directory observations."""

    def test_date_bounds(self) -> None:
        """Expand UTC precision and allow either open range limit."""
        day = dt.datetime(2024, 2, 29, tzinfo=dt.UTC)
        minute = day.replace(hour=9, minute=30)
        second = minute.replace(second=15)
        last = day.replace(hour=23, minute=59, second=59, microsecond=999999)
        for value, expected in (
            ("2024-02-29", (day, last)),
            (
                "2024-02-29T09:30Z",
                (minute, minute.replace(second=59, microsecond=999999)),
            ),
            (
                "2024-02-29T09:30:15Z",
                (second, second.replace(microsecond=999999)),
            ),
            ("2024-02-29T09:30:15Z..2024-02-29", (second, last)),
            ("..2024-02-29", (None, last)),
            ("2024-02-29T09:30Z..", (minute, None)),
            ("..9999-12-31", (None, dt.datetime.max.replace(tzinfo=dt.UTC))),
        ):
            with self.subTest(value=value):
                assert date_bounds(value) == expected
                assert parse(f"created({json.dumps(value)})")["value"] == value

    def test_metadata_options_and_invalid_literals(self) -> None:
        """Reject invalid ranges and unsupported directory options."""
        source = (
            'author({"甲", "乙"}, role="significant") '
            '& last_edit("2024-02-29")'
        )
        tree = parse(source)
        author, last_edit = predicates(tree)
        assert author["value"] == ["甲", "乙"]
        assert author["options"] == {"role": "significant"}
        assert last_edit["start"] == source.index("last_edit")
        assert not uses_wiki(tree)
        assert parse('author("Alice", role="main")')["options"] == {
            "role": "main"
        }
        for source in (
            'created("")',
            'created("..")',
            'created("2023-02-29")',
            'created("2024-02-29..2024-02-28")',
            'created("..2024-02-29..")',
            'created("2024-2-29")',
            'created("2024-02-29T30:00Z")',
            'created("2024-02-29T24:00Z")',
            'created("2024-02-29T23:59:60Z")',
            'created("2024-02-29T00:00")',
            'created("2024-02-29 00:00Z")',
            'created("2024-02-29T00:00+00:00")',
            'last_edit("2024-02-29T00:00:00.123Z")',
            'last_edit({"2024-02-29"})',
            'created("2024-02-29", site="zh")',
            'last_edit("2024-02-29", on="main")',
            'author("Alice", site="en")',
            'author("Alice", role={"main"})',
            'author("Alice", role="all")',
            'created("2024-02-29", role="main")',
        ):
            with (
                self.subTest(source=source),
                self.assertRaises(QuerySyntaxError),  # ruff: ignore[pytest-unittest-raises-assertion]
            ):
                parse(source)

    @staticmethod
    def test_pure_metadata_selects_without_an_index() -> None:
        """Restrict negated evidence to the known candidate IDs."""
        source = '~author("Alice") & ~author("Bob")'
        first, second = predicates(tree := parse(source))
        query = ArticleQuery(
            tree,
            None,
            _DEFAULT_OPTIONS,
            metadata={
                first["start"]: Truth({1}, {2, 3, 90}),
                second["start"]: Truth({3}, {2, 4, 90}),
            },
        )
        assert query.preview() == []
        assert query.select(_CANDIDATES) == ({2}, 1)
        assert query.counterparts([2]) == {}

    @staticmethod
    def test_maximum_terms_in_large_metadata_only_cohort() -> None:
        """Filter a full English cohort using only metadata."""
        source = " | ".join(['author("Alice")'] * MAX_QUERY_TERMS)
        tree = parse(source, subject_site="en")
        ids = list(range(1, 100_001))
        truth = Truth({ids[0], ids[-1]}, {ids[1]})
        query = ArticleQuery(
            tree,
            None,
            _DEFAULT_OPTIONS,
            metadata={term["start"]: truth for term in predicates(tree)},
            subject_site="en",
        )
        assert query.preview() == []
        assert query.select(ids) == ({ids[0], ids[-1]}, len(ids) - 3)


class TestSavedDirectoryQueries(TestCase):
    """Serve editor previews and filtered pages without acquisition."""

    def setUp(self) -> None:
        """Publish both wikis and fail any request-time source read."""
        self.runtime = Path(self.enterContext(TemporaryDirectory())).resolve()
        query_index.publish(
            self.runtime, _NOW, _partitions(), english_observed_at=_EN_NOW
        )
        self.url = self._save_directory()
        for call in ("shared.sources.quarry.Replica.query", "pywikibot.Site"):
            mock = self.enterContext(
                patch(call, side_effect=AssertionError(call))
            )
            self.addCleanup(mock.assert_not_called)
        self.client = self.enterContext(TestClient(create_app(self.runtime)))

    def _save_directory(
        self,
        *,
        locale: str = "en",
        all_grades: bool = False,
        source: str = "first",
        prefix: str = "Game",
    ) -> str:
        """Return the exact resource URL of a prepared preset."""
        saved = json.dumps({
            "articles": [
                {
                    "page_id": page_id,
                    "title": f"{prefix}_{page_id:02d}",
                    "grade": "Bplus" if page_id <= 14 else "Stub",
                    "importance": "High",
                    "listed_date": None,
                }
                for page_id in range(1, 17)
            ],
            "authors": {},
            "author_profiles": {},
            "grades": ["Bplus", "Stub"],
            "importance": ["High"],
            "last_year": 2026,
        })
        name = f"directory-{sha256(saved.encode()).hexdigest()}.json"
        quality_pages.save(
            quality_pages.path_for(
                self.runtime, locale, all_grades=all_grades
            ),
            '{"fixture":true}',
            (source,),
            resources={name: saved},
        )
        cohort = "all" if all_grades else "0"
        return f"/article-list/resources/{locale}/{cohort}/current/{name}"

    def _preview(
        self, route: str = "/article-list/query/", **options: str
    ) -> Response:
        """Read the filter editor endpoint.

        Returns:
            Parser output or advisory title checks.
        """
        return self.client.get(
            route,
            params={"expression": 'has_wiki("en")', "preview": "1", **options},
        )

    def _page(
        self,
        url: str | None = None,
        *,
        html: bool = False,
        **options: object,
    ) -> Response:
        """Read the advanced directory endpoint.

        Returns:
            A filtered page or an error response.
        """
        return self.client.get(
            url or self.url,
            headers={"Accept": "text/html"} if html else None,
            params={
                "q": encode_directory_query({
                    "view": "articles",
                    "cells": ["Bplus:High"],
                    "expression": 'has_wiki("en")',
                    **options,
                })
            },
        )

    def test_previews_use_subject_site_sql_completion_times(self) -> None:
        """Validate the same expression against each project's wiki."""
        assert self._preview(preview="0").status_code == HTTPStatus.OK
        assert (
            self._preview(expression="cat(").status_code
            == HTTPStatus.UNPROCESSABLE_CONTENT
        )
        index = query_index.load(self.runtime)
        for route, site, project, observed in (
            ("/article-list/query/", "zh", "电子游戏", _NOW),
            ("/article-list-enwiki/query/", "en", "Video games", _EN_NOW),
        ):
            result = self._preview(route, expression='class("B")').json()
            assert result["generation"] == index.generation
            assert result["observed_at"] == observed.isoformat()
            (check,) = result["checks"]
            assert check["entered"] == project
            assert check["site"] == site
            assert check["status"] == "exists"
        title = self._preview(expression='link("Unchecked title")').json()
        assert title["checks"][0]["status"] == "unverified"

    def test_english_directory_uses_its_own_scope_and_clock(self) -> None:
        """Filter English pages against Chinese counterpart evidence."""
        index = query_index.load(self.runtime, subject_site="en")
        rows = index.read("en", "subjects").filter(
            pl.col("page_id").is_in([1, 2, 1001])
        )
        members = [
            {
                "page_id": page,
                "page_namespace": 0,
                "page_title": title,
                "rev_id": 100_000 + page,
                "talk_page_id": talk,
                "pa_class": "B",
                "pa_importance": "High" if page == 1001 else "Low",
                "page_is_redirect": 0,
                "page_length": 2000,
                "taskforces": [],
                "page_rev_timestamp": _EN_NOW - dt.timedelta(days=1),
            }
            for _, page, talk, title, _ in rows.iter_rows()
        ]
        project_data.ensure_snapshot(
            "enwiki",
            "Video games",
            _EN_NOW.date(),
            load_members=lambda _: pl.DataFrame(
                members, schema=project_data.SCHEMA
            ),
            observed_at=_EN_NOW,
            runtime=self.runtime,
        )
        clock = self.enterContext(patch("webservice.server.dt", wraps=dt))
        clock.datetime.now.return_value = _EN_NOW
        response = self._page(
            "/article-list-enwiki/directory/en",
            cells=["B:Low", "B:High"],
            expression='class("B") & has_wiki("zh")',
            query_generation=index.generation,
        )
        assert response.status_code == HTTPStatus.OK
        result = response.json()
        assert [row[0] for row in result["rows"]] == [1001]
        assert result["advanced"] == {
            "generation": index.generation,
            "observed_at": _EN_NOW.isoformat(),
            "unknown": 1,
        }

    def test_preview_and_pagination_share_the_same_observation(self) -> None:
        """Serve HTML, JSON and editor data from one observation."""
        preview = self._preview().json()
        assert self._preview().json() == preview
        first = self._page().json()
        assert first["advanced"] == {
            "generation": preview["generation"],
            "observed_at": _NOW.isoformat(),
            "unknown": 1,
        }
        assert first["total"] == 12
        assert [row[0] for row in first["rows"]] == list(range(14, 4, -1))
        second = self._page(page=2).json()
        assert [row[0] for row in second["rows"]] == [2, 1]
        assert second["counterparts"] == {
            "2": "Second_game",
            "1": "First_game",
        }
        sorted_page = self._page(page=2, column=1, descending=False).json()
        assert [row[0] for row in sorted_page["rows"]] == [13, 14]
        assert (
            sorted_page["advanced"] == second["advanced"] == first["advanced"]
        )
        assert self._page(size=20).json()["total"] == 12
        fragment = self._page(page=2, html=True)
        assert fragment.status_code == HTTPStatus.OK
        assert 'data-page-id="2"' in fragment.text
        assert "Second game" in fragment.text
        assert self._page().json() == first

    def test_readers_see_the_previous_index_during_publication(self) -> None:
        """Expose a changed counterpart only after a complete write."""
        previous = self._page(page=2).json()

        def partitions() -> Iterator[tuple[str, str, pl.DataFrame]]:
            for site, name, frame in _partitions():
                if site == "en" and name in {"subjects", "counterparts"}:
                    yield (
                        site,
                        name,
                        frame.with_columns(
                            pl
                            .when(pl.col("page_id") == 1002)
                            .then(pl.lit("Moved_game"))
                            .otherwise("title")
                            .alias("title")
                        ),
                    )
                else:
                    yield site, name, frame
            assert self._page(page=2).json() == previous

        query_index.publish(
            self.runtime,
            _NOW + _QUARTER,
            partitions(),
            english_observed_at=_EN_NOW + _QUARTER,
        )
        current = self._page(page=2).json()
        assert current["counterparts"]["2"] == "Moved_game"
        assert (
            current["advanced"]["observed_at"] == (_NOW + _QUARTER).isoformat()
        )
        pinned = self._page(
            page=2, query_generation=previous["advanced"]["generation"]
        )
        assert pinned.json() == previous

    def test_paging_pins_the_preceding_generation_until_expiry(self) -> None:
        """Prevent a query from switching generations between pages."""
        before = self._preview().json()
        selected = before["generation"]
        page = self._page(page=2, query_generation=selected).json()
        for step in (1, 2):
            query_index.publish(
                self.runtime,
                _NOW + step * _QUARTER,
                _partitions(),
                english_observed_at=_EN_NOW + step * _QUARTER,
            )
            fresh = self._page().json()["advanced"]
            assert fresh["generation"] != selected
            assert fresh["observed_at"] == (_NOW + step * _QUARTER).isoformat()
            old = self._page(page=2, query_generation=selected)
            if step == 1:
                assert old.json() == page
            else:
                assert old.status_code == HTTPStatus.NOT_FOUND

    def test_query_inputs_and_presets_have_separate_results(self) -> None:
        """Restrict site facts to the selected cohort."""
        translated = self._save_directory(locale="zh-hant")
        expanded = self._save_directory(all_grades=True)
        for options in (
            {},
            {"query_redirects": False},
            {"query_variants": False},
        ):
            assert self._page(**options).json()["total"] == 12
        other = self._page(cells=["Stub:High"]).json()
        assert [row[0] for row in other["rows"]] == [16, 15]
        assert self._page(search="Game 01").json()["total"] == 1
        assert self._page(translated).json()["total"] == 12
        assert self._page(expanded).json()["total"] == 12
        self._save_directory(source="second", prefix="New")
        assert self._page().status_code == HTTPStatus.OK
        self._save_directory(source="third", prefix="Latest")
        assert self._page().status_code == HTTPStatus.NOT_FOUND

    def test_concurrent_directory_requests_share_the_admission_gate(
        self,
    ) -> None:
        """Protect the bounded reader during concurrent lookups."""
        entered = Event()
        release = Event()
        index = query_index.load(self.runtime)
        assert index is not None

        def hold(*_args: object, **_kwargs: object) -> query_index.QueryIndex:
            entered.set()
            release.wait(timeout=5)
            return index

        with (
            patch.object(query_index, "load", side_effect=hold),
            ThreadPoolExecutor(max_workers=1) as pool,
        ):
            pending = pool.submit(self._page)
            try:
                assert entered.wait(timeout=5)
                assert (
                    self._preview().status_code == HTTPStatus.TOO_MANY_REQUESTS
                )
                assert self._page().status_code == HTTPStatus.TOO_MANY_REQUESTS
            finally:
                release.set()
            assert pending.result().status_code == HTTPStatus.OK

    def test_one_contributor_waiter_across_directories(self) -> None:
        """Allow a foreground filter to wait while other reads yield."""
        slot = BoundedSemaphore()
        with patch("webservice.server.BoundedSemaphore", return_value=slot):
            client = self.enterContext(TestClient(create_app(self.runtime)))
        waiting = Event()
        acquire = slot.acquire

        def entering(
            *, blocking: bool = True, timeout: int | None = None
        ) -> bool:
            if timeout == 3:
                waiting.set()
            return acquire(blocking=blocking, timeout=timeout)

        english = "/article-list-enwiki/directory/en"
        headers = {"Prefer": "wait=3"}
        bounds = {
            "contribution_from": "2026-01-01",
            "contribution_to": "2026-12-26",
        }
        empty = {
            "grades": [],
            "importance": [],
            "articles": [],
            "author_profiles": {},
        }
        with (
            patch(
                "webservice.server._PublicViews._english_directory_record",
                return_value={"data": empty},
            ),
            ThreadPoolExecutor(max_workers=1) as pool,
        ):
            for route, other, period in (
                (self.url, english, bounds),
                (english, self.url, {}),
            ):
                query = {"view": "authors", **period}
                params = {"q": encode_directory_query(query)}
                waiting.clear()
                with slot, patch.object(slot, "acquire", side_effect=entering):
                    pending = pool.submit(
                        client.get, route, headers=headers, params=params
                    )
                    assert waiting.wait(timeout=2)
                    assert client.get("/healthz").json() == {"ready": True}
                    for preference in (headers, {}):
                        response = client.get(
                            other, params=params, headers=preference
                        )
                        assert (
                            response.status_code
                            == HTTPStatus.TOO_MANY_REQUESTS
                        )
                    assert not pending.done()
                assert pending.result(timeout=4).status_code == HTTPStatus.OK

    def test_contributor_wait_is_bounded_and_opt_in(self) -> None:
        """Limit requested waits and release the place on timeout."""
        slot = BoundedSemaphore()
        with patch("webservice.server.BoundedSemaphore", return_value=slot):
            client = self.enterContext(TestClient(create_app(self.runtime)))
        params = {"q": encode_directory_query({"view": "authors"})}
        headers = {"Prefer": "wait=3"}
        with (
            slot,
            patch.object(slot, "acquire", wraps=slot.acquire) as acquire,
        ):
            for view, prefer in (
                ("articles", "wait=3"),
                ("authors", "wait=99"),
            ):
                response = client.get(
                    self.url,
                    params={"q": encode_directory_query({"view": view})},
                    headers={"Prefer": prefer},
                )
                assert response.status_code == HTTPStatus.TOO_MANY_REQUESTS
                acquire.assert_called_with(blocking=False)
            with patch("webservice.server._CONTRIBUTOR_WAIT_SECONDS", 0):
                response = client.get(self.url, params=params, headers=headers)
                assert response.status_code == HTTPStatus.TOO_MANY_REQUESTS
                acquire.assert_called_with(timeout=0)
        with patch("webservice.server.read_directory", side_effect=OSError):
            response = client.get(self.url, params=params, headers=headers)
            assert response.status_code == HTTPStatus.SERVICE_UNAVAILABLE
        response = client.get(self.url, params=params, headers=headers)
        assert response.status_code == HTTPStatus.OK
