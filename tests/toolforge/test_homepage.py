"""Verify primary-subject extraction from homepage display sources."""

# The repository's offline suite runs with unittest, without pytest.
# ruff: file-ignore[pytest-unittest-raises-assertion, magic-value-comparison]

from __future__ import annotations

import datetime as dt
import unittest
from unittest.mock import Mock

import polars as pl
from pywikibot.exceptions import NoPageError
from wiki_fixtures import article_url

from tasks.zhwiki import homepage


class HomepageProjectionTests(unittest.TestCase):
    """Separate future projections from actual homepage evidence."""

    @staticmethod
    def test_closed_passed_queue_keeps_all_wiki_positions() -> None:
        """Project passed subjects and preserve queue positions."""
        now = dt.datetime(2026, 11, 10, 1, tzinfo=dt.UTC)
        titles = ["Already shown", *[f"Other {n}" for n in range(5)], "Game"]
        candidates = "".join(
            f"{{{{DYKEntry|article={title}|result=^}}}}\n"
            "{{DYKvoteH|通過}}\n{{DYKvoteF}}\n"
            for title in titles
        )
        candidates += (
            "{{DYKEntry|article=臺北狂飆|result=^}}\n"
            "{{DYKEntry|article=Failed}}\n"
            "{{DYKvoteH|未獲通過}}{{DYKvoteF}}\n"
            "<!-- {{DYKEntry|article=Hidden}}"
            "{{DYKvoteH|通過}}{{DYKvoteF}} -->"
        )
        read = Mock(return_value=candidates)
        history = [
            {
                "timestamp": dt.datetime(2026, 11, 10, tzinfo=dt.UTC),
                "text": "{{Dyk/auto|0='''[[Already shown]]'''}}",
            },
        ]
        rows = homepage.collect_dyk_forecast(
            history,
            {"Game", "臺北狂飆", "Failed", "Hidden"},
            read,
            url=article_url,
            end=dt.date(2026, 11, 13),
            now=now,
        )
        assert [row["title"] for row in rows] == ["Game"]
        assert rows[0]["date"] == "2026-11-11"
        assert rows[0]["scheduled_at"] == "2026-11-11T08:00:00+00:00"
        assert rows[0]["date_kind"] == "estimated"
        assert rows[0]["schedule_basis"] == "source-order-cadence-estimate"
        read.assert_called_once_with("Wikipedia:新条目推荐/候选")

    @staticmethod
    def test_overdue_anchor_advances_without_consuming_queue() -> None:
        """Keep queued articles scheduled after a missed slot."""
        now = dt.datetime(2026, 11, 10, 13, tzinfo=dt.UTC)
        read = Mock(
            return_value=(
                "{{DYKEntry|article=Game|result=^}}"
                "{{DYKvoteH|通过}}{{DYKvoteF}}"
            ),
        )
        history = [
            {
                "timestamp": dt.datetime(2026, 11, 9, tzinfo=dt.UTC),
                "text": "{{Dyk/auto}}",
            },
        ]
        rows = homepage.collect_dyk_forecast(
            history,
            {"Game"},
            read,
            url=article_url,
            now=now,
        )
        assert rows[0]["title"] == "Game"
        assert rows[0]["scheduled_at"] == "2026-11-10T18:00:00+00:00"
        assert rows[0]["date_kind"] == "estimated"

    @staticmethod
    def test_anniversary_future_sources_are_current_and_marked() -> None:
        """Separate future anniversary assignments from appearances."""
        start = dt.date(2026, 11, 10)
        read = Mock(
            side_effect=[
                "{{Otd/format|date=11月11日|event1='''[[Future game]]'''}}",
                "",
            ],
        )
        read_at = Mock(return_value="{{Otd/format|date=11月10日}}")
        rows = homepage.collect_history_forecast(
            start + dt.timedelta(days=1),
            start + dt.timedelta(days=3),
            {"Future game"},
            read,
            url=article_url,
        )
        actual = homepage.collect_history(
            start,
            start + dt.timedelta(days=1),
            {"Future game"},
            read,
            url=article_url,
            read_at=read_at,
        )
        assert actual == []
        assert rows == [
            {
                "title": "Future game",
                "url": article_url("Future game"),
                "date": "2026-11-11",
                "date_kind": "scheduled",
            },
        ]
        read_at.assert_called_once()
        assert read.call_count == 2


