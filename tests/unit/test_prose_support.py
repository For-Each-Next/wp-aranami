"""Test configurable wikitext prose extraction and word counting."""

from __future__ import annotations

import re
from unittest import TestCase
from unittest.mock import patch

from wiki_fixtures import OfflineSite

from shared.support import prose, words
from shared.support.prose import ProseProfile, extract_prose
from tasks.prose import PROFILE


class TestProseSupport(TestCase):
    """Check extraction with caller-owned section and template rules."""

    @staticmethod
    def test_profile_defines_trailing_sections() -> None:
        """Truncate only sections identified by the caller."""
        text = "Opening prose.\n== Archive ==\nOther content."
        site = OfflineSite("en", "wikipedia")
        customized = extract_prose(
            text,
            site=site,
            profile=ProseProfile(non_prose_headings=frozenset({"archive"})),
        )
        unrestricted = extract_prose(text, site=site, profile=ProseProfile())
        assert customized == "Opening prose."
        assert "Other content." in unrestricted

    @staticmethod
    def test_template_identity_and_parameter_rule_are_configurable() -> None:
        """Extract a configured template through a namespace alias."""
        profile = ProseProfile(
            prose_templates=frozenset({"Episode list"}),
            prose_parameters=re.compile(r"summary\d*", re.IGNORECASE),
        )
        text = (
            "Introduction. {{模板:episode_list"
            "|summary 2=More [[prose]]|other=Hidden text}}"
        )
        assert (
            extract_prose(
                text,
                site=OfflineSite("zh", "wikipedia"),
                profile=profile,
            )
            == "Introduction. More prose"
        )

    @staticmethod
    def test_template_values_are_opt_in_and_fragments_not_duplicated() -> None:
        """Include extra values without doubling summaries."""
        text = (
            "Introduction. {{Episode list|ShortSummary=Shared prose}}"
            "{{Custom|label=Additional value}}"
        )
        site = OfflineSite("en", "wikipedia")
        standard = extract_prose(text, site=site, profile=PROFILE)
        expanded = extract_prose(
            text,
            site=site,
            profile=PROFILE,
            include_template_values=True,
        )
        assert standard == "Introduction. Shared prose"
        assert expanded == "Introduction. Shared prose Additional value"

    @staticmethod
    def test_repeated_templates_share_title_normalization() -> None:
        """Normalize each name once and retain selected summaries."""
        profile = ProseProfile(
            prose_templates=frozenset({"Episode list"}),
            prose_parameters=re.compile(r"summary"),
        )
        text = (
            "Introduction. {{模板:episode_list|summary=First.}}"
            "{{Cite web}}{{Cite web}}"
            "{{模板:episode_list|summary=Second.}}"
        )
        with patch.object(
            prose,
            "template_page",
            wraps=prose.template_page,
        ) as normalize:
            result = extract_prose(
                text,
                site=OfflineSite("zh", "wikipedia"),
                profile=profile,
            )
        assert result == "Introduction. First. Second."
        assert [call.args[0] for call in normalize.call_args_list] == [
            "Episode list",
            "模板:episode_list",
            "Cite web",
        ]

    @staticmethod
    def test_chinese_profile_preserves_summaries() -> None:
        """Apply translated episode fields and section headings."""
        text = (
            "故事開始。{{劇集列表|劇情=接著發生。}}\n== 參考資料 ==\n不計算。"
        )
        assert (
            extract_prose(
                text,
                site=OfflineSite("zh", "wikipedia"),
                profile=PROFILE,
            )
            == "故事開始。 接著發生。"
        )


class TestWordCounting(TestCase):
    """Check the weighted Chinese article measure."""

    @staticmethod
    def test_weighted_chinese_units_do_not_segment_chinese_words() -> None:
        """Weight CJK once and Western words or numbers twice."""
        cases = {
            "PlayStation 5": 4,
            "中文游戏 PlayStation 5。": 8,
            "Hello, world! 2026": 6,
            "中文\uff0c标点\uff01\n\t": 4,
            "café cafe\u0301": 4,
            "": 0,
            "2026年11月": 6,
        }
        for text, expected in cases.items():
            assert words.count_chinese_units(text) == expected
