"""Verify project activity facts in the dashboard's saved-data views."""

import datetime as dt
import json
import re
from html import unescape
from unittest import TestCase
from urllib.parse import unquote

from webservice.browser import browser_document
from webservice.pages import render_dashboard, render_reader_observations
from webservice.presentation import Interface

_NOW = dt.datetime(2026, 10, 18, 12, tzinfo=dt.UTC)
_ARTICLE = {"title": "Games", "url": "https://zh.wikipedia.org/wiki/Games"}
_SOURCE = "https://zh.wikipedia.org/w/index.php?oldid=123#Games"
_WORKFLOWS = (
    "AfD XfD CV LLM CSD N SUB RfC ER SPL MRG RM AFC FAC FAR "
    "FLC FLRC ACR GAN GAR BPAN PR PPR ASSESS DYKN ITNC MP"
)


def _activity(rendered: str) -> str:
    """Read the independent activity section of a native document.

    Returns:
        The activity section's native-rendered markup.
    """
    return rendered.partition('id="project-activity"')[2].partition(
        "</section>"
    )[0]


class ProjectActivityPresentationTests(TestCase):
    """Keep date precision, links and saved evidence in both views."""

    @staticmethod
    def test_quick_links_match_visible_groups_across_languages() -> None:
        """Show every workflow and link only to visible groups."""
        snapshot = {
            "project_alerts": {
                "items": [
                    {**_ARTICLE, "kind": kind, "page_id": 1}
                    for kind in ("speedy", "llmprod", "tfd", "afd", "cfd")
                ]
            }
        }
        expected = {
            "afd": "AfD",
            "mfd": "XfD",
            "llmprod": "LLM",
            "speedy": "CSD",
        }
        for locale in ("en", "zh-hans", "zh-hant"):
            t = Interface(locale).text
            result = _activity(
                render_dashboard(snapshot, None, None, locale, _NOW)
            )
            assert result == _activity(
                render_reader_observations("/", snapshot, locale, _NOW)
            )
            links, _, content = result.partition("</nav>")
            assert t("activity.quick_links") in links
            labels = re.findall(r">([A-Za-z]+)</(?:a|abbr)>", links)
            assert " ".join(labels) == _WORKFLOWS
            assert f'<abbr title="{t("reviews.gan")}">GAN</abbr>' in links
            assert f'<abbr title="{t("activity.itnc")}">ITNC</abbr>' in links
            assert "project-activity-gan" not in result
            assert t("activity.reviews_unavailable") in content
            assert links.count("<a ") == len(expected)
            for kind, abbreviation in expected.items():
                title = t(f"activity.{kind}")
                anchor = f"project-activity-{kind}"
                assert f'href="#{anchor}"' in links
                assert f">{abbreviation}</a>" in links
                assert f'<h3 id="{anchor}">{title}</h3>' in content
            with browser_document("/?render=html", data_only=True):
                model = render_dashboard(snapshot, None, None, locale, _NOW)
            activity = json.loads(model)["context"]["project_activity"]
            assert (
                " ".join(
                    item["abbreviation"] for item in activity["shortcuts"]
                )
                == _WORKFLOWS
            )
            assert [
                item["key"] for item in activity["shortcuts"] if item["anchor"]
            ] == list(expected)
            assert [
                (group["key"], group["abbreviation"])
                for group in activity["groups"]
            ] == list(expected.items())

    @staticmethod
    def test_empty_quick_links_distinguish_missing_observations() -> None:
        """Keep empty abbreviations without a navigation landmark."""
        snapshot = {"reviews": {"items": []}, "project_alerts": {"items": []}}
        result = _activity(render_dashboard(snapshot, None, None, "en", _NOW))
        assert "No records." in result
        labels = re.findall(r">([A-Za-z]+)</abbr>", result)
        assert " ".join(labels) == _WORKFLOWS
        assert "<nav" not in result
        assert "<a " not in result
        assert "<h3" not in result
        missing = _activity(render_dashboard({}, None, None, "en", _NOW))
        assert "Data is temporarily unavailable." in missing
        assert "project-activity-links" not in missing

    @staticmethod
    def test_news_candidates_use_nomination_dates_and_board_results() -> None:
        """Keep board outcomes separate from Main Page dates."""
        board = "https://zh.wikipedia.org/wiki/Wikipedia:新闻动态候选"
        revision = "https://zh.wikipedia.org/wiki/Special:PermanentLink/123"
        alerts = [
            {
                **_ARTICLE,
                "page_id": 1,
                "kind": "itnc",
                "started_on": day,
                "candidate_status": status,
                "recent_death": status == "posted",
                "discussion_kind": "discussion",
                "discussion_url": f"{board}#{topic}",
                "source_url": f"{revision}#{topic}",
                "source_revision_id": 123,
            }
            for status, day, topic in (
                ("declined", "2026-10-06", "Games_1"),
                ("posted", "2026-10-17", "RD:_Games"),
                ("open", "2026-10-08", "Games_2"),
            )
        ]
        snapshot = {"project_alerts": {"items": alerts}}
        for locale in ("en", "zh-hans", "zh-hant"):
            t = Interface(locale).text
            result = _activity(
                render_dashboard(snapshot, None, None, locale, _NOW)
            )
            assert result == _activity(
                render_reader_observations("/", snapshot, locale, _NOW)
            )
            assert 'href="#project-activity-itnc"' in result
            assert 'href="#project-activity-tfa"' not in result
            assert re.findall(r'<time datetime="([^"]+)"', result) == [
                "2026-10-08",
                "2026-10-17",
                "2026-10-06",
            ]
            active, posted, declined = result.split("</li>")[:3]
            assert t("activity.action.itnc") in active
            assert t("activity.under_discussion") in active
            assert f'href="{board}#Games_2"' in active
            assert "project-activity-closed" not in active
            assert t("activity.action.itnc_recent_death") in posted
            assert t("activity.outcome.posted") in posted
            assert f'href="{revision}#RD:_Games"' in posted
            assert "project-activity-closed" in posted
            assert t("activity.outcome.declined") in declined
            assert f'href="{revision}#Games_1"' in declined
            with browser_document("/?render=html", data_only=True):
                model = render_dashboard(snapshot, None, None, locale, _NOW)
            (group,) = json.loads(model)["context"]["project_activity"][
                "groups"
            ]
            assert group["key"] == "itnc"
            assert [row["closed"] for row in group["entries"]] == [
                False,
                True,
                True,
            ]

    @staticmethod
    def test_unavailable_news_board_does_not_hide_other_alerts() -> None:
        """Keep an unavailable board distinct from an empty one."""
        alert = {**_ARTICLE, "page_id": 1, "kind": "substub"}
        for items in ([], [alert]):
            snapshot = {
                "project_alerts": {"items": items, "itnc_unavailable": True},
                "reviews": {"items": []},
            }
            result = _activity(
                render_dashboard(snapshot, None, None, "en", _NOW)
            )
            assert (
                "In the news candidates are temporarily unavailable." in result
            )
            assert "No records." not in result
            assert '<abbr title="In the news candidates">ITNC</abbr>' in result
            assert ('href="#project-activity-substub"' in result) == bool(
                items
            )

    def test_speedy_deletion_credits_the_tag_editor(self) -> None:
        """Show a proposal byline when the tag editor is known."""
        shared = {
            **_ARTICLE,
            "kind": "speedy",
            "opening_kind": "tag",
            "reason": "O7",
        }
        snapshot = {
            "project_alerts": {
                "items": [
                    {
                        **shared,
                        "page_id": 1,
                        "nominator": "TagEditor",
                        "started_at": "2026-10-17T10:00:00Z",
                    },
                    {
                        **shared,
                        "page_id": 2,
                        "started_at": "2026-10-16T10:00:00Z",
                    },
                ]
            }
        }
        for locale, before_editor, after_shortcuts, unattributed in (
            (
                "en",
                "is tagged for speedy deletion (tag added by ",
                ")",
                "is tagged for speedy deletion",
            ),
            ("zh-hans", "由", "提出快速删除", "被标记为快速删除候选"),
            ("zh-hant", "由", "提出快速刪除", "被標記為快速刪除候選"),
        ):
            with self.subTest(locale=locale):
                result = _activity(
                    render_dashboard(snapshot, None, None, locale, _NOW)
                )
                known, unknown = result.split("</li>")[:2]
                assert f"{before_editor}<a " in known
                assert (
                    'href="https://zh.wikipedia.org/wiki/User%3ATagEditor"'
                    in known
                )
                reason = Interface(locale).text(
                    "activity.result", entry="", status="O7"
                )
                assert f"</small>{after_shortcuts}{reason}" in known
                assert f"{unattributed}{reason}" in unknown

    def test_substub_and_ai_removal_credit_the_editor_once(self) -> None:
        """Keep the Chinese byline next to the action in every view."""
        discussion = "https://zh.wikipedia.org/wiki/Talk:Games"
        for kind, fields, simplified, traditional in (
            (
                "substub",
                {"opening_kind": "tag"},
                "标记为小小作品",
                "標記為小小作品",
            ),
            (
                "llmprod",
                {
                    "discussion_url": discussion,
                    "discussion_kind": "discussion",
                },
                "提出移除疑似人工智能生成内容",
                "提出移除疑似人工智能生成內容",
            ),
        ):
            common = {**_ARTICLE, "kind": kind, **fields}
            alerts = [
                {
                    **common,
                    "page_id": 1,
                    "nominator": "Editor",
                    "started_at": "2026-10-17T10:00:00Z",
                },
                {**common, "page_id": 2, "started_at": "2026-10-16T10:00:00Z"},
            ]
            snapshot = {"project_alerts": {"items": alerts}}
            for locale, action in (
                ("zh-hans", simplified),
                ("zh-hant", traditional),
            ):
                with self.subTest(kind=kind, locale=locale):
                    native = _activity(
                        render_dashboard(snapshot, None, None, locale, _NOW)
                    )
                    assert native == _activity(
                        render_reader_observations("/", snapshot, locale, _NOW)
                    )
                    with browser_document("/?render=html", data_only=True):
                        model = render_dashboard(
                            snapshot, None, None, locale, _NOW
                        )
                    (group,) = json.loads(model)["context"][
                        "project_activity"
                    ]["groups"]
                    known, unknown = (
                        entry["sentence"] for entry in group["entries"]
                    )
                    assert known in native
                    assert unknown in native
                    assert known.count("由<a ") == 1
                    assert "User_talk%3AEditor" in known
                    assert "Special%3AContributions%2FEditor" in known
                    assert f"</small>{action}" in known
                    fallback = Interface(locale).text(
                        f"activity.action.{kind}"
                    )
                    assert fallback not in known
                    assert fallback in unknown
                    assert "由<a " not in unknown
                    if kind == "llmprod":
                        assert discussion in known

    def test_participation_breakdowns_distinguish_zero_and_unknown(
        self,
    ) -> None:
        """Keep signed opinions even without a participant total."""
        alerts = [
            {
                **_ARTICLE,
                "page_id": 1,
                "kind": "afd",
                "discussion_url": "https://zh.wikipedia.org/wiki/AfD#Games",
                "discussion_kind": "discussion",
                "started_at": "2026-10-16T10:00:00Z",
                "nominator": "Editor & Company",
                "reason": "See <draft> & source evidence.",
                "participant_count": 0,
                "delete_count": 0,
                "keep_count": 0,
                "relisted": True,
                "source_url": _SOURCE,
                "source_revision_id": 123,
            },
            {
                **_ARTICLE,
                "page_id": 2,
                "kind": "tfd",
                "discussion_url": "https://zh.wikipedia.org/wiki/TfD#Games",
                "discussion_kind": "discussion",
                "delete_count": 1,
            },
        ]
        snapshot = {
            "reviews": {"items": []},
            "project_alerts": {"items": alerts},
            "reports": {
                "project_alerts": {"last_success_at": "2026-10-17T10:00:00Z"},
            },
        }
        for locale in ("en", "zh-hans", "zh-hant"):
            with self.subTest(locale=locale):
                t = Interface(locale).text
                result = _activity(
                    render_dashboard(snapshot, None, None, locale, _NOW)
                )
                zero_positions = t("activity.position_separator").join(
                    t(f"activity.position.{stance}", count=0)
                    for stance in ("delete", "keep")
                )
                one_position = t("activity.position.delete", count=1)
                assert (
                    f">{t('activity.participants', count=0)}</button>"
                ) in result
                assert f">{t('activity.positions')}</button>" in result
                assert f'role="tooltip">{zero_positions}</span>' in result
                assert f'role="tooltip">{one_position}</span>' in result
                assert (
                    f"{zero_positions}</span></span>"
                    f"{t('activity.position_separator')}{t('activity.relisted')}"
                ) in result
                assert result.count(t("activity.relisted")) == 1
                assert result.count('-reason" aria-describedby=') == 1
                assert (
                    'role="tooltip">See &lt;draft&gt; &amp; source evidence.'
                    "</span>"
                ) in result
                assert result.count("source evidence.") == 1
                byline = result.index("Editor &amp; Company")
                action = result.index(t("activity.action.afd_attributed"))
                assert (action < byline) == (locale == "en")
                assert (
                    result.index('datetime="2026-10-16"')
                    < byline
                    < result.index("/wiki/AfD#Games")
                    < result.index(zero_positions)
                    < result.index('datetime="2026-10-17"')
                )
                assert _SOURCE not in result
                checked = "17 Oct 2026" if locale == "en" else "2026年10月17日"
                assert t("activity.checked_date", date=checked) in result

    @staticmethod
    def test_case_identity_and_dates_in_browser_data() -> None:
        """Keep case identity, partial dates and safe target links."""
        shared = {
            **_ARTICLE,
            "page_id": 1,
            "kind": "merge",
            "discussion_kind": "discussion",
        }
        alerts = [
            {
                **shared,
                "discussion_url": "https://zh.wikipedia.org/wiki/Talk:Games#A",
                "started_on": "2026-10",
            },
            {
                **shared,
                "discussion_url": "https://zh.wikipedia.org/wiki/Talk:Games#B",
                "started_at": "2026-10-15T13:00:00Z",
                "opening_kind": "tag",
                "nominator": "Tag editor",
                "source_url": _SOURCE,
                "source_revision_id": 123,
                "targets": [
                    {
                        "title": "Tricks & Games",
                        "url": "https://zh.wikipedia.org/wiki/Tricks_%26_Games",
                        "direction": "from",
                    },
                ],
            },
            {
                **_ARTICLE,
                "page_id": 2,
                "kind": "rfc",
                "discussion_url": "https://zh.wikipedia.org/wiki/Talk:Games",
            },
        ]
        snapshot = {"project_alerts": {"items": alerts}}
        with browser_document("/?render=html", data_only=True):
            rendered = render_dashboard(snapshot, None, None, "en", _NOW)
        model = json.loads(rendered)
        request, merge = model["context"]["project_activity"]["groups"]
        undated = request["entries"][0]
        exact, month = merge["entries"]
        assert undated["date"] is None
        assert undated["date_label"] == "Opening date unknown"
        assert "; see <a " in undated["sentence"]
        assert ">discussion</a>" in undated["sentence"]
        assert exact["key"] != month["key"]
        assert (exact["date"], month["date"]) == ("2026-10-15", "2026-10")
        assert exact["date_label"] == "15 Oct 2026"
        assert month["date_label"] == "October 2026"
        assert ">discussion</a>" in exact["sentence"]
        assert "a merge from <a href=" in exact["sentence"]
        assert ">Tricks &amp; Games</a>" in exact["sentence"]
        assert " by <a " in exact["sentence"]
        assert ["project_activity", "groups", 1, "entries", 0, "sentence"] in (
            model["markup"]
        )

    @staticmethod
    def test_signed_merge_cases_keep_distinct_keys_at_one_anchor() -> None:
        """Keep independent signed requests on one board section."""
        shared = {
            **_ARTICLE,
            "page_id": 1,
            "kind": "merge",
            "discussion_kind": "discussion",
            "discussion_url": "https://zh.wikipedia.org/wiki/WP:Merge#October",
        }
        alerts = [
            {
                **shared,
                "started_at": f"2026-10-{day}T13:00:00Z",
                "nominator": f"Editor {day}",
                "case_id": case_id,
            }
            for day, case_id in ((16, "a" * 64), (17, "b" * 64))
        ]
        with browser_document("/?render=html", data_only=True):
            rendered = render_dashboard(
                {"project_alerts": {"items": alerts}}, None, None, "en", _NOW
            )
        groups = json.loads(rendered)["context"]["project_activity"]["groups"]
        (group,) = groups
        entries = group["entries"]
        discussion = shared["discussion_url"]
        assert len(entries) == len(alerts)
        assert len({entry["key"] for entry in entries}) == len(alerts)
        assert all(discussion in entry["sentence"] for entry in entries)

    @staticmethod
    def test_main_page_group_keeps_distinct_slots_and_links() -> None:
        """Name each slot in all languages at the historic anchor."""
        schedule = [
            {
                **_ARTICLE,
                "kind": kind,
                "date_kind": "scheduled",
                "date": day,
                "source_url": f"https://zh.wikipedia.org/w/index.php?oldid={rid}",
            }
            for kind, day, rid in (
                ("fa", "2026-10-19", 121),
                ("fl", "2026-10-18", 122),
                ("ga", "2026-10-18", 123),
            )
        ]
        forecasts = {"featured_schedule": schedule}
        for locale in ("en", "zh-hans", "zh-hant"):
            t = Interface(locale).text
            result = _activity(
                render_dashboard(
                    {}, None, None, locale, _NOW, forecasts=forecasts
                )
            )
            assert 'href="#project-activity-tfa"' in result
            assert ">MP</a>" in result
            assert (
                f'<h3 id="project-activity-tfa">{t("activity.tfa")}</h3>'
                in result
            )
            for row in schedule:
                assert t(f"activity.action.t{row['kind']}") in unescape(result)
                assert f'href="{row["source_url"]}"' in result
            with browser_document("/?render=html", data_only=True):
                model = render_dashboard(
                    {}, None, None, locale, _NOW, forecasts=forecasts
                )
            activity = json.loads(model)["context"]["project_activity"]
            [group] = activity["groups"]
            assert group["abbreviation"] == "MP"
            entries = group["entries"]
            assert len({row["key"] for row in entries}) == len(schedule)
            assert [row["date"] for row in entries] == [
                "2026-10-18",
                "2026-10-18",
                "2026-10-19",
            ]

    @staticmethod
    def test_main_page_fallback_uses_the_correct_daily_sources() -> None:
        """Keep older schedules separate from unconfirmed forecasts."""
        upcoming = [
            {
                **_ARTICLE,
                "date": "2026-10-19",
                "kind": kind,
                "date_kind": "scheduled",
            }
            for kind in ("fl", "ga")
        ]
        upcoming.append({
            **upcoming[0],
            "title": "Unconfirmed",
            "date_kind": "estimated",
        })
        result = _activity(
            render_dashboard(
                {},
                None,
                None,
                "zh-hant",
                _NOW,
                forecasts={"upcoming": upcoming},
            )
        )
        assert "Unconfirmed" not in result
        assert "Wikipedia:典范条目/2026年10月19日" in unquote(result)
        assert "Wikipedia:优良条目/2026年10月19日" in unquote(result)

    @staticmethod
    def test_scheduled_featured_slots_have_pinned_blurbs() -> None:
        """List current and future slots after article reviews."""
        scheduled = {
            **_ARTICLE,
            "kind": "fa",
            "date_kind": "scheduled",
            "source_url": _SOURCE,
        }
        forecasts = {
            "featured_schedule": [
                {**scheduled, "date": "2026-10-17", "title": "Expired game"},
                {**scheduled, "date": "2026-10-24", "title": "Later game"},
                {**scheduled, "date": "2026-10-18"},
            ],
            "upcoming": [
                {**scheduled, "date": "2026-10-19", "title": "Legacy game"},
            ],
        }
        review = {
            **_ARTICLE,
            "review_type": "gan",
            "activity_kind": "gar",
            "result": "passed",
            "started_at": "2026-10-10T10:00:00Z",
            "closed_at": "2026-10-17T10:00:00Z",
            "review_url": "https://zh.wikipedia.org/wiki/GAR#Games",
            "participant_count": 1,
        }
        snapshot = {"reviews": {"items": [], "closed_items": [review]}}
        result = _activity(
            render_dashboard(
                snapshot, None, None, "en", _NOW, forecasts=forecasts
            )
        )
        assert "Expired game" not in result
        assert "Legacy game" not in result
        assert f'href="{_SOURCE}">blurb</a>' in result
        assert 'href="#project-activity-gar"' in result
        assert ">GAR</a>" in result
        assert (
            result.index("Good article reassessments")
            < result.index('datetime="2026-10-18"')
            < result.index('datetime="2026-10-24"')
        )
        assert '<strong class="project-activity-subject">' in result
        future = result.partition('datetime="2026-10-24"')[2]
        assert (
            '<span class="project-activity-subject">'
            in future.split("</li>", 1)[0]
        )
        assert (
            'class="project-activity-closed"><time datetime="2026-10-10"'
            in result
        )
        assert "Retained; see" in result
        assert "(1 participant)" not in result

    @staticmethod
    def test_review_results_display_opening_through_the_closure_window() -> (
        None
    ):
        """Show the opening date for a recently closed review."""
        review = {
            **_ARTICLE,
            "review_type": "flc",
            "started_at": "2026-08-01T00:00:00Z",
            "review_url": "https://zh.wikipedia.org/wiki/FLC#Games",
            "source_url": _SOURCE,
            "result": "failed",
        }
        snapshot = {
            "reviews": {
                "items": [],
                "closed_items": [
                    {**review, "closed_at": "2026-10-12T00:01:00Z"},
                    {**review, "closed_at": "2026-10-11T23:59:00Z"},
                    {**review, "closed_at": "2026-10-18T12:01:00Z"},
                    {
                        **review,
                        "started_at": "2026-07-01T00:00:00Z",
                        "closed_observed_at": "2026-10-17T00:01:00Z",
                    },
                ],
            },
            "project_alerts": {"items": []},
        }
        closed_marker = 'class="project-activity-closed"'
        closed_count = 2
        for locale in ("en", "zh-hans", "zh-hant"):
            rendered = _activity(
                render_dashboard(snapshot, None, None, locale, _NOW)
            )
            assert rendered.count(closed_marker) == closed_count
            assert rendered.index('datetime="2026-07-01"') < rendered.index(
                'datetime="2026-08-01"'
            )
            t = Interface(locale).text
            assert t("activity.outcome.failed") in rendered
            assert (
                f'href="{_SOURCE}">{t("activity.discussion")}</a>' in rendered
            )

    @staticmethod
    def test_observed_deletion_result_uses_the_nomination_date() -> None:
        """Keep the nomination date and the decision link."""
        title = "维亚切斯拉夫·巴兰尼科夫"
        decision_url = "https://zh.wikipedia.org/w/index.php?oldid=96052928"
        alert = {
            **_ARTICLE,
            "title": title,
            "page_id": 1,
            "kind": "afd",
            "started_at": "2026-11-24T05:12:00Z",
            "nominator": "TigerZhang",
            "discussion_url": "https://zh.wikipedia.org/wiki/WP:AfD#Games",
            "discussion_kind": "discussion",
            "closed_observed_at": "2026-12-06T00:00:00Z",
            "result": "ended",
            "relisted": True,
            "source_url": decision_url,
            "source_revision_id": 96052928,
        }
        now = dt.datetime(2026, 12, 12, 12, tzinfo=dt.UTC)
        snapshot = {"project_alerts": {"items": [], "closed_items": [alert]}}
        result = _activity(
            render_dashboard(snapshot, None, None, "zh-hans", now)
        )
        assert '<time datetime="2026-11-24">2026年11月24日</time>' in result
        assert "/wiki/User%3ATigerZhang" in result
        assert f'已结案\uff1b见<a href="{decision_url}"' in result
        assert "2026年12月6日" not in result
        assert "已重新列出" in result

    @staticmethod
    def test_verified_placements_supply_proposal_dates_and_bylines() -> None:
        """Show the tag edit and link the signed discussion."""
        talk = "https://zh.wikipedia.org/wiki/Talk:Games#Proposal"
        alerts = [
            {
                **_ARTICLE,
                "page_id": 1,
                "kind": kind,
                "started_at": "2026-10-13T12:00:00Z",
                "nominator": "Proposer",
                "discussion_url": talk,
                "discussion_kind": "discussion",
                "tag_placement": {
                    "timestamp": "2026-10-15T03:00:00Z",
                    "editor": "TagEditor",
                    "revision_id": 456,
                },
            }
            for kind in ("split", "merge", "move")
        ]
        snapshot = {"project_alerts": {"items": alerts}}
        for locale in ("en", "zh-hans", "zh-hant"):
            t = Interface(locale).text
            result = _activity(
                render_dashboard(snapshot, None, None, locale, _NOW)
            )
            label = "15 Oct 2026" if locale == "en" else "2026年10月15日"
            assert result.count(
                f'<time datetime="2026-10-15">{label}</time>'
            ) == len(alerts)
            assert result.count(">TagEditor</a>") == len(alerts)
            assert result.count(
                f'href="{talk}">{t("activity.discussion")}</a>'
            ) == len(alerts)
            assert "Proposer" not in result
