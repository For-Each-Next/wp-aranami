"""Verify Chinese Wikipedia maintenance tags without wiki requests."""

import datetime as dt
from unittest import TestCase

from pywikibot import Page
from wiki_fixtures import OfflineSite

from tasks.zhwiki.alert_evidence import match_alert_discussion, parse_alerts


class TestAlertEvidence(TestCase):
    """Verify dates, links and targets in the originating source."""

    @staticmethod
    def test_draft_merge_tags_use_main_targets_and_local_talk() -> None:
        """Read the directions in revisions 93843384 and 93001291."""
        site = OfflineSite("zh", "wikipedia")
        (into,) = parse_alerts(
            Page(site, "Draft:阿神"),
            "{{Merge to|1=阿神|time=2026-08-11T01:16:20+00:00}}",
            "merge",
        )
        (incoming,) = parse_alerts(
            Page(site, "Draft:音樂遊戲"),
            "{{Merge from|节奏游戏}}",
            "merge",
        )
        assert (into.direction, into.targets) == ("to", ("阿神",))
        assert into.discussion_title == "Draft talk:阿神"
        assert into.started_at == dt.datetime(
            2026, 8, 11, 1, 16, 20, tzinfo=dt.UTC
        )
        assert (incoming.direction, incoming.targets) == (
            "from",
            ("节奏游戏",),
        )
        assert incoming.discussion_title == "Draft talk:音樂遊戲"
        assert incoming.started_on is None
        assert incoming.started_at is None

    @staticmethod
    def test_split_tags_preserve_sections_targets_and_months() -> None:
        """Read nested tags and dates at their documented precision."""
        article = Page(OfflineSite("zh", "wikipedia"), "我的世界")
        text = """-{zh-tw:文字'';}-
=== 基岩版 ===
{{main|我的世界\uff1a基岩版}}
{{split section|我的世界\uff1a基岩版|talk=Talk:我的世界#建議拆分}}
主機版''
== 提議 ==
{{Multiple issues|{{拆分|1='''甲'''|2=乙#新章节|date=6月 2024}}}}
<!-- {{Split|A}} -->
<nowiki>{{Split|B}}</nowiki>
{{tl|{{Split|C}}}}
"""
        section, article_mark = parse_alerts(article, text, "split")
        assert section.section == "基岩版"
        assert section.targets == ("我的世界\uff1a基岩版",)
        assert section.discussion_title == "Talk:我的世界#建議拆分"
        assert section.discussion_kind == "discussion"
        assert article_mark.section == "提議"
        assert article_mark.targets == ("甲", "乙#新章节")
        assert article_mark.started_on == "2024-06"
        assert article_mark.started_at is None

    @staticmethod
    def test_later_split_conversation_preserves_proposal_opening() -> None:
        """Keep the proposal separate from the later discussion."""
        site = OfflineSite("zh", "wikipedia")
        subject = Page(site, "主播女孩重度依赖")
        talk = Page(site, "Talk:主播女孩重度依赖")
        (mark,) = parse_alerts(
            subject,
            "{{Split|1=主播女孩重度依赖 (電視動畫)|"
            "time=2026-06-14T03:19:46+00:00}}",
            "split",
        )
        result = match_alert_discussion(
            mark,
            subject,
            talk,
            """\
== 有關拆分至「主播女孩重度依賴 (電視動畫)」之頁面 ==
請問拆分的理由?--[[User:HelloYu0910]] 2026年6月14日 (日) 03:50 (UTC)
:內容足以獨立成條。--[[User:Kurgenera]] 2026年6月14日 (日) 05:03 (UTC)
""",
        )
        assert result is not None
        assert result.discussion_title == (
            "Talk:主播女孩重度依赖#有關拆分至「主播女孩重度依賴_(電視動畫)」之頁面"
        )
        assert result.started_at is None
        assert result.nominator is None
        expected_participants = 2
        assert result.participant_count == expected_participants
        assert mark.started_at == dt.datetime(
            2026, 6, 14, 3, 19, 46, tzinfo=dt.UTC
        )

    @staticmethod
    def test_draft_merge_related_main_topic_is_linked_without_its_date() -> (
        None
    ):
        """Link the mainspace proposal that preceded the draft."""
        site = OfflineSite("zh", "wikipedia")
        subject = Page(site, "Draft:音樂遊戲")
        talk = Page(site, "Talk:音樂遊戲")
        (mark,) = parse_alerts(subject, "{{Merge from|节奏游戏}}", "merge")
        result = match_alert_discussion(
            mark,
            subject,
            talk,
            """\
== 建议将[[节奏游戏]]并入此条目 ==
建议合并。——[[User:星幻丶碎梦]] 2026年5月29日 (五) 15:44 (UTC)
:新建了[[Draft:音乐游戏]]。--[[User:Heerxingen]] 2026年6月9日 (二) 07:27 (UTC)
""",
        )
        assert result is not None
        assert (
            result.discussion_title == "Talk:音樂遊戲#建议将节奏游戏并入此条目"
        )
        assert result.nominator is None
        assert result.started_at is None

    @staticmethod
    def test_talk_request_dates_require_an_opening() -> None:
        """Read the opener and leave unsigned requests undated."""
        page = Page(OfflineSite("zh", "wikipedia"), "Talk:Game")
        text = """\
== 徵求意見 ==
{{RfC|media|rfcid=0ec48e244923f791d0ff34b21a1b61f6}}
如何編寫[[User:Referenced]]的段落? 2026年10月22日 (四) 19:07 (UTC)
:回覆。--[[User:Reply]] 2026年10月23日 (五) 19:07 (UTC)
== Unsigned request ==
{{EP}}
Please edit the page.
:Reply. --[[User:Reply]] 2026年10月23日 (五) 19:07 (UTC)
== Other examples ==
{{RFC|1234}}
{{Edit request}}
{{EP|OK=0|sign=[[User:Responder]]}}
"""
        rfc, request = parse_alerts(page, text, {"rfc", "edit_request"})
        assert rfc.discussion_title == (
            "Talk:Game#rfc_0ec48e244923f791d0ff34b21a1b61f6"
        )
        assert rfc.started_at == dt.datetime(
            2026, 10, 22, 19, 7, tzinfo=dt.UTC
        )
        assert rfc.nominator is None
        assert request.discussion_title == "Talk:Game#Unsigned_request"
        assert request.nominator is None
        assert request.started_at is None

    @staticmethod
    def test_move_discussion_matches_the_active_subject_and_target() -> None:
        """Link the actual move opening, with its UTF-8 fragment."""
        site = OfflineSite("zh", "wikipedia")
        subject = Page(site, "吳世勛")
        talk = Page(site, "Talk:吳世勛")
        (mark,) = parse_alerts(
            subject,
            "{{Requested move|吳世勳 (消歧義)|"
            "time=2026-11-28T08:02:50+00:00}}",
            "move",
        )
        result = match_alert_discussion(
            mark,
            subject,
            talk,
            """\
== 建議更名\uff1a“-{吳世勛}-”→“-{吳世勳 (消歧義)}-” ==
建議更名。--[[User:Requester]] 2026年11月28日 (六) 08:11 (UTC)
{{RMCategory|吳世勛|[[吳世勳 (消歧義)]]}}
== 舊請求 ==
{{RMCategory|吳世勛|吳世勳 (消歧義)|not done}}
""",
        )
        assert result is not None
        assert result.nominator == "Requester"
        assert result.started_at == dt.datetime(
            2026, 11, 28, 8, 11, tzinfo=dt.UTC
        )
        assert result.discussion_title == (
            "Talk:吳世勛#建議更名\uff1a“-{吳世勛}-”→“-{吳世勳_(消歧義)}-”"
        )

    @staticmethod
    def test_delete_and_copyvio_tags_keep_their_specific_metadata() -> None:
        """Read board dates and the separately signed copyright mark."""
        site = OfflineSite("zh", "wikipedia")
        page = Page(site, "File:Game.png")
        text = """\
{{Vfd|Discuss the image|date=2026/11/27}}
{{Delete|g3|f1}}
{{Copyvio|url=[https://example.com Source]|date=11月28日
|sign=[[User:Reporter]] 2026年11月28日 (六) 01:05 (UTC)}}
"""
        file_mark, speedy, copyvio = parse_alerts(
            page, text, {"ffd", "speedy", "copyvio"}
        )
        assert file_mark.started_on == "2026-11-27"
        assert (
            file_mark.discussion_title
            == "Wikipedia:檔案存廢討論/記錄/2026/11/27#File:Game.png"
        )
        assert file_mark.reason == "Discuss the image"
        assert speedy.reason == "G3, F1"
        assert copyvio.started_at == dt.datetime(
            2026, 11, 28, 1, 5, tzinfo=dt.UTC
        )
        assert copyvio.started_on is None
        assert copyvio.nominator == "Reporter"
        assert copyvio.reason == "Source"
        assert (
            copyvio.discussion_title
            == "Wikipedia:頁面存廢討論/疑似侵權#11月28日"
        )
        assert not parse_alerts(page, "{{Vfd|A file}}", {"ffd", "mfd"})