class HomepageTests(unittest.TestCase):
    """Verify primary subjects and their actual display dates."""

    def setUp(self) -> None:
        """Use one current display date without contacting Wikimedia."""
        self.start = dt.date(2026, 10, 18)
        self.end = self.start + dt.timedelta(days=1)

    def test_featured_uses_daily_transclusion_and_resolved_membership(
        self,
    ) -> None:
        """Resolve featured-list subjects before checking membership."""
        read = Mock(return_value="{{Wikipedia:特色列表/原名}}")
        resolve = Mock(return_value="新名")
        items = homepage.collect_featured(
            self.start,
            self.end,
            {"新名"},
            read,
            resolve=resolve,
            url=article_url,
        )
        assert items == [
            {
                "title": "新名",
                "url": "https://zh.wikipedia.org/wiki/%E6%96%B0%E5%90%8D",
                "date": "2026-10-18",
                "kind": "fl",
            },
        ]
        read.assert_called_once_with("Wikipedia:典范条目/2026年10月18日")
        resolve.assert_called_once_with("原名")

    def test_good_missing_today_falls_back_without_changing_display_day(
        self,
    ) -> None:
        """Date yesterday's configured fallback by today's display."""
        missing_page = Mock()
        missing_page.title.return_value = "Wikipedia:优良条目/2026年10月18日"
        read = Mock(
            side_effect=[
                NoPageError(missing_page),
                "{{Wikipedia:优良条目/游戏}}",
            ],
        )
        items = homepage.collect_good(
            self.start,
            self.end,
            {"游戏"},
            read,
            url=article_url,
        )
        assert items[0]["date"] == "2026-10-18"
        assert [call.args[0] for call in read.call_args_list] == [
            "Wikipedia:优良条目/2026年10月18日",
            "Wikipedia:优良条目/2026年10月17日",
        ]

    def test_daily_subjects_are_primed_before_resolving_and_filtering(
        self,
    ) -> None:
        """Batch archives and retain redirected game articles."""
        read = Mock(
            side_effect=[
                "{{Wikipedia:特色列表/Old_name}}",
                "{{Wikipedia:典范条目/Other topic}}",
            ],
        )
        primed = set()
        prime = Mock(side_effect=primed.update)

        def resolve(title: str) -> str:
            """Require priming before returning a canonical title.

            Returns:
                The redirect target or the unchanged unrelated subject.
            """
            assert title in primed
            return "Game" if title == "Old name" else title

        items = homepage.collect_featured(
            self.start,
            self.end + dt.timedelta(days=1),
            {"Game"},
            read,
            resolve=resolve,
            resolve_many=prime,
            url=article_url,
        )
        prime.assert_called_once_with(["Old name", "Other topic"])
        assert [item["title"] for item in items] == ["Game"]
        assert items[0]["kind"] == "fl"

    def test_bulletin_primes_all_revisions_before_merging_aliases(
        self,
    ) -> None:
        """Keep a renamed subject in one continuous display."""
        history = Mock(
            return_value=[
                {
                    "timestamp": dt.datetime(2026, 10, 17, tzinfo=dt.UTC),
                    "text": "{{Dyk/auto|0='''[[Old name]]'''}}",
                },
                {
                    "timestamp": dt.datetime(2026, 10, 18, 12, tzinfo=dt.UTC),
                    "text": (
                        "{{Dyk/auto|0='''[[New name]]'''|1='''[[Other]]'''}}"
                    ),
                },
            ],
        )
        primed = set()
        prime = Mock(side_effect=primed.update)

        def resolve(title: str) -> str:
            """Resolve aliases after every revision is primed.

            Returns:
                The shared game target or unrelated title.
            """
            assert primed == {"Old name", "New name", "Other"}
            return "Game" if title.endswith("name") else title

        items = homepage.collect_dyk(
            self.start,
            self.end,
            {"Game"},
            Mock(),
            resolve=resolve,
            resolve_many=prime,
            history=history,
            url=article_url,
        )
        prime.assert_called_once_with(["Old name", "New name", "Other"])
        assert [(item["title"], item["date_kind"]) for item in items] == [
            ("Game", "window_start"),
        ]

    def test_failed_request_does_not_use_yesterday(self) -> None:
        """Keep failed requests unavailable."""
        read = Mock(side_effect=RuntimeError("Read failed."))
        with self.assertRaisesRegex(RuntimeError, "Read failed"):
            homepage.collect_good(
                self.start,
                self.end,
                {"游戏"},
                read,
                url=article_url,
            )
        read.assert_called_once()

    def test_unrecognised_daily_contract_is_an_error(self) -> None:
        """Report unknown transclusions as unavailable."""
        with self.assertRaisesRegex(ValueError, "unknown source format"):
            homepage.collect_featured(
                self.start,
                self.end,
                {"游戏"},
                Mock(return_value="{{Unverified|游戏}}"),
                url=article_url,
            )

    def test_dyk_requires_bold_question_subjects(self) -> None:
        """Read bold subjects around links or inside their labels."""
        read = Mock(
            return_value="""
<div id='column-dyk'>{{Dyk/auto
|0=[[游戏_甲#章节|'''哪款游戏''']]由[[公司]]制作?
|1='''[[游戏乙|哪部作品]]'''改编自[[游戏甲]]?
|2='''[[其他领域]]'''与[[游戏丙]]有什么关联?
|3=<strong><span>[[游戏丁]]</span><ref>[[参考文章]]</ref></strong>?
|4=[[Rockstar Games|'''Rockstar''' Games]]发行[[游戏戊]]?
|5=[[File:Example.png|thumb|'''[[图注文章]]''']]
|p0='''[[假条目]]'''
|t0=video game
}}</div>
'''[[页脚]]'''
""",
        )
        members = {
            "Rockstar Games",
            "假条目",
            "公司",
            "参考文章",
            "图注文章",
            "游戏 甲",
            "游戏丁",
            "游戏丙",
            "游戏乙",
            "游戏戊",
            "页脚",
        }
        items = homepage.collect_dyk(
            self.start,
            self.end,
            members,
            read,
            url=article_url,
        )
        assert [item["title"] for item in items] == [
            "游戏 甲",
            "游戏丁",
            "游戏乙",
        ]
        assert {item["date"] for item in items} == {"2026-10-18"}

    def test_news_excludes_incidental_and_footer_links(self) -> None:
        """Read primary subjects in headlines and auxiliary lists."""
        sources = {
            "Template:Itn": """
<div id='column-itn'>
{{*mp|10月12日}}[[公司]]发布'''[[游戏甲]]'''。
{{*mp|10月6日}}'''[[游戏甲]]'''获得奖项。
</div>
'''[[页脚]]'''
""",
            "Template:Itn/Ongoing": """
{{Separated entries|separator=-
|<!-- 2022-02-24 -->[[游戏乙]]\uff08[[过程]]·[[谈判]]\uff09
|[[Rockstar Games]]宣布<strong>[[游戏丙]]</strong>延期。
|[[Rockstar Games]]发布了消息。
|[[其他领域]]
}}
""",
            "Template:Itn/Recentdeaths": """
{{Separated entries|separator=-|<!-- 10-11 -->[[人物]]}}
""",
        }
        members = {
            "Rockstar Games",
            "人物",
            "公司",
            "游戏丙",
            "游戏乙",
            "游戏甲",
            "谈判",
            "过程",
            "页脚",
        }
        items = homepage.collect_news(
            self.start,
            self.end,
            members,
            sources.__getitem__,
            url=article_url,
        )
        assert [item["title"] for item in items] == [
            "人物",
            "游戏丙",
            "游戏乙",
            "游戏甲",
        ]
        assert [item["source_title"] for item in items] == [
            "Template:Itn/Recentdeaths",
            "Template:Itn/Ongoing",
            "Template:Itn/Ongoing",
            "Template:Itn",
        ]
        assert all("source_revision" not in item for item in items)
        assert {item["date"] for item in items} == {"2026-10-18"}

    def test_recent_deaths_retains_the_opening_revision(self) -> None:
        """Bind the slot and revision to the same resolved subject."""
        when = dt.datetime(2026, 10, 18, 1, tzinfo=dt.UTC)
        later = when + dt.timedelta(hours=2)
        revisions = {
            "Template:Itn": [
                {
                    "timestamp": when,
                    "revision": 81,
                    "text": "<div id='column-itn'>'''[[甲]]'''</div>",
                },
            ],
            "Template:Itn/Ongoing": [
                {
                    "timestamp": later,
                    "revision": 84,
                    "text": "{{Separated entries|[[麻枝准]]}}",
                },
            ],
            "Template:Itn/Recentdeaths": [
                {
                    "timestamp": when,
                    "revision": 82,
                    "text": "{{Separated entries|[[舊名]]|[[甲]]}}",
                },
                {
                    "timestamp": later,
                    "revision": 83,
                    "text": "{{Separated entries}}",
                },
            ],
        }
        items = homepage.collect_news(
            self.start,
            self.end,
            {"甲", "麻枝准"},
            Mock(),
            resolve=lambda title: "麻枝准" if title == "舊名" else title,
            history=lambda title, _start, _end: revisions[title],
            url=article_url,
        )
        assert [
            (row["title"], row["source_title"], row["source_revision"])
            for row in items
        ] == [
            ("甲", "Template:Itn", 81),
            ("麻枝准", "Template:Itn/Recentdeaths", 82),
        ]
        assert {row["appeared_at"] for row in items} == {when.isoformat()}
        revisions["Template:Itn/Recentdeaths"][0]["revision"] = True
        with self.assertRaisesRegex(
            ValueError, "Invalid news display revision"
        ):
            homepage.collect_news(
                self.start,
                self.end,
                None,
                Mock(),
                history=lambda title, _start, _end: revisions[title],
                url=article_url,
            )

    def test_repeated_news_keeps_the_first_confirmed_display(self) -> None:
        """Prefer an actual start and preserve distinct ledger slots."""
        start = dt.datetime(2026, 10, 18, tzinfo=dt.UTC)

        def revision(hour: int, number: int, text: str) -> dict:
            """Return one bulletin revision at a fixed UTC hour."""
            return {
                "revision": number,
                "text": text,
                "timestamp": start + dt.timedelta(hours=hour),
            }

        revisions = {
            "Template:Itn": [
                revision(1, 101, "<div id='column-itn'>'''[[甲]]'''</div>"),
                revision(2, 102, "<div id='column-itn'></div>"),
            ],
            "Template:Itn/Ongoing": [
                revision(-1, 97, "{{Separated entries}}"),
            ],
            "Template:Itn/Recentdeaths": [
                revision(-1, 98, "{{Separated entries|[[乙]]}}"),
                revision(1, 99, "{{Separated entries}}"),
                revision(3, 103, "{{Separated entries|[[甲]]|[[乙]]}}"),
                revision(4, 104, "{{Separated entries}}"),
                revision(5, 105, "{{Separated entries|[[乙]]}}"),
            ],
        }
        for separate in (False, True):
            displays = homepage.collect_news(
                self.start,
                self.end,
                None,
                Mock(),
                history=lambda title, _start, _end: revisions[title],
                url=article_url,
                separate_sources=separate,
            )
            expected = [("乙", 103), ("甲", 101)]
            if separate:
                expected.append(("甲", 103))
            assert (
                sorted(
                    (row["title"], row["source_revision"]) for row in displays
                )
                == expected
            )

    def test_news_keeps_broken_markup_inside_its_own_headline(self) -> None:
        """Isolate the broken link before the Rockstar Games mention."""
        # Structure from Template:Itn revision 95807907.
        sources = {
            "Template:Itn": """
<div id='column-itn'>
{{*mp|11月23日}} '''[[损坏链接]发表声明。
{{*mp|11月22日}} 《[[电影]]》在'''[[电影奖]]'''获奖。
<!--
{{*mp|11月21日}} '''[[Rockstar Games]]'''
-->
{{*mp|11月20日}} [[Rockstar Games]]开发游戏《'''[[俠盜獵車手VI]]'''》。
</div>
""",
            "Template:Itn/Ongoing": "{{Separated entries}}",
            "Template:Itn/Recentdeaths": "{{Separated entries}}",
        }
        items = homepage.collect_news(
            self.start,
            self.end,
            {"Rockstar Games", "电影", "电影奖", "俠盜獵車手VI"},
            sources.__getitem__,
            url=article_url,
        )
        assert [item["title"] for item in items] == ["俠盜獵車手VI", "电影奖"]

    def test_history_selects_today_events_not_historical_years_or_festivals(
        self,
    ) -> None:
        """Anniversary subject dates identify the display day alone."""
        read = Mock(
            return_value="""
{{Otd/format
|date=10月18日
|festival='''[[节日]]'''
|year1=[[1985年]]
|event1=[[公司]]发布'''[[游戏甲]]'''。
|year2=[[1990年]]
|event2=[[游戏乙|'''哪部作品''']]首次发行。
}}
""",
        )
        items = homepage.collect_history(
            self.start,
            self.end,
            {"游戏甲", "游戏乙", "公司", "节日"},
            read,
            url=article_url,
        )
        assert [item["title"] for item in items] == ["游戏乙", "游戏甲"]
        assert {item["date"] for item in items} == {"2026-10-18"}
        read.assert_called_once_with("Wikipedia:历史上的今天/10月18日")

    def test_history_rejects_conflicting_display_date(self) -> None:
        """Reject a source with a conflicting display date."""
        with self.assertRaisesRegex(ValueError, "conflicting date"):
            homepage.collect_history(
                self.start,
                self.end,
                set(),
                Mock(return_value="{{Otd/format|date=10月17日}}"),
                url=article_url,
            )

    def test_calendar_snapshots_exclude_later_edits(self) -> None:
        """Exclude annual updates made after the display day."""
        read = Mock(
            return_value=(
                "{{Otd/format|date=10月18日|event1='''[[后来加入的条目]]'''}}"
            ),
        )
        read_at = Mock(
            return_value=(
                "{{Otd/format|date=10月18日|event1='''[[当日展示的条目]]'''}}"
            ),
        )
        items = homepage.collect_history(
            self.start,
            self.end,
            None,
            read,
            read_at=read_at,
            url=article_url,
        )
        assert [item["title"] for item in items] == ["当日展示的条目"]
        read.assert_not_called()
        read_at.assert_called_once_with(
            "Wikipedia:历史上的今天/10月18日",
            dt.datetime(2026, 10, 19, tzinfo=dt.UTC),
        )

    def test_past_bulletins_require_complete_revision_history(self) -> None:
        """Require revision histories for past displays."""
        read = Mock()
        with self.assertRaisesRegex(ValueError, "Complete revision history"):
            homepage.collect_dyk(
                self.start,
                self.end + dt.timedelta(days=1),
                set(),
                read,
                url=article_url,
            )
        read.assert_not_called()

    @staticmethod
    def test_dyk_revisions_distinguish_carry_in_and_reappearance() -> None:
        """Identify display intervals while ignoring wording edits."""
        start = dt.date(2026, 7, 21)
        end = dt.date(2026, 10, 19)
        first = "{{Dyk/auto|0='''[[甲]]'''}}"
        both = "{{Dyk/auto|0='''[[甲]]'''|1='''[[乙]]'''}}"
        second = "{{Dyk/auto|0='''[[乙]]'''}}"
        revisions = [
            {
                "timestamp": dt.datetime(2026, 7, 20, tzinfo=dt.UTC),
                "text": first,
            },
            {
                "timestamp": dt.datetime(2026, 7, 21, 10, tzinfo=dt.UTC),
                "text": both,
            },
            {
                "timestamp": dt.datetime(2026, 7, 22, tzinfo=dt.UTC),
                "text": both,
            },
            {
                "timestamp": dt.datetime(2026, 7, 23, tzinfo=dt.UTC),
                "text": second,
            },
            {
                "timestamp": dt.datetime(2026, 7, 24, tzinfo=dt.UTC),
                "text": both,
            },
        ]
        history = Mock(return_value=revisions)
        read = Mock()
        items = homepage.collect_dyk(
            start,
            end,
            None,
            read,
            history=history,
            url=article_url,
        )
        assert [
            (item["title"], item["date"], item["date_kind"]) for item in items
        ] == [
            ("甲", "2026-07-24", "appearance"),
            ("乙", "2026-07-21", "appearance"),
            ("甲", "2026-07-21", "window_start"),
        ]
        assert [item.get("appeared_at") for item in items] == [
            "2026-07-24T00:00:00+00:00",
            "2026-07-21T10:00:00+00:00",
            None,
        ]
        read.assert_not_called()
        history.assert_called_once_with("Template:Dyk", start, end)

    def test_revision_validity_excludes_exact_interval_boundaries(
        self,
    ) -> None:
        """Respect both exclusive snapshot validity boundaries."""
        history = Mock(
            return_value=[
                {
                    "timestamp": dt.datetime(2026, 10, 17, tzinfo=dt.UTC),
                    "text": "{{Dyk/auto|0='''[[甲]]'''}}",
                },
                {
                    "timestamp": dt.datetime(2026, 10, 18, tzinfo=dt.UTC),
                    "text": "{{Dyk/auto}}",
                },
                {
                    "timestamp": dt.datetime(2026, 10, 19, tzinfo=dt.UTC),
                    "text": "{{Dyk/auto|0='''[[乙]]'''}}",
                },
            ],
        )
        items = homepage.collect_dyk(
            self.start,
            self.end,
            None,
            Mock(),
            history=history,
            url=article_url,
        )
        assert items == []

    @staticmethod
    def test_news_merges_overlapping_headline_and_ongoing_displays() -> None:
        """Merge subjects continuously shown in several news lists."""
        before = dt.datetime(2026, 10, 16, tzinfo=dt.UTC)
        middle = dt.datetime(2026, 10, 18, tzinfo=dt.UTC)
        revisions = {
            "Template:Itn": [
                {
                    "timestamp": before,
                    "text": "<div id='column-itn'>'''[[甲]]'''</div>",
                },
                {"timestamp": middle, "text": "<div id='column-itn'></div>"},
            ],
            "Template:Itn/Ongoing": [
                {"timestamp": before, "text": "{{Separated entries}}"},
                {
                    "timestamp": dt.datetime(2026, 10, 17, tzinfo=dt.UTC),
                    "text": "{{Separated entries|[[甲]]([[旁支]])}}",
                },
                {
                    "timestamp": dt.datetime(2026, 10, 17, 12, tzinfo=dt.UTC),
                    "text": "{{Separated entries}}",
                },
            ],
            "Template:Itn/Recentdeaths": [
                {"timestamp": before, "text": "{{Separated entries}}"},
            ],
        }
        history = Mock(
            side_effect=lambda title, _start, _end: revisions[title],
        )
        items = homepage.collect_news(
            dt.date(2026, 10, 17),
            dt.date(2026, 10, 19),
            None,
            Mock(),
            history=history,
            url=article_url,
        )
        assert [(item["title"], item["date_kind"]) for item in items] == [
            ("甲", "window_start"),
        ]
        assert items[0]["source_title"] == "Template:Itn"
        assert "source_revision" not in items[0]

    @staticmethod
    def test_daily_archive_range_preserves_repeat_display_dates() -> None:
        """Preserve repeat display dates in the daily archives."""
        read = Mock(return_value="{{Wikipedia:优良条目/甲}}")
        items = homepage.collect_good(
            dt.date(2026, 1, 1),
            dt.date(2026, 1, 3),
            None,
            read,
            url=article_url,
        )
        assert [item["date"] for item in items] == ["2026-01-02", "2026-01-01"]
        assert [call.args[0] for call in read.call_args_list] == [
            "Wikipedia:优良条目/2026年1月1日",
            "Wikipedia:优良条目/2026年1月2日",
        ]


