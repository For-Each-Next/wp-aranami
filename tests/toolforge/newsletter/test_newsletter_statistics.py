"""Verify annual intervals and historical statistics."""

# Exact dates and counts express regression fixtures.
# ruff: file-ignore[magic-value-comparison, ambiguous-unicode-character-string]

from __future__ import annotations

import datetime as dt
import json
from unittest import TestCase

import mwparserfromhell
import polars as pl

from data.newsletter.figures import dyk_points, promotion_counts
from data.newsletter.grades import QUALITY_GRADES
from shared.newsletter import Issue
from tasks.zhwiki.legacy.newsletter_popularity import parse_popularity
from tasks.zhwiki.newsletter.statistics import (
    collect_popularity,
    quality_statistics,
)
from updater.services.newsletter_editorial import render_annual_feature


def _popular(start: str, end: str, duration: str = "yearly") -> str:
    """Build a verified HOT/v2-shaped source with an explicit interval.

    Returns:
        Wikitext containing one project ranking and its measured totals.
    """
    data = {
        "metadata": {
            "project": "电子游戏",
            "duration": duration,
            "start": list(dt.date.fromisoformat(start).timetuple()[:3]),
            "end": list(dt.date.fromisoformat(end).timetuple()[:3]),
            "total_pages": 13000,
            "total_views": 36600000,
        },
        "items": [{"title": "Game", "views": 31000}],
    }
    heading = "月瀏覽量" if duration == "monthly" else "年瀏覽量"
    return (
        f"=== {heading} ===\n{{{{#invoke:PJ:VG/HOT/v2|main|data="
        f"{json.dumps(data)} <!-- #endinvoke -->}}}}"
    )


def _chart(
    code: mwparserfromhell.wikicode.Wikicode,
    function: str,
) -> mwparserfromhell.nodes.Template:
    """Identify one invocation by function without matching comments.

    Returns:
        The complete module call as a top-level template.
    """
    (chart,) = [
        template
        for template in code.filter_templates(recursive=False)
        if template.name.strip() == "#invoke:PJ:VG/NL/graph"
        and template.get("1").value == function
    ]
    return chart


def _preceding_introduction(
    code: mwparserfromhell.wikicode.Wikicode,
    node: mwparserfromhell.nodes.Node,
) -> str:
    """Read the paragraph immediately preceding a displayed block.

    Returns:
        Introduction prose without the following list or figure.
    """
    position = next(
        index
        for index, candidate in enumerate(code.nodes)
        if candidate is node
    )
    prefix = "".join(map(str, code.nodes[:position]))
    return prefix.rstrip().rsplit("\n\n", 1)[-1]


def _with_dyk_years(review: dict) -> dict:
    """Prepare observations with independent source coverage.

    Returns:
        Appearances and creation cohorts, with gaps and a known zero.
    """
    return {
        **review,
        "dyk_years": [
            {"year": 2024, "count": 0},
            {"year": 2026, "count": 2},
        ],
        "creation_years": [
            {"year": 2023, "count": 500},
            {"year": 2024, "count": 499},
            {"year": 2025, "count": 660},
            {"year": 2026, "count": 505},
        ],
        "creation_observed_at": "2026-10-29T08:00:00+00:00",
    }


def _partial_annual_review() -> dict:
    """Prepare all annual figures and lists with distinct cutoff dates.

    Returns:
        Partial observations with distinct DYK and directory dates.
    """
    return _with_dyk_years({
        "complete": False,
        "observation_end": "2026-11-01",
        "quality_statistics": [
            {
                "year": year,
                "counts": {**dict.fromkeys(QUALITY_GRADES, 0), "fa": 10},
                "provisional": year == 2026,
            }
            for year in (2025, 2026)
        ],
        "quality_year_ends": [
            {
                "year": year,
                "grades": {
                    **dict.fromkeys(("FA", "FL", "A", "AL", "GA", "Bplus"), 0),
                    "FA": 1,
                },
            }
            for year in (2025, 2026)
        ],
        "quality_changes": [
            {
                "title": "Quality",
                "date": "2026-03-01",
                "grade": "FA",
                "action": "added",
                "nominator": "Editor",
                "authors": ["Editor"],
            },
        ],
        "dyk": [{"title": "DYK", "date": "2026-03-01"}],
        "dyk_new_quarters": [{"date": "2026-09-30", "count": 1}],
        "monthly_popularity": [
            {"month": 1, "days": 31, "title": "Monthly", "views": 31000},
        ],
        "annual_popularity": {
            "start": "2026-01-01",
            "end": "2026-10-30",
            "items": [{"title": "Popular", "views": 31000}],
            "article_count": 1,
            "total_views": 31000,
            "provisional": True,
        },
        "revision_ranking": [{"title": "Revised", "revisions": 123}],
        "awards": [{"user": "Editor", "gained": 12, "total": 12}],
        "newcomers": ["Editor"],
    })


