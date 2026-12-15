"""Verify annual promotion cohorts and annual chart inputs."""

from __future__ import annotations

import datetime as dt
from copy import deepcopy
from pathlib import Path
from runpy import run_path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import mwparserfromhell
import polars as pl
from matplotlib.figure import Figure

from data.newsletter.figures import annual_figures
from data.newsletter.grades import QUALITY_HISTORY_GRADES
from data.newsletter.schema import valid_newsletter
from newsletter.test_newsletter_data import Reader
from shared.newsletter import Issue
from tasks.zhwiki.newsletter.annual import prepare_quality_year_ends
from tasks.zhwiki.newsletter.collection import collect_source_facts
from tasks.zhwiki.newsletter.refresh import (
    _add_bl_cohorts,  # ruff: ignore[import-private-name] - Verify exact evidence binding.
)
from updater.services.newsletter_editorial import render_annual_feature
from webservice import newsletter_png


def _events() -> pl.DataFrame:
    """Build additions, removals, repeated evidence, and unknown dates.

    Returns:
        Complete historical events independent of current assessments.
    """
    rows = [
        ("Former GA", "GA", "added", dt.date(2012, 1, 1)),
        ("Former GA", "GA", "added", dt.date(2012, 1, 1)),
        ("Former GA", "GA", "removed", dt.date(2013, 1, 1)),
        ("Former FA", "FA", "added", dt.date(2012, 2, 1)),
        ("Former FA", "FA", "removed", dt.date(2014, 1, 1)),
        ("Featured list", "FL", "added", dt.date(2012, 3, 1)),
        ("A article", "A", "added", dt.date(2026, 1, 1)),
        ("A list", "AL", "added", dt.date(2026, 1, 2)),
        ("Bplus article", "Bplus", "added", dt.date(2026, 1, 3)),
        ("Former GA", "GA", "added", dt.date(2026, 1, 4)),
        ("Boundary", "GA", "added", dt.date(2026, 2, 1)),
        ("Undated", "FA", "added", None),
    ]
    return pl.DataFrame(
        rows,
        schema={
            "title": pl.String,
            "grade": pl.String,
            "action": pl.String,
            "date": pl.Date,
        },
        orient="row",
    ).with_columns(
        pl.lit("quality").alias("kind"),
        pl.lit(1).alias("revision_id"),
        pl.lit("Stub").alias("current_class"),
    )


