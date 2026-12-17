"""Verify exact assessment history and durable incremental coverage."""

# Explicit IDs and years illustrate source and chart boundaries.
# ruff: file-ignore[magic-value-comparison,pytest-unittest-raises-assertion]

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING
from unittest import TestCase
from unittest.mock import Mock, patch

import polars as pl
from wiki_fixtures import OfflineSite

from data.articles import (
    assessment_facts,
    assessment_history as store,
    quality_details,
    rating_history as proofs,
)
from shared.project_base import ALIASES_SCHEMA, ProjectBase
from shared.sources import assessment_history as source_history
from shared.sources.assessment_history import HistoricalRevision
from shared.sources.cycle import source_cycle
from tasks.articles import assessment_history as collector, rating_history

if TYPE_CHECKING:
    from collections.abc import Iterator

_NOW = dt.datetime(2026, 11, 23, tzinfo=dt.UTC)
_ALIASES = (
    ("Template:WikiProject Video games", "Template:VG"),
    ("Template:WikiProject banner shell", "Template:WPBS"),
)


def _day(days: int) -> dt.datetime:
    """Offset the synthetic source observation.

    Returns:
        A UTC day in the fixture history.
    """
    return _NOW - dt.timedelta(days=days)


def _membership(
    head: int,
    *,
    talk: int = 20,
    page: int = 2,
) -> pl.DataFrame:
    """Build a normalized committed snapshot member.

    Returns:
        One non-redirect project article with an exact talk head.
    """
    return pl.DataFrame({
        "page_id": [page],
        "page_namespace": [0],
        "page_is_redirect": [0],
        "pa_class": ["丙"],
        "talk_page_id": [talk],
        "talk_page_rev": [head],
    })


def _revision(
    identifier: int,
    parent: int,
    days: int,
    text: str | None,
) -> HistoricalRevision:
    """Use a deterministic exact talk revision for offline source tests.

    Returns:
        The requested revision with UTC timestamp and optional content.
    """
    return HistoricalRevision(identifier, parent, _day(days), text)


