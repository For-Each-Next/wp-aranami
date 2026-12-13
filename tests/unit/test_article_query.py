"""Exercise cross-wiki relationships and title correction."""

# Fixture IDs and threshold values are literal.
# ruff: file-ignore[magic-value-comparison]

from __future__ import annotations

import datetime as dt
import json
from base64 import urlsafe_b64encode
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from http import HTTPStatus
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from typing import TYPE_CHECKING
from unittest import TestCase
from unittest.mock import Mock, patch

import polars as pl
from starlette.testclient import TestClient

from data.articles import quality_pages, query_index
from data.articles.article_query import ArticleQuery, QueryOptions
from data.caching.article_query_checks import TitleChecks
from runtime.services.query_server import evaluate
from shared import article_query_transport as transport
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
from shared.toolforge.state import QUERY_SERVICE_PATH
from tasks.articles import article_query as collection
from webservice.quality_directory import encode_directory_query
from webservice.server import create_app

if TYPE_CHECKING:
    from httpx2 import Response

_ZH_CATEGORY = "14:小作品级电子游戏条目"
_ZH_TRADITIONAL = "14:小作品級電子遊戲條目"
_EN_CATEGORY = "14:B-Class_video_game_articles"
_CANDIDATES = [1, 2, 3, 4]
_NOW = dt.datetime(2026, 11, 21, 14, 40, tzinfo=dt.UTC)
_DEFAULT_OPTIONS = QueryOptions()
_LIVE_EXPRESSION = 'has_wiki("en")'


