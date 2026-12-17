"""Verify rendered opening excerpts, revision reuse, and failures."""

# Exact HTML, identities and fixture revisions define contracts.
# ruff: file-ignore[magic-value-comparison, pytest-unittest-raises-assertion, ambiguous-unicode-character-string]

from __future__ import annotations

import datetime as dt
import tempfile
from dataclasses import replace
from functools import partial
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.parse import unquote

import polars as pl
from wiki_fixtures import article_url, offline_site

from data.website import valid_report_data
from shared.review_sources import DISCUSSION_VARIANTS
from shared.sources.discussions import RenderedComment
from tasks.zhwiki import review_cache
from tasks.zhwiki.discussions import (
    _rendered_topics,  # ruff: ignore[import-private-name] - Verify revision matching.
    collect_discussions,
    talk_topics,
)
from tasks.zhwiki.review_cache import ReviewCache
from tasks.zhwiki.reviews import retain_review_results, talk_review
from webservice.browser import browser_document
from webservice.pages import (
    render_dashboard,
    render_discussions,
    render_reader_observations,
)

_NOW = dt.datetime(2026, 11, 9, 12, tzinfo=dt.UTC)
_OPEN = "2026-10-28T17:47:00+00:00"
_LATEST = "2026-10-29T01:03:00+00:00"
_SOURCE = (
    "== Topic ==\n[https://example.test/ raw source label] "
    "{{Expanded template}} [[User:MintCandy]] "
    "2026年10月28日 (三) 17:47 (UTC)\n"
    ": Later raw reply [[User:Liminalto]] "
    "2026年10月29日 (四) 01:03 (UTC)"
)
_HEADING = "建議更名：“-{光聚晶電聯合}-”→“-{大宇資訊}-”"
_RENAME = (
    f"== {_HEADING} ==\n"
    "“-{光聚晶電聯合}-”→“-{大宇資訊}-”：如{{ping|Nostalgiacn}}所說，"
    "當前條目9成內容都在描述遊戲業務。"
    "[[User:R0BB1NA1R]] 2026年12月13日 (日) 03:00 (UTC)"
)
_RENDERED = (
    """<p>“<span typeof="mw:LanguageVariant" """
    """data-mw-variant='{"disabled":{"t":"光聚晶電聯合"}}'></span>”→"""
    """“<span data-mw-variant='{"disabled":{"t":"大宇資訊"}}'></span>”"""
    """：如@<a href="./User:Nostalgiacn"></a>所說，"""
    "當前條目9成內容都在描述遊戲業務。</p>"
)
_GAR = """\
==優良條目重審==
<p class="metadata">移動自'''[[Wikipedia:優良條目評選/提名區]]'''</p>
<div class="mw-archivedtalk">{{article|星露谷物语}}
提名人：[[U:Proposer]] 2026年12月7日 (一) 13:56 (UTC)
: <small>投票期：2026年12月7日 (一) 13:56 (UTC)至\
2026年12月14日 (一) 13:56 (UTC)</small>
* {{noGA}} [[User:Voter]] 2026年12月8日 (二) 13:14 (UTC)
<hr>{{GANresult|GAR|0|7|0|no|sign=[[U:Closer]] \
2026年12月14日 (一) 13:56 (UTC)}}</div>
"""
_PROJECT_CLOSURE = """\
== 甲級條目評審 ==
{{Archive top|status=not done|result=執行者：[[User talk:Closer]] \
2026年12月17日 (四) 17:11 (UTC)}}
[[User:Reviewer]] 2026年6月20日 (六) 13:16 (UTC)
=== 意見 ===
[[User:Opener]] 2026年2月5日 (四) 14:15 (UTC)
{{Archive bottom}}

{{DYKEntry/archive|article=豐川祥子}}
[[User:Voter]] 2026年2月2日 (一) 11:36 (UTC)
{{DYKvoteF}}
"""


