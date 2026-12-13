"""Check observations of project maintenance categories."""

import datetime as dt
from unittest import TestCase
from unittest.mock import call, patch
from urllib.parse import unquote, urlsplit

import polars as pl
from pywikibot import Page
from pywikibot.site import Namespace
from wiki_fixtures import offline_site

from data.website import valid_report_data
from shared.sources.quarry.revisions import PageRevision, RevisionWindow
from shared.sources.revisions import RevisionContent
from shared.sources.wiki import SourcePage
from tasks.zhwiki import alert_history, project_alerts
from tasks.zhwiki.deletion_discussions import deletion_log_title
from tasks.zhwiki.merge_requests import MERGE_BOARD
from webservice.pages import render_dashboard

_NOW = dt.datetime(2026, 11, 29, tzinfo=dt.UTC)


def _source(  # ruff: ignore[too-many-arguments]
    title: str,
    page_id: int,
    revision_id: int,
    text: str,
    *,
    stamp: dt.datetime = _NOW,
    parent_id: int = 0,
) -> SourcePage:
    """Create a readable public source revision for the fixture.

    Returns:
        Offline title metadata and its exact readable revision.
    """
    namespace = (
        Namespace.PROJECT
        if title.startswith("Wikipedia:")
        else Namespace.TALK
        if title.startswith("Talk:")
        else Namespace.MAIN
    )
    return SourcePage(
        title,
        namespace,
        redirect=False,
        revision=RevisionContent(
            page_id, title, revision_id, stamp, "", text, parent_id
        ),
    )


def _cohort(*titles: str) -> pl.DataFrame:
    """Prepare stable fixture identities for main-namespace candidates.

    Returns:
        Current membership with deterministic positive page IDs.
    """
    return pl.DataFrame({
        "page_id": list(range(1, len(titles) + 1)),
        "page_namespace": [Namespace.MAIN] * len(titles),
        "page_title": list(titles),
        "talk_page_id": list(range(101, len(titles) + 101)),
    })


def _marks(*rows: tuple[int, str, dt.datetime | None]) -> pl.DataFrame:
    """Create typed category observations even when there are no marks.

    Returns:
        Replica category entries with their optional lookup clocks.
    """
    return pl.DataFrame(
        rows,
        orient="row",
        schema={
            "page_id": pl.Int64,
            "name": pl.String,
            "link_updated_at": pl.Datetime("us", "UTC"),
        },
    )