class ArticleAssessmentHistoryTests(TestCase):
    """Exercise source admission, the collector, and the read API."""

    def setUp(self) -> None:
        """Use offline wiki metadata and a temporary runtime."""
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.runtime = Path(temporary.name)
        self.site = OfflineSite("zh", "wikipedia")
        paced = patch.object(
            collector.HistoryBudget,
            "admit",
            return_value=True,
        )
        paced.start()
        self.addCleanup(paced.stop)

    def _refresh(
        self,
        members: pl.DataFrame,
        *batches: list[tuple[int, HistoricalRevision]],
        observed_at: dt.datetime = _NOW,
        backfill: bool = False,
    ) -> tuple[dict, dict]:
        """Refresh from fixture batches.

        Returns:
            Requested inclusive start IDs and excluded complete heads.
        """
        with (
            patch.object(collector, "template_aliases", side_effect=_ALIASES),
            patch.object(
                collector,
                "read_talk_revision_batches",
                return_value=iter(batches),
            ) as source,
        ):
            collector.refresh(
                self.site,
                members,
                runtime=self.runtime,
                observed_at=observed_at,
                backfill=backfill,
            )
        if source.call_args is None:
            return {}, {}
        return source.call_args.args[1], source.call_args.kwargs["stops"]

    def _checked(self) -> list[tuple[int, int, int, bool]]:
        """Read exact backfill receipts in article order.

        Returns:
            Checked keys and whether each has parsed grade spans.
        """
        return (
            store
            .load_backfill(self.runtime)
            .select(*store.BACKFILL_KEY, "charted")
            .sort("page_id")
            .rows()
        )

    def test_shared_literal_grades_survive_restart_and_chart_repair(
        self,
    ) -> None:
        """Recover a chart and derive a proof without parsing."""
        revisions = [
            (20, _revision(10, 9, 1, "{{VG|class=C}}")),
            (20, _revision(9, 8, 2, "{{VG|class=C}}")),
            (20, _revision(8, 0, 3, "{{VG|class=B}}")),
        ]
        members = _membership(10)
        self._refresh(members, revisions, backfill=True)
        history = store.load(self.runtime, 2)
        assert history is not None
        assert [span.source_revision_id for span in history.spans] == [8, 9]
        path = store.path_for(self.runtime, 2)
        tampered = json.loads(path.read_bytes())
        tampered["spans"][0][1] = "优良"
        path.write_text(json.dumps(tampered), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "digest"):
            store.load(self.runtime, 2)
        with (
            patch.object(
                collector, "banner_class", side_effect=AssertionError
            ),
            self.assertLogs(collector.__name__, level="WARNING"),
        ):
            assert self._refresh(members, revisions, backfill=True) == (
                {20: 10},
                {20: None},
            )
        repaired = store.load(self.runtime, 2)
        assert repaired is not None
        assert repaired.spans == history.spans
        with (
            patch.object(
                rating_history, "template_aliases", side_effect=_ALIASES
            ),
            patch.object(
                rating_history,
                "read_talk_revision_batches",
                return_value=[revisions],
            ),
            patch.object(
                rating_history, "banner_class", side_effect=AssertionError
            ),
        ):
            rating_history.refresh_rating_history(
                self.site,
                members.rename({
                    "talk_page_rev": "talk_revision"
                }).with_columns(
                    pl.lit("Game").alias("full_title"),
                    pl.lit("Talk:Game").alias("talk_title"),
                ),
                runtime=self.runtime,
                observed_at=_NOW,
            )
        result = proofs.load(self.runtime)["inference"].row(0, named=True)
        assert result["banner_entry_talk_rev_id"] == 9
        assert result["banner_prior_talk_rev_id"] == 8
        assert result["parser_version"] == repaired.parser_contract

    def test_corrupt_resume_boundary_replays_only_unparsed_facts(self) -> None:
        """Reject a modified parent and resume from the head."""
        members = _membership(10)
        head = (20, _revision(10, 9, 1, "{{VG|class=C}}"))
        self._refresh(members, [head])
        path = self.runtime / "state/article-assessment-history/2.json"
        damaged = json.loads(path.read_bytes())
        damaged["next_revision"] = 8
        path.write_text(json.dumps(damaged), encoding="utf-8")
        with (
            self.assertLogs(collector.__name__, level="WARNING"),
            patch.object(
                collector, "banner_class", wraps=collector.banner_class
            ) as parse,
        ):
            assert self._refresh(
                members,
                [head, (20, _revision(9, 0, 2, "{{VG|class=B}}"))],
            ) == ({20: 10}, {20: None})
        parse.assert_called_once()
        assert parse.call_args.args[0] == "{{VG|class=B}}"
        history = store.load(self.runtime, 2)
        assert history is not None
        assert [span.source_revision_id for span in history.spans] == [9, 10]

    def test_cache_cleanup_keeps_exact_proofs_and_charts(self) -> None:
        """Rebuild the coverage index without another scan."""
        members = _membership(10)
        self._refresh(
            members,
            [(20, _revision(10, 0, 1, "{{VG|class=GA}}"))],
            backfill=True,
        )
        index = self.runtime / "cache/article-assessment-backfill.parquet"
        index.unlink()
        with (
            patch.object(
                collector, "banner_class", side_effect=AssertionError
            ),
            patch.object(store, "commit", side_effect=AssertionError),
        ):
            assert self._refresh(
                members,
                observed_at=_NOW + dt.timedelta(minutes=15),
                backfill=True,
            ) == ({}, {})
        assert self._checked() == [(2, 20, 10, True)]

    def test_alias_inventory_scopes_parser_and_reopens_changed_head(
        self,
    ) -> None:
        """Bind template revisions independently of row order."""
        rows = [
            (
                "WikiProject_Video_games",
                "WikiProject_Video_games",
                100,
                "VG",
                10,
            ),
            (
                "WikiProject_banner_shell",
                "WikiProject_banner_shell",
                200,
                "WPBS",
                20,
            ),
        ]
        aliases = pl.DataFrame(rows, schema=ALIASES_SCHEMA, orient="row")
        members = _membership(10)
        base = ProjectBase(_NOW, members, pl.DataFrame(), aliases=aliases)
        batch = [(20, _revision(10, 0, 1, "{{VG|class=C}}"))]
        with (
            source_cycle(base_reader=lambda _wiki: base),
            patch.object(
                collector.project_base,
                "observed_table",
                return_value=(_NOW, aliases.reverse()),
            ),
        ):
            self._refresh(members, batch, backfill=True)
            history = store.load(self.runtime, 2)
            assert history is not None
            assert history.parser_contract == collector.saved_parser_contract(
                self.runtime
            )
            assert self._refresh(members, backfill=True) == ({}, {})
        revised = ProjectBase(
            _NOW,
            members,
            pl.DataFrame(),
            aliases=aliases.with_columns(pl.col("revision_id") + 1),
        )
        with (
            source_cycle(base_reader=lambda _wiki: revised),
            patch.object(
                collector, "banner_class", wraps=collector.banner_class
            ) as parse,
        ):
            assert self._refresh(members, batch, backfill=True) == (
                {20: 10},
                {20: None},
            )
            parse.assert_called_once()
        updated = store.load(self.runtime, 2)
        assert updated is not None
        assert updated.parser_contract != history.parser_contract

    def test_revision_facts_scope_validate_and_restrict_independently(
        self,
    ) -> None:
        """Bind per-revision grades to site, owner, parser and text."""
        blank = ""
        extract = Mock(side_effect=[blank, None, "GA", "C", "B", "FA", "FL"])
        parser = "a" * 64
        with assessment_facts.BannerFacts(
            self.runtime, "enwiki", parser
        ) as facts:
            assert facts.grade(20, 9, "Blank", extract) == blank
            assert facts.grade(20, 10, "Unknown", extract) is None
            assert facts.grade(20, 9, "Blank", extract) == blank
        with assessment_facts.BannerFacts(
            self.runtime, "zhwiki", parser
        ) as facts:
            assert facts.grade(20, 9, "Blank", extract) == "GA"
        with assessment_facts.BannerFacts(
            self.runtime, "enwiki", parser
        ) as facts:
            assert facts.grade(20, 9, "Blank", extract) == blank
            assert facts.grade(20, 10, "Unknown", extract) is None
            assert facts.grade(30, 9, "Blank", extract) == "C"
        assessment_facts.invalidate(
            self.runtime,
            "enwiki",
            [20],
            revision_ids=[9],
        )
        with assessment_facts.BannerFacts(
            self.runtime, "enwiki", parser
        ) as facts:
            assert facts.grade(20, 9, "Blank", extract) == "B"
            assert facts.grade(20, 10, "Unknown", extract) is None
            assert facts.grade(30, 9, "Blank", extract) == "C"
            assert facts.grade(20, 9, None, extract) is None
        with assessment_facts.BannerFacts(
            self.runtime, "enwiki", parser
        ) as facts:
            assert facts.grade(20, 9, "Blank", extract) == "FA"
            assert facts.grade(20, 9, "Different", extract) == "FL"
        assert extract.call_count == 7

    def test_historical_visibility_change_reopens_only_affected_talk(
        self,
    ) -> None:
        """Invalidate a range when its older evidence becomes hidden."""
        members = _membership(10)
        head = (20, _revision(10, 9, 1, "{{VG|class=GA}}"))
        before = pl.DataFrame({
            "talk_page_id": [20],
            "visibility_version": ["a" * 32],
        })
        after = before.with_columns(
            pl.lit("b" * 32).alias("visibility_version"),
        )
        with patch.object(
            collector.RevisionStore,
            "talk_visibility_versions",
            return_value=before,
        ) as versions:
            self._refresh(
                members,
                [head, (20, _revision(9, 0, 2, "{{VG|class=B}}"))],
                backfill=True,
            )
            original = store.load_current(self.runtime, 2)
            assert original is not None
            assert original.spans[0].status == "listed"
            assert self._refresh(members, backfill=True) == ({}, {})
            versions.return_value = after
            assert store.load_current(self.runtime, 2) is None
            assert self._refresh(
                members,
                [head, (20, _revision(9, 0, 2, None))],
                backfill=True,
            ) == ({20: 10}, {20: None})
            updated = store.load_current(self.runtime, 2)
            assert updated is not None
        assert updated.checked_head == original.checked_head
        assert updated.visibility_version == "b" * 32
        assert updated.spans[0].status == "hidden"

    def test_retains_exact_spans_and_neutral_periods(self) -> None:
        """Preserve absent, hidden, unparseable and gap intervals."""
        self._refresh(
            _membership(17),
            [
                (20, _revision(17, 16, 1, "{{VG|class=C}}")),
                (20, _revision(16, 15, 2, "{{VG|class=C}}")),
                (20, _revision(15, 14, 3, "{{VG|class={{unknown}}}}")),
                (20, _revision(14, 12, 4, None)),
                (20, _revision(11, 10, 5, "{{VG|class=GA}}")),
                (20, _revision(10, 9, 6, "{{VG|class=B}}")),
                (20, _revision(9, 8, 6, "{{VG|class=GA}}")),
                (20, _revision(8, 0, 7, "Talk without a banner")),
            ],
        )
        history = store.load(self.runtime, 2)
        assert history is not None
        assert history.talk_page_id == 20
        assert history.checked_head == 17
        assert history.head_timestamp == _day(1)
        assert history.observed_at == _NOW
        assert [
            (span.started_at, span.ended_at, span.status, span.raw_class)
            for span in history.spans
        ] == [
            (_day(7), _day(6), "not-listed", None),
            (_day(6), _day(5), "listed", "乙"),
            (_day(5), _day(4), "gap", None),
            (_day(4), _day(3), "hidden", None),
            (_day(3), _day(2), "unparseable", None),
            (_day(2), _NOW, "listed", "丙"),
        ]
        assert store.load(self.runtime, 3) is None

    def test_resumes_pinned_history_then_appends_new_heads(self) -> None:
        """Keep completed evidence while scanning newer revisions."""
        self._refresh(
            _membership(10),
            [(20, _revision(10, 8, 12, "{{VG|class=B}}"))],
            observed_at=_day(8),
        )
        assert store.load(self.runtime, 2) is None
        assert self._refresh(
            _membership(15),
            [(20, _revision(8, 0, 20, "{{VG|class=Start}}"))],
            observed_at=_day(6),
        ) == ({20: 8}, {20: None})
        prior = store.load(self.runtime, 2)
        assert prior is not None
        assert prior.checked_head == 10
        assert prior.observed_at == _day(8)

        assert self._refresh(
            _membership(15),
            [(20, _revision(15, 14, 7, "{{VG|class=C}}"))],
            observed_at=_day(6),
        ) == ({20: 15}, {20: 10})
        assert store.load(self.runtime, 2) == prior
        assert self._refresh(
            _membership(15),
            [(20, _revision(14, 10, 9, "{{VG|class=B}}"))],
            observed_at=_day(5),
        ) == ({20: 14}, {20: 10})

        updated = store.load(self.runtime, 2)
        assert updated is not None
        assert updated.checked_head == 15
        assert updated.observed_at == _day(5)
        assert [
            (span.started_at, span.ended_at, span.raw_class)
            for span in updated.spans
        ] == [
            (_day(20), _day(12), "初"),
            (_day(12), _day(7), "乙"),
            (_day(7), _day(5), "丙"),
        ]
        assert store.load_checkpoint(self.runtime, 2) is None
        assert self._refresh(_membership(15)) == ({}, {})
        latest = store.load(self.runtime, 2)
        assert latest is not None
        assert latest.spans[-1].ended_at == _NOW

    def test_backfill_retains_independent_progress_through_failure(
        self,
    ) -> None:
        """Record a completed history and resume its unfinished peer."""
        members = pl.concat([
            _membership(10),
            _membership(30, talk=40, page=4),
        ]).rename({"talk_page_rev": "talk_revision"})

        def fail_after_batch() -> Iterator[
            list[tuple[int, HistoricalRevision]]
        ]:
            """Fail after delivering a mixed batch.

            Yields:
                One complete head and the prefix of a second history.

            Raises:
                OSError: The next content request failed.
            """
            yield [
                (20, _revision(10, 0, 2, "{{VG|class=B}}")),
                (40, _revision(30, 29, 1, "{{VG|class={{unknown}}}}")),
            ]
            message = "The next content request failed."
            raise OSError(message)

        with (
            patch.object(collector, "template_aliases", side_effect=_ALIASES),
            patch.object(
                collector,
                "read_talk_revision_batches",
                return_value=fail_after_batch(),
            ),
            self.assertLogs(collector.__name__, level="WARNING"),
        ):
            collector.refresh(
                self.site,
                members,
                runtime=self.runtime,
                observed_at=_NOW,
                backfill=True,
            )
        assert self._checked() == [(2, 20, 10, True)]
        partial = store.load_checkpoint(self.runtime, 4)
        assert partial is not None
        assert partial.next_revision == 29
        assert self._refresh(
            members,
            [(40, _revision(29, 0, 4, "{{VG|class=GA}}"))],
            backfill=True,
        ) == ({40: 29}, {40: None})
        assert self._checked() == [(2, 20, 10, True), (4, 40, 30, True)]
        history = store.load(self.runtime, 4)
        assert history is not None
        assert [(span.status, span.raw_class) for span in history.spans] == [
            ("listed", "优良"),
            ("unparseable", None),
        ]
        assert self._refresh(members, backfill=True) == ({}, {})

    def test_backfill_distinguishes_absence_from_deferred_content(
        self,
    ) -> None:
        """Require confirmed absence before closing unread history."""
        members = pl.concat([
            _membership(10),
            _membership(22, talk=30, page=3),
        ])
        self._refresh(
            members,
            [(30, _revision(22, 21, 1, "{{VG|class=C}}"))],
            backfill=True,
        )
        rows = pl.DataFrame({
            "page_id": [30],
            "revision_id": [19],
            "parent_id": [0],
            "timestamp": [_day(8)],
            "text_visible": [True],
        })
        with (
            patch.object(collector, "template_aliases", side_effect=_ALIASES),
            patch.object(
                collector.HistoryBudget,
                "admit",
                side_effect=[True, True, True, False],
            ),
            patch.object(
                source_history,
                "talk_revision_rows",
                return_value=rows,
            ),
            patch.object(source_history, "read_revision_contents") as contents,
        ):
            collector.refresh(
                self.site,
                members,
                runtime=self.runtime,
                observed_at=_NOW,
                backfill=True,
            )
        contents.assert_not_called()
        assert self._checked() == [(2, 20, 10, False)]
        assert store.load(self.runtime, 3) is None
        partial = store.load_checkpoint(self.runtime, 3)
        assert partial is not None
        assert partial.next_revision == 21
        assert self._refresh(
            members,
            [(30, _revision(19, 0, 8, "{{VG|class=GA}}"))],
            backfill=True,
        ) == ({30: 21}, {30: None})
        assert self._checked() == [(2, 20, 10, False), (3, 30, 22, True)]

    def test_backfill_keeps_outcomes_with_their_exact_talk_heads(self) -> None:
        """Finish an older pinned scan without certifying a new head."""
        self._refresh(
            _membership(10),
            [(20, _revision(10, 9, 2, "{{VG|class=B}}"))],
            backfill=True,
        )
        latest = _membership(11)
        assert self._refresh(
            latest,
            [(20, _revision(9, 0, 1, "{{VG|class=C}}"))],
            backfill=True,
        ) == ({20: 9}, {20: None})
        assert self._checked() == []
        history = store.load(self.runtime, 2)
        assert history is not None
        assert history.checked_head == 10
        assert self._refresh(
            latest,
            [(20, _revision(11, 10, 1, "Talk without a banner"))],
            backfill=True,
        ) == ({20: 11}, {20: 10})
        assert self._checked() == [(2, 20, 11, True)]
        assert self._refresh(
            _membership(11, talk=30),
            backfill=True,
        ) == ({30: 11}, {30: None})
        assert self._checked() == []

    def test_backfill_revalidates_saved_parser_scope_daily(self) -> None:
        """Stamp retained results only after both alias sets resolve."""
        members = _membership(10)
        self._refresh(
            members,
            [(20, _revision(10, 0, 2, "{{VG|class=B}}"))],
            backfill=True,
        )
        store.save_backfill(
            self.runtime,
            store.load_backfill(self.runtime).with_columns(
                pl.lit(_day(1)).alias("parser_checked_at"),
            ),
        )
        with patch.object(
            collector.HistoryBudget,
            "admit",
            side_effect=[True, False],
        ):
            assert self._refresh(members, backfill=True) == ({}, {})
        assert store.load_backfill(self.runtime)[
            "parser_checked_at"
        ].item() == _day(1)
        lookup_started = dt.datetime.now(dt.UTC)
        assert self._refresh(members, backfill=True) == ({}, {})
        assert (
            store.load_backfill(self.runtime)["parser_checked_at"].item()
            >= lookup_started
        )
        assert self._checked() == [(2, 20, 10, True)]

    def test_reconstructs_disconnected_history_through_neutral_gap(
        self,
    ) -> None:
        """Drop the stale anchor when the newer parent disappeared."""
        self._refresh(
            _membership(10),
            [
                (20, _revision(10, 8, 10, "{{VG|class=B}}")),
                (20, _revision(8, 0, 15, "{{VG|class=Start}}")),
            ],
            observed_at=_day(5),
        )
        self._refresh(
            _membership(15),
            [(20, _revision(15, 14, 4, "{{VG|class=C}}"))],
        )

        def disappeared(
            _site: object,
            starts: dict[int, int],
            *,
            missing: set[int],
            **_options: object,
        ) -> tuple:
            """Confirm the pending parent is gone in the batch query.

            Returns:
                Empty evidence after a confirmed history change.
            """
            assert starts == {20: 14}
            missing.add(20)
            return ()

        with (
            patch.object(collector, "template_aliases", side_effect=_ALIASES),
            patch.object(
                collector,
                "read_talk_revision_batches",
                side_effect=disappeared,
            ),
        ):
            collector.refresh(
                self.site,
                _membership(15),
                runtime=self.runtime,
                observed_at=_NOW,
            )
        prior = store.load(self.runtime, 2)
        assert prior is not None
        assert prior.checked_head == 10
        assert self._refresh(
            _membership(15),
            [
                (20, _revision(10, 8, 10, "{{VG|class=B}}")),
                (20, _revision(8, 0, 15, "{{VG|class=Start}}")),
            ],
        ) == ({20: 14}, {20: None})
        updated = store.load(self.runtime, 2)
        assert updated is not None
        assert [(span.status, span.raw_class) for span in updated.spans] == [
            ("listed", "初"),
            ("gap", None),
            ("listed", "丙"),
        ]

    def test_talk_replacement_never_reuses_previous_talk_grades(self) -> None:
        """Keep an old complete result until its new talk is ready."""
        self._refresh(
            _membership(10),
            [(20, _revision(10, 0, 10, "{{VG|class=B}}"))],
            observed_at=_day(1),
        )
        prior = store.load(self.runtime, 2)
        assert prior is not None
        assert self._refresh(
            _membership(20, talk=30),
            [(30, _revision(20, 19, 4, "{{VG}}"))],
        ) == ({30: 20}, {30: None})
        assert store.load(self.runtime, 2) == prior
        self._refresh(
            _membership(20, talk=30),
            [(30, _revision(19, 0, 5, "Talk without a banner"))],
        )
        history = store.load(self.runtime, 2)
        assert history is not None
        assert history.talk_page_id == 30
        assert [(span.status, span.raw_class) for span in history.spans] == [
            ("not-listed", None),
            ("blank", None),
        ]

    def test_rebuild_marks_observed_automatic_grades(self) -> None:
        """Keep automatic observations distinct from exact changes."""
        members = _membership(10).with_columns(pl.lit("List").alias("grade"))
        self._refresh(
            members,
            [
                (20, _revision(10, 9, 4, "{{WPBS|1={{VG}}}}")),
                (20, _revision(9, 8, 5, "{{VG|class=low}}")),
                (20, _revision(8, 7, 6, "{{VG|class=substub}}")),
                (20, _revision(7, 0, 7, "{{VG|class=d}}")),
            ],
            backfill=True,
        )
        history = store.load(self.runtime, 2)
        assert history is not None
        assert [(span.status, span.raw_class) for span in history.spans] == [
            ("listed", "初"),
            ("listed", "小作品"),
            ("listed", "未评"),
            ("blank", None),
        ]
        archived = {}
        for days, talk, grade in (
            (3, 21, "丙"),
            (2, 20, "小作品"),
            (1, 20, "小作品"),
        ):
            captured = _day(days)
            archived[captured.date()] = Mock(
                manifest={"calculated_at": captured.isoformat()},
                tables={
                    "members": pl.DataFrame({
                        "page_id": [2],
                        "talk_page_id": [talk],
                        "talk_page_rev": [10],
                        "rev_id": [12],
                        "page_namespace": [0],
                        "page_is_redirect": [0],
                        "pa_class": [grade],
                    })
                },
            )
        with (
            patch.object(
                store.project_data,
                "snapshot_dates",
                return_value=list(archived),
            ),
            patch.object(
                store.project_data,
                "read_snapshot",
                side_effect=lambda _wiki, _project, day, **_: archived[day],
            ),
        ):
            trends = quality_details.assessment_trends(
                self.runtime,
                {2: history},
                members,
                observed_at=_NOW,
            )
        spans = trends[2]["spans"]
        assert [span["grade"] for span in spans] == [
            "Start",
            "Stub",
            "Unassessed",
            "Stub",
            "List",
        ]
        assert [
            (span["start"], span["end"])
            for span in spans
            if span.get("observation")
        ] == [
            (_day(2).isoformat(), _day(2).isoformat()),
            (_NOW.isoformat(), _NOW.isoformat()),
        ]

    def test_snapshot_selection_and_cursor_are_fair(self) -> None:
        """Resume after a departed cursor page and skip non-articles."""
        members = pl.concat([
            _membership(55, page=1),
            _membership(70, talk=30, page=3),
            _membership(99, talk=40, page=4).with_columns(
                pl.lit("消歧义").alias("pa_class"),
            ),
            _membership(100, talk=50, page=5).with_columns(
                pl.lit(1, dtype=pl.Int64).alias("page_is_redirect"),
            ),
        ]).rename({"talk_page_rev": "talk_page_latest"})
        store.write_cursor(self.runtime, 2)
        with (
            patch.object(collector, "_TALKS_PER_BATCH", 1),
            patch.object(collector, "_collect_group") as batches,
            patch.object(collector, "template_aliases", side_effect=_ALIASES),
        ):
            collector.refresh(
                self.site,
                members,
                runtime=self.runtime,
                observed_at=_NOW,
            )
        assert [
            call.args[1]["page_id"].item() for call in batches.call_args_list
        ] == [3, 1]

    def test_reader_rejects_corrupt_and_misidentified_history(self) -> None:
        """Reject invalid and mismatched completed metadata."""
        self._refresh(
            _membership(10),
            [(20, _revision(10, 0, 5, "{{VG|class=B}}"))],
        )
        path = store.path_for(self.runtime, 2)
        store.path_for(self.runtime, 3).write_bytes(path.read_bytes())
        with self.assertRaisesRegex(ValueError, "identity"):
            store.load(self.runtime, 3)
        path.write_text("{", encoding="utf-8")
        with self.assertRaises(ValueError):
            store.load(self.runtime, 2)

    def test_rotates_bounded_passes_across_grades(self) -> None:
        """Keep deferred work due and rotate past unfinished FA work."""
        members = pl.concat([
            _membership(55, page=1).with_columns(
                pl.lit("典范").alias("pa_class"),
            ),
            _membership(70, talk=30, page=2).with_columns(
                pl.lit("优良").alias("pa_class"),
            ),
            _membership(99, talk=40, page=3).with_columns(
                pl.lit("小作品").alias("pa_class"),
            ),
        ])
        expired = False
        reads = iter([
            ({20: 55}, [(20, _revision(55, 54, 1, "{{VG|class=FA}}"))], False),
            ({30: 70}, [], True),
            ({30: 70}, [(30, _revision(70, 0, 2, "{{VG|class=GA}}"))], True),
            ({40: 99}, [(40, _revision(99, 0, 3, "{{VG|class=Stub}}"))], True),
            ({20: 54}, [(20, _revision(54, 0, 4, "{{VG|class=C}}"))], True),
        ])

        def read_batch(
            _site: object,
            starts: dict[int, int],
            **_options: object,
        ) -> Iterator[list[tuple[int, HistoricalRevision]]]:
            """Check the selected talk and update the fixture's budget.

            Yields:
                The next group of exact revisions when a read completes.
            """
            nonlocal expired
            selection, revisions, expired = next(reads)
            assert starts == selection
            if revisions:
                yield revisions

        def refresh_pass() -> None:
            """Resume the next bounded maintenance window."""
            nonlocal expired
            expired = False
            collector.refresh(
                self.site,
                members,
                runtime=self.runtime,
                observed_at=_NOW,
                should_yield=lambda: expired,
            )

        with (
            patch.object(collector, "_TALKS_PER_BATCH", 1),
            patch.object(
                collector,
                "read_talk_revision_batches",
                side_effect=read_batch,
            ),
            patch.object(
                collector,
                "template_aliases",
                side_effect=_ALIASES * 4,
            ),
        ):
            refresh_pass()
            assert store.read_cursor(self.runtime) == 1
            partial = store.load_checkpoint(self.runtime, 1)
            assert partial is not None
            assert partial.next_revision == 54
            assert store.load(self.runtime, 1) is None
            assert store.load(self.runtime, 2) is None
            refresh_pass()
            assert store.read_cursor(self.runtime) == 2
            refresh_pass()
            assert store.read_cursor(self.runtime) == 3
            refresh_pass()

        assert store.read_cursor(self.runtime) == 1
        expected = {1: ["丙", "典范"], 2: ["优良"], 3: ["小作品"]}
        for page, grades in expected.items():
            history = store.load(self.runtime, page)
            assert history is not None
            assert [span.raw_class for span in history.spans] == grades
        assert store.load_checkpoint(self.runtime, 1) is None
