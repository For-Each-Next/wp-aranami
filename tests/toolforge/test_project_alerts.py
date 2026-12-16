"""Check observations of project maintenance categories."""

import datetime as dt
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import call, patch
from urllib.parse import unquote, urlsplit

import polars as pl
from pywikibot import Page
from pywikibot.site import Namespace
from wiki_fixtures import offline_site

from data.alert_metadata import AlertEvidence, AlertMetadata
from data.website import valid_report_data
from shared.config import PROJECT_TALK_PAGES
from shared.review_sources import (
    ITN_CANDIDATES,
    MERGE_REQUESTS,
    deletion_log_title,
    source_titles,
)
from shared.sources.quarry.revisions import PageRevision, RevisionWindow
from shared.sources.revisions import RevisionContent
from shared.sources.wiki import SourcePage
from tasks.zhwiki import alert_history, deletion_discussions, project_alerts
lazy from webservice.pages import render_dashboard

_NOW = dt.datetime(2026, 11, 29, tzinfo=dt.UTC)


def _source(  # ruff: ignore[too-many-arguments]
    title: str,
    page_id: int,
    revision_id: int,
    text: str,
    *,
    stamp: dt.datetime = _NOW,
    parent_id: int | None = 0,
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
        loaded.setdefault(
            ITN_CANDIDATES, _source(ITN_CANDIDATES, 400, 401, "= 建議區 =\n")
        )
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

    def test_alerts_skip_the_project_talk_page(self) -> None:
        """Read the central boards without mining general discussion."""
        self._sources([], _marks())
        project_alerts.collect_alerts(
            offline_site(), _cohort("Game"), now=_NOW
        )
        requested = {
            title
            for fetch in project_alerts.read_current_pages.call_args_list
            for title in fetch.args[1]
        }
        assert MERGE_REQUESTS in requested
        assert PROJECT_TALK_PAGES["zhwiki"] not in requested

    def test_news_nominees_follow_the_board_and_current_members(self) -> None:
        """Keep the proposal date and status apart from appearances."""
        now = dt.datetime(2026, 12, 16, 8, tzinfo=dt.UTC)
        board = _source(
            ITN_CANDIDATES,
            400,
            96121229,
            "= 建議區 =\n== 12月8日 ==\n=== RD\uff1a麻枝准 ===\n"
            "{{ITNc|article=麻枝准|status={{Status|+}}|RD=yes}}\n"
            "=== Nominated ===\n{{ITNc|article=game_list|status={{Status}}}}\n"
            "=== Earlier ===\n{{ITNc|article=Game list|status={{Status|-}}}}\n"
            "=== Redirect ===\n{{ITNc|article=Old|status={{Status}}}}\n"
            "=== Unrelated ===\n{{ITNc|article=Other|status={{Status}}}}\n",
            stamp=now,
        )
        assert (4, "新闻动态候选") in source_titles("zhwiki", now.date())
        self._sources([board], _marks())
        members = _cohort("麻枝准", "Game_list", "Old").with_columns(
            page_is_redirect=pl.col("page_title") == "Old"
        )
        site = offline_site()
        result = project_alerts.collect_alerts(site, members, now=now)
        assert valid_report_data("project_alerts", result, 1)
        assert "closed_items" not in result
        assert {
            (row["page_id"], row["candidate_status"], row["recent_death"])
            for row in result["items"]
        } == {(1, "posted", True), (2, "open", False), (2, "declined", False)}
        row = next(item for item in result["items"] if item["recent_death"])
        assert row["kind"] == "itnc"
        assert row["started_on"] == "2026-12-08"
        assert unquote(row["discussion_url"]).endswith(
            "/Wikipedia:新闻动态候选#RD\uff1a麻枝准"
        )
        assert unquote(row["source_url"]).endswith(
            "/Special:PermanentLink/96121229#RD\uff1a麻枝准"
        )
        self._sources([], _marks())
        assert project_alerts.collect_alerts(
            site, members, now=now, previous=result
        ) == {"items": []}

    def test_news_unavailability_preserves_independent_alerts(self) -> None:
        """Keep other cases when the candidate board cannot be read."""
        site = offline_site()
        board = _source(ITN_CANDIDATES, 400, 401, "Unsupported")
        marks = _marks((1, "小小作品", _NOW))
        self._sources([board], marks)
        read = project_alerts.read_current_pages.side_effect

        def unavailable(source: object, titles: list[str]) -> list[SourcePage]:
            """Simulate an isolated failure during the board read.

            Returns:
                Any other requested source pages.

            Raises:
                OSError: The source board cannot be read.
            """
            if ITN_CANDIDATES in titles:
                raise OSError
            return read(source, titles)

        for source in (
            board,
            replace(board, redirect=True),
            replace(board, revision=None),
            None,
        ):
            if source:
                self._sources([source], marks)
            else:
                project_alerts.read_current_pages.side_effect = unavailable
            result = project_alerts.collect_alerts(
                site, _cohort("Game"), now=_NOW
            )
            assert valid_report_data("project_alerts", result, 1)
            assert result["itnc_unavailable"]
            assert [r["kind"] for r in result["items"]] == ["substub"]

    def test_previous_public_facts_skip_body_reads_after_restart(self) -> None:
        """Recheck history and reuse facts by revision."""
        data = Path(self.enterContext(TemporaryDirectory()))
        path = data / "parsed/alerts.parquet"
        path.parent.mkdir()
        epoch = data / "revisions/restricted-epoch"
        epoch.parent.mkdir()
        day = deletion_log_title(_NOW.date())
        board = _source(
            day,
            500,
            501,
            "== [[:New member]] ==\n[[User:One]] 2026年11月28日 08:00 (UTC)\n"
            "{{Relist}}\n",
        )
        tag = _source("Game", 1, 102, "{{Notability}}", parent_id=101)
        stamp = _NOW - dt.timedelta(days=1)
        old = _source("Game", 1, 101, "Game", stamp=stamp)
        self._sources(
            [board, tag],
            _marks((1, "所有主題不滿足收錄標準的條目", _NOW)),
            logs=(day,),
        )
        rows = [
            PageRevision(
                1,
                102,
                101,
                _NOW,
                15,
                text_visible=True,
                author="Tagger",
                comment="",
            ),
            PageRevision(
                1,
                101,
                0,
                stamp,
                4,
                text_visible=True,
                author="Creator",
                comment="",
            ),
        ]
        site = offline_site()
        clock = _NOW

        def refresh(*titles: str) -> dict:
            """Return the selected public evidence after a restart."""
            return project_alerts.collect_alerts(
                site, _cohort("Game", *titles), now=clock, metadata_path=path
            )

        lookup = self.enterContext(
            patch.object(
                alert_history,
                "bounded_page_revisions",
                side_effect=lambda _site, windows, **_opts: dict.fromkeys(
                    windows, rows
                ),
            )
        )
        with patch.object(
            alert_history,
            "read_revision_contents",
            return_value={101: old.revision},
        ) as read:
            first = refresh()
        lookup.assert_called_once()
        read.assert_called_once()
        assert read.call_args.args[1] == [101]
        assert read.call_args.kwargs["metadata"][101]["timestamp"] == stamp
        assert first["items"][0]["nominator"] == "Tagger"
        initial = path.stat().st_ino
        with (
            patch.object(
                alert_history,
                "read_revision_contents",
                side_effect=AssertionError,
            ),
            patch.object(
                project_alerts, "_parse_tag", side_effect=AssertionError
            ),
            patch.object(
                deletion_discussions, "_read_log", side_effect=AssertionError
            ),
        ):
            clock += dt.timedelta(minutes=15)
            assert refresh() == first
            updated = refresh("New member")
            assert updated["items"][0]["relisted"]
            assert {row["nominator"] for row in updated["items"]} == {
                "Tagger",
                "One",
            }
            assert path.stat().st_ino == initial
            lookup.assert_called_once()
            rows[0] = replace(rows[0], author=None)
            clock += dt.timedelta(hours=6)
            assert not refresh()["items"][0].get("nominator")
            rows[0] = replace(rows[0], author="Tagger")
            rows[1] = replace(rows[1], text_visible=False)
            epoch.touch()
            with patch.object(alert_history, "mark_revision_hidden") as hidden:
                assert not refresh()["items"][0].get("nominator")
            hidden.assert_called_once_with(site, 101)
        rows[1] = replace(rows[1], text_visible=True)
        with patch.object(
            alert_history,
            "read_revision_contents",
            return_value={101: old.revision},
        ) as restored:
            assert refresh() == first
        restored.assert_called_once()

    def test_metadata_recomputes_only_changed_dependencies(self) -> None:
        """Invalidate changes to inputs, schema or parser versions."""
        path = Path(self.enterContext(TemporaryDirectory())) / "alerts.parquet"
        source = _source("Game", 1, 102, "Text").revision
        saved = AlertMetadata("zhwiki", path)
        entries = {
            "Game": (
                AlertEvidence("split", targets=("Next",), started_at=_NOW),
            )
        }
        assert (
            saved.evidence(source, "tag:1:split", lambda: entries) == entries
        )
        assert saved.titles(source, "backlog:1", lambda: ["Other"]) == (
            "Other",
        )
        saved.save()
        initial = path.stat().st_ino
        fresh = AlertMetadata("zhwiki", path)
        assert fresh.evidence(source, "tag:1:split", self.fail) == entries
        assert fresh.titles(source, "backlog:1", self.fail) == ("Other",)
        fresh.save()
        assert path.stat().st_ino == initial

        def expect_miss(
            wiki: str, revision: RevisionContent, parser: str
        ) -> None:
            """Verify no facts are reused for a different dependency."""
            facts = AlertMetadata(wiki, path)
            assert facts.evidence(revision, parser, dict) == {}

        expect_miss("enwiki", source, "tag:1:split")
        expect_miss("zhwiki", source, "tag:2:split")
        for fields in (
            {"page_id": 2},
            {"title": "New"},
            {"parent_id": 12},
            {"text": "Different"},
        ):
            expect_miss("zhwiki", replace(source, **fields), "tag:1:split")
        path.write_bytes(b"corrupt")
        recovered = AlertMetadata("zhwiki", path)
        assert (
            recovered.evidence(source, "tag:1:split", lambda: entries)
            == entries
        )
        recovered.save()
        assert (
            AlertMetadata("zhwiki", path).evidence(
                source, "tag:1:split", self.fail
            )
            == entries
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
            "{{Template:Relist}}\n"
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
        assert [
            row["nominator"] for row in data["items"] if row.get("relisted")
        ] == ["First"]
        for invalid in (1, "relisted"):
            row = {**data["items"][0], "relisted": invalid}
            assert not valid_report_data("project_alerts", {"items": [row]}, 1)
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
            '<div class="xfd_relist">Relisted</div>\n'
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
        assert decision["relisted"]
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
            MERGE_REQUESTS,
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
        path = Path(self.enterContext(TemporaryDirectory())) / "alerts.parquet"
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
            offline_site(), _cohort("New game"), now=_NOW, metadata_path=path
        )
        assert valid_report_data("project_alerts", data, 1)
        (row,) = data["items"]
        assert row["title"] == "New game"
        assert row["nominator"] == "Proposer"
        assert row["discussion_url"].endswith("#Old_game")
        with patch.object(
            project_alerts, "previous_titles", side_effect=AssertionError
        ):
            assert (
                project_alerts.collect_alerts(
                    offline_site(),
                    _cohort("New game"),
                    now=_NOW + dt.timedelta(minutes=15),
                    metadata_path=path,
                )
                == data
            )

    def test_archive_selection_follows_the_verified_talk_head(self) -> None:
        """Repeat archive discovery only for new talk heads."""
        path = Path(self.enterContext(TemporaryDirectory())) / "alerts.parquet"
        site = offline_site()
        subject = _source("Game", 1, 510, "{{Split|date=2026-11-29}}")
        title = "Talk:Game"
        talk = _source(title, 101, 610, "Talk")
        self._sources([subject, talk], _marks((1, "需要拆分的条目", _NOW)))

        def select() -> dict:
            """Return one report after reopening metadata."""
            return project_alerts.collect_alerts(
                site, _cohort("Game"), now=_NOW, metadata_path=path
            )

        with (
            patch.object(
                alert_history,
                "bounded_page_revisions",
                side_effect=lambda _site, windows, **_opts: {
                    window: [] for window in windows
                },
            ),
            patch.object(
                project_alerts,
                "pages_with_prefix",
                return_value=pl.DataFrame({
                    "full_title": [f"{title}/Archive 1"]
                }),
            ) as scan,
            patch.object(
                project_alerts,
                "read_current_page_ids",
                return_value=[subject, talk],
            ) as source,
        ):
            first = select()
            assert select() == first
            scan.assert_called_once()
            scan.reset_mock()
            scan.return_value = pl.DataFrame(schema={"full_title": pl.String})
            source.return_value = [subject, _source(title, 101, 611, "New")]
            assert select() == first
            assert select() == first
            scan.assert_called_once()

    def test_signed_merge_cases_can_share_one_board_section(self) -> None:
        """Keep separate proposals with a shared board anchor."""
        board = _source(
            MERGE_REQUESTS,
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
        for edits in ([tagged], [replace(tagged, comment="Restored")], []):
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

    def test_notability_restoration_dates_the_current_mark(self) -> None:
        """Use the visible restoration in diff 93083029 to 93083192."""
        title = "The Grimoire of Marisa"
        placed = dt.datetime(2026, 6, 16, 2, 48, 2, tzinfo=dt.UTC)
        parent = _source(
            title,
            1,
            93083029,
            "{{Infobox Book}}",
            stamp=placed - dt.timedelta(minutes=25),
        ).revision
        head = _source(
            title,
            1,
            93083192,
            "{{Notability|time=2026-06-15T13:12:39+00:00}}\n{{Infobox Book}}",
            stamp=placed,
            parent_id=parent.revision_id,
        )
        self._sources(
            [head], _marks((1, "所有主題不滿足收錄標準的條目", placed))
        )
        edit = PageRevision(
            1,
            head.revision.revision_id,
            parent.revision_id,
            placed,
            100,
            text_visible=True,
            author="MonoFinet",
            comment="回退先前的編輯",
        )
        with (
            patch.object(
                alert_history,
                "bounded_page_revisions",
                side_effect=lambda _site, windows, **_opts: {
                    window: [edit] for window in windows
                },
            ),
            patch.object(
                alert_history,
                "read_revision_contents",
                return_value={parent.revision_id: parent},
            ) as read,
        ):
            site, membership = offline_site(), _cohort(title)
            (row,) = project_alerts.collect_alerts(site, membership, now=_NOW)[
                "items"
            ]
            assert row["started_at"] == placed.isoformat()
            assert row["source_revision_id"] == edit.revision_id
            assert row["nominator"] == edit.author
            for comment in ("", None, "Undid revision", "加入模板"):
                edit = replace(edit, comment=comment)
                assert project_alerts.collect_alerts(
                    site, membership, now=_NOW
                )["items"] == [row]
            read.return_value = {parent.revision_id: None}
            (missing,) = project_alerts.collect_alerts(
                site, membership, now=_NOW
            )["items"]
            assert not {"started_at", "nominator"} & missing.keys()

    def _mock_history(
        self, metadata: list[PageRevision], contents: dict[int, SourcePage]
    ) -> list[int]:
        """Supply bounded public histories.

        Returns:
            A log of every requested body ID.
        """
        requested = []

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
                    if row.page_id == window.page_id
                    and row.timestamp <= window.end
                    and (window.start is None or row.timestamp >= window.start)
                ][:limit]
                for window in windows
            }

        def read(_site: object, ids: list[int], **_opts: object) -> dict:
            requested.extend(ids)
            return {i: contents[i].revision for i in ids}

        self.enterContext(
            patch.object(
                alert_history, "bounded_page_revisions", side_effect=select
            )
        )
        self.enterContext(
            patch.object(
                alert_history, "read_revision_contents", side_effect=read
            )
        )
        return requested

    def _merge_histories(
        self, length: int, *pages: tuple[str, int | None, int]
    ) -> tuple[dict[str, dict], list[int]]:
        """Collect merges by title, root parent and first tag offset.

        Returns:
            The alerts by title and the requested historical revisions.
        """
        contents = {}
        metadata = []
        heads = []
        for page_id, (title, root, marked) in enumerate(pages, 1):
            for offset in range(length):
                identifier = page_id * 100 + offset
                parent = identifier - 1 if offset else root
                stamp = _NOW - dt.timedelta(days=length - 1 - offset)
                text = "{{Merge from|Other}}" if offset >= marked else "Body"
                contents[identifier] = _source(
                    title,
                    page_id,
                    identifier,
                    text,
                    stamp=stamp,
                    parent_id=parent,
                )
                metadata.append(
                    PageRevision(
                        page_id,
                        identifier,
                        parent,
                        stamp,
                        len(text),
                        text_visible=True,
                        author="Editor",
                    )
                )
            heads.append(contents[metadata[-1].revision_id])
        category = "全部需要合併的條目頁面"
        marks = _marks(
            *((i, category, None) for i in range(1, len(heads) + 1))
        )
        self._sources(heads, marks)
        requested = self._mock_history(metadata, contents)
        data = project_alerts.collect_alerts(
            offline_site(), _cohort(*(head.title for head in heads)), now=_NOW
        )
        return {row["title"]: row for row in data["items"]}, requested

    def test_substub_uses_the_revision_and_keeps_unverified_categories(
        self,
    ) -> None:
        """Date a substub even after its time field changes."""
        stamp = _NOW - dt.timedelta(days=1)
        earlier = _NOW - dt.timedelta(days=2)
        contents = {
            100: _source("Game", 1, 100, "Body", stamp=earlier),
            101: _source(
                "Game",
                1,
                101,
                "{{Substub|time=2026-10-03}}",
                stamp=stamp,
                parent_id=100,
            ),
            102: _source(
                "Game", 1, 102, "{{小小作品|time=2026-10-04}}", parent_id=101
            ),
        }
        only_category = _source(
            "Other", 2, 201, "<nowiki>{{Substub}}</nowiki>"
        )
        self._sources(
            [contents[102], only_category],
            _marks((1, "小小作品", _NOW), (2, "小小作品", _NOW)),
        )
        self._mock_history(
            [
                PageRevision(
                    1,
                    identifier,
                    parent,
                    instant,
                    40,
                    text_visible=True,
                    author=author,
                )
                for identifier, parent, instant, author in (
                    (100, 0, earlier, "Creator"),
                    (101, 100, stamp, "Tagger"),
                    (102, 101, _NOW, "Editor"),
                )
            ],
            contents,
        )
        result = project_alerts.collect_alerts(
            offline_site(), _cohort("Game", "Other"), now=_NOW
        )
        assert valid_report_data("project_alerts", result, 1)
        rows = {row["title"]: row for row in result["items"]}
        assert rows["Game"]["kind"] == "substub"
        assert (
            rows["Game"]["source_revision_id"]
            == contents[101].revision.revision_id
        )
        assert rows["Game"]["started_at"] == stamp.isoformat()
        assert rows["Game"]["nominator"] == "Tagger"
        assert rows["Other"]["kind"] == "substub"
        assert not {"started_at", "nominator"} & rows["Other"].keys()

    def test_recent_additions_leave_room_for_a_seven_revision_draft(
        self,
    ) -> None:
        """Spend remaining reads on the still unresolved merge."""
        with patch.object(alert_history, "_MAX_HISTORY_BODIES", 16):
            rows, reads = self._merge_histories(
                7, ("Draft:Example", 0, 0), ("One", 0, 6), ("Two", 0, 6)
            )
        assert {
            title: row["tag_placement"]["revision_id"]
            for title, row in rows.items()
        } == {
            "Draft:Example": 100,
            "One": 206,
            "Two": 306,
        }
        assert not set(reads).intersection({200, 201, 202, 300, 301, 302})

    def test_sampled_first_revision_needs_an_explicit_zero_parent(
        self,
    ) -> None:
        """Only a confirmed first revision establishes the opening."""
        rows, _ = self._merge_histories(
            40, ("First", 0, 0), ("Unknown", None, 0)
        )
        assert rows["First"]["tag_placement"] == {
            "revision_id": 100,
            "editor": "Editor",
            "timestamp": (_NOW - dt.timedelta(days=39)).isoformat(),
        }
        assert (
            rows["First"]["started_at"]
            == rows["First"]["tag_placement"]["timestamp"]
        )
        assert not {"tag_placement", "started_at"} & rows["Unknown"].keys()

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
            contents[identifier] = _source(
                "Game", 1, identifier, text, stamp=stamp, parent_id=parent
            )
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

        reads = self._mock_history(metadata, contents)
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
        assert len(reads) <= history_read_limit


