"""Verify shared grade colors across profiles and newsletter charts."""

# Inspect prepared renderer metadata without publishing a newsletter.
# ruff: file-ignore[private-member-access]

import re
from pathlib import Path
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
        """Keep the Lua palette aligned with both profile variants."""
        profile = assessment_profile("zhwiki", "电子游戏")
        module = (
            Path(__file__).resolve().parents[2] / "wiki/PJ-VG-NL/graph.lua"
        ).read_text(encoding="utf-8")
        grades = module.split("local grades =", 1)[1].split("\n}", 1)[0]
        palette = dict(
            re.findall(
                r'\{\s*"([A-Za-z]+)",\s*"[^"]+",\s*"(#[0-9A-F]{6})"\s*\}',
                grades,
            )
        )
        for code in QUALITY_SERIES:
            assert palette[code] == profile.color(
                code,
                "class",
                variant="newsletter_annual",
            )
        quarterly = palette | dict(
            re.findall(
                r'quarterly and key == "([A-Za-z]+)" then '
                r'color = "(#[0-9A-F]{6})"',
                module,
            )
        )
        for code in newsletter._NEW_PAGE_GRADES:
            assert quarterly[code] == profile.color(
                code,
                "class",
                variant="newsletter_new_pages",
            )
        assert palette["Unassessed"] == "#EEEEEE"
        assert quarterly["Unassessed"] == "#DCDCDC"
        assert profile.color("D", "class") == "#FFD466"
        assert quarterly["D"] == "#FFFFAA"
        assert profile.color("Substub", "class") == "#FF9292"
        assert quarterly["Substub"] == "#FF6666"
