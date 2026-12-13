"""Verify quality charts, native rows and read-only HTTP."""

# Fixture identities, coverage and percentile endpoints are explicit.
# ruff: file-ignore[magic-value-comparison]

from __future__ import annotations

import datetime as dt
import json
import re
import unittest
from http import HTTPStatus
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import call, patch

import polars as pl
from starlette.testclient import TestClient
from status_fixtures import status_snapshot

from data import pageviews
from data.articles import (
    current_quality,
    quality_analysis as store,
    quality_pages,
)
from data.runtime.status import save_status
from shared.assessment_profiles import assessment_profile
from shared.deployment import project_version
from webservice.pages import prepare_quality_view, render_quality_analysis
from webservice.presentation import Interface
from webservice.quality_analysis import quality_analysis_context
from webservice.quality_directory import encode_directory_query
from webservice.quality_pages import prepare_quality_pages
from webservice.server import create_app

_NOW = dt.datetime(2026, 11, 13, 12, tzinfo=dt.UTC)


def analysis_fixture() -> dict:
    """Provide saved summaries and a complete list with unknown values.

    Returns:
        One current cohort with known, zero and pending measurements.
    """
    summary = {
        "pages": 2,
        "measured": 1,
        "dated": 1,
        "median_characters": 1000.0,
        "central_68_low": 1000.0,
        "central_68_high": 1000.0,
        "central_95_low": 1000.0,
        "central_95_high": 1000.0,
    }
    return {
        "available": True,
        "observed_at": _NOW.isoformat(),
        "coverage": {
            "total": 3,
            "measured": 2,
            "dated": 2,
            "median_characters": 500,
        },
        "grade_totals": [
            {"grade": "FA", **summary},
            {"grade": "Bplus", **summary, "pages": 1},
        ],
        "importance_available": True,
        "importance_totals": [
            {"importance": code, "pages": 1, "measured": 1, "dated": 1}
            for code in ("High", "Low", "Unknown")
        ],
        "year_totals": [
            {"year": 2026, "grade": "FA", "pages": 1},
            {"year": 2025, "grade": "Bplus", "pages": 1},
        ],
        "years": [
            {"year": 2026, "pages": 1, "grades": {"FA": 1}},
            {"year": 2025, "pages": 1, "grades": {"Bplus": 1}},
        ],
        "lengths_available": True,
        "lengths": [
            {"group": "grade", "grade": grade, "importance": None, **summary}
            for grade in ("FA", "GA", "Bplus")
        ]
        + [
            {
                "group": "importance",
                "grade": None,
                "importance": importance,
                **summary,
            }
            for importance in ("Top", "High", "Mid", "Low")
        ],
        "articles": [
            {
                "page_id": index,
                "title": title,
                "grade": grade,
                "importance": importance,
                "listed_date": date,
                "listed_oldid": 456 if date else None,
                "source_bytes": 12345,
                "prose_words": words,
                "prose_characters": words,
                "prose_bytes": words * 4 if words is not None else None,
                "article_revision_id": 123 + index,
                "talk_revision_id": 456 + index,
                "measured_at": _NOW.isoformat() if words is not None else None,
            }
            for index, title, grade, importance, date, words in (
                (
                    1,
                    'Game <script> & "name"',
                    "FA",
                    "High",
                    "2026-01-01",
                    1000,
                ),
                (2, "Pending 遊戲", "FA", "Unknown", None, None),
                (3, "Bplus list", "Bplus", "Low", "2025-12-31", 0),
            )
        ],
    }


def _article_frame() -> pl.DataFrame:
    """Prepare retained source article measurements for HTTP fixtures.

    Returns:
        The typed, measured and pending article cohort.
    """
    return pl.DataFrame(
        [
            {
                **source,
                "talk_page_id": source["page_id"] + 100,
                "listed_date": dt.date.fromisoformat(source["listed_date"])
                if source["listed_date"]
                else None,
                "observed_at": _NOW,
                "measurement_contract": "http-fixture:1",
                "measured_at": _NOW
                if source["prose_words"] is not None
                else None,
                "attempted_at": _NOW,
            }
            for source in analysis_fixture()["articles"]
        ],
        schema=store.ARTICLE_SCHEMA,
    )