class NewsletterStatisticsTests(TestCase):
    """Keep annual charts and calendar boundaries accurate."""

    @staticmethod
    def test_quality_history_keeps_zero_bars_without_legend_items() -> None:
        """Retain each year of a group with any positive counts."""
        rows = [
            {
                "year": 2025,
                "grades": {
                    "FA": 1,
                    "FL": 0,
                    "A": 0,
                    "AL": 0,
                    "GA": 2,
                    "Bplus": 0,
                },
            },
            {
                "year": 2026,
                "grades": {
                    "FA": 0,
                    "FL": 0,
                    "A": 0,
                    "AL": 0,
                    "GA": 3,
                    "Bplus": 4,
                },
            },
        ]
        assert promotion_counts(rows) == {
            "years": [2025, 2026],
            "FA": [1, 0],
            "GA": [2, 3],
            "Bplus": [0, 4],
        }

    @staticmethod
    def test_pies_keep_observed_grades_for_each_year() -> None:
        """Send each original grade with a positive count to Lua."""
        review = {
            "observation_end": "2026-11-01",
            "quality_statistics": [
                {
                    "year": year,
                    "counts": {
                        **dict.fromkeys(QUALITY_GRADES, 0),
                        "fa": 499,
                        "fl": 500,
                        "a": 5000 if year == 2026 else 0,
                        "al": 150 if year == 2026 else 0,
                        "ga": 3851,
                        "bplus": 2,
                        "b": 3,
                        "bl": 4,
                        "c": 5,
                        "cl": 6,
                        "start": 7,
                        "list": 8,
                        "stub": 9,
                        "sl": 10,
                        "unassessed": 11,
                    },
                    "provisional": year == 2026,
                }
                for year in (2025, 2026)
            ],
        }
        text = render_annual_feature(Issue(2027, 1), review)
        chart = _chart(mwparserfromhell.parse(text), "annual_quality")
        for key, row in zip(
            ("data1", "data2"),
            reversed(review["quality_statistics"]),
            strict=True,
        ):
            counts = json.loads(str(chart.get(key).value))
            expected = {
                "FA": 499,
                "FL": 500,
                **({"A": 5000, "AL": 150} if row["year"] == 2026 else {}),
                "GA": 3851,
                "Bplus": 2,
                "B": 3,
                "BL": 4,
                "C": 5,
                "CL": 6,
                "Start": 7,
                "List": 8,
                "Stub": 9,
                "SL": 10,
                "Unassessed": 11,
            }
            assert list(counts.items()) == list(expected.items())
            assert row["counts"]["fl"] == 500
            assert sum(counts.values()) == sum(row["counts"].values())

    @staticmethod
    def test_one_positive_year_uses_the_first_pie_arguments() -> None:
        """Keep the available year and omit the empty comparison."""
        review = _partial_annual_review()
        previous, current = review["quality_statistics"]
        current["counts"]["fa"] = 0
        previous["counts"].update(bplus=7, unassessed=1290)
        code = mwparserfromhell.parse(
            render_annual_feature(Issue(2027, 1), review),
        )
        chart = _chart(code, "annual_quality")
        assert chart.get("2").value.strip() == "400px"
        assert chart.get("year1").value.strip() == "2025"
        assert json.loads(str(chart.get("data1").value)) == {
            "FA": 10,
            "Bplus": 7,
            "Unassessed": 1290,
        }
        assert not chart.has("year2")
        assert not chart.has("data2")
        assert (
            _preceding_introduction(code, chart) == "各年度條目品質分布如下："
        )

    @staticmethod
    def test_zero_pie_counts_do_not_create_percentages() -> None:
        """Skip empty pies without inventing percentages."""
        text = render_annual_feature(
            Issue(2027, 1),
            {
                "quality_statistics": [
                    {
                        "year": year,
                        "counts": dict.fromkeys(QUALITY_GRADES, 0),
                        "provisional": year == 2026,
                    }
                    for year in (2025, 2026)
                ],
            },
        )
        assert "|annual_quality|" not in text

    @staticmethod
    def test_current_and_legacy_popularity_contracts() -> None:
        """Read both verified popularity report formats."""
        current = parse_popularity(
            _popular("2026-01-01", "2026-12-31"),
            "yearly",
        )
        assert current["items"] == [{"title": "Game", "views": 31000}]
        assert current["total_views"] == 36600000
        legacy = (
            "=== 月瀏覽量 ===\n"
            "{{PJ:VG/HOT/header|start=2026-01-01|end=2026-01-31|"
            "page_count=12534|total_views=5751704|tag=vg|limit=100}}\n"
            "# {{PJ:VG/HOT/item|Music|丙|低|views=40,710|rank=1}}\n"
            "{{PJ:VG/HOT/footer}}"
        )
        parsed = parse_popularity(legacy, "monthly")
        assert parsed["start"] == "2026-01-01"
        assert parsed["items"] == [{"title": "Music", "views": 40710}]
        assert (
            parse_popularity(legacy.replace("tag=vg", "tag=se"), "monthly")
            is None
        )

    @staticmethod
    def test_months_require_exact_calendar_intervals() -> None:
        """Exclude rolling periods from calendar-month slots."""
        now = dt.datetime(2026, 4, 3, tzinfo=dt.UTC)

        def read(_title: str, boundary: dt.datetime) -> str:
            """Return a calendar report or a rolling report.

            Returns:
                Synthetic source at the requested publication cutoff.
            """
            if boundary.month == 2:
                return _popular("2026-01-01", "2026-01-31", "monthly")
            return _popular("2026-02-02", "2026-03-01", "monthly")

        data = collect_popularity(read, Issue(2027, 1), now)
        assert data["monthly_popularity"] == [
            {
                "month": 1,
                "days": 31,
                "title": "Game",
                "views": 31000,
            },
        ]

    @staticmethod
    def test_january_revisits_delayed_year_end_source() -> None:
        """Find a delayed year-end report captured on January 3."""
        now = dt.datetime(2027, 1, 4, tzinfo=dt.UTC)

        def read(_title: str, boundary: dt.datetime) -> str:
            """Expose a delayed report at its actual capture.

            Returns:
                A rolling report or the exact reviewed calendar year.
            """
            if boundary.date() == dt.date(2027, 1, 3):
                return _popular("2026-01-01", "2026-12-31")
            return _popular("2026-01-02", "2027-01-01")

        data = collect_popularity(read, Issue(2027, 1), now)
        assert data["annual_popularity"]["start"] == "2026-01-01"
        assert not data["annual_popularity"]["provisional"]

    @staticmethod
    def test_audited_quality_history_and_current_schema() -> None:
        """Exclude non-articles from annual assessment charts."""
        rows = quality_statistics(
            pl.DataFrame({
                "page_namespace": [0, 0, 14],
                "pa_class": ["优良", "小作品", "分类"],
            }),
            2026,
            complete=False,
        )
        assert sum(rows[0]["counts"].values()) == 11952
        assert sum(rows[1]["counts"].values()) == 12497
        assert rows[-1]["counts"]["ga"] == 1
        assert rows[-1]["counts"]["stub"] == 1
        assert sum(rows[-1]["counts"].values()) == 2
        assert rows[-1]["provisional"]

    @staticmethod
    def test_annual_prose_charts_rankings_and_award_summary() -> None:
        """Keep year-only popularity prose and inline cutoff notices."""
        popularity = parse_popularity(
            _popular("2026-01-01", "2026-10-31"),
            "yearly",
        )
        popularity["provisional"] = True
        review = _with_dyk_years({
            "overview": {"total": 13000},
            "previous_overview": {"total": 12497},
            "quality_statistics": quality_statistics(
                pl.DataFrame({
                    "pa_class": ["FA"] * 25,
                    "page_namespace": [0] * 25,
                }),
                2026,
                complete=False,
            ),
            "complete": False,
            "observation_end": "2026-11-01",
            "dyk_new_quarters": [
                {"date": "2026-03-31", "count": 20},
                {"date": "2026-06-30", "count": 40},
                {"date": "2026-09-30", "count": 60},
            ],
            "monthly_popularity": [
                {
                    "month": 1,
                    "days": 31,
                    "title": "Game",
                    "views": 31000,
                    "revision_id": 123456789,
                },
            ],
            "annual_popularity": popularity,
            "revision_ranking": [{"title": "Game", "revisions": 123}],
            "awards": [{"user": "New", "gained": 12, "total": 12}],
            "newcomers": ["New"],
        })
        text = render_annual_feature(Issue(2027, 1), review)
        assert "較去年年末的12,497篇淨增長503篇，日均淨增長1.65篇" in text
        assert "{{Badge|截至2026年10月31日}}" in text
        assert "以下列出2026年瀏覽量前25名" in text
        assert "2025-11-01至2026-10-31統計期間內" not in text
        assert "暫定" not in text
        assert "# [[:Game]]：123笔修订" in text
        assert "年内共有1名编辑获得ACG专题奖得分。其中1名編者首次得分" in text
        assert "1名首次達到10分。" in text
        assert text.count("{{#invoke:PJ:VG/NL/graph|") == 2
        code = mwparserfromhell.parse(text)
        chart = _chart(code, "annual_quality")
        assert json.loads(str(chart.get("data1").value)) == {"FA": 25}
        previous = json.loads(str(chart.get("data2").value))
        assert sum(previous.values()) == 12497
        assert previous == {
            "FA": 23,
            "FL": 11,
            "GA": 208,
            "Bplus": 6,
            "B": 264,
            "BL": 5,
            "C": 1269,
            "CL": 39,
            "Start": 4463,
            "List": 338,
            "Stub": 5849,
            "SL": 18,
            "Unassessed": 4,
        }
        assert chart.get("year1").value.strip() == "2026"
        assert chart.get("year2").value.strip() == "2025"
        assert '<svg xmlns="http://www.w3.org/2000/svg"' not in text
        assert "歷年資料來源" not in text
        assert "! 年份 !! 新增优良条目" not in text
        assert "! 日期 !! 累计新条目推荐" not in text
        trend = _chart(code, "annual_trends")
        points = json.loads(str(trend.get("data").value))
        assert points == dyk_points(review, 2026)
        assert points == {
            "years": [2023, 2024, 2025, 2026],
            "dyk": [False, 0, False, 2],
            "articles": [500, 499, 660, 505],
        }
        assert points["dyk"][0] is False
        assert type(points["dyk"][1]) is int
        assert points["dyk"][2] is False
        assert "! 品質 !!" not in text
        assert "总浏览量为3,660万" in text
        assert "[[:Special:PermaLink/123456789#月瀏覽量|1月]]" in text
        assert "* 2月：" in text
        assert "|600px|center\n" in str(trend)