if __name__ == "__main__":
    unittest.main()


class HistoryIdentityTests(unittest.TestCase):
    """Verify primary article IDs and unfiltered observations."""

    def setUp(self) -> None:
        """Use a completed daily source without external requests."""
        self.start = dt.date(2026, 10, 18)
        self.end = self.start + dt.timedelta(days=1)

    @staticmethod
    def test_history_membership_uses_resolved_primary_article_ids() -> None:
        """Cache main subjects before filtering article identities."""
        day = dt.date(2026, 10, 31)
        read = Mock(
            return_value="""
{{Otd/format
|date=10月31日
|event1=[[马丁·路德]]发表'''[[九十五条论纲旧名]]'''。
|event2='''[[九十五条论纲别名]]'''。
|event3='''[[其他主条目]]'''。
|event4='''[[已删除主条目]]'''。
}}
""",
        )
        titles = {
            "九十五条论纲旧名": "九十五条论纲",
            "九十五条论纲别名": "九十五条论纲",
            "其他主条目": "其他主条目",
            "已删除主条目": "已删除主条目",
        }
        identities = {
            "九十五条论纲旧名": 101,
            "九十五条论纲别名": 101,
            "其他主条目": 202,
            "已删除主条目": None,
        }
        prime = Mock()
        retain = Mock()
        items = homepage.collect_history(
            day,
            day + dt.timedelta(days=1),
            {"过期的数据库标题", "马丁·路德"},
            read,
            resolve=titles.__getitem__,
            resolve_many=prime,
            member_ids={101},
            resolve_page_id=identities.__getitem__,
            retain_subjects=retain,
            url=article_url,
        )
        assert [(row["title"], row["date"]) for row in items] == [
            ("九十五条论纲", "2026-10-31"),
        ]
        prime.assert_called_once()
        assert set(prime.call_args.args[0]) == set(titles)
        retain.assert_called_once()
        subjects = retain.call_args.args[0]
        assert subjects.schema == {
            "date": pl.Date,
            "linked_title": pl.String,
            "target_title": pl.String,
            "target_page_id": pl.Int64,
        }
        assert subjects.to_dicts() == [
            {
                "date": day,
                "linked_title": title,
                "target_title": target,
                "target_page_id": identities[title],
            }
            for title, target in titles.items()
        ]

    def test_empty_history_membership_still_retains_unfiltered_subjects(
        self,
    ) -> None:
        """Retain subjects even when this project is empty."""
        retain = Mock()
        items = homepage.collect_history(
            self.start,
            self.end,
            {"游戏甲"},
            Mock(
                return_value=(
                    "{{Otd/format|date=10月18日|event1='''[[游戏甲]]'''}}"
                ),
            ),
            member_ids=set(),
            resolve_page_id=Mock(return_value=101),
            retain_subjects=retain,
            url=article_url,
        )
        assert items == []
        retain.assert_called_once()
        assert retain.call_args.args[0]["target_page_id"].to_list() == [101]

    def test_history_without_main_subjects_retains_typed_empty_frame(
        self,
    ) -> None:
        """Distinguish an analyzed empty day from missing metadata."""
        retain = Mock()
        resolve = Mock()
        items = homepage.collect_history(
            self.start,
            self.end,
            None,
            Mock(
                return_value=(
                    "{{Otd/format|date=10月18日|event1=[[旁支链接]]}}"
                ),
            ),
            member_ids={101},
            resolve_page_id=resolve,
            retain_subjects=retain,
            url=article_url,
        )
        assert items == []
        resolve.assert_not_called()
        retain.assert_called_once()
        subjects = retain.call_args.args[0]
        assert subjects.is_empty()
        assert subjects.schema["target_page_id"] == pl.Int64

    def test_history_id_membership_requires_identity_resolver(self) -> None:
        """Reject incomplete identity selection before source reads."""
        read = Mock()
        with self.assertRaisesRegex(ValueError, "requires an ID resolver"):
            homepage.collect_history(
                self.start,
                self.end,
                None,
                read,
                member_ids=set(),
                url=article_url,
            )
        read.assert_not_called()


