"""Check quarterly counts from the current project's creation dates."""

# Use unittest to check missing evidence and exact calendar totals.
# ruff: file-ignore[magic-value-comparison, pytest-unittest-raises-assertion]

from __future__ import annotations

import datetime as dt
from copy import deepcopy
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

import polars as pl

from data.newsletter.validation import valid_new_pages
from newsletter.test_newsletter_data import creation_rows
from shared.newsletter import Issue
from tasks.zhwiki.newsletter import newpages
from tasks.zhwiki.newsletter.newpages import collect_new_pages


class CreationCohortTests(TestCase):
    """Match the current Article List scope and exact revision heads."""

    def setUp(self) -> None:
        """Supply local timelines and one uncovered article."""
        self.members = pl.DataFrame({
            "page_id": [1, 2, 3, 4, 5, 6, 7],
            "page_revision": [11, 22, 33, 44, 55, 66, 77],
            "page_namespace": [0, 0, 0, 1, 0, 0, 0],
            "page_is_redirect": [0, 0, 0, 0, 1, 0, 0],
            "pa_class": ["優良級", "List", "未评", "GA", "GA", "NA", None],
            "full_title": [
                "Old",
                "List",
                "Game",
                "Talk",
                "Alias",
                "NA",
                "Other",
            ],
        })
        self.site = Mock()
        first = dt.datetime(2025, 1, 1, tzinfo=dt.UTC)
        recent = dt.datetime(2026, 11, 1, tzinfo=dt.UTC)
        self.timeline = self.enterContext(
            patch.object(
                newpages.revision_timeline,
                "edit_years",
                return_value=pl.DataFrame({
                    "page_id": [1, 2, 1],
                    "first_edit": [recent, recent, first],
                }),
            )
        )
        self.creators = pl.DataFrame({
            "page_id": [3],
            "revision_id": [33],
            "created_at": [recent],
        })
        self.fetch = self.enterContext(
            patch.object(
                newpages,
                "article_revision_creators",
                return_value=self.creators,
            )
        )

    def test_only_uncovered_heads_require_a_first_revision_lookup(
        self,
    ) -> None:
        """Keep the earliest surviving edit through a rename."""
        before = newpages.creation_cohort(self.site, self.members, Path())
        heads = self.timeline.call_args.args[1]
        assert heads.sort("page_id").rows() == [(1, 11), (2, 22), (3, 33)]
        self.fetch.assert_called_once_with(
            self.site,
            {3: 33},
            include_created_at=True,
        )
        assert before is not None
        assert before.sort("page_id").equals(
            creation_rows(
                (1, "GA", dt.datetime(2025, 1, 1, tzinfo=dt.UTC)),
                (2, "List", dt.datetime(2026, 11, 1, tzinfo=dt.UTC)),
                (3, "Unassessed", dt.datetime(2026, 11, 1, tzinfo=dt.UTC)),
            )
        )
        renamed = self.members.with_columns(
            pl.col("full_title").replace({"Old": "New title"})
        )
        after = newpages.creation_cohort(self.site, renamed, Path())
        assert after is not None
        assert after.sort("page_id").equals(before.sort("page_id"))

    def test_missing_or_changed_head_does_not_reduce_the_count(self) -> None:
        """Require every selected page to have creation evidence."""
        for rows in (
            self.creators.clear(),
            self.creators.with_columns(pl.col("revision_id") + 1),
        ):
            self.fetch.return_value = rows
            with self.assertRaisesRegex(ValueError, "creation evidence"):
                newpages.creation_cohort(self.site, self.members, Path())