class AnnualFigureIntroductionTests(TestCase):
    """Keep notices in the prose before annual lists and figures."""

    @staticmethod
    def test_award_summary_uses_both_rankings_and_new_milestones() -> None:
        """Credit leaders and only those crossing the threshold."""
        awards = [
            {"user": "First", "gained": 213, "total": 586},
            {"user": "Overall", "gained": 196, "total": 1450},
            {"user": "Crossed", "gained": 15, "total": 400},
            {"user": "Almost", "gained": 12, "total": 399},
        ]
        text = render_annual_feature(
            Issue(2027, 1),
            {"awards": awards, "newcomers": []},
        )
        assert (
            "名首次達到10分。\n\n"
            "本年度得分以[[:User:First|First]]为最，获得213分；"
            "[[:User:Overall|Overall]]以总分1,450领跑榜单。"
            "恭喜[[:User:First|First]]、[[:User:Crossed|Crossed]]"
            "年内总分突破40级奖（400分）大关。"
        ) in text

    @staticmethod
    def test_grade_comparisons_use_both_distributions() -> None:
        """Pair shares and describe only the observed B-class change."""
        counts = dict.fromkeys(QUALITY_GRADES, 0)
        review = _partial_annual_review()
        previous, current = review["quality_statistics"]
        previous["counts"] = dict(counts, stub=50, start=30, c=15, b=5)
        current["counts"] = dict(
            counts,
            stub=42,
            sl=3,
            start=25,
            list=3,
            c=14,
            cl=1,
            b=10,
            bl=2,
        )
        text = render_annual_feature(Issue(2027, 1), review)
        assert (
            "條目品質方面，小作品級內容占45.0%，較去年下降5.0個百分點。"
            "初級、丙級內容分別占28.0%和15.0%，"
            "前者較去年下降2.0個百分點，後者與去年持平。"
            "乙級內容由去年年末的5篇增至12篇。"
        ) in text
        previous["counts"] = current["counts"]
        text = render_annual_feature(Issue(2027, 1), review)
        assert "均與去年持平。乙級內容共12篇，與去年年末持平。" in text
        review["quality_statistics"] = [current]
        text = render_annual_feature(Issue(2027, 1), review)
        assert "去年占比資料待補充。乙級內容共12篇，去年數量待補充。" in text

    @staticmethod
    def test_chart_limits_saved_observations_to_the_reviewed_year() -> None:
        """Exclude the next year from both counts and chart coverage."""
        review = _with_dyk_years({"complete": True})
        for name in ("dyk_years", "creation_years"):
            review[name].append({"year": 2027, "count": 999})
        text = render_annual_feature(Issue(2027, 1), review)
        chart = _chart(mwparserfromhell.parse(text), "annual_trends")
        points = json.loads(str(chart.get("data").value))
        assert points["years"][-1] == 2026
        assert points["dyk"][-1] == 2
        assert points["articles"][-1] == 505
        title = chart.get("title").value.strip()
        assert title == "各年新建條目和新條目推薦數推移"

    @staticmethod
    def test_first_appearances_cannot_supply_either_line() -> None:
        """Do not substitute a cumulative series or a stock increase."""
        for key in ("dyk_years", "creation_years"):
            review = _with_dyk_years({
                "dyk_series": [{"date": "2025-12-31", "count": 1360}],
                "overview": {"total": 13500},
                "previous_overview": {"total": 12497},
            })
            del review[key]
            assert not dyk_points(review, 2026)
            assert "|annual_trends|" not in render_annual_feature(
                Issue(2027, 1), review
            )

    @staticmethod
    def test_final_year_keeps_independently_provisional_dates() -> None:
        """Remove each badge only when its own coverage is final."""
        review = _partial_annual_review()
        review.update(complete=True, observation_end="2027-01-01")
        review["quality_statistics"][-1]["provisional"] = False
        text = render_annual_feature(Issue(2027, 1), review)
        assert text.count("{{Badge|截至2026年10月30日}}") == 1
        assert text.count("{{Badge|截至") == 1
        assert "建立年份]]（2026-10-29 UTC） -->" in text
        review["annual_popularity"].update(end="2026-12-31", provisional=False)
        text = render_annual_feature(Issue(2027, 1), review)
        assert "{{Badge|截至" not in text
        assert "{{Badge|截止日期待補}}" not in text
        assert text.count("{{Badge|N|good}}") == 2
        assert "{{Memo|" not in text
        assert "[[:Quality]]<!-- 0301 -->" in text

    @staticmethod
    def test_each_chart_is_one_self_contained_module_call() -> None:
        """Keep each invocation intact and on its own lines."""
        text = render_annual_feature(Issue(2027, 1), _partial_annual_review())
        for legacy in ("{{Graph:Chart", "{{File2", "{{Image frame", ".png"):
            assert legacy not in text
        charts = [
            template
            for template in mwparserfromhell.parse(text).filter_templates(
                recursive=False,
            )
            if template.name.strip() == "#invoke:PJ:VG/NL/graph"
        ]
        assert [chart.get("1").value for chart in charts] == [
            "promotions",
            "annual_trends",
            "annual_quality",
        ]
        for chart in charts:
            assert f"\n{chart}\n" in text

    @staticmethod
    def test_pie_pair_follows_one_inline_notice() -> None:
        """Compare current and prior distributions after one notice."""
        review = _partial_annual_review()
        review["quality_statistics"][0]["counts"]["ga"] = 1234
        code = mwparserfromhell.parse(
            render_annual_feature(Issue(2027, 1), review),
        )
        chart = _chart(code, "annual_quality")
        assert str(chart) == (
            "{{#invoke:PJ:VG/NL/graph|annual_quality|400px|center\n"
            "| year1 = 2026\n"
            '| data1 = {"FA": 10}\n'
            "| year2 = 2025\n"
            '| data2 = {"FA": 10, "GA": 1234}\n'
            "}}"
        )
        assert json.loads(str(chart.get("data1").value)) == {"FA": 10}
        assert json.loads(str(chart.get("data2").value)) == {
            "FA": 10,
            "GA": 1234,
        }
        introduction = _preceding_introduction(code, chart)
        assert "各年度條目品質分布如下：" in introduction
        notices = mwparserfromhell.parse(introduction).filter_templates()
        assert len(notices) == 1
        assert notices[0].name.matches("Badge")
        assert notices[0].get("1").value == "截至2026年10月31日"
        assert len(notices[0].params) == 1
        assert introduction.startswith(str(notices[0]))
        assert introduction.endswith("各年度條目品質分布如下：")

    def test_each_block_has_its_notice_in_the_immediate_introduction(
        self,
    ) -> None:
        """Date each block before it using that observation's cutoff."""
        text = render_annual_feature(Issue(2027, 1), _partial_annual_review())
        assert "{{Memo|" not in text
        assert text.count("年度得分名單如下") == 1
        sections = {
            name: mwparserfromhell.parse(
                text.partition(f"==== {name} ====")[2].partition(
                    "==== ",
                )[0],
            )
            for name in ("內容評審", "新章推薦", "条目报告", "榮譽表彰")
        }
        quality = sections["內容評審"]
        dyk = sections["新章推薦"]
        articles = sections["条目报告"]
        awards = sections["榮譽表彰"]
        quality_blocks = quality.filter_tags(recursive=False)
        columns = [
            template
            for template in articles.filter_templates(recursive=False)
            if template.name.matches("div col")
        ]
        blocks = (
            (
                quality,
                _chart(quality, "promotions"),
                "歷年高品質條目入選數量如下：",
                "2026年10月31日",
            ),
            (
                quality,
                next(tag for tag in quality_blocks if tag.tag == "li"),
                "新入選或晉級條目如下：",
                "2026年10月31日",
            ),
            (
                quality,
                next(tag for tag in quality_blocks if tag.tag == "table"),
                "主要貢獻者如下：",
                "2026年10月31日",
            ),
            (
                dyk,
                next(
                    tag
                    for tag in dyk.filter_tags(recursive=False)
                    if tag.tag == "li"
                ),
                "本年度新條目推薦名單如下：",
                "2026年10月31日",
            ),
            (
                articles,
                columns[0],
                "以下是各月瀏覽量最高的條目：",
                "2026年10月31日",
            ),
            (
                articles,
                columns[1],
                (
                    "以下列出2026年瀏覽量前25名；前200名可參見"
                    "[[WikiProject:电子游戏/热门条目#年瀏覽量|熱門條目頁]]："
                ),
                "2026年10月30日",
            ),
            (
                articles,
                columns[2],
                "以下列出本年度修訂筆數前25名的條目：",
                "2026年10月31日",
            ),
            (
                awards,
                next(
                    template
                    for template in awards.filter_templates(recursive=False)
                    if template.name.matches("div col")
                ),
                "ACG專題獎年度得分名單如下，首次得分者以{{Badge|N|good}}標記：",
                "2026年10月31日",
            ),
        )
        for code, node, sentence, date in blocks:
            with self.subTest(introduction=sentence):
                introduction = _preceding_introduction(code, node)
                assert introduction == f"{{{{Badge|截至{date}}}}}  {sentence}"
        popularity_intro = _preceding_introduction(articles, columns[1])
        assert "2025-11-01至2026-10-31統計期間內" not in popularity_intro
        assert "歷年新條目推薦累計數量如下：" not in text
        dyk_chart = _chart(dyk, "annual_trends")
        title = "{{Badge|截至2026年10月31日}}  各年新建條目和新條目推薦數推移"
        assert (
            "<!-- [[toolforge:aranami/article-list/#analysis-years-heading|"
            "建立年份]]（2026-10-29 UTC） -->\n" + str(dyk_chart)
        ) in str(dyk)
        assert str(dyk_chart) == (
            "{{#invoke:PJ:VG/NL/graph|annual_trends|600px|center\n"
            f"| title = {title}\n"
            '| data = {"years": [2023, 2024, 2025, 2026], '
            '"dyk": [false, 0, false, 2], "articles": [500, 499, 660, 505]}\n'
            "}}"
        )
        points = json.loads(str(dyk_chart.get("data").value))
        assert points["years"][-1] == 2026
        assert str(dyk_chart.get("title").value).strip() == title
        assert str(dyk).count(title) == 1
        revision_tail = str(articles).partition("[[:Revised]]")[2]
        assert not any(
            template.name.matches("Badge")
            for template in mwparserfromhell.parse(
                revision_tail,
            ).filter_templates()
        )