class TestAlertSources(TestCase):
    """Exercise the report through its collection entry point."""

    def _sources(
        self,
        sources: list[SourcePage],
        marks: pl.DataFrame,
        *,
        logs: tuple[str, ...] = (),
        former: dict[int, tuple[str, ...]] | None = None,
    ) -> None:
        """Replace source clients and keep the actual case parsers."""
        loaded = {item.title: item for item in sources}
        identities = {
            item.revision.page_id: item for item in sources if item.revision
        }
        for name, value in (
            (
                "category_members",
                pl.DataFrame(schema={"page_title": pl.String}),
            ),
            ("category_observations", marks),
            ("deletion_log_titles", logs),
            (
                "pages_with_prefix",
                pl.DataFrame(schema={"full_title": pl.String}),
            ),
            ("previous_titles", former or {}),
        ):
            self.enterContext(
                patch.object(project_alerts, name, return_value=value)
            )
        self.enterContext(
            patch.object(
                project_alerts,
                "read_current_page_ids",
                side_effect=lambda _site, ids: [
                    identities[i] for i in ids if i in identities
                ],
            )
        )
        self.enterContext(
            patch.object(
                project_alerts,
                "read_current_pages",
                side_effect=lambda _site, titles: [
                    loaded.get(
                        title,
                        SourcePage(title, 4, redirect=False, revision=None),
                    )
                    for title in titles
                ],
            )
        )

    def test_central_underlies_open_rounds_and_blocks_stale_tag(self) -> None:
        """Keep open rounds and drop a tag for a closed discussion."""
        daily = deletion_log_title(_NOW.date())
        board = _source(
            daily,
            501,
            5105,
            "== [[:Game]] ==\n理由。[[User:First]] "
            "2026年11月29日 00:01 (UTC)\n"
            "* {{刪除}} [[User:Voter]] 2026年11月29日 00:02 (UTC)\n"
            "== [[:Game]] ==\n理由。[[User:Second]] "
            "2026年11月29日 01:01 (UTC)\n"
            "== [[:Closed]] ==\n{{delh}}[[User:First]] "
            "2026年11月29日 02:01 (UTC)\n",
        )
        stale = _source("Closed", 2, 5133, "{{Vfd|理由|date=2026/11/29}}")
        self._sources(
            [board, stale], _marks((2, "条目删除候选", None)), logs=(daily,)
        )
        data = project_alerts.collect_alerts(
            offline_site(), _cohort("Game", "Closed"), now=_NOW
        )
        assert valid_report_data("project_alerts", data, 1)
        assert {row["nominator"] for row in data["items"]} == {
            "First",
            "Second",
        }
        assert {row["delete_count"] for row in data["items"]} == {0, 1}
        assert {
            urlsplit(row["discussion_url"]).fragment for row in data["items"]
        } == {
            "Game",
            "Game_2",
        }

    def test_retains_deleted_subject_after_daily_log_rotates_out(self) -> None:
        """Track closure of a saved nomination for a deleted article."""
        site = offline_site()
        daily = deletion_log_title(dt.date(2026, 11, 18))
        board = _source(
            daily,
            501,
            5105,
            "== [[:Removed game]] ==\n{{delh|d}}\n"
            ":[[User:First]] 2026年11月18日 00:01 (UTC)\n"
            "<hr>\n:删除。--[[User:Closer]] 2026年11月28日 03:00 (UTC)\n"
            "{{delf}}\n",
        )
        prior = {
            "page_id": 42,
            "kind": "afd",
            "title": "Removed game",
            "url": Page(site, "Removed game").full_url(),
            "discussion_kind": "discussion",
            "discussion_url": Page(site, daily).full_url() + "#Removed_game",
            "started_at": "2026-11-18T00:01:00+00:00",
            "nominator": "First",
        }
        self._sources([board], _marks())
        data = project_alerts.collect_alerts(
            site,
            _cohort("A current game"),
            now=_NOW,
            previous={"items": [prior]},
        )
        assert not data["items"]
        (decision,) = data["closed_items"]
        assert decision["page_id"] == prior["page_id"]
        assert decision["result"] == "deleted"
        assert decision["closed_at"] == "2026-11-28T03:00:00+00:00"
        assert decision["source_url"].endswith("oldid=5105#Removed_game")
        assert valid_report_data("project_alerts", data, 1)

        self._sources([], _marks())
        retained = project_alerts.collect_alerts(
            site, _cohort(), now=_NOW + dt.timedelta(days=5), previous=data
        )
        assert retained["closed_items"] == [decision]
        expired = project_alerts.collect_alerts(
            site, _cohort(), now=_NOW + dt.timedelta(days=6), previous=retained
        )
        assert expired == {"items": []}

    def test_undated_decision_keeps_its_first_observation(self) -> None:
        """Use one stable observation date for an undated decision."""
        site = offline_site()
        membership = _cohort("Game")
        daily = deletion_log_title(dt.date(2026, 11, 24))
        heading = "== [[:Game]] ==\n"
        opening = ":--[[User:Proposer]] 2026年11月24日 05:00 (UTC)\n"
        board = _source(daily, 501, 5104, heading + opening)
        self._sources([board], _marks(), logs=(daily,))
        opened = project_alerts.collect_alerts(site, membership, now=_NOW)
        assert opened["items"]

        source = _source(
            daily, 501, 5105, heading + "{{delh|k}}\n" + opening + "{{delf}}\n"
        )
        self._sources([source], _marks(), logs=(daily,))
        assert project_alerts.collect_alerts(site, membership, now=_NOW) == {
            "items": []
        }
        closed = project_alerts.collect_alerts(
            site, membership, now=_NOW, previous=opened
        )
        (decision,) = closed["closed_items"]
        assert decision["result"] == "kept"
        assert decision["closed_observed_at"] == _NOW.isoformat()
        assert "closed_at" not in decision
        assert valid_report_data("project_alerts", closed, 1)
        refreshed = project_alerts.collect_alerts(
            site, membership, now=_NOW + dt.timedelta(days=1), previous=closed
        )
        assert refreshed == closed

    def test_hosted_merge_returns_opening_by_original_proposer(self) -> None:
        """Use the signed opening of the hosted merge discussion."""
        hosted_revision = 9302
        expected_members = 2
        board = _source(
            MERGE_BOARD,
            901,
            9201,
            "== 建議合併的条目 ==\n=== 2026年11月 ===\n"
            "* [[Old game]] → [[New game]]\uff1a相同。"
            "([[Talk:New game#合併建議|討論]]) "
            "--[[User:Filer]] 2026年11月13日 10:20 (UTC)\n",
        )
        talk = _source(
            "Talk:New game",
            102,
            hosted_revision,
            "== 合併建議 ==\n建議將[[Old game]]合併至[[New game]]。"
            "--[[User:Proposer]] 2026年11月12日 12:20 (UTC)\n",
        )
        self._sources([board, talk], _marks())
        data = project_alerts.collect_alerts(
            offline_site(),
            _cohort("Old game", "New game"),
            now=_NOW,
        )
        assert valid_report_data("project_alerts", data, 1)
        assert len(data["items"]) == expected_members
        assert all(row["nominator"] == "Proposer" for row in data["items"])
        assert all(
            row["source_revision_id"] == hosted_revision
            for row in data["items"]
        )
        assert all(
            unquote(urlsplit(row["discussion_url"]).fragment) == "合併建議"
            for row in data["items"]
        )
        assert {row["targets"][0]["direction"] for row in data["items"]} == {
            "to",
            "from",
        }

    def test_deletion_after_page_move_keeps_original_log_anchor(self) -> None:
        """Use the public move log to find the old heading."""
        daily = deletion_log_title(_NOW.date())
        board = _source(
            daily,
            501,
            5200,
            "== [[:Old game]] ==\n理由。[[User:Proposer]] "
            "2026年11月29日 00:01 (UTC)\n",
        )
        subject = _source("New game", 1, 500, "{{Vfd|理由|date=2026/11/29}}")
        self._sources(
            [board, subject],
            _marks((1, "条目删除候选", None)),
            logs=(daily,),
            former={1: ("Old game",)},
        )
        data = project_alerts.collect_alerts(
            offline_site(), _cohort("New game"), now=_NOW
        )
        assert valid_report_data("project_alerts", data, 1)
        (row,) = data["items"]
        assert row["title"] == "New game"
        assert row["nominator"] == "Proposer"
        assert row["discussion_url"].endswith("#Old_game")

    def test_signed_merge_cases_can_share_one_board_section(self) -> None:
        """Keep separate proposals with a shared board anchor."""
        board = _source(
            MERGE_BOARD,
            901,
            9201,
            "== 建議合併的条目 ==\n=== 2026年11月 ===\n"
            "* [[Old game]] → [[New game]]\uff1a相同。"
            "--[[User:One]] 2026年11月13日 10:20 (UTC)\n"
            "* [[Old game]] → [[Different game]]\uff1a主題。"
            "--[[User:Two]] 2026年11月14日 11:20 (UTC)\n",
        )
        tag = _source("Old game", 1, 510, "{{Merge to|New game}}")
        edit = PageRevision(
            1,
            510,
            0,
            _NOW,
            100,
            text_visible=True,
            author="Tagger",
            comment="",
        )
        self._sources(
            [board, tag], _marks((1, "全部需要合併的條目頁面", _NOW))
        )
        with patch.object(
            alert_history,
            "bounded_page_revisions",
            side_effect=lambda _site, windows, **_opts: {
                window: [edit] for window in windows
            },
        ):
            data = project_alerts.collect_alerts(
                offline_site(),
                _cohort("Old game"),
                now=_NOW,
            )
        assert valid_report_data("project_alerts", data, 1)
        first, second = data["items"]
        assert {first["nominator"], second["nominator"]} == {"One", "Two"}
        assert first["case_id"] != second["case_id"]
        assert first["discussion_url"] == second["discussion_url"]
        tagged = {
            row["nominator"]: row.get("tag_placement")
            for row in (first, second)
        }
        assert tagged == {
            "One": {
                "timestamp": _NOW.isoformat(),
                "editor": "Tagger",
                "revision_id": 510,
            },
            "Two": None,
        }

    def test_preserves_original_split_day_and_month(self) -> None:
        """Retain date precision when history is unavailable."""
        sources = [
            _source("One", 1, 500, "{{Split|One next|time=2024-06-12}}"),
            _source("Two", 2, 501, "{{Split|Two next|date=2024年6月}}"),
        ]
        self._sources(
            sources,
            _marks(
                (1, "需要拆分的条目", None),
                (2, "需要拆分的条目", None),
            ),
        )
        with patch.object(
            alert_history,
            "bounded_page_revisions",
            side_effect=lambda _site, windows, **_opts: {
                window: [] for window in windows
            },
        ) as history:
            data = project_alerts.collect_alerts(
                offline_site(),
                _cohort("One", "Two"),
                now=_NOW,
            )
        assert valid_report_data("project_alerts", data, 1)
        assert {row["started_on"] for row in data["items"]} == {
            "2024-06",
            "2024-06-12",
        }
        assert all("started_at" not in row for row in data["items"])
        assert all(not urlsplit(row["url"]).fragment for row in data["items"])
        dated, *_recent = history.call_args_list
        assert {window.page_id for window in dated.args[1]} == {1, 2}

    def test_split_keeps_the_signed_proposal_and_tag_placement(
        self,
    ) -> None:
        """Retain the signed proposal and the introducing edit."""
        subject = _source(
            "Game",
            1,
            510,
            "{{Split|Next game|date=2026-11-29|discuss=Talk:Game#拆分建議}}",
            parent_id=509,
        )
        before = _source("Game", 1, 509, "Original article", parent_id=508)
        discussion = _source(
            "Talk:Game",
            101,
            900,
            "== 拆分建議 ==\n建議將內容拆分到[[Next game]]。"
            "--[[User:Proposer]] 2026年11月28日 23:00 (UTC)\n",
        )
        self._sources(
            [subject, discussion], _marks((1, "需要拆分的条目", _NOW))
        )
        tagged = PageRevision(
            1,
            510,
            509,
            _NOW,
            100,
            text_visible=True,
            author="Tagger",
            comment="Added split tag",
        )
        for edits in ([tagged], []):
            with (
                self.subTest(verified_tagger=bool(edits)),
                patch.object(
                    alert_history,
                    "bounded_page_revisions",
                    side_effect=lambda _site, windows, rows=edits, **_opts: (
                        dict.fromkeys(
                            windows,
                            rows,
                        )
                    ),
                ),
                patch.object(
                    alert_history,
                    "read_revision_contents",
                    return_value={509: before.revision},
                ) as history,
            ):
                data = project_alerts.collect_alerts(
                    offline_site(),
                    _cohort("Game"),
                    now=_NOW,
                )
                assert history.called == bool(edits)
                (row,) = data["items"]
                assert valid_report_data("project_alerts", data, 1)
                assert row["nominator"] == "Proposer"
                assert row["started_at"] == "2026-11-28T23:00:00+00:00"
                assert (
                    row["source_revision_id"]
                    == discussion.revision.revision_id
                )
                assert "opening_kind" not in row
                if edits:
                    assert row["tag_placement"] == {
                        "timestamp": _NOW.isoformat(),
                        "editor": "Tagger",
                        "revision_id": 510,
                    }
                else:
                    assert "tag_placement" not in row

    def test_notability_uses_the_introducing_revision(self) -> None:
        """Find the tag editor after a template date correction."""
        introduced = _NOW - dt.timedelta(days=4)
        history = [
            PageRevision(
                1,
                522,
                521,
                _NOW,
                100,
                text_visible=True,
                author="Later",
                comment="",
            ),
            PageRevision(
                1,
                521,
                520,
                introduced,
                100,
                text_visible=True,
                author="Tagger",
                comment="",
            ),
        ]
        head = _source(
            "Game", 1, 522, "{{Notability|time=2026-11-29}}", parent_id=521
        )
        prior = _source(
            "Game",
            1,
            521,
            "{{Multiple issues|{{收录标准|time=2026-11-24}}}}",
            stamp=introduced,
            parent_id=520,
        )
        before = _source(
            "Game", 1, 520, "Game", stamp=introduced - dt.timedelta(days=1)
        )
        unchecked = _source(
            "Other game", 2, 523, "{{Notability|time=2026-11-24}}"
        )
        category = "所有主題不滿足收錄標準的條目"
        self._sources(
            [head, unchecked], _marks((1, category, _NOW), (2, category, _NOW))
        )
        contents = {521: prior.revision, 520: before.revision}
        with (
            patch.object(
                alert_history,
                "bounded_page_revisions",
                side_effect=lambda _site, windows, **_opts: {
                    window: [
                        row
                        for row in history
                        if row.page_id == window.page_id
                        and row.timestamp <= window.end
                    ]
                    for window in windows
                },
            ),
            patch.object(
                alert_history, "read_revision_contents", return_value=contents
            ),
        ):
            data = project_alerts.collect_alerts(
                offline_site(), _cohort("Game", "Other game"), now=_NOW
            )
        assert valid_report_data("project_alerts", data, 1)
        tagged, unknown = data["items"]
        assert tagged["started_at"] == introduced.isoformat()
        assert tagged["nominator"] == "Tagger"
        assert tagged["source_revision_id"] == prior.revision.revision_id
        assert not {"started_at", "started_on", "nominator"} & unknown.keys()

    def test_old_split_uses_adjacent_tag_revision_despite_category_update(
        self,
    ) -> None:
        """Recover an old undated split with its exact predecessor."""
        earliest = dt.datetime(2023, 1, 1, tzinfo=dt.UTC)
        introduced = 128
        identifier_offset = 500
        contents = {}
        metadata = []
        for offset in range(400):
            identifier = identifier_offset + offset
            parent = identifier - 1 if offset else 0
            stamp = earliest + dt.timedelta(days=offset)
            text = "== 基岩版 ==\n" + (
                "{{Split|Next game}}\nGame" if offset >= introduced else "Game"
            )
            source = _source(
                "Game", 1, identifier, text, stamp=stamp, parent_id=parent
            )
            contents[identifier] = source
            metadata.append(
                PageRevision(
                    1,
                    identifier,
                    parent,
                    stamp,
                    len(text),
                    text_visible=True,
                    author="Tagger" if offset == introduced else "Editor",
                    comment="",
                )
            )
        head = contents[max(contents)]
        follow_up = _source(
            "Talk:Game",
            101,
            971,
            "== 拆分建議 ==\n是否應把內容拆分到[[Next game]]\uff1f"
            "--[[User:Later]] 2024年3月1日 00:00 (UTC)\n",
        )
        self._sources([head, follow_up], _marks((1, "需要拆分的条目", _NOW)))

        def select(
            _site: object,
            windows: list[RevisionWindow],
            *,
            limit: int,
        ) -> dict[RevisionWindow, list[PageRevision]]:
            return {
                window: [
                    row
                    for row in reversed(metadata)
                    if row.timestamp <= window.end
                    and (window.start is None or row.timestamp >= window.start)
                ][:limit]
                for window in windows
            }

        with (
            patch.object(
                alert_history, "bounded_page_revisions", side_effect=select
            ),
            patch.object(
                alert_history,
                "read_revision_contents",
                side_effect=lambda _site, ids: {
                    i: contents[i].revision for i in ids
                },
            ) as history,
        ):
            data = project_alerts.collect_alerts(
                offline_site(), _cohort("Game"), now=_NOW
            )
        assert valid_report_data("project_alerts", data, 1)
        (row,) = data["items"]
        assert row["opening_kind"] == "tag"
        assert row["source_revision_id"] == identifier_offset + introduced
        assert row["nominator"] == "Tagger"
        assert unquote(urlsplit(row["url"]).fragment) == "基岩版"
        assert unquote(urlsplit(row["discussion_url"]).fragment) == "拆分建議"
        assert (
            row["started_at"]
            == (earliest + dt.timedelta(days=introduced)).isoformat()
        )
        history_read_limit = 40
        assert (
            sum(len(call.args[1]) for call in history.call_args_list)
            <= history_read_limit
        )