class QualityAnalysisPresentationTests(unittest.TestCase):
    """Preserve coverage and the complete native article list."""

    @staticmethod
    def test_unknown_dates_note_requires_a_nonzero_count() -> None:
        """Show the note only when the overview has undated articles."""
        data = analysis_fixture()
        output = render_quality_analysis(data, None, None, "zh-hans", _NOW)
        assert "另有1篇条目未获取评级时间。" in output
        data["coverage"]["dated"] = data["coverage"]["total"]
        output = render_quality_analysis(data, None, None, "zh-hans", _NOW)
        assert "另有0篇条目未获取评级时间。" not in output
        assert '未获取评级时间。" hidden></span>' in output
        assert "年份代表讨论页专题横幅评级最后变更时间" in output

    @staticmethod
    def test_coverage_cards_keep_zeroes_and_independent_clocks() -> None:
        """Advance preparation times and retain coverage counts."""
        source = analysis_fixture()
        source["articles"][0]["authorship_available"] = True
        source["articles"][0]["authorship_editors"] = []
        cards = {
            card["key"]: card
            for card in quality_analysis_context(source, Interface("en"))[
                "quality_analysis"
            ]["coverage_cards"]
        }
        assert {key: row["count"] for key, row in cards.items()} == {
            "total": "3",
            "authorship": "1",
            "dates": "2",
            "length": "2",
        }
        assert cards["length"]["updated_at"] == _NOW.isoformat()
        assert cards["total"]["updated_at"] == source["observed_at"]
        assert cards["authorship"]["updated_at"] is None
        assert cards["dates"]["updated_at"] is None
        source["coverage_updated_at"] = {
            "authorship": "2026-11-12T01:00:00Z",
            "dates": "2026-11-12T02:00:00Z",
        }
        updated = quality_analysis_context(source, Interface("en"))[
            "quality_analysis"
        ]["coverage_cards"]
        assert [card["key"] for card in updated] == [
            "total",
            "length",
            "dates",
            "authorship",
        ]
        assert updated[1]["updated_at"] == _NOW.isoformat()
        assert updated[2]["updated_at"] == "2026-11-12T02:00:00Z"
        assert updated[3]["updated_at"] == "2026-11-12T01:00:00Z"
        for prepared_at in ("2026-11-14T00:00:00Z", "2026-11-14T01:00:00Z"):
            source["prepared_at"] = prepared_at
            prepared = quality_analysis_context(source, Interface("en"))[
                "quality_analysis"
            ]["coverage_cards"]
            assert prepared[:2] == updated[:2]
            assert [card["count"] for card in prepared] == [
                card["count"] for card in updated
            ]
            assert [card["updated_at"] for card in prepared[2:]] == [
                prepared_at,
                prepared_at,
            ]

    @staticmethod
    def test_missing_banner_date_preserves_listing_provenance() -> None:
        """Keep milestone and proof when the table date is unknown."""
        source = analysis_fixture()
        article = source["articles"][0]
        article.update(
            title="PlayStation_5",
            listed_review_link="#Review",
            authors=["Main author"],
            authorship_available=True,
            authorship_start_revision=11,
            authorship_end_revision=22,
            authorship_start_timestamp="2000-01-01T00:00:00Z",
            authorship_end_timestamp="2026-01-01T23:59:59Z",
            authorship_eligible_bytes=100,
            authorship_editors=[
                {
                    "editor": "1",
                    "name": "Main author",
                    "share": 0.6,
                    "bytes": 60,
                },
                {
                    "editor": "0|192.0.2.1",
                    "name": None,
                    "share": 0.2,
                    "bytes": 20,
                },
                {"editor": "2", "name": "Boundary", "share": 0.1, "bytes": 10},
                {"editor": "3", "name": "Other", "share": 0.1, "bytes": 10},
            ],
        )
        row = quality_analysis_context(source, Interface("en"))[
            "quality_analysis"
        ]["articles"][0]
        assert row["title_label"] == "PlayStation 5"
        assert "PlayStation_5" in row["url"]
        assert row["listed_oldid"] == 456
        assert row["assessment_date"] is None
        assert row["date_label"] is None
        assert row["review_url"] is None
        assert row["milestone_date"] == "2026-01-01"
        assert row["milestone_date_label"] == Interface("en").date(
            "2026-01-01",
        )
        proof = row["authorship"]
        assert proof["range_start"]["url"].endswith("oldid=11")
        assert proof["range_end"]["url"].endswith("oldid=22")
        assert [editor["name"] for editor in proof["editors"]] == [
            "Main author",
            "192.0.2.1",
            "Boundary",
            "Other",
        ]
        assert (
            "Special%3AContributions%2F192.0.2.1" in proof["editors"][1]["url"]
        )

    @staticmethod
    def test_word_only_measurements_are_not_presented_as_characters() -> None:
        """Keep missing characters distinct from word evidence."""
        source = analysis_fixture()
        source["articles"][0].pop("prose_characters")
        source["coverage"].pop("median_characters")
        source["coverage"]["median_words"] = 9876
        result = quality_analysis_context(source, Interface("en"))[
            "quality_analysis"
        ]
        assert result["median"] == "—"
        assert result["articles"][0]["characters_label"] == "—"

    @staticmethod
    def test_context_uses_precomputed_totals_and_retains_unknowns() -> None:
        """Keep zero, missing data and listing evidence distinct."""
        source = analysis_fixture()
        source["coverage"]["median_characters"] = 9876
        source["articles"][1]["source_bytes"] = None
        source["articles"][2]["source_bytes"] = 0
        context = quality_analysis_context(source, Interface("en"))[
            "quality_analysis"
        ]
        assert context["median"] == "9\N{THIN SPACE}876"
        assert context["articles"][1]["characters_label"] == "—"
        assert context["articles"][2]["characters_label"] == "0.0"
        assert [row["source_label"] for row in context["articles"]] == [
            "13",
            "—",
            "0",
        ]
        assert context["articles"][0]["source_bytes"] == 12345
        assert context["articles"][1]["date_label"] is None
        assert context["articles"][0]["review_url"] is None
        assert context["articles"][0]["source_url"].endswith("oldid=124")
        source["articles"][0]["listed_oldid"] = 999999
        evidence = quality_analysis_context(source, Interface("en"))[
            "quality_analysis"
        ]["articles"][0]
        assert evidence["review_url"] is None
        source["articles"][0]["listed_oldid"] = None
        assert (
            quality_analysis_context(source, Interface("en"))[
                "quality_analysis"
            ]["articles"][0]["review_url"]
            is None
        )
        assert context["years"][0]["segments"][0]["grade"] == "Bplus"

    @staticmethod
    def test_localized_native_rows_and_chart_data() -> None:
        """Keep complete native rows and supply browser chart inputs."""
        for locale in ("en", "zh-hans", "zh-hant"):
            output = render_quality_analysis(
                analysis_fixture(),
                None,
                None,
                locale,
                _NOW,
            )
            assert Interface(locale).text("quality_analysis.heading") in output
            assert output.count("data-analysis-row ") == 3
            assert 'id="analysis-method"' not in output
            assert 'href="#analysis-method"' not in output
            assert 'data-grade="Bplus"' in output
            assert "data-analysis-row hidden" not in output
            assert "Game &lt;script&gt;" in output
            assert "Game <script>" not in output
            assert 'data-sort="0" class="analysis-number">0' in output
            assert 'href="/article-list/"' in output
            assert "quality_analysis.js" in output
            assert "oldid=94091952" not in output
            assert "sandbox analysis" not in output
            assert 'data-quality-chart="grades"' in output
            assert 'data-quality-chart="importance"' in output
            assert 'data-quality-chart="years"' in output
            assert 'data-chart-renderer="matplotlib"' not in output
            assert "data-analysis-filter-note" not in output
            assert "oldid=456" not in output
            assert "analysis-review" not in output

    @staticmethod
    def test_distribution_groups_articles_before_lists_and_unassessed() -> (
        None
    ):
        """Keep class counts in the requested order for every locale."""
        source = analysis_fixture()
        expected = [
            "FA",
            "A",
            "GA",
            "Bplus",
            "B",
            "C",
            "Start",
            "Stub",
            "FL",
            "AL",
            "BL",
            "CL",
            "List",
            "SL",
            "Unassessed",
        ]
        source["grade_totals"] = [
            {**source["grade_totals"][0], "grade": code, "pages": index + 1}
            for index, code in enumerate(reversed(expected))
        ]
        counts = {row["grade"]: row["pages"] for row in source["grade_totals"]}
        for locale in ("en", "zh-hans", "zh-hant"):
            context = quality_analysis_context(source, Interface(locale))[
                "quality_analysis"
            ]
            assert [row["grade"] for row in context["grades"]] == expected
            assert {
                row["grade"]: row["pages"] for row in context["grades"]
            } == counts

    @staticmethod
    def test_year_and_prose_chart_inputs() -> None:
        """Preserve the annual and prose chart inputs."""
        source = analysis_fixture()
        context = quality_analysis_context(source, Interface("en"))[
            "quality_analysis"
        ]
        assert [row["year"] for row in context["years"]] == [2025, 2026]
        for row in context["years"]:
            assert row["segments"][0]["count"] > 0
        assert [row["grade"] for row in context["grade_lengths"]] == [
            "FA",
            "GA",
            "Bplus",
        ]
        assert [
            row["importance"] for row in context["importance_lengths"]
        ] == [
            "Top",
            "High",
            "Mid",
            "Low",
        ]
        output = render_quality_analysis(source, None, None, "en", _NOW)
        assert 'data-quality-chart="years"' in output
        assert 'data-chart-year="2026"' in output
        assert "data-quality-figures=" not in output
        assert 'data-quality-length="grade:FA"' in output
        assert 'class="analysis-mini-violin"' not in output
        assert 'id="analysis-lengths"' not in output
        assert "PlayStation 5" not in output
        assert 'data-analysis-violin="FL"' not in output
        source.update(lengths=[], lengths_available=False)
        for article in source["articles"]:
            article["prose_characters"] = None
        pending = render_quality_analysis(source, None, None, "en", _NOW)
        assert "data-statistic=" not in pending
        assert pending.count("data-analysis-row ") == 3
        assert 'data-quality-chart="years"' in pending

    @staticmethod
    def test_unassessed_gray_and_compact_labels_match_all_presentations() -> (
        None
    ):
        """Share page colors and labels with the browser catalog."""
        source = analysis_fixture()
        source["articles"][0]["grade"] = "Unassessed"
        source["articles"][0]["importance"] = "Unknown"
        source["articles"][1]["grade"] = "FL"
        source["grade_totals"][0]["grade"] = "Unassessed"
        source["lengths"][0]["grade"] = "Unassessed"
        source["years"][0]["grades"] = {"Unassessed": 1}
        source["selection"] = {
            "cells": [],
            "last_year": 2026,
            "articles": source["articles"],
            "defaults": [{"articles": source["articles"]}],
            "authors": [],
        }
        for locale in ("en", "zh-hans", "zh-hant"):
            interface = Interface(locale)
            result = quality_analysis_context(source, interface)[
                "quality_analysis"
            ]
            assert (
                next(
                    row["color"]
                    for row in result["grades"]
                    if row["grade"] == "Unassessed"
                )
                == "#72989c"
            )
            assert result["articles"][0]["grade_color"] == "#72989c"
            assert result["articles"][0]["importance_color"] == "#72989c"
            assert result["lengths"][0]["color"] == "#72989c"
            assert result["years"][1]["segments"][0]["color"] == "#72989c"
            catalog = result["matrix"]
            grade = next(
                row
                for row in catalog["grades"]
                if row["value"] == "Unassessed"
            )
            importance = next(
                row
                for row in catalog["importance"]
                if row["value"] == "Unknown"
            )
            assert grade["color"] == importance["color"] == "#72989c"
            unknown = (
                "???"
                if locale == "en"
                else interface.text(
                    "assessment.importance.Unknown",
                )
            )
            assert result["articles"][0]["importance_label"] == unknown
            assert importance["label"] == unknown
            if locale == "en":
                assert result["grade_groups"][0]["label"] == "FC"
                assert (
                    interface.text("quality_analysis.matrix_article")
                    == "Prose"
                )
                assert interface.text("quality_analysis.matrix_list") == "List"
            for article in result["articles"]:
                assessment = "class" if locale == "en" else "short_class"
                code = article["grade"]
                expected = (
                    "???"
                    if locale == "en" and code == "Unassessed"
                    else (interface.text(f"assessment.{assessment}.{code}"))
                )
                assert article["grade_label"] == expected
                metadata = next(
                    row
                    for row in catalog["grades"]
                    if row["value"] == article["grade"]
                )
                assert metadata["article_label"] == expected
                assert metadata["label"] == expected

    @staticmethod
    def test_pies_use_full_counts_and_default_class_palette() -> None:
        """Preserve circular geometry and default class colors."""
        source = analysis_fixture()
        context = quality_analysis_context(source, Interface("en"))[
            "quality_analysis"
        ]
        profile = assessment_profile("zhwiki", "电子游戏")
        assert context["grades"][0]["share_label"] == "66.7%"
        assert context["grades"][0]["pages"] == 2
        assert context["grades"][0]["color"] == profile.color("FA", "class")
        assert context["grades"][0]["color"] != profile.color(
            "FA",
            "class",
            variant="analysis",
        )
        assert context["years"][1]["segments"][0]["color"] == profile.color(
            "FA",
            "class",
        )
        assert [row["importance"] for row in context["importance_totals"]] == [
            "High",
            "Low",
            "Unknown",
        ]
        assert context["articles"][0]["grade_color"] == profile.color(
            "FA",
            "class",
        )
        source["grade_totals"] = [{"grade": "FA", "pages": 3}]
        full = quality_analysis_context(source, Interface("en"))[
            "quality_analysis"
        ]["grades"][0]
        assert full["share_label"] == "100.0%"
        source.update(importance_totals=[], importance_available=False)
        output = render_quality_analysis(source, None, None, "en", _NOW)
        assert (
            Interface("en").text("quality_analysis.importance_pending")
            in output
        )
        assert 'data-quality-chart="grades"' in output
        assert 'data-quality-chart="importance"' not in output
        assert output.count("data-analysis-row ") == 3

    @staticmethod
    def test_unavailable_and_empty_states_without_method_content() -> None:
        """Distinguish missing analysis from an empty cohort."""
        missing = render_quality_analysis(
            {"available": False},
            None,
            None,
            "en",
            _NOW,
        )
        assert Interface("en").text("quality_analysis.unavailable") in missing
        assert 'href="#analysis-overview"' in missing
        assert 'id="analysis-method"' not in missing
        empty = render_quality_analysis(
            {"available": True},
            None,
            None,
            "en",
            _NOW,
        )
        assert 'class="analysis-mini-violin"' not in empty
        assert 'id="analysis-lengths"' not in empty
        assert 'id="analysis-articles"' in empty
        assert "data-analysis-row " not in empty


