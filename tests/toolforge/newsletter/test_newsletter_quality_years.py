"""Verify annual promotion cohorts and annual chart inputs."""

from __future__ import annotations

import datetime as dt
import json
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import mwparserfromhell
import polars as pl

from data.newsletter.figures import promotion_counts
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


def _promotions(review: dict) -> mwparserfromhell.nodes.Template:
    """Find the only top-level chart in a promotion-only fixture.

    Returns:
        The newsletter module invocation with its JSON argument.
    """
    text = render_annual_feature(Issue(2027, 1), review)
    (chart,) = [
        template
        for template in mwparserfromhell.parse(text).filter_templates(
            recursive=False,
        )
        if template.name.strip() == "#invoke:PJ:VG/NL/graph"
    ]
    assert chart.get("1").value == "promotions"
    return chart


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
        assert promotion_counts(rows) == {"years": [2025, 2026]}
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
    def test_figure_groups_article_and_list_promotions_by_year() -> None:
        """Send the four promotion groups, including the empty year."""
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
        chart = _promotions(review)
        assert str(chart) == (
            "{{#invoke:PJ:VG/NL/graph|promotions|600px|center\n"
            "| title = 历年新入选、晋级高品质条目\n"
            '| data = {"years": [2025, 2026], "FA": [0, 1], "FL": [0, 2], '
            '"A": [0, 3], "AL": [0, 4], "GA": [0, 6], "Bplus": [0, 5]}\n'
            "}}"
        )
        assert json.loads(str(chart.get("data").value)) == {
            "years": [2025, 2026],
            "FA": [0, 1],
            "FL": [0, 2],
            "A": [0, 3],
            "AL": [0, 4],
            "GA": [0, 6],
            "Bplus": [0, 5],
        }

    @staticmethod
    def test_stack_keeps_large_cohorts() -> None:
        """Pass counts above fifty without an upper axis bound."""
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
        chart = _promotions(review)
        assert json.loads(str(chart.get("data").value)) == {
            "years": [2026],
            "GA": [cohort],
        }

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
        chart = _promotions(review)
        assert json.loads(str(chart.get("data").value)) == {
            "years": [2025],
            "FA": [1],
            "FL": [2],
            "GA": [6],
            "Bplus": [5],
        }
        assert review["quality_year_ends"][0]["grades"]["A"] == 0
        review["quality_year_ends"][0]["grades"] = dict.fromkeys(
            QUALITY_HISTORY_GRADES,
            0,
        )
        empty = _promotions(review)
        assert json.loads(str(empty.get("data").value)) == {"years": [2025]}
        missing = render_annual_feature(Issue(2027, 1), {})
        assert "|promotions|" not in missing
