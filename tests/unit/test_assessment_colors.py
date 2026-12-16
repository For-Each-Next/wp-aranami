"""Verify shared grade colors across profiles and newsletter charts."""

# Inspect prepared renderer metadata without publishing a newsletter.
# ruff: file-ignore[private-member-access]

from unittest import TestCase

import polars as pl

from data.newsletter.grades import QUALITY_SERIES
from shared.assessment_profiles import assessment_profile
from updater.services import newsletter


class AssessmentColorTests(TestCase):
    """Keep chart styles explicit without duplicating grade colors."""

    @staticmethod
    def test_default_color_is_shared_with_scalar_and_native_lookups() -> None:
        """Resolve audited colors while unknown styles remain absent."""
        profile = assessment_profile("zhwiki", "电子游戏")
        assert profile.color("典範級", "class") == "#9CBDFF"
        assert profile.color("Future", "class") is None
        assert (
            assessment_profile("enwiki", "Example").color(
                "FA",
                "class",
            )
            is None
        )
        colors = pl.DataFrame({
            "grade": ["FA", "未评", "Future", None],
        }).select(
            profile.expression(
                "grade",
                "class",
                field="color",
                preserve_unknown=False,
            ),
        )
        assert colors["grade"].to_list() == [
            "#9CBDFF",
            "transparent",
            None,
            None,
        ]

    @staticmethod
    def test_named_variants_preserve_existing_chart_styles() -> None:
        """Only the designated grades override their project colors."""
        profile = assessment_profile("zhwiki", "电子游戏")
        variants = (
            ("newsletter_annual", QUALITY_SERIES, {"Unassessed": "#EEEEEE"}),
            (
                "newsletter_new_pages",
                newsletter._NEW_PAGE_GRADES,
                {
                    "Unassessed": "#DCDCDC",
                    "D": "#FFFFAA",
                    "Substub": "#FF6666",
                },
            ),
        )
        for variant, codes, overrides in variants:
            for code in codes:
                expected = overrides.get(code, profile.color(code, "class"))
                assert expected is not None
                assert (
                    profile.color(code, "class", variant=variant) == expected
                )
        assert profile.color("D", "class") == "#FFD466"
        assert profile.color("Substub", "class") == "#FF9292"
