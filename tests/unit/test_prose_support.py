"""Test configurable wikitext prose extraction and word counting."""

from __future__ import annotations

import re
from unittest import TestCase

from shared.support import words
from shared.support.prose import (
    ProseProfile,
    extract_prose,
    prose_unit_positions,
)
from tasks.prose import PROFILE


class TestProseSupport(TestCase):
    """Check extraction with caller-owned section and template rules."""

    @staticmethod
    def test_profile_defines_trailing_sections() -> None:
        """Truncate only sections identified by the caller."""
        text = "Opening prose.\n== Archive ==\nOther content."
        customized = extract_prose(
            text,
            profile=ProseProfile(non_prose_headings=frozenset({"archive"})),
        )
        unrestricted = extract_prose(text, profile=ProseProfile())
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
                profile=profile,
            )
            == "Introduction. More prose"
        )

    @staticmethod
    def test_template_fields_retain_the_visible_value_once() -> None:
        """Keep the last effective known prose value."""
        text = (
            "Introduction. {{Episode list|ShortSummary=Hidden value"
            "|ShortSummary=Shared prose|title=Catalog title}}"
            "{{Custom|label=Additional value}}"
            "<ref>{{Episode list|ShortSummary=Hidden citation}}</ref>"
        )
        assert extract_prose(text, profile=PROFILE) == (
            "Introduction. Shared prose"
        )

    @staticmethod
    def test_structured_descriptions_and_paragraphs_use_one_projection() -> (
        None
    ):
        """Keep prose inside bullets, definitions and tables."""
        text = (
            "A short opening\n== Heading ==\n"
            "* [[A very long linked title!]]\n"
            "* 開發商\uff1aThe Game Software Company, Inc.\n"
            "* An independent studio added several hidden rooms.\n"
            "; Definition term: 這個角色在故事後半接替隊長。\n"
            "{| class=wikitable\n|+ This caption should be excluded.\n"
            "|-\n! This header should be excluded. !! Launch date\n"
            "|-\n| The Game Software Company, Inc. || 2002-09-20\n"
            "|-\n| 追加的章節描寫兩個家族如何和解。 || <p>Short note</p>\n"
            "|}\n"
            "<ul><li>Platform label</li>"
            "<li>玩家可組成隊伍一同探索地下迷宮。</li></ul>\n"
            "Final paragraph without punctuation"
        )
        assert extract_prose(text, profile=PROFILE) == (
            "A short opening "
            "An independent studio added several hidden rooms. "
            "這個角色在故事後半接替隊長。 追加的章節描寫兩個家族如何和解。 "
            "Short note 玩家可組成隊伍一同探索地下迷宮。 "
            "Final paragraph without punctuation"
        )

    @staticmethod
    def test_game_tables_discount_notes_and_release_facts() -> None:
        """Count handwritten notes and estimate contextual facts."""
        text = (
            "導言\n{{VG titles|{{VG titles/item|title=Game title"
            "|date=2005|release=\n* 2005年 - [[掌上遊戲機]]\n"
            "* 2009年\n|notes=\n"
            "* 日文標題為「遊戲作品正式名稱」。\n"
            "* 續作建立在本作的戰鬥系統之上。\n"
            "* 《續篇》的前傳}}}}\n"
            "{{Video game table|body={{Video game table item"
            "|title=A sequel|release1=2007|notes=\n"
            "* A new illustrator designed the characters.}}}}"
        )
        estimates = []
        visible = extract_prose(text, profile=PROFILE, estimates=estimates)
        assert visible == (
            "導言 2005年 - 掌上遊戲機 「遊戲作品正式名稱」。 "
            "續作建立在本作的戰鬥系統之上。 《續篇》的前傳 "
            "A new illustrator designed the characters."
        )
        assert [visible[start:end] for start, end in estimates] == [
            "2005年 - 掌上遊戲機",
            "「遊戲作品正式名稱」。",
            "《續篇》的前傳",
        ]

    @staticmethod
    def test_simple_table_notes_estimate_only_informative_cells() -> None:
        """Use note headers and avoid guessed alignment after spans."""
        text = (
            "{| class=wikitable\n|+ Table caption\n"
            "! 作品 !! 年份 !! 備註\n|-\n"
            "| Game title || 1992 || 只收錄移植版本\n|-\n"
            "| Other game || 1998 || 2024年1月1日\n|-\n"
            "| Third game || 2006 || [[補充說明的連結]]\n|-\n"
            "| colspan=2 | Another game || 跨欄之後欄位未確認\n|}\n"
            "<table><thead><tr><th>Title</th><th>Notes</th></tr></thead>"
            "<tbody><tr><th>A sequel</th><td>New ending for this port</td>"
            "</tr></tbody></table>"
        )
        offsets, estimates = [], []
        visible = extract_prose(
            text, profile=PROFILE, source_offsets=offsets, estimates=estimates
        )
        assert visible == "只收錄移植版本 New ending for this port"
        assert [visible[start:end] for start, end in estimates] == [
            "只收錄移植版本",
            "New ending for this port",
        ]
        assert all(
            text[offset] == char
            for char, offset in zip(visible, offsets, strict=True)
            if char.isalpha()
        )

    @staticmethod
    def test_estimated_units_fold_and_cap_each_fragment() -> None:
        """Credit actual positions with half the ordinary weight."""
        text = "導言 " + "遊" * 40 + " Development credits 正文"
        estimates = [(3, 43), (44, 63)]
        upper_limit = 12
        for count_words in (False, True):
            credited = dict(
                prose_unit_positions(text, estimates, count_words=count_words)
            )
            assert (
                sum(credited.get(index, 0) for index in range(3, 43))
                == upper_limit
            )
            assert credited.get(44, 0) == (0 if count_words else 1)
            assert credited[56] == 1
            assert credited[64] == credited[65] == 1

    @staticmethod
    def test_unbalanced_emphasis_cannot_join_separate_cells() -> None:
        """Keep table rows independent of apostrophes inside a cell."""
        text = (
            "Lead.\n{| class=wikitable\n|-\n| ''First title'\n"
            "|-\n| Another label || A later patch added a tutorial.\n"
            "|-\n| ''Last title'' || 2010-09-01\n|}\nClosing."
        )
        assert extract_prose(text, profile=PROFILE) == (
            "Lead. A later patch added a tutorial. Closing."
        )

    @staticmethod
    def test_visible_prose_keeps_literal_source_offsets() -> None:
        """Align nested links, styling and template fields."""
        text = (
            "[[File:game.jpg|thumb|A caption]] ''Opening'' {{lang|ja|説明}}.\n"
            "{{VG titles|{{VG titles/item|notes=\n"
            "* 本作在[[使用千色|新舊]]主機上增加了關卡。}}}}\n"
            "{| class=wikitable\n|-\n| class=note | "
            "This [https://example.test patch] added a level.\n|}\n"
            '<div style="display:none">A hidden paragraph.</div>'
        )
        offsets = []
        visible = extract_prose(text, profile=PROFILE, source_offsets=offsets)
        assert visible == (
            "Opening 説明. 本作在新舊主機上增加了關卡。 "
            "This patch added a level."
        )
        assert len(offsets) == len(visible)
        assert all(
            text[offset] == char
            for char, offset in zip(visible, offsets, strict=True)
            if char.isalpha()
        )

    @staticmethod
    def test_chinese_profile_preserves_summaries() -> None:
        """Apply translated episode fields and section headings."""
        text = (
            "故事開始。{{劇集列表|劇情=接著發生。}}\n== 參考資料 ==\n不計算。"
        )
        assert (
            extract_prose(
                text,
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
