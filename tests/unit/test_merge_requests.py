"""Verify signed Chinese merge board markup with offline wiki titles."""

import datetime as dt
from unittest import TestCase

from pywikibot.site import Namespace
from wiki_fixtures import OfflineSite

from shared.review_sources import MERGE_REQUESTS
from shared.sources.revisions import RevisionContent
from shared.sources.wiki import SourcePage
from tasks.zhwiki.merge_requests import parse_merge_board

_STAMP = dt.datetime(2026, 11, 28, tzinfo=dt.UTC)


def _source(text: str) -> SourcePage:
    """Build a readable board observation for one test.

    Returns:
        A fixed board identity with the supplied wikitext.
    """
    return SourcePage(
        MERGE_REQUESTS,
        Namespace.PROJECT,
        redirect=False,
        revision=RevisionContent(24473, MERGE_REQUESTS, 42, _STAMP, "", text),
    )


class TestMergeRequests(TestCase):
    """Collect open board proposals from each subject's perspective."""

    def setUp(self) -> None:
        """Use fixed Chinese Wikipedia namespace and title metadata."""
        self.site = OfflineSite("zh", "wikipedia")

    def test_direction_and_hosted_section_for_draft_and_article(self) -> None:
        """Match both sides of a querylink request by title."""
        reason = "主題相同\uff0c可補充\uff08資料表\uff09。"
        opening = (
            "== 建議合併的条目 ==\n"
            "=== 2026年11月 ===\n"
            "* {{querylink|Draft:game_guide|qs=redirect=no}} "
            f"&rarr; [[Game|另名]]\uff1a{reason}"
            "\uff08'''[[Talk:Game#合併建議|討論]]'''\uff09"
            "--<span>[[U:Builder|筆名]]</span>\uff08[[UT:Builder|留言]]\uff09"
            " 2026年11月13日 (五) 10:20 (UTC)\n"
        )
        result = parse_merge_board(
            self.site,
            _source(opening),
            titles={"Draft:Game guide", "Game", "Game guide", "另名"},
        )
        assert set(result) == {"Draft:Game guide", "Game"}
        (draft,) = result["Draft:Game guide"]
        (article,) = result["Game"]
        assert draft.direction == "to"
        assert draft.targets == ("Game",)
        assert article.direction == "from"
        assert article.targets == ("Draft:Game guide",)
        for item in (draft, article):
            assert item.kind == "merge"
            assert item.discussion_kind == "discussion"
            assert item.discussion_title == "Talk:Game#合併建議"
            assert item.section == "2026年11月"
            assert item.started_at == dt.datetime(
                2026,
                11,
                13,
                10,
                20,
                tzinfo=dt.UTC,
            )
            assert item.nominator == "Builder"
            assert item.reason == reason

    def test_shared_batch_and_individually_linked_children(self) -> None:
        """Inherit openings and retain distinct discussion sections."""
        board = _source(
            "== 建议合并的条目 ==\n"
            "=== 2026年10月 ===\n"
            "*內容互補([[Talk:Unified#整合|討論]])"
            "--[[User:Builder]] 2026年10月5日 03:40 (UTC)\n"
            "**[[Old branch]] → [[Unified]]\n"
            "**[[Another branch]] → [[Unified]]\n"
            "* 另有兩條請求\n"
            "** [[More]] &rarr; [[Unified]]"
            "([[WP:存廢討論/記錄/2026/10/04#另行提議|討論]])"
            "--[[User:Editor]] 2026年10月7日 11:31 (UTC)\n"
            "** [[Unrelated]] → [[Unified]]([[Talk:Unified#另組|討論]])"
            "--[[User:Editor]] 2026年10月7日 11:31 (UTC)\n"
            "**:{{done}} --[[User:Closer]] 2026年10月9日 00:30 (UTC)\n"
        )
        result = parse_merge_board(
            self.site,
            board,
            titles={"Unified", "Old branch", "More", "Unrelated"},
        )
        assert set(result) == {"Unified", "Old branch", "More"}
        first, second = result["Unified"]
        assert first.targets == ("Old branch", "Another branch")
        assert first.discussion_title == "Talk:Unified#整合"
        assert first.started_at == dt.datetime(
            2026,
            10,
            5,
            3,
            40,
            tzinfo=dt.UTC,
        )
        assert first.nominator == "Builder"
        assert first.reason == "內容互補"
        assert second.targets == ("More",)
        assert second.discussion_title == (
            "Wikipedia:存廢討論/記錄/2026/10/04#另行提議"
        )
        assert second.nominator == "Editor"

        completed = parse_merge_board(
            self.site,
            board,
            titles={"Unified", "Unrelated"},
            include_closed=True,
        )
        (closed,) = completed["Unrelated"]
        assert closed.result == "completed"
        assert closed.closed_at == dt.datetime(
            2026, 10, 9, 0, 30, tzinfo=dt.UTC
        )
        siblings = completed["Unified"]
        assert [item.closed_at for item in siblings] == [
            None,
            None,
            closed.closed_at,
        ]
        assert siblings[-1].targets == ("Unrelated",)

    def test_undirected_and_month_fallback_ignore_replies(self) -> None:
        """Use the verified month heading for an undirected proposal."""
        board = _source(
            "== 說明 ==\n"
            "=== 2026年11月 ===\n"
            "* [[Explanation]] → [[Blue]] "
            "--[[User:Example]] 2026年11月1日 01:00 (UTC)\n"
            "== 建議合併的条目 ==\n"
            "=== 2026年11月 ===\n"
            "* [[Blue]]、[[Amber]]\uff1a定義相近。([[Talk:Blue|討論]])"
            "[[Special:Contributions/&#126;2026-12-3]]"
            "([[User talk:&#126;2026-12-3|留言]]) 2026年11月5日 03:40 (UTC)\n"
            "*:建議改放[[Different article]] "
            "--[[User:Respondent]] 2026年11月6日 09:12 (UTC)\n"
            "* [[Unsigned]] → [[Blue]]\uff1a來源相同。\n"
            "** [[User:Respondent]] 2026年11月7日 10:10 (UTC)\n"
            "* [[Pending]] → [[Elsewhere]] "
            "--[[User:Editor]] 2026年11月10日 11:00 (UTC)\n"
            "** {{done}}\n"
            "** {{done}} --[[User:Earlier]] 2026年11月9日 00:00 (UTC)\n"
            "* [[Completed]] → [[Blue]] "
            "--[[User:Editor]] 2026年11月10日 11:00 (UTC)\n"
            "** {{done}} --[[User:Closer]] 2026年11月11日 00:00 (UTC)\n"
        )
        result = parse_merge_board(
            self.site,
            board,
            titles={"Blue", "Amber", "Unsigned", "Completed", "Explanation"},
        )
        assert set(result) == {"Blue", "Amber"}
        (blue,) = result["Blue"]
        assert blue.direction == "with"
        assert blue.targets == ("Amber",)
        assert blue.started_at == dt.datetime(
            2026,
            11,
            5,
            3,
            40,
            tzinfo=dt.UTC,
        )
        assert blue.nominator == "~2026-12-3"
        assert blue.section == "2026年11月_2"
        assert blue.discussion_title == f"{MERGE_REQUESTS}#2026年11月_2"
        assert blue.reason == "定義相近。"

        including_closed = parse_merge_board(
            self.site,
            board,
            titles={"Completed", "Pending"},
            include_closed=True,
        )
        (closed,) = including_closed["Completed"]
        assert closed.result == "completed"
        assert closed.closed_at == dt.datetime(2026, 11, 11, tzinfo=dt.UTC)
        (open_request,) = including_closed["Pending"]
        assert open_request.closed_at is None
