"""Check signed topic reviews in the Chinese Video games project."""

from __future__ import annotations

import datetime as dt
from unittest import TestCase

from pywikibot import Page
from wiki_fixtures import OfflineSite

from shared.sources.revisions import RevisionContent
from shared.sources.wiki import SourcePage
from tasks.zhwiki.topic_alerts import (
    TOPIC_BOARD,
    parse_topic_alerts,
    topic_candidates,
)

_GROUP = "WikiProject:电子游戏/话题/Alpha 系列"
_OPENING = "--[[User:Proposer|提名人]] 2025年8月28日 (四) 05:25 (UTC)"
_REPLY = "--[[User talk:Reviewer|留言]] 2025年8月28日 (四) 06:28 (UTC)"
_OPENED = dt.datetime(2025, 8, 28, 5, 25, tzinfo=dt.UTC)
_BOX = """
'''[[Alpha]]'''由[[Unrelated company]]发行。
<onlyinclude>{{Featured topic box
| fulltitle = {{FULLPAGENAME}}
| lead = {{icon|GA}} [[Alpha|系列名称]]
| count = 4
| column1 = : {{icon|FA}} [[Game_one|第一部]]
| column2 = : {{icon|GA}} [[Game two]]
| column3 = : {{icon|GA}} [[Game three]]
}}</onlyinclude>
"""


class TestTopicAlerts(TestCase):
    """Preserve each candidate discussion as a distinct group alert."""

    def setUp(self) -> None:
        """Use the offline site and its normal title rules."""
        self.site = OfflineSite("zh", "wikipedia")

    def _source(
        self,
        title: str,
        text: str,
        revision_id: int,
    ) -> SourcePage:
        """Build a fixture source.

        Returns:
            Revision text paired with its fixture page identity.
        """
        namespace = Page(self.site, title).namespace()
        return SourcePage(
            title,
            namespace,
            redirect=False,
            revision=RevisionContent(1, title, revision_id, _OPENED, "", text),
        )

    def test_topic_candidate_identity_and_opening(self) -> None:
        """Use a listed member's title to establish group membership."""
        source = self._source(
            TOPIC_BOARD,
            f"== Alpha 优良话题 ==\n"
            f"页面\uff1a[[:{_GROUP.replace(' ', '_')}|请查看]]。"
            f"若无异议即可入选。{_OPENING}\n"
            f":同意。{_REPLY}",
            101,
        )
        candidates = topic_candidates(self.site, source)
        assert tuple(candidates) == (_GROUP,)
        topic = self._source(_GROUP, _BOX, 102)
        indexed = parse_topic_alerts(
            self.site,
            candidates,
            topic_sources={_GROUP: topic},
            project_titles={"Game one"},
        )
        (alert,) = indexed[_GROUP]
        assert alert.kind == "gtc"
        assert alert.discussion_title == f"{TOPIC_BOARD}#Alpha_优良话题"
        assert alert.discussion_kind == "discussion"
        assert alert.started_at == _OPENED
        assert alert.nominator == "Proposer"
        expected_participants = 2
        assert alert.participant_count == expected_participants
        assert not parse_topic_alerts(
            self.site,
            candidates,
            topic_sources={_GROUP: topic},
            project_titles={"Unrelated company"},
        )

    def test_featured_reassessment_and_multiple_attempts(self) -> None:
        """Distinguish repeated headings and reassessments."""
        source = self._source(
            TOPIC_BOARD,
            "== 專題候選 ==\n"
            "=== 典範級話題提名 ===\n"
            f"提議 {{{{{_GROUP}}}}} 成為典範級話題。{_OPENING}\n"
            "=== 典範級話題提名 ===\n"
            f"提名 [[{_GROUP}]]。{_REPLY}\n"
            "=== 優良話題重審 ===\n"
            f"提議重新評審 [[{_GROUP}]]。{_OPENING}\n",
            101,
        )
        topic = self._source(_GROUP, _BOX, 102)
        candidates = topic_candidates(self.site, source)
        assert tuple(candidates) == (_GROUP,)
        result = parse_topic_alerts(
            self.site,
            candidates,
            topic_sources={_GROUP: topic},
            project_titles={"Alpha"},
        )
        assert [alert.kind for alert in result[_GROUP]] == [
            "ftc",
            "ftc",
            "ftrc",
        ]
        assert [alert.section for alert in result[_GROUP]] == [
            "典範級話題提名",
            "典範級話題提名_2",
            "優良話題重審",
        ]

    def test_closed_nominations_require_signed_outcomes(self) -> None:
        """Include signed results and omit undated archives."""
        opening = f"頁面\uff1a[[{_GROUP}]]。若無異議即可入選。{_OPENING}\n"
        source = self._source(
            TOPIC_BOARD,
            "== 甲優良話題 ==\n"
            "{{Archive top|status=resolved}}\n"
            + opening
            + "{{Archive bottom}}\n"
            "== 乙優良話題 ==\n"
            + opening
            + ":我就先通過了。--[[User:Proposer]] "
            "2025年8月28日 (四) 06:43 (UTC)\n"
            "== 丙優良話題除名 ==\n"
            f"提議撤銷 [[{_GROUP}]]。{_OPENING}\n"
            f":結論\uff1a保留。{_REPLY}\n"
            "== 丁優良話題 ==\n" + opening + f":結果\uff1a未通過。{_REPLY}\n"
            "== 戊優良話題 ==\n"
            + opening
            + ":我撤回提名。--[[User:Proposer]] 2025年8月28日 06:49 (UTC)\n",
            101,
        )
        assert not topic_candidates(self.site, source)
        candidates = topic_candidates(self.site, source, include_closed=True)
        assert tuple(candidates) == (_GROUP,)
        result = parse_topic_alerts(
            self.site,
            candidates,
            topic_sources={_GROUP: self._source(_GROUP, _BOX, 102)},
            project_titles={"Alpha"},
        )
        assert [alert.result for alert in result[_GROUP]] == [
            "passed",
            "retained",
            "failed",
            "withdrawn",
        ]
        assert [alert.closed_at for alert in result[_GROUP]] == [
            dt.datetime(2025, 8, 28, 6, minute, tzinfo=dt.UTC)
            for minute in (43, 28, 28, 49)
        ]

    def test_generic_quoted_and_unsigned_discussions_are_omitted(self) -> None:
        """Require an actual signed opening and a topic identity."""
        source = self._source(
            TOPIC_BOARD,
            f"== 閱讀近況 ==\n查看 [[{_GROUP}]] 的優良話題正文。{_OPENING}\n"
            "== 典范话题提名 ==\n"
            f"<blockquote>提名 [[{_GROUP}]]。{_OPENING}</blockquote>\n"
            "== 典范话题提名 ==\n"
            f"提名 [[{_GROUP}]]。\n:可以考慮。{_REPLY}\n"
            "== 優良話題提名 ==\n"
            "提名 [[WikiProject:电子游戏/话题/潜在典优话题#甲]]。" + _OPENING,
            101,
        )
        assert not topic_candidates(self.site, source)

    def test_sitewide_and_archive_discussions_are_omitted(self) -> None:
        """Apply this parser to one live project source only."""
        text = f"== 典范话题提名 ==\n提名 [[{_GROUP}]]。{_OPENING}"
        for title in ("Wikipedia:話題評選", f"{TOPIC_BOARD}/2025年"):
            with self.subTest(title=title):
                assert not topic_candidates(
                    self.site,
                    self._source(title, text, 101),
                )