class QualityAnalysisHTTPTests(unittest.TestCase):
    """Read immutable report generations without source acquisition."""

    @staticmethod
    def test_retained_html_refreshes_query_labels() -> None:
        """Deliver the current editor catalog with HTML-only presets."""
        marker = "<div data-article-query='"
        saved = marker + """{"heading": "Old filter"}'></div><p>Saved</p>"""
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            client = TestClient(create_app(runtime))
            for locale in ("en", "zh-hans", "zh-hant"):
                preset = quality_pages.path_for(runtime, locale)
                quality_pages.save(preset, saved, ())
                response = client.get(f"/article-list/?lang={locale}")
                remainder = response.text.partition(marker)[2]
                payload, _, tail = remainder.partition("'")
                assert tail == "></div><p>Saved</p>"
                labels = json.loads(payload)
                for key in ("heading", "created", "last_edit", "author"):
                    assert labels[key] == Interface(locale).text(
                        f"article_query.{key}"
                    )

    def test_retained_html_uses_current_contribution_controls(self) -> None:
        """Render current search controls around saved article rows."""
        legacy_controls = (
            '<div class="form-options">'
            '<input type="checkbox" data-analysis-author-role>'
            '<input type="checkbox" data-analysis-author-all></div>'
        )
        retained_radios = (
            '<fieldset class="form-fieldset">'
            '<div class="form-options analysis-contribution-options">'
            '<div><div><input type="radio" data-analysis-author-role>'
            "</div></div></div></fieldset>"
        )
        for accordion, controls in (
            ("cdx-accordion", legacy_controls),
            (
                "cdx-accordion cdx-accordion--separation-divider",
                retained_radios,
            ),
        ):
            with (
                self.subTest(accordion=accordion),
                TemporaryDirectory() as directory,
            ):
                saved = (
                    f'<details class="{accordion}" open data-analysis-filters>'
                    '<datalist id="analysis-author-names"></datalist>\n'
                    f"{controls}</details>"
                    '<dl class="article-list-guide" aria-label="Old guide">'
                    "\n<div><dt>Page length</dt>"
                    "<dd>Old instructions</dd></div>\n"
                    "</dl>\n"
                    '<div class="analysis-directory" data-quality-analysis '
                    'data-sort-caption="Sort" '
                    'data-result-count="Obsolete total">'
                    '<p role="status" data-analysis-result-count></p>'
                    "<table><tr><td>Saved article</td></tr></table></div>"
                )
                runtime = Path(directory)
                preset = quality_pages.path_for(runtime, "en")
                quality_pages.save(preset, saved, ())
                client = TestClient(create_app(runtime))
                response = client.get("/article-list/?lang=en")
                assert response.status_code == HTTPStatus.OK
                assert "cdx-accordion--separation-outline" in response.text
                assert "article-list-guide" not in response.text
                assert "Old instructions" not in response.text
                assert response.text.count('name="contribution-role"') == 3
                assert response.text.count("data-analysis-creator-only") == 1
                assert response.text.count("#help-notice") == 3
                assert "Obsolete total" not in response.text
                assert "data-analysis-page-status" in response.text
                assert "Saved article" in response.text

    @staticmethod
    def test_missing_store_does_not_create_runtime_files() -> None:
        """Serve an unpopulated report without triggering collection."""
        with TemporaryDirectory() as directory:
            root = Path(directory) / "absent"
            client = TestClient(create_app(root))
            for locale in ("en", "zh-hans", "zh-hant"):
                response = client.get(f"/article-list/?lang={locale}")
                assert response.status_code == HTTPStatus.OK
                assert (
                    Interface(locale).text("quality_analysis.unavailable")
                    in response.text
                )
            assert not root.exists()

    @staticmethod
    def test_real_parquet_generation_invalidates_html_without_writes() -> None:
        """Read saved generations without grouping or lock writes."""
        frame = _article_frame()
        with TemporaryDirectory() as directory:
            root = Path(directory)
            store.checkpoint(
                root,
                members=frame,
                updates=frame,
                observed_at=_NOW,
            )
            assert current_quality.refresh_saved_quality(root)
            prepare_quality_pages(root)
            client = TestClient(create_app(root))
            with patch(
                "data.articles.quality_analysis._summaries",
                side_effect=AssertionError("HTTP must not aggregate"),
            ):
                before = {
                    path: path.stat().st_mtime_ns
                    for path in root.rglob("*")
                    if path.is_file()
                }
                response = client.get("/article-list/?lang=en")
                assert response.status_code == HTTPStatus.OK
                assert 'data-grade="Bplus"' in response.text
                assert "article-list-guide" not in response.text
                assert (
                    response.text.index("cdx-accordion--separation-outline")
                    < response.text.index("data-analysis-search")
                    < response.text.index("data-analysis-author-role")
                    < response.text.index("data-analysis-creator-only")
                    < response.text.index("data-matrix-cell")
                    < response.text.index("data-article-query-open")
                    < response.text.index("data-matrix-apply")
                    < response.text.index("data-analysis-reset")
                )
                assert all(
                    " checked" in control.split(">", 1)[0]
                    for control in response.text.split("data-matrix-cell")[1:]
                )
                assert '<dialog id="article-query-dialog"' in response.text
                assert "data-quality-page-total>1<" in response.text
                assert before == {
                    path: path.stat().st_mtime_ns
                    for path in root.rglob("*")
                    if path.is_file()
                }
            changed = frame.with_columns(
                pl.lit("Updated analysis title").alias("title"),
                pl.lit(_NOW + dt.timedelta(minutes=1)).alias("observed_at"),
            )
            store.checkpoint(
                root,
                members=changed,
                observed_at=_NOW + dt.timedelta(minutes=1),
            )
            assert current_quality.refresh_saved_quality(root)
            prepare_quality_pages(root)
            response = client.get("/article-list/?lang=en")
            assert "Updated analysis title" in response.text
            model = client.get(
                "/article-list/?lang=en",
                headers={"Accept": "application/vnd.aranami.page+json"},
            )
            assert model.status_code == HTTPStatus.OK
            assert model.json()["page"] == "quality_analysis"
            assert "Updated analysis title" in model.text
            assert "<!doctype html>" not in model.text

    @staticmethod
    def test_daily_views_follow_complete_coverage_and_sort() -> None:
        """Project the latest sixty measured days into the directory."""
        frame = _article_frame()
        stop = _NOW.date()
        start = stop - dt.timedelta(days=61)
        days = [start + dt.timedelta(days=index) for index in range(61)]
        titles = frame["title"].to_list()
        values = ([1_000, *([1] * 59), 31], [5] * 60, [0] * 61)
        observations = {
            title: (
                start,
                stop,
                pl.DataFrame({"date": days[: len(views)], "pageview": views}),
            )
            for title, views in zip(titles, values, strict=True)
        }
        with TemporaryDirectory() as directory:
            root = Path(directory)
            store.checkpoint(
                root, members=frame, updates=frame, observed_at=_NOW
            )
            pageviews.save_snapshot(
                "zhwiki",
                "电子游戏",
                frame.select("page_id", "title", "importance").with_columns(
                    frame["grade"].alias("class")
                ),
                observations,
                started_at=_NOW,
                observed_at=_NOW,
                hostname="zh.wikipedia.org",
                runtime=root,
            )
            assert current_quality.refresh_saved_quality(root)
            with patch.object(pageviews, "read_snapshot") as read:
                assert pageviews.directory_averages(root).sort(
                    "page_id"
                ).rows() == [
                    (1, 2),
                    (3, 0),
                ]
                read.assert_not_called()
            prepare_quality_pages(root)
            client = TestClient(create_app(root))
            response = client.get("/article-list/?lang=zh-hant")
            assert response.status_code == HTTPStatus.OK
            table = response.text.partition('id="analysis-articles"')[2]
            assert "日均瀏覽</th></tr>" in table
            assert "篇幅</th>" in table
            link = re.search(r'data-directory-url="([^"]+)"', response.text)
            assert link is not None
            params = {
                "q": encode_directory_query({
                    "view": "articles",
                    "column": 8,
                    "descending": False,
                    "cells": ["FA:High", "FA:Unknown", "Bplus:Low"],
                })
            }
            rows = client.get(link[1], params=params).json()["rows"]
            assert [row[0] for row in rows] == [3, 1, 2]
            assert [row[21] for row in rows[:2]] == [0, 2]
            native = client.get(
                link[1], params=params, headers={"Accept": "text/html"}
            )
            assert native.status_code == HTTPStatus.OK
            assert (
                '>0<small class="analysis-unit" data-unit="次"> 次'
                in native.text
            )
            assert (
                '>2<small class="analysis-unit" data-unit="次"> 次'
                in native.text
            )
            assert 'data-sort="" class="analysis-number">—' in native.text

    @staticmethod
    def test_cached_generation_reuse_and_invalidation() -> None:
        """Reuse the Article List until its saved model changes."""
        analysis = analysis_fixture()

        def save_generation(preset: Path, generation: int, title: str) -> None:
            """Replace a saved preset with a newly prepared model."""
            analysis["articles"][0]["title"] = title
            model, resources = prepare_quality_view(
                analysis,
                None,
                None,
                "en",
                navigation={},
                resource_prefix="/article-list/resources/en/0/current/",
            )
            quality_pages.save(
                preset,
                None,
                (generation,),
                resources=resources,
                browser=model,
            )

        with (
            TemporaryDirectory() as directory,
            patch(
                "webservice.server.quality_pages.read",
                wraps=quality_pages.read,
            ) as read,
            patch(
                "webservice.server.pages.render_quality_analysis",
                side_effect=AssertionError(
                    "HTTP must not render a prepared cohort",
                ),
            ),
        ):
            runtime = Path(directory)
            preset = quality_pages.path_for(runtime, "en")
            save_generation(preset, 1, "First saved article title")
            client = TestClient(create_app(runtime))
            target = "/article-list/?lang=en"
            version = project_version()
            missing = client.get(target)
            assert missing.status_code == HTTPStatus.OK
            assert "First saved article title" in missing.text
            unknown = f"Aranami ({version}) uptime: unavailable</span>"
            assert unknown in missing.text
            model_read = call(preset, browser=True)
            assert read.call_args_list.count(model_read) == 1
            read.reset_mock()

            stamp = dt.datetime.now(dt.UTC).isoformat(timespec="microseconds")
            web = status_snapshot()["services"]["scheduler"]
            web.pop("freshness")
            assert save_status(
                "services",
                "web",
                {
                    **web,
                    "service_id": "web",
                    "started_at": stamp,
                    "heartbeat_at": stamp,
                    "updated_at": stamp,
                },
                runtime=runtime,
            )
            current = client.get(target)
            assert current.status_code == HTTPStatus.OK
            assert "First saved article title" in current.text
            assert f'data-started-at="{stamp}"' in current.text
            assert current.headers["Cache-Control"] == "no-store"
            read.assert_not_called()

            save_generation(preset, 2, "Replacement saved article title")
            refreshed = client.get(target)
            assert refreshed.status_code == HTTPStatus.OK
            assert "Replacement saved article title" in refreshed.text
            assert "First saved article title" not in refreshed.text
            assert f'data-started-at="{stamp}"' in refreshed.text
            assert read.call_args_list.count(model_read) == 1
            read.reset_mock()
            for locale in ("en", "zh-hans", "zh-hant"):
                response = client.get(
                    f"/article-list/?unexpected=1&lang={locale}",
                )
                assert response.status_code == HTTPStatus.BAD_REQUEST
                unknown = Interface(locale).text(
                    "footer.uptime_unknown",
                    version=version,
                )
                assert f"{unknown}</span>" in response.text
            read.assert_not_called()

    @staticmethod
    def test_corrupt_data_is_unavailable_and_request_is_read_only() -> None:
        """Keep the route available despite damaged saved data."""
        with (
            TemporaryDirectory() as directory,
            patch(
                "webservice.server.quality_pages.read",
                side_effect=ValueError("damaged"),
            ),
        ):
            response = TestClient(create_app(Path(directory))).get(
                "/article-list/?lang=en",
            )
            assert response.status_code == HTTPStatus.OK
            assert (
                Interface("en").text("quality_analysis.unavailable")
                in response.text
            )
