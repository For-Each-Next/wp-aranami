"""Verify quality charts, native rows and read-only HTTP."""

# Fixture identities, coverage and percentile endpoints are explicit.
# ruff: file-ignore[magic-value-comparison]

from __future__ import annotations

import datetime as dt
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
    quality_history,
    quality_pages,
)
from data.revision_invalidations import notify
from data.runtime.status import save_status
from shared.assessment_profiles import assessment_profile
from shared.deployment import project_version
from webservice.pages import prepare_quality_view, render_quality_analysis
from webservice.presentation import Interface
from webservice.quality_analysis import quality_analysis_context
from webservice.quality_directory import encode_directory_query
from webservice.quality_pages import prepare_quality_pages, quality_pages_ready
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
        assert "另有1篇条目的评级时间不详。" in output
        data["coverage"]["dated"] = data["coverage"]["total"]
        output = render_quality_analysis(data, None, None, "zh-hans", _NOW)
        assert "另有0篇条目的评级时间不详。" not in output
        assert '评级时间不详。" hidden></span>' in output
        assert "按讨论页专题横幅中评级最后一次变更的年份统计。" in output

    @staticmethod
    def test_coverage_cards_use_the_shared_source_clock() -> None:
        """Preserve the SQL clock across preparation and rendering."""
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
        assert list(cards) == ["total", "length", "dates", "authorship"]
        assert {row["updated_at"] for row in cards.values()} == {
            source["observed_at"]
        }
        source["prepared_at"] = "2026-11-14T01:00:00Z"
        source["articles"][0]["measured_at"] = "2026-11-14T00:45:13Z"
        source["coverage_updated_at"] = {
            "authorship": "2026-11-12T01:00:00Z",
            "dates": "2026-11-12T02:00:00Z",
        }
        rendered = quality_analysis_context(source, Interface("en"))[
            "quality_analysis"
        ]["coverage_cards"]
        assert rendered == list(cards.values())
        source["observed_at"] = None
        missing = quality_analysis_context(source, Interface("en"))[
            "quality_analysis"
        ]["coverage_cards"]
        assert all(row["updated_at"] is None for row in missing)

    @staticmethod
    def test_coverage_cards_show_signed_preset_changes() -> None:
        """Keep measured zero and missing comparisons distinct."""
        data = analysis_fixture()
        output = render_quality_analysis(data, None, None, "zh-hant", _NOW)
        assert "data-coverage-cycle-change" not in output
        data["coverage_change"] = {
            "total": 7,
            "length": 2,
            "dates": 0,
            "authorship": -3,
        }
        output = render_quality_analysis(data, None, None, "zh-hant", _NOW)
        assert re.findall(
            r"<small data-coverage-cycle-change>(.*?)</small>", output
        ) == [
            f"預設範圍上輪淨變動 {change}"
            for change in ("+7", "+2", "0", "-3")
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
        ]["articles"][-1]
        assert row["title_label"] == "PlayStation 5"
        assert "PlayStation_5" in row["url"]
        assert row["listed_oldid"] == 456
        assert row["assessment_date"] is None
        assert row["date_label"] is None
        assert row["review_url"] is None
        assert row["milestone_date"] == "2026-01-01"
        assert row["milestone_date_label"] == "1 Jan 2026"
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
        assert result["articles"][-1]["characters_label"] == "—"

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
        assert [row["page_id"] for row in context["articles"]] == [3, 2, 1]
        assert context["articles"][1]["characters_label"] == "—"
        assert context["articles"][0]["characters_label"] == "0.0"
        assert [row["source_label"] for row in context["articles"]] == [
            "0",
            "—",
            "13",
        ]
        assert context["articles"][-1]["source_bytes"] == 12345
        assert context["articles"][1]["date_label"] is None
        assert context["articles"][-1]["review_url"] is None
        assert context["articles"][-1]["source_url"].endswith("oldid=124")
        source["articles"][0]["listed_oldid"] = 999999
        evidence = quality_analysis_context(source, Interface("en"))[
            "quality_analysis"
        ]["articles"][-1]
        assert evidence["review_url"] is None
        source["articles"][0]["listed_oldid"] = None
        assert (
            quality_analysis_context(source, Interface("en"))[
                "quality_analysis"
            ]["articles"][-1]["review_url"]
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
    def test_distribution_combines_articles_and_lists() -> None:
        """Use each article grade's label and count both forms."""
        source = analysis_fixture()
        codes = [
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
            for index, code in enumerate(reversed(codes))
        ]
        counts = {
            "FA": 22,
            "A": 20,
            "GA": 13,
            "Bplus": 12,
            "B": 16,
            "C": 14,
            "Start": 12,
            "Stub": 10,
            "Unassessed": 1,
        }
        for locale in ("en", "zh-hans", "zh-hant"):
            context = quality_analysis_context(source, Interface(locale))[
                "quality_analysis"
            ]
            assert [row["grade"] for row in context["grades"]] == list(counts)
            assert {
                row["grade"]: row["pages"] for row in context["grades"]
            } == counts

    @staticmethod
    def test_list_distribution_keeps_counts_without_prose() -> None:
        """Retain list counts and use only article-form measurements."""
        source = analysis_fixture()
        article_total = source["grade_totals"][0]
        article_length = source["lengths"][0]
        source["grade_totals"] = [
            article_total,
            {**article_total, "grade": "FL"},
        ]
        source["lengths"] = [article_length, {**article_length, "grade": "FL"}]
        interface = Interface("zh-hant")
        [mixed] = quality_analysis_context(source, interface)[
            "quality_analysis"
        ]["grades"]
        assert mixed["pages"] == 4
        assert mixed["length"]["pages"] == 2
        source["grade_totals"].pop(0)
        source["lengths"].pop(0)
        [lists] = quality_analysis_context(source, interface)[
            "quality_analysis"
        ]["grades"]
        assert (
            lists["grade"],
            lists["label"],
            lists["pages"],
            lists["length"],
        ) == ("FA", "典範", 2, None)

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
            unassessed = result["articles"][-1]
            assert unassessed["grade_color"] == "#72989c"
            assert unassessed["importance_color"] == "#72989c"
            assert (
                unassessed["grade_order"],
                unassessed["importance_order"],
            ) == ("", "")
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
            assert unassessed["importance_label"] == unknown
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
        assert context["articles"][-1]["grade_color"] == profile.color(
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
    def test_missing_store_does_not_create_runtime_files() -> None:
        """Serve an unpopulated report without triggering collection."""
        with TemporaryDirectory() as directory:
            root = Path(directory) / "absent"
            assert not quality_pages_ready(root)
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
    def test_reuse_and_repair_prepared_presets() -> None:
        """Read the catalog only for changed or missing projections."""
        frame = _article_frame()
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            store.checkpoint(
                runtime, members=frame, updates=frame, observed_at=_NOW
            )
            assert current_quality.refresh_saved_quality(runtime)
            assert not quality_pages_ready(runtime)
            prepare_quality_pages(runtime)
            assert quality_pages_ready(runtime)
            counts = quality_history.read_counts(runtime)
            assert counts is not None
            preset = quality_pages.path_for(runtime, "zh-hant")
            initial = quality_pages.read(preset)
            assert initial
            with patch(
                "webservice.quality_pages.read_quality_presets"
            ) as read:
                prepare_quality_pages(runtime)
                read.assert_not_called()

            with patch(
                "webservice.quality_pages.pages.prepare_quality_view",
                wraps=prepare_quality_view,
            ) as render:
                preset.write_bytes(b"{}")
                assert not quality_pages_ready(runtime)
                prepare_quality_pages(runtime)
                assert quality_pages_ready(runtime)
                render.assert_called_once()
                assert render.call_args.args[3] == "zh-hant"
                assert quality_pages.read(preset) is not None
                render.reset_mock()

                (runtime / quality_history.COUNTS_PATH).write_bytes(b"{}")
                prepare_quality_pages(runtime)
                render.assert_not_called()
                assert quality_history.read_counts(runtime) == counts

                quality_history.save_counts(
                    runtime, total=999, high_quality=10, source=(1,)
                )
                prepare_quality_pages(runtime)
                render.assert_not_called()
                assert quality_history.read_counts(runtime) == counts

                with patch(
                    "webservice.quality_pages.assessment_comparison.identity",
                    return_value=(2,),
                ):
                    assert not quality_pages_ready(runtime)
                    prepare_quality_pages(runtime)
                    assert quality_pages_ready(runtime)
                    assert render.call_count == 6
                render.reset_mock()

                notify(runtime)
                with patch.object(
                    quality_pages, "matches", wraps=quality_pages.matches
                ) as matches:
                    assert not quality_pages_ready(runtime)
                    matches.assert_called_once()
                prepare_quality_pages(runtime)
                render.assert_not_called()
                assert quality_pages.read(preset) is None

    @staticmethod
    def test_catalog_generation_invalidates_html_without_writes() -> None:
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
                "data.articles.current_quality._summary_tables",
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
                assert (
                    'class="cdx-button" data-analysis-reset' in response.text
                )
                assert (
                    'aria-describedby="analysis-regex-error"'
                    not in response.text
                )
                assert (
                    'data-analysis-regex-error role="status" hidden'
                    in response.text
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
    def test_daily_views_follow_measured_days_and_sort() -> None:
        """Sort full and partial averages, zero and unknown values."""
        frame = _article_frame()
        frame = frame.vstack(
            frame.head(1).with_columns(
                pl.col("page_id", "talk_page_id") + 3,
                pl.col("article_revision_id", "talk_revision_id") + 3,
                pl.lit("Outside window").alias("title"),
            )
        )
        stop = _NOW.date()
        start = stop - dt.timedelta(days=61)
        days = [start + dt.timedelta(days=index) for index in range(61)]
        values = ([1_000, *([1] * 59), 31], [1_000, 0, 9], [0] * 60, [100])
        observations = {
            title: (
                start,
                stop,
                pl.DataFrame({"date": days[: len(views)], "pageview": views}),
            )
            for title, views in zip(frame["title"], values, strict=True)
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
                    (2, 5),
                    (3, 0),
                ]
                read.assert_not_called()
            prepare_quality_pages(root)
            client = TestClient(create_app(root))
            response = client.get("/article-list/?lang=zh-hant")
            assert response.status_code == HTTPStatus.OK
            table = response.text.partition('id="analysis-articles"')[2]
            assert "日均瀏覽</th>" in table
            assert "篇幅</th>" in table
            link = re.search(r'data-directory-url="([^"]+)"', response.text)
            assert link is not None
            query = {
                "view": "articles",
                "column": 8,
                "descending": False,
                "cells": ["FA:High", "FA:Unknown", "Bplus:Low"],
            }
            params = {"q": encode_directory_query(query)}
            rows = client.get(link[1], params=params).json()["rows"]
            assert [row[0] for row in rows] == [3, 1, 2, 4]
            assert [row[21] for row in rows[:3]] == [0, 2, 5]
            query["descending"] = True
            params = {"q": encode_directory_query(query)}
            rows = client.get(link[1], params=params).json()["rows"]
            assert [row[0] for row in rows] == [2, 1, 3, 4]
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
            assert (
                '>5<small class="analysis-unit" data-unit="次"> 次'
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
                model,
                (generation,),
                resources=resources,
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
            model_read = call(preset)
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