class UpcomingTests(unittest.TestCase):
    """Verify explicit future slots without claiming actual displays."""

    def setUp(self) -> None:
        """Start at tomorrow without contacting Wikimedia."""
        self.end = dt.date(2026, 10, 19)

    @staticmethod
    def test_empty_future_page_keeps_other_scheduled_slots() -> None:
        """Accept the blank December 2 source at revision 94201228."""
        day = dt.date(2026, 12, 2)
        for blank in ("", " \n\t "):
            read = Mock(
                side_effect=[
                    blank,
                    "{{Wikipedia:典范条目/Game}}",
                    NoPageError(Mock()),
                    NoPageError(Mock()),
                ],
            )
            items = homepage.collect_upcoming(
                day,
                day + dt.timedelta(days=2),
                {"Game"},
                read,
                url=article_url,
            )
            assert items == [
                {
                    "title": "Game",
                    "url": article_url("Game"),
                    "date": "2026-12-03",
                    "kind": "fa",
                    "date_kind": "scheduled",
                },
            ]
            assert read.call_args_list[0].args == (
                "Wikipedia:典范条目/2026年12月2日",
            )

    def test_blank_actual_display_stays_unavailable(self) -> None:
        """Keep blank historical displays unavailable."""
        for collect in (homepage.collect_featured, homepage.collect_good):
            with self.assertRaisesRegex(ValueError, "unknown source format"):
                collect(
                    self.end,
                    self.end + dt.timedelta(days=1),
                    None,
                    Mock(return_value=""),
                    url=article_url,
                )

    def test_upcoming_reads_explicit_slots_and_filters_resolved_subjects(
        self,
    ) -> None:
        """Keep FA, FL and GA schedules distinct from past displays."""
        start = self.end
        end = start + dt.timedelta(days=30)
        sources = {
            "Wikipedia:典范条目/2026年10月19日": (
                "{{Wikipedia:典范条目/Old title}}"
            ),
            "Wikipedia:典范条目/2026年10月20日": (
                "{{Wikipedia:典范条目/Other}}"
            ),
            "Wikipedia:典范条目/2026年11月17日": (
                "{{Wikipedia:特色列表/Game}}"
            ),
            "Wikipedia:优良条目/2026年11月17日": (
                "{{Wikipedia:优良条目/Game}}"
            ),
        }
        days = [start + dt.timedelta(days=offset) for offset in range(30)]
        titles = [
            f"{root}{day.year}年{day.month}月{day.day}日"
            for root in ("Wikipedia:典范条目/", "Wikipedia:优良条目/")
            for day in days
        ]
        read = Mock(
            side_effect=[
                sources.get(title, NoPageError(Mock())) for title in titles
            ],
        )
        primed = set()
        prime = Mock(side_effect=primed.update)

        def resolve(title: str) -> str:
            """Resolve only after the scheduled subjects are batched.

            Returns:
                Canonical article title for membership filtering.
            """
            assert title in primed
            return "Game" if title == "Old title" else title

        items = homepage.collect_upcoming(
            start,
            end,
            {"Game"},
            read,
            resolve=resolve,
            resolve_many=prime,
            url=article_url,
        )
        prime.assert_called_once_with(["Old title", "Other", "Game"])
        assert {(item["date"], item["kind"]) for item in items} == {
            ("2026-10-19", "fa"),
            ("2026-11-17", "fl"),
            ("2026-11-17", "ga"),
        }
        assert all(item["title"] == "Game" for item in items)
        assert all(item["date_kind"] == "scheduled" for item in items)
        assert [call.args[0] for call in read.call_args_list] == titles

    def test_missing_future_slots_never_reuse_yesterday(self) -> None:
        """Missing schedules stay empty without a display fallback."""
        read = Mock(side_effect=NoPageError(Mock()))
        assert (
            homepage.collect_upcoming(
                self.end,
                self.end + dt.timedelta(days=30),
                None,
                read,
                url=article_url,
            )
            == []
        )
        titles = [call.args[0] for call in read.call_args_list]
        expected_source_count = 60
        assert len(titles) == expected_source_count
        assert titles[:2] == [
            "Wikipedia:典范条目/2026年10月19日",
            "Wikipedia:典范条目/2026年10月20日",
        ]
        assert titles[-1] == "Wikipedia:优良条目/2026年11月17日"

    def test_upcoming_rejects_unknown_existing_schedule(self) -> None:
        """Keep unreadable future slots unavailable."""
        for error in (
            ValueError("Unknown source format."),
            RuntimeError("Read failed."),
        ):
            with self.subTest(error=error):
                read = Mock(
                    return_value="{{Unknown schedule|Game}}",
                    side_effect=(
                        error if isinstance(error, RuntimeError) else None
                    ),
                )
                with self.assertRaises(type(error)):
                    homepage.collect_upcoming(
                        self.end,
                        self.end + dt.timedelta(days=1),
                        None,
                        read,
                        url=article_url,
                    )
                read.assert_called_once_with(
                    "Wikipedia:典范条目/2026年10月19日",
                )