def _partitions() -> list[tuple[str, str, pl.DataFrame]]:
    """Build a small saved corpus with partial relationship coverage.

    Returns:
        Typed partitions for both sites and every relationship.
    """
    zh = {
        "subjects": [
            (1, 1, 11, "甲", True),
            (2, 2, 22, "乙", True),
            (3, 3, None, "丙", True),
            (4, 4, None, "丁", True),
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
            (1, 1001, 1011, "First_game", True),
            (2, 1002, None, "Second_game", True),
            (3, None, None, None, True),
            (4, None, None, None, False),
        ],
        "assessment": [
            (1001, "Video games", "B", "High"),
            (1002, "Video games", "Start", "Low"),
            (1002, "Software", "B", "High"),
        ],
        "projects": [("Video games",), ("Software",)],
        "cat": [(1011, _EN_CATEGORY, 0), (1011, "14:Video_games", 2)],
        "coverage": [
            (1011, "cat", 5),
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
        query_index.publish(self.runtime, _NOW, _partitions())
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

    def test_uncached_title_uses_background_facts(self) -> None:
        """Queue unknown titles and reuse confirmed facts."""
        checks = Mock(spec=TitleChecks)
        checks.read.return_value = {}
        tree = parse('link("Unchecked title")')
        key = "zh", "0:Unchecked_title"
        pending = ArticleQuery(tree, self.index, _DEFAULT_OPTIONS, checks)
        assert pending.preview()[0]["status"] == "unverified"
        checks.request.assert_called_once_with({key})
        assert pending.select(_CANDIDATES) == (set(), len(_CANDIDATES))
        checks.read.return_value = {
            key: {"titles": {key[1]: (None, None)}, "variants": []},
        }
        settled = ArticleQuery(tree, self.index, _DEFAULT_OPTIONS, checks)
        assert settled.preview()[0]["status"] == "missing"
        assert settled.select(_CANDIDATES) == (set(), 0)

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
        """Keep the selected generation when a staged write fails."""
        first = self.index.generation
        with self.assertRaises(ValueError):  # ruff: ignore[pytest-unittest-raises-assertion]
            query_index.publish(self.runtime, _NOW + dt.timedelta(hours=1), [])
        assert query_index.load(self.runtime).generation == first
        query_index.publish(
            self.runtime,
            _NOW + dt.timedelta(hours=1),
            _partitions(),
        )
        assert query_index.load(self.runtime, first).generation == first
        assert query_index.load(self.runtime).generation != first

    def test_public_preview_and_directory_use_same_snapshot(self) -> None:
        """Run a saved query against the confirmed matrix cohort."""
        saved = json.dumps({
            "articles": [
                {
                    "page_id": article,
                    "title": title,
                    "grade": "Bplus",
                    "importance": "High",
                    "listed_date": None,
                }
                for article, title in ((1, "甲"), (2, "乙"))
            ],
            "authors": {},
            "grades": ["Bplus", "Stub"],
            "importance": ["High"],
            "last_year": 2026,
        })
        name = f"directory-{sha256(saved.encode()).hexdigest()}.json"
        quality_pages.save(
            quality_pages.path_for(self.runtime, "en"),
            "<p>Fixture</p>",
            ("source",),
            resources={name: saved},
        )
        client = TestClient(create_app(self.runtime))
        expression = 'class("B", project="Video games", site="en")'
        response = client.get(
            "/article-list/query/",
            params={"expression": expression, "preview": "1"},
        )
        assert response.status_code == HTTPStatus.OK
        preview = response.json()
        assert preview["checks"][0]["status"] == "exists"
        assert preview["generation"] == self.index.generation
        query = {
            "view": "articles",
            "expression": expression,
            "query_generation": preview["generation"],
            "cells": ["Bplus:High"],
            "first": 2009,
            "last": 2026,
            "unknown": True,
        }
        url = "/article-list/resources/en/all/current/" + name
        encoded = urlsafe_b64encode(json.dumps(query).encode()).decode()
        response = client.get(url, params={"q": encoded})
        assert response.status_code == HTTPStatus.OK
        result = response.json()
        assert "cohort" not in result
        assert result["total"] == 1
        assert result["rows"][0][0] == 1
        assert result["counterparts"] == {"1": "First_game"}
        for hours, expected in ((1, HTTPStatus.OK), (2, HTTPStatus.NOT_FOUND)):
            query_index.publish(
                self.runtime,
                _NOW + dt.timedelta(hours=hours),
                _partitions(),
            )
            assert (
                client.get(url, params={"q": encoded}).status_code == expected
            )
        marker = self.runtime / QUERY_SERVICE_PATH
        marker.parent.mkdir(parents=True)
        marker.touch()
        live_result = {
            "generation": None,
            "observed_at": _NOW.isoformat(),
            "matches": [2],
            "unknown": 0,
            "counterparts": {"2": "Second_game"},
        }
        response_path = set(self.runtime.rglob("*"))
        with patch.object(
            transport,
            "run_query_worker",
            return_value=json.dumps(live_result).encode(),
        ) as worker:
            response = client.get(url, params={"q": encoded})
        assert response.status_code == HTTPStatus.OK
        result = response.json()
        assert result["rows"][0][0] == 2
        assert result["counterparts"] == {"2": "Second_game"}
        assert result["advanced"]["generation"] is None
        request = json.loads(worker.call_args.args[0])
        assert request["expression"] == expression
        assert request["ids"] == [1, 2]
        assert response_path == set(self.runtime.rglob("*"))
        response = client.get(
            "/article-list/query/",
            params={"expression": "cat("},
        )
        assert response.status_code == HTTPStatus.UNPROCESSABLE_CONTENT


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
    def test_pure_metadata_selects_without_an_index_or_title_checks() -> None:
        """Restrict negated evidence to the known candidate IDs."""
        source = '~author("Alice") & ~author("Bob")'
        first, second = predicates(tree := parse(source))
        checks = Mock(spec=TitleChecks)
        query = ArticleQuery(
            tree,
            None,
            _DEFAULT_OPTIONS,
            checks,
            metadata={
                first["start"]: Truth({1}, {2, 3, 90}),
                second["start"]: Truth({3}, {2, 4, 90}),
            },
        )
        assert query.preview() == []
        assert query.select(_CANDIDATES) == ({2}, 1)
        assert query.counterparts([2]) == {}
        assert checks.mock_calls == []

    @staticmethod
    def test_mixed_worker_uses_metadata_and_the_requested_wiki() -> None:
        """Reuse worker results for the same directory evidence."""
        source = 'author("Alice") | has_wiki("en")'
        tables = {(site, name): frame for site, name, frame in _partitions()}
        ids = [4, 3, 2, 1]
        results = transport.ArticleQueryResults()

        def worker(body: bytes) -> bytes:
            return json.dumps(evaluate(json.loads(body))).encode()

        with (
            patch.object(
                transport, "run_query_worker", side_effect=worker
            ) as run,
            patch.object(
                collection,
                "subjects",
                return_value={"en": tables["en", "subjects"]},
            ) as subjects,
            patch.object(
                collection,
                "_request_site",
                wraps=collection._request_site,  # ruff: ignore[private-member-access]
            ) as site,
        ):
            args = {"redirects": True, "variants": True}
            first = {0: Truth({3}, {1, 2})}
            saved = results.read(source, ids, metadata=first, **args)
            assert saved["matches"] == [1, 2, 3]
            assert saved["counterparts"] == {
                "1": "First_game",
                "2": "Second_game",
            }
            assert saved["unknown"] == 1
            assert results.read(source, ids, metadata=first, **args) == saved
            run.assert_called_once()
            subjects.assert_called_once_with(
                ids, include_counterpart=True, subject_site="zh"
            )
            assert [call.args[0] for call in site.call_args_list] == ["en"]
            changed = results.read(
                source, ids, metadata={0: Truth({4}, {3})}, **args
            )
            assert changed["matches"] == [1, 2, 4]
            assert changed["unknown"] == 0
            assert run.call_count == 2

    def test_worker_validates_masks_before_reading_replica_data(self) -> None:
        """Reject wrong offsets, encodings, overlaps and stray bits."""
        request = {
            "expression": 'author("Alice") | cat("Games")',
            "ids": [9, 2],
            "redirects": True,
            "variants": True,
        }
        with patch.object(collection, "subjects") as subjects:
            for masks in (
                None,
                {},
                {"1": ["AA==", "AA=="]},
                {"0": ["AA=="]},
                {"0": [None, "AA=="]},
                {"0": ["!!!!", "AA=="]},
                {"0": ["AB==", "AA=="]},
                {"0": ["AAAA", "AA=="]},
                {"0": ["BA==", "AA=="]},
                {"0": ["AQ==", "AQ=="]},
            ):
                with (
                    self.subTest(masks=masks),
                    self.assertRaises(ValueError),  # ruff: ignore[pytest-unittest-raises-assertion]
                ):
                    evaluate({**request, "metadata": masks})
            with self.assertRaises(ValueError):  # ruff: ignore[pytest-unittest-raises-assertion]
                evaluate({**request, "ids": None, "metadata": {}})
        subjects.assert_not_called()

    @staticmethod
    def test_metadata_preview_and_full_cohort_skip_replica_work() -> None:
        """Fit all term masks within the original worker byte budget."""
        source = " | ".join(['author("Alice")'] * MAX_QUERY_TERMS)
        ids = list(range(1, transport.MAX_COHORT + 1))
        truth = Truth({ids[0], ids[-1]}, {ids[1]})
        metadata = {term["start"]: truth for term in predicates(parse(source))}
        results = transport.ArticleQueryResults()

        def worker(body: bytes) -> bytes:
            assert len(body) <= transport.MAX_REQUEST_BYTES
            return json.dumps(evaluate(json.loads(body))).encode()

        with (
            patch.object(transport, "run_query_worker", side_effect=worker),
            patch.object(collection, "subjects") as subjects,
            patch.object(collection, "_request_site") as site,
        ):
            preview = results.read(source, None, redirects=True, variants=True)
            selected = results.read(
                source, ids, redirects=True, variants=True, metadata=metadata
            )
        assert preview["checks"] == []
        assert selected["matches"] == [ids[0], ids[-1]]
        assert selected["unknown"] == len(ids) - 3
        subjects.assert_not_called()
        site.assert_not_called()


class TestEnglishQueryScope(TestCase):
    """Resolve English page IDs and cross-wiki title facts."""

    @staticmethod
    def test_matches_and_unknown_counterparts_use_english_subject_ids() -> (
        None
    ):
        """Follow a verified counterpart and keep an unresolved link."""
        ids = [1001, 1002, 1003]
        english = pl.DataFrame(
            [(page_id, f"Game_{page_id}", page_id + 100) for page_id in ids],
            schema={
                "page_id": pl.Int64,
                "title": pl.String,
                "talk_id": pl.Int64,
            },
            orient="row",
        )
        chinese = pl.DataFrame(
            [(1002, "新标题", 99)], schema=english.schema, orient="row"
        )
        links = pl.DataFrame({
            "page_id": [1001, 1002],
            "zh_title": ["旧 标题", "未创建"],
        })
        titles = pl.DataFrame(
            [
                ("0:旧_标题", 85, "0:新标题"),
                ("0:未创建", None, None),
                ("0:新标题", 1002, None),
            ],
            schema=query_index.SCHEMAS["titles"],
            orient="row",
        )
        assessments = pl.DataFrame(
            [(page_id, "Video games", "B", "High") for page_id in ids],
            schema=query_index.SCHEMAS["assessment"],
            orient="row",
        )
        request = {
            "ids": ids,
            "redirects": True,
            "variants": True,
            "subject_site": "en",
        }
        with (
            patch.object(
                collection.replica,
                "subject_pages",
                side_effect=[english, chinese] * 2,
            ) as pages,
            patch.object(
                collection, "chinese_sitelinks", return_value=links
            ) as sitelinks,
            patch.object(collection, "english_sitelinks") as other,
            patch.object(
                collection, "title_facts", return_value=titles
            ) as facts,
            patch.object(
                collection.replica,
                "assessments",
                return_value=(assessments, set(ids)),
            ) as observed,
        ):
            linked = evaluate({
                **request,
                "expression": 'class("B") & has_wiki("zh")',
            })
            unlinked = evaluate({
                **request,
                "expression": 'class("B") & ~has_wiki("zh")',
            })
        assert linked["matches"] == [1001]
        assert linked["counterparts"] == {1001: "新标题"}
        assert unlinked["matches"] == [1003]
        assert unlinked["counterparts"] == {}
        assert linked["unknown"] == unlinked["unknown"] == 1
        assert pages.call_args_list[0].args == ("enwiki", ids)
        assert pages.call_args_list[1].args[0] == "zhwiki"
        assert pages.call_args_list[1].args[1].to_list() == [1002]
        assert [call.args for call in sitelinks.call_args_list] == [(ids,)] * 2
        assert [call.args[0] for call in facts.call_args_list] == [
            "zhwiki"
        ] * 2
        assert all(
            call.args[0] == "enwiki" for call in observed.call_args_list
        )
        assert set(observed.call_args.args[1]) == set(ids)
        other.assert_not_called()

    @staticmethod
    def test_preview_cache_keeps_same_expression_separate_by_wiki() -> None:
        """Check defaults without reading any candidate subjects."""
        results = transport.ArticleQueryResults()
        source = 'class("B")'
        options = {"redirects": True, "variants": True}

        def worker(body: bytes) -> bytes:
            return json.dumps(evaluate(json.loads(body))).encode()

        with (
            patch.object(
                transport, "run_query_worker", side_effect=worker
            ) as run,
            patch.object(collection, "subjects") as subjects,
            patch.object(
                collection.replica,
                "project_names",
                side_effect=[
                    pl.DataFrame({"project": ["电子游戏"]}),
                    pl.DataFrame({"project": ["Video games"]}),
                ],
            ) as projects,
        ):
            zh = results.read(source, None, **options)
            en = results.read(source, None, subject_site="en", **options)
            assert (
                results.read(source, None, subject_site="en", **options) == en
            )
        assert zh["checks"][0]["entered"] == "电子游戏"
        assert zh["checks"][0]["site"] == "zh"
        assert en["checks"][0]["entered"] == "Video games"
        assert en["checks"][0]["site"] == "en"
        assert [call.args for call in projects.call_args_list] == [
            ("zhwiki",),
            ("enwiki",),
        ]
        assert "subject_site" not in json.loads(run.call_args_list[0].args[0])
        assert (
            json.loads(run.call_args_list[1].args[0])["subject_site"] == "en"
        )
        subjects.assert_not_called()

    def test_validates_site_and_handles_larger_english_cohorts(self) -> None:
        """Keep larger English selections within the worker's limits."""
        results = transport.ArticleQueryResults()
        ids = list(range(1, transport.MAX_COHORT + 2))
        source = 'author("Alice")'
        options = {"redirects": True, "variants": True}
        metadata = {0: Truth({ids[-1]}, set())}

        def worker(body: bytes) -> bytes:
            return json.dumps(evaluate(json.loads(body))).encode()

        with (
            patch.object(transport, "run_query_worker", side_effect=worker),
            patch.object(collection, "subjects") as subjects,
        ):
            selected = results.read(
                source, ids, subject_site="en", metadata=metadata, **options
            )
            with self.assertRaises(OSError):  # ruff: ignore[pytest-unittest-raises-assertion]
                results.read(source, ids, metadata=metadata, **options)
            for site in ("de", ["en"], None):
                with (
                    self.subTest(site=site),
                    self.assertRaises(ValueError),  # ruff: ignore[pytest-unittest-raises-assertion]
                ):
                    evaluate({
                        **options,
                        "expression": 'cat("Games")',
                        "ids": [1001],
                        "subject_site": site,
                    })
        assert selected["matches"] == [ids[-1]]
        assert selected["unknown"] == len(ids) - 1
        subjects.assert_not_called()


class TestLiveArticleQuery(TestCase):
    """Count worker admissions through the public query routes."""

    def setUp(self) -> None:
        """Serve a paginated fixture with a timed worker stub."""
        self.runtime = Path(self.enterContext(TemporaryDirectory())).resolve()
        marker = self.runtime / QUERY_SERVICE_PATH
        marker.parent.mkdir(parents=True)
        marker.touch()
        self.url = self._save_directory()
        self.client = self.enterContext(TestClient(create_app(self.runtime)))
        self.clock = self.enterContext(
            patch.object(transport, "monotonic", return_value=0.0),
        )
        self.worker = self.enterContext(
            patch.object(
                transport,
                "run_query_worker",
                side_effect=self._live_response,
                autospec=True,
            ),
        )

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
                    "grade": "Bplus" if page_id <= 12 else "Stub",
                    "importance": "High",
                    "listed_date": None,
                }
                for page_id in range(1, 15)
            ],
            "authors": {},
            "grades": ["Bplus", "Stub"],
            "importance": ["High"],
            "last_year": 2026,
        })
        name = f"directory-{sha256(saved.encode()).hexdigest()}.json"
        quality_pages.save(
            quality_pages.path_for(
                self.runtime, locale, all_grades=all_grades
            ),
            "<p>Fixture</p>",
            (source,),
            resources={name: saved},
        )
        cohort = "all" if all_grades else "0"
        return f"/article-list/resources/{locale}/{cohort}/current/{name}"

    def _live_response(self, body: bytes) -> bytes:
        """Return matching IDs from a single timed observation."""
        ids = json.loads(body)["ids"]
        stamp = _NOW + dt.timedelta(seconds=self.clock.return_value)
        result = (
            {"checks": []}
            if ids is None
            else {
                "matches": ids,
                "unknown": 0,
                "counterparts": {
                    page_id: f"English_{page_id}" for page_id in ids
                },
            }
        )
        return json.dumps({
            **result,
            "generation": None,
            "observed_at": stamp.isoformat(),
        }).encode()

    def _preview(self, **options: str) -> Response:
        """Read the filter editor endpoint.

        Returns:
            The parser response or advisory title checks.
        """
        return self.client.get(
            "/article-list/query/",
            params={"expression": _LIVE_EXPRESSION, "preview": "1", **options},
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
            The directory page or its error response.
        """
        return self.client.get(
            url or self.url,
            headers={"Accept": "text/html"} if html else None,
            params={
                "q": encode_directory_query({
                    "view": "articles",
                    "cells": ["Bplus:High"],
                    "expression": _LIVE_EXPRESSION,
                    **options,
                })
            },
        )

    def test_repeated_precheck_and_pagination_reuse_replica_work(self) -> None:
        """Reuse one advisory read and one cohort evaluation."""
        assert self._preview(preview="0").status_code == HTTPStatus.OK
        self.worker.assert_not_called()
        preview = self._preview().json()
        assert self._preview().json() == preview
        self.worker.assert_called_once()

        first = self._page().json()
        assert first["total"] == 12
        assert len(first["rows"]) == 10
        second = self._page(page=2).json()
        assert [row[0] for row in second["rows"]] == [11, 12]
        assert second["counterparts"] == {
            "11": "English_11",
            "12": "English_12",
        }
        sorted_page = self._page(page=2, column=1, descending=True).json()
        assert [row[0] for row in sorted_page["rows"]] == [2, 1]
        assert (
            sorted_page["advanced"] == second["advanced"] == first["advanced"]
        )
        assert self._page(size=20).json()["total"] == 12
        fragment = self._page(page=2, html=True)
        assert fragment.status_code == HTTPStatus.OK
        assert 'data-page-id="11"' in fragment.text
        assert "English 11" in fragment.text
        assert self._page().json() == first
        assert self.worker.call_count == 2

    def test_query_inputs_and_presets_have_separate_results(self) -> None:
        """Miss on changed inputs or locale."""
        translated = self._save_directory(locale="zh-hant")
        expanded = self._save_directory(all_grades=True)
        for options in (
            {},
            {"expression": " " + _LIVE_EXPRESSION},
            {"query_redirects": False},
            {"query_variants": False},
            {"cells": ["Stub:High"]},
            {"search": "Game 01"},
        ):
            assert self._page(**options).status_code == HTTPStatus.OK
        assert self._page(translated).status_code == HTTPStatus.OK
        assert self._page(expanded).status_code == HTTPStatus.OK
        bodies = [
            json.loads(call.args[0]) for call in self.worker.call_args_list
        ]
        assert len(bodies) == 8
        assert bodies[4]["ids"] == [13, 14]
        assert bodies[5]["ids"] == [1]
        assert bodies[0] == bodies[6] == bodies[7]

    def test_saved_replacement_invalidates_even_identical_directory(
        self,
    ) -> None:
        """Recheck the live result after replacing the saved preset."""
        assert self._page().status_code == HTTPStatus.OK
        assert self._save_directory(source="second") == self.url
        assert self._page().status_code == HTTPStatus.OK
        assert self.worker.call_count == 2
        self._save_directory(source="third", prefix="New")
        assert self._page().status_code == HTTPStatus.OK
        self._save_directory(source="fourth", prefix="Latest")
        assert self._page().status_code == HTTPStatus.NOT_FOUND
        assert self.worker.call_count == 3

    def test_cache_expires_even_after_a_recent_hit(self) -> None:
        """Measure freshness from when the worker started."""
        preview = self._preview().json()
        selected = self._page().json()["advanced"]
        self.clock.return_value = 59.0
        assert self._preview().json() == preview
        assert self._page(page=2).json()["advanced"] == selected
        assert self.worker.call_count == 2
        self.clock.return_value = 60.0
        assert self._preview().json()["observed_at"] != preview["observed_at"]
        fresh = self._page(page=2).json()["advanced"]
        assert fresh["observed_at"] != selected["observed_at"]
        assert self.worker.call_count == 4

    def test_failed_refresh_cannot_reuse_an_expired_result(self) -> None:
        """Retry worker errors and invalid payloads."""
        assert self._page().status_code == HTTPStatus.OK
        self.clock.return_value = 60.0
        wrong_scope = b'{"ids":[99]}'
        self.worker.side_effect = [
            OSError("Worker timed out"),
            b"not valid JSON",
            self._live_response(wrong_scope),
        ]
        for _ in range(3):
            assert self._page().status_code == HTTPStatus.SERVICE_UNAVAILABLE
        self.worker.side_effect = self._live_response
        assert self._page().status_code == HTTPStatus.OK
        assert self._page().status_code == HTTPStatus.OK
        assert self.worker.call_count == 5

    def test_cache_evicts_within_entry_and_byte_limits(self) -> None:
        """Evict response entries in least recently used order."""
        first, second, third = (
            _LIVE_EXPRESSION + " " * count for count in range(3)
        )
        with patch.object(transport, "_MAX_CACHE_ENTRIES", 2):
            for expression in (first, second, first, third, first, second):
                assert (
                    self._preview(expression=expression).status_code
                    == HTTPStatus.OK
                )
        assert self.worker.call_count == 4

        size = len(self._live_response(b'{"ids":null}'))
        with patch.object(transport, "_MAX_CACHE_BYTES", size):
            for expression in (fourth := " " + first, first, fourth):
                assert (
                    self._preview(expression=expression).status_code
                    == HTTPStatus.OK
                )
        assert self.worker.call_count == 7

    def test_worker_admission_still_rejects_concurrent_requests(self) -> None:
        """Preserve the shared directory and preview admission gate."""
        entered = Event()
        release = Event()

        def hold(body: bytes) -> bytes:
            entered.set()
            release.wait(timeout=5)
            return self._live_response(body)

        self.worker.side_effect = hold
        with ThreadPoolExecutor(max_workers=1) as pool:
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
        self.worker.assert_called_once()


class TestCategoryCollection(TestCase):
    """Keep minimum distance when a category graph loops."""

    @staticmethod
    def test_live_assessment_uses_current_cohort_only() -> None:
        """Read assessment facts on demand without a complete graph."""
        tables = {(site, name): frame for site, name, frame in _partitions()}
        scope = {"zh": tables["zh", "subjects"]}
        with (
            patch.object(collection, "subjects", return_value=scope) as select,
            patch(
                "shared.sources.quarry.article_query.assessments",
                return_value=(tables["zh", "assessment"], set(_CANDIDATES)),
            ),
            patch("shared.sources.quarry.article_query.edges") as edges,
        ):
            result = evaluate({
                "expression": 'class("小作品")',
                "ids": _CANDIDATES,
                "redirects": True,
                "variants": True,
            })
        select.assert_called_once_with(
            _CANDIDATES, include_counterpart=False, subject_site="zh"
        )
        edges.assert_not_called()
        assert result["matches"] == [1]
        assert result["unknown"] == 0
        assert result["generation"] is None

    @staticmethod
    def test_cycle_closure() -> None:
        """Return the direct category and its ancestor exactly once."""
        links = {1: "14:Child", 20: "14:Parent", 30: "14:Child"}
        page_ids = {"14:Child": 20, "14:Parent": 30}

        def category_edges(
            _wiki: str,
            _kind: str,
            ids: list[int],
            _limit: int,
        ) -> tuple[pl.DataFrame, set[int]]:
            return (
                pl.DataFrame(
                    [(page, links[page]) for page in ids],
                    schema={"page_id": pl.Int64, "key": pl.String},
                    orient="row",
                ),
                set(ids),
            )

        def title_facts(_wiki: str, keys: pl.Series) -> pl.DataFrame:
            return pl.DataFrame(
                [(key, page_ids[key]) for key in keys],
                schema={"key": pl.String, "page_id": pl.Int64},
                orient="row",
            )

        with (
            patch.object(
                collection.replica,
                "edges",
                side_effect=category_edges,
            ),
            patch.object(
                collection.replica,
                "titles",
                side_effect=title_facts,
            ),
        ):
            paths, coverage = collection._category_paths("zhwiki", [1])  # ruff: ignore[private-member-access]
        assert paths.sort("depth").rows() == [
            (1, "14:Child", 0),
            (1, "14:Parent", 1),
        ]
        assert coverage["depth"].item() == 5