class TestNewsletterNewPages(TestCase):
    """Measure completed UTC days in the selected quarter."""

    def setUp(self) -> None:
        """Include both adjacent quarters and month transitions."""
        self.issue = Issue.parse("2027-01")
        self.observed = dt.datetime(2027, 1, 5, 0, 2, tzinfo=dt.UTC)
        self.pages = creation_rows(
            (
                1,
                "FA",
                dt.datetime(2026, 9, 30, 23, 59, 59, 999999, tzinfo=dt.UTC),
            ),
            (2, "GA", dt.datetime(2026, 10, 1, tzinfo=dt.UTC)),
            (
                3,
                "Unassessed",
                dt.datetime(2026, 10, 31, 23, 59, 59, 999999, tzinfo=dt.UTC),
            ),
            (4, "FL", dt.datetime(2026, 11, 1, tzinfo=dt.UTC)),
            (
                5,
                "Unassessed",
                dt.datetime(2026, 12, 31, 23, 59, 59, 999999, tzinfo=dt.UTC),
            ),
            (6, "B", dt.datetime(2027, 1, 1, tzinfo=dt.UTC)),
        )

    def test_quarter_excludes_both_neighboring_periods(self) -> None:
        """Keep October 1 and the last microsecond of December."""
        result = collect_new_pages(
            self.pages,
            self.issue,
            through=self.issue.end,
            observed_at=self.observed,
        )
        assert result["total"] == result["known_count"] == 4
        assert result["missing_days"] == 0
        assert result["grades"] == {"GA": 1, "Unassessed": 2, "FL": 1}
        assert result["observation_end"] == "2027-01-01"
        assert result["source_observed_at"] == self.observed.isoformat()
        assert result["grades_observed_at"] == self.observed.isoformat()
        assert [
            (row["month"], row["count"], row["grades"])
            for row in result["months"]
        ] == [
            ("2026-10", 2, {"GA": 1, "Unassessed": 1}),
            ("2026-11", 1, {"FL": 1}),
            ("2026-12", 1, {"Unassessed": 1}),
        ]
        assert valid_new_pages(result, self.issue)

    def test_completed_days_exclude_creations_on_the_capture_day(self) -> None:
        """Keep November 1 outside the October observation."""
        through = dt.date(2026, 11, 1)
        result = collect_new_pages(
            self.pages,
            self.issue,
            through=through,
            observed_at=dt.datetime(2026, 11, 1, 18, tzinfo=dt.UTC),
        )
        assert result["total"] == 2
        assert result["grades"] == {"GA": 1, "Unassessed": 1}
        assert [month["count"] for month in result["months"]] == [
            2,
            None,
            None,
        ]
        assert [month["observed_days"] for month in result["months"]] == [
            31,
            0,
            0,
        ]
        assert valid_new_pages(result, self.issue, through=through)
        assert not valid_new_pages(result, self.issue, through=self.issue.end)

    def test_unelapsed_months_differ_from_observed_zero(self) -> None:
        """Count an empty population only where days have elapsed."""
        empty = creation_rows()
        for day, total, months in (
            (self.issue.start, None, [None, None, None]),
            (dt.date(2026, 11, 2), 0, [0, 0, None]),
            (self.issue.end, 0, [0, 0, 0]),
        ):
            with self.subTest(through=day):
                result = collect_new_pages(
                    empty, self.issue, through=day, observed_at=self.observed
                )
                assert result["total"] == total
                assert result["grades"] == {}
                assert [row["count"] for row in result["months"]] == months
                assert all(row["grades"] == {} for row in result["months"])
                assert valid_new_pages(result, self.issue)

    def test_monthly_grade_and_total_mismatches_are_rejected(self) -> None:
        """Check that the monthly and saved totals agree."""
        result = collect_new_pages(
            self.pages,
            self.issue,
            through=self.issue.end,
            observed_at=self.observed,
        )
        assert not valid_new_pages(result, Issue.parse("2026-10"))
        for field, invalid in (
            ("total", True),
            ("total", 5),
            ("grades", {"Invented": 4}),
            ("grades", {"GA": 4}),
            ("grades_observed_at", "2027-01-05T00:02:00"),
            ("source_observed_at", "2026-12-31T23:59:59+00:00"),
        ):
            assert not valid_new_pages({**result, field: invalid}, self.issue)
        changed = deepcopy(result)
        changed["months"][0]["grades"] = {"GA": 2}
        assert not valid_new_pages(changed, self.issue)