def _comments(revision: int, body: str) -> tuple[RenderedComment, ...]:
    """Build detached rendered opening and later-comment observations.

    Returns:
        Two separate source-revision identities and visible bodies.
    """
    return (
        RenderedComment(revision, "c-opening", "MintCandy", _OPEN, body),
        RenderedComment(
            revision,
            "c-latest",
            "Liminalto",
            _LATEST,
            "Later rendered reply.",
        ),
    )


class TestRenderedTopicCache(TestCase):
    """Retain only revision-matched server-rendered opening content."""

    def setUp(self) -> None:
        """Prepare one detached talk-page revision source and cache."""
        self.site = offline_site()
        self.path = (
            Path(self.enterContext(tempfile.TemporaryDirectory()))
            / "topics.parquet"
        )
        self.revision = 11
        self.talk = "Talk:Game"
        self.content = _SOURCE
        self.requests = {
            ("Talk:Game", "discussion"): partial(
                talk_topics,
                talk="Talk:Game",
                url=article_url,
            ),
        }
        self.enrich = partial(_rendered_topics, site=self.site)
        self.enterContext(
            patch.object(
                self.site,
                "simple_request",
                side_effect=self.request,
                create=True,
            ),
        )

    def request(self, **parameters: object) -> Mock:
        """Return source info and content at the selected revision.

        Returns:
            A detached source response without any external requests.
        """
        if parameters["prop"] == "info":
            pages = [{"title": self.talk, "lastrevid": self.revision}]
        else:
            pages = [
                {
                    "title": self.talk,
                    "revisions": [
                        {
                            "revid": self.revision,
                            "slots": {"main": {"content": self.content}},
                        },
                    ],
                },
            ]
        return Mock(submit=Mock(return_value={"query": {"pages": pages}}))

    def read(self) -> tuple[ReviewCache, list[dict]]:
        """Read through the normal source cache enrichment boundary.

        Returns:
            The cache owner and its revision-identified topic records.
        """
        cache = ReviewCache(self.site, self.path, _NOW)
        rows = cache.read(
            self.requests,
            include_sources=True,
            enrich=self.enrich,
        )
        return cache, rows

    def test_signed_gar_survives_move_between_board_reads(self) -> None:
        """Recover the result without listing the archived votes."""
        self.content = "==優良條目重審==\n" + _GAR
        title = "星露谷物语"
        self.talk = "Talk:" + title
        now = dt.datetime(2026, 12, 15, tzinfo=dt.UTC)

        def collect(at: dt.datetime) -> list[dict]:
            """Return recent decisions from a pinned talk revision."""
            outcomes = []
            assert not collect_discussions(
                self.site,
                pl.DataFrame({"full_title": [title]}),
                now=at,
                cache_directory=self.path.parent,
                observed={self.talk: self.revision},
                closed_reviews=outcomes,
            )
            return outcomes

        with (
            patch(
                "tasks.zhwiki.discussions.read_comments",
                side_effect=AssertionError,
            ),
            patch(
                "tasks.zhwiki.discussions.convert_discussion_texts",
                side_effect=AssertionError,
            ),
        ):
            (decision,) = collect(now)
            assert decision["review_type"] == "gan"
            assert decision["activity_kind"] == "gar"
            assert decision["nominator"] == "Proposer"
            assert decision["started_at"] == "2026-12-07T13:56:00+00:00"
            assert decision["closed_at"] == "2026-12-14T13:56:00+00:00"
            assert decision["result"] == "failed"
            assert unquote(decision["source_url"]).endswith(
                "/Special:PermanentLink/11#優良條目重審_2"
            )
            assert collect(now.replace(day=20)) == [decision]
            assert not collect(now.replace(day=21))
            self.site.simple_request.assert_called_once()

        board = {
            **decision,
            "review_url": article_url("Wikipedia:GAN") + "#Game",
            "source_url": article_url("Special:PermanentLink/10") + "#Game",
        }
        data = {"items": [], "closed_items": [decision]}
        retain_review_results(data, {"items": [board]}, now)
        assert data["closed_items"] == [decision]
        assert valid_report_data("reviews", data, 30)
        reopened = {"items": [{**board, "result": None, "closed_at": None}]}
        retain_review_results(reopened, data, now)
        assert "closed_items" not in reopened

    def test_unverified_archives_supply_no_gar(self) -> None:
        """Ignore unsigned and ambiguous results and other subjects."""
        for content in (
            _GAR,
            _GAR.replace("星露谷物语", "Game").replace("sign=", "comment="),
            _GAR.replace("星露谷物语", "Game").replace("投票期", "时间"),
            (_GAR + _GAR).replace("星露谷物语", "Game"),
        ):
            self.content = content
            self.revision += 1
            outcomes = []
            assert not collect_discussions(
                self.site,
                pl.DataFrame({"full_title": ["Game"]}),
                now=dt.datetime(2026, 12, 15, tzinfo=dt.UTC),
                observed={"Talk:Game": self.revision},
                closed_reviews=outcomes,
            )
            assert not outcomes

    def test_closed_project_review_stays_in_activity_for_seven_utc_dates(
        self,
    ) -> None:
        """Recover the decision after removal from its category."""
        title = "豐川祥子"
        self.talk = "Talk:" + title
        self.content = _PROJECT_CLOSURE
        now = dt.datetime(2026, 12, 17, 17, 12, tzinfo=dt.UTC)

        def collect(at: dt.datetime) -> dict:
            """Build the reviews report from this talk source.

            Returns:
                Discussions and closures for the selected collection.
            """
            closed = []
            discussions = collect_discussions(
                self.site,
                pl.DataFrame({"full_title": [title]}),
                now=at,
                cache_directory=self.path.parent,
                observed={self.talk: self.revision},
                closed_reviews=closed,
            )
            return {
                "items": [],
                "discussions": discussions,
                "closed_items": closed,
            }

        data = collect(now)
        (decision,) = data["closed_items"]
        assert not data["discussions"]
        assert valid_report_data("reviews", data, 30)
        assert decision["review_type"] == "acc"
        assert decision["result"] == "failed"
        assert decision["started_at"] == "2026-02-05T14:15:00+00:00"
        assert decision["closed_at"] == "2026-12-17T17:11:00+00:00"
        assert unquote(decision["source_url"]).endswith(
            "/Special:PermanentLink/11#甲級條目評審"
        )
        snapshot = {"reviews": data}
        dashboard = render_dashboard(snapshot, {}, {}, "zh-hant", now)
        assert 'href="#project-activity-acc"' in dashboard
        assert decision["source_url"] in dashboard
        assert decision["review_url"] not in render_discussions(
            snapshot, {}, {}, "zh-hant", now
        )
        assert collect(now.replace(day=23))["closed_items"] == [decision]
        assert not collect(now.replace(day=24))["closed_items"]
        self.site.simple_request.assert_called_once()

    def test_only_a_whole_project_review_archive_closes_it(self) -> None:
        """Skip ordinary or partially archived topics as decisions."""
        for kind, heading in (
            ("acc", "甲級條目評審"),
            ("bpan", "乙上級評審"),
            ("ppr", "專題同儕評審"),
            ("reassess", "重新評級"),
        ):
            with self.subTest(kind=kind):
                text = _PROJECT_CLOSURE.replace("甲級條目評審", heading)
                (decision,) = talk_review(
                    text, kind, title="Game", talk="Talk:Game", url=article_url
                )
                assert decision["closed_at"] == "2026-12-17T17:11:00+00:00"
                assert not talk_topics(text, talk="Talk:Game", url=article_url)

        for text in (
            _PROJECT_CLOSURE.replace("甲級條目評審", "普通討論"),
            _PROJECT_CLOSURE.replace(
                "{{Archive top", "=== 意見 ===\n{{Archive top"
            ),
            _PROJECT_CLOSURE.replace("{{Archive bottom}}", ""),
        ):
            (topic,) = talk_topics(
                text, talk="Talk:Game", url=article_url, include_results=True
            )
            assert topic["review_type"] == "discussion"

    def test_converted_rename_keeps_ping_and_canonical_links(self) -> None:
        """Join the pinned opening to seven converted heading labels."""
        self.content = _RENAME
        comment_id = "c-R0BB1NA1R-20261213030000-" + _HEADING
        variants = []

        def request(**parameters: object) -> Mock:
            """Return the selected revision, its comment or labels."""
            if parameters["action"] == "query":
                assert parameters["revids"] == [self.revision]
                return self.request(**parameters)
            if parameters["action"] == "discussiontoolspageinfo":
                assert parameters["oldid"] == self.revision
                response = {
                    "discussiontoolspageinfo": {
                        "oldid": self.revision,
                        "threaditemshtml": [
                            {
                                "id": comment_id,
                                "author": "R0BB1NA1R",
                                "timestamp": "2026-12-13T03:00:00Z",
                                "html": _RENDERED,
                            }
                        ],
                    },
                }
            else:
                assert parameters["action"] == "parse"
                variant = parameters["variant"]
                variants.append(variant)
                text = parameters["text"]
                assert text.count("-{R|光聚晶電聯合}-") == 2
                assert text.count("-{R|大宇資訊}-") == 2
                assert "@Nostalgiacn" in text
                assert "R0BB1NA1R" not in text
                assert "{{ping" not in text
                simple = variant in {"zh-cn", "zh-my", "zh-sg"}
                label = "建议更名" if simple else "建議更名"
                body = (
                    "所说，当前条目9成内容都在描述游戏业务。"
                    if simple
                    else "所說，當前條目9成內容都在描述遊戲業務。"
                )
                names = "“光聚晶電聯合”→“大宇資訊”"
                response = {
                    "parse": {
                        "text": (
                            '<span id="aranami-discussion-0">'
                            f"{label}：{names}</span>"
                            f'<span id="aranami-discussion-1">{names}：'
                            f"如@Nostalgiacn{body}</span>"
                        )
                    }
                }
            return Mock(submit=Mock(return_value=response))

        self.site.simple_request.side_effect = request
        (row,) = collect_discussions(
            self.site,
            pl.DataFrame({"full_title": ["大宇資訊"]}),
            now=dt.datetime(2026, 12, 14, tzinfo=dt.UTC),
            observed={"Talk:大宇資訊": self.revision},
        )
        assert tuple(variants) == DISCUSSION_VARIANTS
        assert row["title"] == _HEADING
        assert row["title_variants"]["zh-cn"] == (
            "建议更名：“光聚晶電聯合”→“大宇資訊”"
        )
        assert row["extract_variants"]["zh-tw"] == (
            "“光聚晶電聯合”→“大宇資訊”：如@Nostalgiacn所說，"
            "當前條目9成內容都在描述遊戲業務。"
        )
        assert unquote(row["review_url"]).endswith("#" + _HEADING)
        assert unquote(row["replied_url"]).endswith("#" + comment_id)
        assert row["extract"] == row["extract_variants"]["zh"]
        assert valid_report_data(
            "reviews", {"items": [], "discussions": [row]}, 30
        )

    def collect(self, **options: object) -> list[dict]:
        """Return a fresh collection from the same private directory."""
        options.setdefault("observed", {"Talk:Game": self.revision})
        return collect_discussions(
            self.site,
            pl.DataFrame({"full_title": ["Game"]}),
            now=_NOW,
            cache_directory=self.path.parent,
            **options,
        )

    def test_reparse_missing_external_numbers_on_unchanged_talk(self) -> None:
        """Retire an old parse and convert the bracketed text once."""
        legacy = replace(
            review_cache._DISCUSSION_CACHE,  # ruff: ignore[private-member-access]
            contract="review-sources:discussion-variants:2:archived-gar",
        )
        with (
            patch.object(review_cache, "_DISCUSSION_CACHE", legacy),
            patch(
                "tasks.zhwiki.discussions.read_comments",
                return_value=_comments(self.revision, "舉例（）。"),
            ),
            patch(
                "tasks.zhwiki.discussions.convert_discussion_texts",
                return_value=("Topic", "舉例（）。"),
            ),
        ):
            assert self.collect()[0]["extract"] == "舉例（）。"

        def request(**parameters: object) -> Mock:
            """Return a pinned comment or the converted markup."""
            if parameters["action"] == "query":
                return self.request(**parameters)
            if parameters["action"] == "discussiontoolspageinfo":
                assert parameters["oldid"] == self.revision
                response = {
                    "discussiontoolspageinfo": {
                        "threaditemshtml": [
                            {
                                "id": "c-opening",
                                "author": "MintCandy",
                                "timestamp": _OPEN,
                                "html": (
                                    '舉例（<a class="external autonumber" '
                                    'href="//example.test/"></a>）。'
                                ),
                            }
                        ]
                    }
                }
            else:
                assert parameters["action"] == "parse"
                assert "&#91;1&#93;" in parameters["text"]
                assert "example.test" not in parameters["text"]
                response = {"parse": {"text": parameters["text"]}}
            return Mock(submit=Mock(return_value=response))

        self.site.simple_request.side_effect = request
        (row,) = self.collect()
        label = "舉例（[1]）。"
        assert row["extract"] == label
        assert row["extract_variants"] == dict.fromkeys(
            DISCUSSION_VARIANTS, label
        )
        self.site.simple_request.reset_mock()
        assert self.collect() == [row]
        self.site.simple_request.assert_not_called()
        snapshot = {"reviews": {"items": [], "discussions": [row]}}
        for path, render in (
            ("/", render_dashboard),
            ("/discussions/", render_discussions),
        ):
            args = (snapshot, {}, {}, "zh-hant", _NOW)
            assert label in render(*args)
            with browser_document(path + "?render=html", data_only=True):
                assert label in render(*args)
            assert label in render_reader_observations(
                path, snapshot, "zh-hant", _NOW
            )

    def test_partial_conversion_retries_only_missing_languages(self) -> None:
        """Preserve complete languages through errors and a deadline."""
        self.content = _SOURCE.replace("Topic", "圖片-{遊戲}-封面")
        body = (
            "@Nostalgiacn：你好，你的圖片的Steam版横圖片有點文字太小。"
            "我覺得文字要大一點。其他。"
        )
        with (
            patch(
                "tasks.zhwiki.discussions.read_comments",
                return_value=_comments(11, body),
            ) as comments,
            patch("tasks.zhwiki.discussions.convert_discussion_texts") as api,
        ):
            api.side_effect = [
                ("incomplete",),
                ("图片遊戲封面", "@Nostalgiacn：简体。"),
                OSError("Back off"),
            ]
            (partial_row,) = self.collect()
            assert partial_row["title_variants"] == {
                "zh": "圖片遊戲封面",
                "zh-cn": "图片遊戲封面",
            }
            assert partial_row["extract_variants"]["zh-cn"] == (
                "@Nostalgiacn：简体。"
            )
            assert partial_row["extract"] == body.removesuffix("其他。") + "…"
            api.reset_mock()
            api.side_effect = None
            api.return_value = ("圖片遊戲封面", body)
            assert self.collect(should_yield=lambda: True) == [partial_row]
            api.assert_not_called()
            (complete,) = self.collect()
            assert [call.kwargs["variant"] for call in api.call_args_list] == [
                key for key in DISCUSSION_VARIANTS if key != "zh-cn"
            ]
            assert complete["extract_variants"]["zh-cn"] == (
                "@Nostalgiacn：简体。"
            )
            assert tuple(complete["title_variants"]) == DISCUSSION_VARIANTS
            api.reset_mock()
            assert self.collect() == [complete]
            api.assert_not_called()
            comments.assert_called_once_with(self.site, self.revision)

    def test_one_invalid_topic_cannot_block_its_batch(self) -> None:
        """Isolate nested markup without accepting partial results."""
        self.content = "\n".join(
            _SOURCE.replace("Topic", f"Subject {number}")
            for number in range(25)
        )
        calls = []
        broken = True

        def request(**parameters: object) -> Mock:
            """Return one unexpected tag in an otherwise valid batch."""
            if parameters["action"] == "query":
                return self.request(**parameters)
            assert parameters["action"] == "parse"
            text = parameters["text"]
            calls.append(text)
            if broken:
                text = text.replace("Subject 17", "<b>Unknown</b>")
            return Mock(submit=Mock(return_value={"parse": {"text": text}}))

        self.site.simple_request.side_effect = request
        with (
            patch("tasks.zhwiki.discussions.read_comments", return_value=()),
            self.assertLogs("tasks.zhwiki.discussions", level="WARNING"),
        ):
            rows = self.collect()
        assert len(rows) == 25
        assert len(calls) <= 28
        for row in rows:
            if row["title"] == "Subject 17":
                assert row["title_variants"] == {"zh": "Subject 17"}
            else:
                assert row["title_variants"] == dict.fromkeys(
                    DISCUSSION_VARIANTS, row["title"]
                )
        broken = False
        calls.clear()
        recovered = self.collect()
        assert len(calls) == len(DISCUSSION_VARIANTS)
        assert all(
            "Subject 17" in text and text.count("<span") == 1 for text in calls
        )
        assert all(
            tuple(row["title_variants"]) == DISCUSSION_VARIANTS
            for row in recovered
        )

    def test_changed_or_withdrawn_revision_cannot_reuse_variants(self) -> None:
        """Replace legacy cache records and prune withdrawn sources."""
        self.path = self.path.parent / "discussion-sources-30d-v4"
        with (
            patch(
                "tasks.zhwiki.discussions.read_comments",
                return_value=_comments(11, "Legacy."),
            ) as comments,
            patch(
                "tasks.zhwiki.discussions.convert_discussion_texts",
                return_value=("討論", "新內容。"),
            ) as api,
        ):
            self.read()
            comments.return_value = _comments(11, "New.")
            (first,) = self.collect()
            assert first["extract"] == "新內容。"
            assert comments.call_count == 2
            self.revision = 12
            comments.return_value = ()
            api.return_value = ("討論",)
            (fresh,) = self.collect()
            assert fresh["source_revision"] == 12
            assert fresh["extract"] is None
            assert fresh["extract_variants"] == dict.fromkeys(
                DISCUSSION_VARIANTS
            )
            assert fresh["replied_url"] is None
            assert self.collect(observed={}) == []
            assert self.collect() == [fresh]
            assert comments.call_count == 4

    def test_malformed_variant_maps_fail_validation(self) -> None:
        """Allow older rows but reject mixed keys or unusable labels."""
        with (
            patch("tasks.zhwiki.discussions.read_comments", return_value=()),
            patch(
                "tasks.zhwiki.discussions.convert_discussion_texts",
                return_value=("Topic",),
            ),
        ):
            (row,) = self.collect()
        data = {"items": [], "discussions": [row]}
        assert valid_report_data("reviews", data, 30)
        for key, invalid in (
            ("title_variants", None),
            ("title_variants", {"zh": "Mismatch"}),
            ("extract_variants", {"zh": "Unexpected."}),
            ("extract_variants", dict.fromkeys(DISCUSSION_VARIANTS, "\n")),
            ("title_variants", dict.fromkeys(DISCUSSION_VARIANTS, "X" * 4097)),
        ):
            original = row[key]
            row[key] = invalid
            assert not valid_report_data("reviews", data, 30)
            row[key] = original
        del row["title_variants"], row["extract_variants"]
        assert valid_report_data("reviews", data, 30)

    def test_server_rendered_body_is_authoritative_and_reused(self) -> None:
        """Use rendered labels without replies or raw source syntax."""
        with patch(
            "tasks.zhwiki.discussions.read_comments",
            return_value=_comments(
                11,
                "Rendered helper and expanded template。",
            ),
        ) as source:
            cache, rows = self.read()
            assert (
                rows[0]["extract"] == "Rendered helper and expanded template。"
            )
            assert "raw source" not in rows[0]["extract"]
            assert "Later" not in rows[0]["extract"]
            assert rows[0]["replied_url"].endswith("#c-latest")
            assert rows[0]["source_revision"] == 11
            cache.save()
            again, repeated = self.read()
            again.save()
            assert repeated == rows
            source.assert_called_once_with(self.site, 11)

    def test_inactive_source_needs_no_rendered_comment_request(self) -> None:
        """Keep inactive topic identities without rendering them."""
        rows = talk_topics(
            _SOURCE.replace("2026年", "2017年"),
            talk="Talk:Game",
            url=article_url,
        )
        with patch("tasks.zhwiki.discussions.read_comments") as source:
            result = _rendered_topics(
                "Talk:Game",
                11,
                rows,
                site=self.site,
                active_since=_NOW.replace(month=10),
            )
        source.assert_not_called()
        assert len(result) == 1
        assert result[0]["started_at"].startswith("2017-")
        assert result[0]["extract"] is None
        assert result[0]["replied_url"] is None

    def test_failed_render_preserves_cache_and_retries_same_revision(
        self,
    ) -> None:
        """Retain the previous cache after a failed rendering."""
        with patch(
            "tasks.zhwiki.discussions.read_comments",
            return_value=_comments(11, "Previous complete rendering。"),
        ):
            cache, previous = self.read()
            cache.save()
        saved = self.path.read_bytes()
        self.revision = 12
        with (
            patch(
                "tasks.zhwiki.discussions.read_comments",
                side_effect=OSError("Render service unavailable"),
            ),
            self.assertRaises(OSError),
        ):
            self.read()
        assert self.path.read_bytes() == saved
        with patch(
            "tasks.zhwiki.discussions.read_comments",
            return_value=_comments(12, "New complete rendering。"),
        ) as source:
            cache, current = self.read()
            cache.save()
            source.assert_called_once_with(self.site, 12)
        assert previous[0]["extract"] == "Previous complete rendering。"
        assert current[0]["extract"] == "New complete rendering。"
        assert current[0]["source_revision"] == 12

    def test_complete_reported_vandalism_opening_has_no_added_ellipsis(
        self,
    ) -> None:
        """Keep the reported complete first comment unchanged."""
        body = (
            "我注意到该条目可能被持续蓄意破坏，虽然我不知道为什么，"
            "但是提醒各位维基人即时注意页面信息。"
        )
        rows = talk_topics(
            _SOURCE.replace("== Topic ==", "== 可能的破坏 =="),
            talk="Talk:崔玄準",
            url=article_url,
        )
        with patch(
            "tasks.zhwiki.discussions.read_comments",
            return_value=_comments(11, body),
        ):
            row = _rendered_topics("Talk:崔玄準", 11, rows, site=self.site)[0]
        assert row["extract"] == body
        row.update(url=row["review_url"], source_title="Talk:崔玄準")
        output = render_dashboard(
            {"reviews": {"items": [], "discussions": [row]}},
            {},
            {},
            "zh-hans",
            dt.datetime(2026, 11, 1, 12, tzinfo=dt.UTC),
        )
        assert body in output
        assert body + "…" not in output
        assert ">可能的破坏</a></bdi></h3>" in output
        assert (
            '<p class="article-extract discussion-opening">'
            '<bdi lang="zh-Hans">' in output
        )

    def test_ambiguous_missing_or_mismatched_openings_are_never_guessed(
        self,
    ) -> None:
        """Keep unknown matches and reject incorrect revisions."""
        row = talk_topics(_SOURCE, talk="Talk:Game", url=article_url)
        comments = _comments(11, "Opening body。")
        duplicate = RenderedComment(
            11,
            "c-copy",
            "MintCandy",
            _OPEN,
            "Other body。",
        )
        for observed in ((), (comments[1],), (*comments, duplicate)):
            with patch(
                "tasks.zhwiki.discussions.read_comments",
                return_value=observed,
            ):
                result = _rendered_topics("Talk:Game", 11, row, site=self.site)
                assert result[0]["extract"] is None
        with (
            patch(
                "tasks.zhwiki.discussions.read_comments",
                return_value=_comments(12, "Wrong revision"),
            ),
            self.assertRaises(ValueError),
        ):
            _rendered_topics("Talk:Game", 11, row, site=self.site)