class TestProjectAlerts(TestCase):
    """Read existing alert marks by current project identities."""

    @staticmethod
    def test_subject_and_talk_categories_match_saved_page_ids() -> None:
        """Match article-only flags and other current marks."""
        site = offline_site()
        split_month = "自2023年6月需要拆分的条目"
        substub_month = "2026年11月小小作品"
        notability = "所有主題不滿足收錄標準的條目"
        membership = pl.DataFrame({
            "page_id": [11, 22, 33],
            "page_namespace": [Namespace.MAIN, Namespace.MAIN, 10],
            "page_title": ["Game", "New_member", "Game_list"],
            "talk_page_id": [111, None, 333],
        })
        marks = pl.DataFrame({
            "page_id": [11, 22, 77, 22, 111, 333, 333, 333, 11, 33, 22, 22],
            "name": [
                "条目删除候选",
                split_month,
                "怀疑侵犯版权页面",
                "維基百科徵求意見",
                "維基百科徵求意見",
                "維基百科編輯被保護頁面請求",
                "討論中的移動請求",
                "待处理的移动请求",
                notability,
                notability,
                substub_month,
                "小小作品",
            ],
        }).with_columns(
            pl.lit(value=None, dtype=pl.Datetime("us", "UTC")).alias(
                "link_updated_at"
            )
        )
        with (
            patch.object(
                project_alerts,
                "category_members",
                side_effect=(
                    pl.DataFrame({"page_title": [split_month, "无关分类"]}),
                    pl.DataFrame({"page_title": [substub_month]}),
                ),
            ) as subcategories,
            patch.object(
                project_alerts,
                "category_observations",
                return_value=marks,
            ) as observations,
            patch.object(
                project_alerts, "read_current_page_ids", return_value=[]
            ),
            patch.object(
                project_alerts, "deletion_log_titles", return_value=()
            ),
            patch.object(
                project_alerts,
                "read_current_pages",
                side_effect=lambda _site, titles: [
                    SourcePage(title, 4, redirect=False, revision=None)
                    for title in titles
                ],
            ),
        ):
            data = project_alerts.collect_alerts(site, membership)
        assert subcategories.call_args_list == [
            call(site, "需要拆分的条目", namespace=Namespace.CATEGORY),
            call(site, "小小作品", namespace=Namespace.CATEGORY),
        ]
        categories = observations.call_args.args[1]
        assert categories[split_month] == "split"
        assert categories[substub_month] == "substub"
        assert "无关分类" not in categories
        assert valid_report_data("project_alerts", data, 1)
        indexed = {(row["page_id"], row["kind"]): row for row in data["items"]}
        assert set(indexed) == {
            (11, "afd"),
            (11, "rfc"),
            (11, "notability"),
            (22, "split"),
            (22, "substub"),
            (33, "edit_request"),
            (33, "move"),
        }
        assert indexed[11, "afd"]["discussion_url"] is None
        assert unquote(indexed[11, "rfc"]["discussion_url"]).endswith(
            "/wiki/Talk:Game",
        )
        assert unquote(indexed[33, "edit_request"]["discussion_url"]).endswith(
            "/wiki/Template_talk:Game_list",
        )
        assert all("date" not in row for row in data["items"])
        for key in ((11, "notability"), (22, "substub")):
            assert not indexed[key].get("started_at")
            assert not indexed[key].get("source_revision_id")

    @staticmethod
    def test_saved_alerts_reject_duplicate_and_unsafe_rows() -> None:
        """Validate saved links and one identity per alert type."""
        row = {
            "kind": "rfc",
            "page_id": 22,
            "title": "Game",
            "url": "https://zh.wikipedia.org/wiki/Game",
            "discussion_url": "https://zh.wikipedia.org/wiki/Talk:Game",
        }
        assert valid_report_data("project_alerts", {"items": []}, 1)
        assert not valid_report_data(
            "project_alerts", {"items": [row, row]}, 1
        )
        unsafe = {**row, "discussion_url": "https://example.com/wiki/Game"}
        assert not valid_report_data("project_alerts", {"items": [unsafe]}, 1)

    @staticmethod
    def test_activity_keeps_current_nominations_with_unknown_dates() -> None:
        """Keep old and undated nominations while they are active."""
        now = dt.datetime(2026, 10, 18, tzinfo=dt.UTC)
        stale = {"started_at": "2025-12-12T00:00:00Z"}
        rows = [
            ("Old current nomination", stale),
            ("Undated nomination", {}),
            ("Recent nomination", {"started_at": "2026-10-16T00:00:00Z"}),
            ("Old ended nomination", {**stale, "result": "ended"}),
        ]
        snapshot = {
            "reviews": {
                "items": [
                    {
                        "title": title,
                        "url": "https://zh.wikipedia.org/wiki/Game",
                        "review_url": (
                            "https://zh.wikipedia.org/wiki/Wikipedia:FAC"
                            f"#{title.replace(' ', '_')}"
                        ),
                        "review_type": "fac",
                        **values,
                    }
                    for title, values in rows
                ],
            },
            "project_alerts": {"items": []},
        }
        output = render_dashboard(snapshot, None, None, "en", now)
        activity = output.partition('id="project-activity"')[2].partition(
            "</section>",
        )[0]
        assert "Old ended nomination" not in activity
        assert (
            activity.index("Recent nomination")
            < activity.index("Old current nomination")
            < activity.index("Undated nomination")
        )
        known_dates = ("2025-12-12", "2026-10-16")
        assert all(
            f'<time datetime="{day}">' in activity for day in known_dates
        )
        assert activity.count("<time ") == len(known_dates)