class NewsletterQualityYearTests(TestCase):
    """Classify annual cohorts independently of current grades."""

    @staticmethod
    def test_legacy_bl_evidence_stays_out_of_the_promotion_chart() -> None:
        """Retain proved BL counts in saved annual facts."""
        rows = [
            {"year": year, "grades": dict.fromkeys(QUALITY_HISTORY_GRADES, 0)}
            for year in (2025, 2026)
        ]
        review = {
            "year": 2026,
            "complete": False,
            "observation_end": "2026-11-22",
            "quality_year_ends": rows,
        }
        facts = {"issues": {"2027-01": {"year_review": review}}}
        read = SimpleNamespace(site=SimpleNamespace(dbName=lambda: "zhwiki"))
        membership = pl.DataFrame({
            "page_id": [1],
            "page_namespace": [0],
            "page_is_redirect": [False],
            "pa_class": ["乙级列表"],
            "talk_page_id": [2],
            "talk_revision": [30],
        })
        proofs = pl.DataFrame({
            "page_id": [1],
            "class": ["乙级列表"],
            "talk_page_id": [2],
            "scanned_talk_rev_id": [29],
            "banner_transition_status": ["proven"],
            "banner_entry_timestamp": [
                dt.datetime(2026, 11, 1, tzinfo=dt.UTC),
            ],
        })
        _add_bl_cohorts(facts, membership, proofs, read)
        assert "BL" not in rows[-1]["grades"]
        _add_bl_cohorts(
            facts,
            membership,
            proofs.with_columns(pl.col("scanned_talk_rev_id") + 1),
            read,
        )
        assert "BL" not in rows[0]["grades"]
        assert rows[1]["grades"]["BL"] == 1
        assert all(
            series.counts == (0, 0)
            for series in annual_figures(review, 2026)[1].series
        )
        del rows[1]["grades"]["BL"]
        review.update(complete=True, observation_end="2027-01-01")
        snapshot = membership.rename({"talk_revision": "talk_page_rev"})
        with patch(
            "tasks.zhwiki.newsletter.refresh._assessments_at",
            return_value=(snapshot, "2027-01-01T00:00:00Z"),
        ):
            _add_bl_cohorts(
                facts,
                membership.clear(),
                proofs.with_columns(pl.col("scanned_talk_rev_id") + 1),
                read,
            )
        assert rows[1]["grades"]["BL"] == 1

    @staticmethod
    def test_historical_cohorts_keep_promotions_in_their_original_year() -> (
        None
    ):
        """Count each cohort once without carrying earlier articles."""
        events = _events()
        original = events.clone()
        rows = prepare_quality_year_ends(events, dt.date(2026, 2, 1))
        assert rows == [
            {
                "year": 2012,
                "grades": {
                    "FA": 1,
                    "FL": 1,
                    "A": 0,
                    "AL": 0,
                    "GA": 1,
                    "Bplus": 0,
                },
            },
            *(
                {
                    "year": year,
                    "grades": {
                        "FA": 0,
                        "FL": 0,
                        "A": 0,
                        "AL": 0,
                        "GA": 0,
                        "Bplus": 0,
                    },
                }
                for year in range(2013, 2026)
            ),
            {
                "year": 2026,
                "grades": {
                    "FA": 0,
                    "FL": 0,
                    "A": 1,
                    "AL": 1,
                    "GA": 1,
                    "Bplus": 1,
                },
            },
        ]
        assert events.equals(original)

    @staticmethod
    def test_unknown_history_dates_and_empty_years_stay_distinct() -> None:
        """Keep missing dates and histories unavailable."""
        assert prepare_quality_year_ends(None, dt.date(2027, 1, 1)) is None
        assert (
            prepare_quality_year_ends(_events().clear(), dt.date(2027, 1, 1))
            == []
        )
        undated = _events().filter(pl.col("date").is_null())
        assert prepare_quality_year_ends(undated, dt.date(2027, 1, 1)) == []

    @staticmethod
    def test_collector_retains_all_years_and_optional_schema() -> None:
        """Validate six-grade counts and accept legacy snapshots."""
        result = collect_source_facts(
            Reader(),
            now=dt.datetime(2026, 2, 1, tzinfo=dt.UTC),
            article_history=_events(),
        )
        years = result["issues"]["2027-01"]["year_review"]["quality_year_ends"]
        assert years == prepare_quality_year_ends(
            _events(),
            dt.date(2026, 2, 1),
        )
        assert valid_newsletter(result)
        for invalid in (
            [*years, years[0]],
            list(reversed(years)),
            [
                {
                    "year": 2027,
                    "grades": dict.fromkeys(QUALITY_HISTORY_GRADES, 0),
                },
            ],
            [{"year": 2026, "grades": {"FA": 1}}],
            [
                {
                    "year": 2026,
                    "grades": dict.fromkeys(QUALITY_HISTORY_GRADES, -1),
                },
            ],
            [
                {
                    "year": 2026,
                    "grades": dict.fromkeys(QUALITY_HISTORY_GRADES, True),
                },
            ],
            "unknown",
        ):
            changed = deepcopy(result)
            changed["issues"]["2027-01"]["year_review"][
                "quality_year_ends"
            ] = invalid
            assert not valid_newsletter(changed)
        legacy = deepcopy(result)
        del legacy["issues"]["2027-01"]["year_review"]["quality_year_ends"]
        legacy["issues"]["2027-01"]["year_review"]["quality_years"] = years
        assert valid_newsletter(legacy)

    @staticmethod
    def test_chart_uses_separate_full_inventory_from_saved_parquet() -> None:
        """Keep recognitions outside current membership scope."""
        result = collect_source_facts(
            Reader(),
            now=dt.datetime(2026, 2, 1, tzinfo=dt.UTC),
            article_history=_events().clear(),
            quality_history=_events(),
        )
        review = result["issues"]["2027-01"]["year_review"]
        assert review["quality_changes"] == []
        assert review["quality_year_ends"] == prepare_quality_year_ends(
            _events(),
            dt.date(2026, 2, 1),
        )

    @staticmethod
    def test_figure_preserves_stack_order_and_issue_names() -> None:
        """Keep data series ordered and link each localized image."""
        review = {
            "quality_year_ends": [
                {
                    "year": 2025,
                    "grades": dict.fromkeys(
                        ("FA", "FL", "A", "AL", "GA", "Bplus"),
                        0,
                    ),
                },
                {
                    "year": 2026,
                    "grades": {
                        "FA": 1,
                        "FL": 2,
                        "A": 3,
                        "AL": 4,
                        "GA": 6,
                        "Bplus": 5,
                        "B": 7,
                        "BL": 8,
                    },
                },
            ],
        }
        chart = annual_figures(review, 2026)[1]
        assert chart.axis == (2025, 2026)
        assert tuple(series.counts for series in chart.series) == (
            (0, 3),
            (0, 7),
            (0, 6),
            (0, 5),
        )
        assert tuple(series.label for series in chart.series) == (
            "典特级",
            "甲级 / 甲级列表级",
            "优良级",
            "乙上级",
        )
        assert tuple(series.color for series in chart.series) == (
            "#9CBDFF",
            "#66FFFF",
            "#66FF66",
            "#8CFF66",
        )
        source = newsletter_png.figure_source(chart, "zh-cn", "feature.png")
        assert "QUALITY_YEARS: list[QualityYear] = [" in source
        assert "SERIES =" not in source
        with TemporaryDirectory() as directory:
            script = Path(directory) / "figure.py"
            script.write_text(source, encoding="utf-8")
            generated = run_path(str(script))
        quality_year = generated["QualityYear"]
        assert generated["QUALITY_YEARS"] == [
            quality_year(2025, 0, 0, 0, 0),
            quality_year(2026, 3, 7, 6, 5),
        ]
        assert generated["COLORS"] == {
            "fa": "#9CBDFF",
            "a": "#66FFFF",
            "ga": "#66FF66",
            "bplus": "#8CFF66",
        }
        text = render_annual_feature(Issue(2027, 1), review)
        code = mwparserfromhell.parse(text)
        chart = next(
            template
            for template in code.filter_templates()
            if template.name.matches("Graph:Chart")
        )
        assert chart.get("type").value.strip() == "stackedrect"
        assert chart.get("y1Title").value.strip() == "典特级"
        picture = mwparserfromhell.parse(
            code.filter_comments()[0].contents,
        ).filter_templates()[0]
        for variant in ("zh-cn", "zh-hk", "zh-tw"):
            assert picture.get(variant).value == (
                f"WPVG Newsletter 202701 Feature Graph 1 ({variant}).png"
            )
        assert picture.get("1").value == "600px"
        assert picture.get("2").value == "center"
        assert picture.get("class").value == "skin-invert-image"

    @staticmethod
    def test_stack_axis_expands_instead_of_clipping_large_cohorts() -> None:
        """Leave room above a stack of more than fifty titles."""
        cohort = 64
        review = {
            "quality_year_ends": [
                {
                    "year": 2026,
                    "grades": {
                        **dict.fromkeys(QUALITY_HISTORY_GRADES, 0),
                        "GA": cohort,
                    },
                },
            ],
        }
        chart = annual_figures(review, 2026)[1]
        figure = Figure()
        draw, labels, data = newsletter_png._drawing(chart, "zh-cn")  # ruff: ignore[private-member-access]
        draw(figure, labels, **data)
        minimum, maximum = figure.axes[0].get_ylim()
        assert minimum == 0
        assert maximum > cohort
        counts = {series.label: series.counts for series in chart.series}
        assert counts["优良级"] == (cohort,)

    @staticmethod
    def test_zero_group_stays_in_data_and_off_the_inline_chart() -> None:
        """Keep the zero observations and omit their legend entries."""
        review = {
            "quality_year_ends": [
                {
                    "year": 2025,
                    "grades": {
                        "FA": 1,
                        "FL": 2,
                        "A": 0,
                        "AL": 0,
                        "GA": 6,
                        "Bplus": 5,
                    },
                },
            ],
        }
        chart = annual_figures(review, 2026)[1]
        assert chart.axis == (2025,)
        assert tuple(series.counts for series in chart.series) == (
            (3,),
            (0,),
            (6,),
            (5,),
        )
        text = render_annual_feature(Issue(2027, 1), review)
        assert "甲级 / 甲级列表级" not in text
        assert "| y2Title = 优良级" in text
        assert "| y3Title = 乙上级" in text
        review["quality_year_ends"][0]["grades"] = dict.fromkeys(
            QUALITY_HISTORY_GRADES,
            0,
        )
        empty = render_annual_feature(Issue(2027, 1), review)
        assert "| legend = false" in empty
        assert "Feature Graph 1" in empty
        missing = render_annual_feature(Issue(2027, 1), {})
        assert "Feature Graph 1" not in missing