class TestProjectAlerts(TestCase):
    """Read existing alert marks by current project identities."""

    @staticmethod
    def test_candidate_cache_verifies_the_complete_source() -> None:
        """Require a matching board, day, anchor and revision."""
        root = "https://zh.wikipedia.org/wiki/"
        row = {
            "page_id": 1,
            "title": "Game",
            "url": root + "Game",
            "kind": "itnc",
            "started_on": "2026-11-26",
            "candidate_status": "posted",
            "recent_death": True,
            "discussion_kind": "discussion",
            "discussion_url": root + ITN_CANDIDATES + "#Game",
            "source_revision_id": 11,
            "source_url": root + "Special:PermanentLink/11#Game",
        }
        assert valid_report_data("project_alerts", {"items": [row]}, 1)
        for invalid in (
            {"started_on": "2026-11"},
            {"started_on": None},
            {"candidate_status": "guessed"},
            {"recent_death": 1},
            {"discussion_url": root + "Other#Game"},
            {"source_url": root + "Special:PermanentLink/11#Other"},
            {"source_revision_id": 12},
            {"kind": "afd"},
        ):
            assert not valid_report_data(
                "project_alerts", {"items": [row | invalid]}, 1
            )
        assert not valid_report_data(
            "project_alerts", {"items": [row], "itnc_unavailable": True}, 1
        )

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
