"""Verify Article Statistics coverage and maintenance backfill."""

# Coverage totals and revision IDs are fixture values.
# ruff: file-ignore[magic-value-comparison,private-member-access]

from __future__ import annotations

import datetime as dt
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, call, patch

import polars as pl

from data.articles import (
    assessment_history,
    current_authorship,
    quality_analysis,
    rating_history,
)
from runtime.backfills import article_statistics as statistics
from shared.support.files import atomic_json, read_json_object
from shared.toolforge.jobs import ARTICLE_ASSESSMENT_HISTORY, PROJECT_REFRESH
from shared.toolforge.state import article_data_cycle
from tasks.prose import contract as prose_contract

_NOW = dt.datetime(2026, 11, 25, 12, 20, tzinfo=dt.UTC)
_CYCLE = article_data_cycle(_NOW)
_PREVIOUS = _NOW - dt.timedelta(hours=1)
_LISTED = _NOW - dt.timedelta(days=365)
_PARSER = "a" * 64
_COMPLETE = {
    "prose_targets": 5,
    "prose_unchecked": 0,
    "strip_unchecked": 0,
    "unchecked": 0,
    "history_unchecked": 0,
    "editors_unchecked": 0,
}
_ALL_WORKERS = [
    call.collect("quality-analysis"),
    call.strips(),
    call.collect("quality-authorship"),
]


def _save_prose(runtime: Path) -> pl.DataFrame:
    """Checkpoint current prose counts and an unavailable body.

    Returns:
        The full current article cohort used by the other fixtures.
    """
    articles = pl.DataFrame(
        [
            {
                "page_id": page_id,
                "title": f"Game {page_id}",
                "grade": grade,
                "importance": "Low",
                "article_revision_id": 100 + page_id,
                "source_bytes": 50,
                "talk_page_id": 200 + page_id if has_talk else None,
                "talk_revision_id": 300 + page_id if has_talk else None,
                "observed_at": _NOW,
                "measurement_contract": prose_contract("zhwiki"),
            }
            for page_id, grade, has_talk in (
                (1, "B", True),
                (2, "B", True),
                (3, "B", True),
                (4, "C", True),
                (5, "Unassessed", False),
            )
        ],
        schema=quality_analysis.ARTICLE_SCHEMA,
    )
    previous = articles.filter(pl.col("page_id") == 2).with_columns(
        pl.lit(92, dtype=pl.Int64).alias("article_revision_id"),
        pl.lit(292, dtype=pl.Int64).alias("talk_revision_id"),
        pl.lit(_PREVIOUS).alias("observed_at"),
    )
    quality_analysis.checkpoint(
        runtime,
        members=previous,
        updates=previous.with_columns(
            pl.lit(15, dtype=pl.Int64).alias("prose_characters"),
            pl.lit(30, dtype=pl.Int64).alias("prose_bytes"),
            pl.lit(_PREVIOUS).alias("measured_at"),
            pl.lit(_PREVIOUS).alias("attempted_at"),
        ),
        observed_at=_PREVIOUS,
    )
    measured = pl.col("page_id").is_in([1, 4])
    quality_analysis.checkpoint(
        runtime,
        members=articles,
        updates=articles.filter(pl.col("page_id") != 2).with_columns(
            pl.when(measured).then(0).cast(pl.Int64).alias("prose_characters"),
            pl.when(measured).then(0).cast(pl.Int64).alias("prose_bytes"),
            pl.when(measured).then(pl.lit(_NOW)).alias("measured_at"),
            pl.lit(_NOW).alias("attempted_at"),
        ),
        observed_at=_NOW,
    )
    return articles


def _save_ratings(runtime: Path) -> None:
    """Save exact, stale, unavailable and unfinished rating scans."""
    ranges = pl.DataFrame(
        [
            {
                "page_id": page_id,
                "talk_page_id": 200 + page_id,
                "scanned_talk_rev_id": head,
                "class": grade,
                "parser_version": _PARSER,
                "title": f"Game {page_id}",
                "observed_at": _NOW,
                "attempted_at": _NOW,
                "banner_entry_talk_rev_id": 250
                if status == "proven"
                else None,
                "banner_entry_timestamp": _LISTED
                if status == "proven"
                else None,
                "banner_prior_talk_rev_id": 249
                if status == "proven"
                else None,
                "banner_transition_status": status,
                "reason": reason,
            }
            for page_id, head, grade, status, reason in (
                (1, 301, "乙", "proven", "contiguous_transition"),
                (2, 292, "乙", "proven", "contiguous_transition"),
                (3, 303, "乙", "unavailable", "history_gap"),
                (4, 304, "丙", "partial", "bounded_prefix"),
            )
        ],
        schema=rating_history.INFERENCE_SCHEMA,
    )
    rating_history.checkpoint(
        runtime,
        members=ranges.select(*rating_history.MEMBER_SCHEMA),
        update=ranges,
    )


def _save_authorship(runtime: Path, articles: pl.DataFrame) -> None:
    """Save current credit, attempts and one stale cutoff."""
    members = pl.DataFrame(
        [
            {
                "page_id": page_id,
                "revision_id": 50 + page_id,
                "title": f"Game {page_id}",
                "grade": "B",
                "observed_at": _NOW,
                "article_timestamp": _LISTED,
                "banner_contract": _PARSER,
                "talk_page_id": 200 + page_id,
                "talk_revision": head,
                "listing_talk_revision": 250,
                "listing_timestamp": _LISTED,
            }
            for page_id, head in ((1, 301), (2, 292))
        ],
        schema=current_authorship.MEMBER_SCHEMA,
    )
    evidence = pl.DataFrame(
        [
            {
                "page_id": page_id,
                "revision_id": revision_id,
                "contract": current_authorship.CONTRACT,
                "eligible_bytes": 10,
                "revision_timestamp": _LISTED,
                "fetched_at": _NOW,
                "contributors": [
                    {
                        "editor": "1",
                        "name": "Editor",
                        "tokens": 1,
                        "bytes": 10,
                        "characters": 5,
                        "prose_characters": 5,
                        "raw_bytes": 10,
                        "share": 1.0,
                    },
                ],
                "contribution_days": [
                    {
                        "editor": "1",
                        "day": _LISTED.date(),
                        "prose_characters": 5,
                        "raw_bytes": 10,
                    }
                ],
            }
            for page_id, revision_id in ((1, 101), (1, 51), (2, 92), (5, 105))
        ],
        schema=current_authorship.EVIDENCE_SCHEMA,
    )
    targets = articles.select(
        "page_id",
        pl.col("article_revision_id").alias("revision_id"),
        "title",
        "grade",
        "observed_at",
    )
    tables = current_authorship.checkpoint(
        runtime,
        members=members,
        targets=targets,
        evidence=evidence,
        attempts=targets.filter(pl.col("page_id").is_in([3, 4])).select(
            *current_authorship.KEY,
            pl.col("observed_at").alias("attempted_at"),
        ),
        editors=pl.DataFrame(
            [
                (1, 101, ["Editor"], [3]),
                (2, 92, ["Stale editor"], [1]),
                (5, 105, [], []),
            ],
            schema=current_authorship.EDITOR_SCHEMA,
            orient="row",
        ),
    )
    current_authorship.save_editor_attempts(
        runtime,
        pl.DataFrame(
            [(2, 102, _NOW, False), (3, 103, _NOW, True)],
            schema=current_authorship.EDITOR_ATTEMPT_SCHEMA,
            orient="row",
        ),
        targets=tables["targets"],
        editors=tables["editors"],
    )


class ArticleStatisticsCoverageTests(TestCase):
    """Keep coverage tied to the exact current revisions and grades."""

    @staticmethod
    def test_current_coverage_excludes_stale_evidence() -> None:
        """Keep unavailable data distinct from work still to do."""
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            articles = _save_prose(runtime)
            _save_ratings(runtime)
            _save_authorship(runtime, articles)
            assessment_history.save_backfill(
                runtime,
                pl.DataFrame(
                    [
                        (
                            1,
                            201,
                            301,
                            _PARSER,
                            True,
                            _NOW.replace(minute=2),
                            None,
                        ),
                        (2, 202, 292, _PARSER, True, _NOW, None),
                        (3, 203, 303, _PARSER, False, _NOW, None),
                        (4, 204, 304, _PARSER, True, _LISTED, None),
                    ],
                    schema=assessment_history.BACKFILL_SCHEMA,
                    orient="row",
                ),
            )
            with patch.object(
                statistics, "saved_parser_contract", return_value=_PARSER
            ) as parser:
                coverage, observed = statistics._backfill_coverage(runtime)
                parser.return_value = "b" * 64
                changed, _ = statistics._backfill_coverage(runtime)
                with patch.object(
                    statistics, "prose_contract", return_value="c" * 64
                ):
                    obsolete, _ = statistics._backfill_coverage(runtime)
        assert changed["strip_unchecked"] == 4
        assert changed["strip_charted"] == 0
        assert obsolete["prose_measured"] == 0
        assert obsolete["prose_unchecked"] == 5
        assert observed == _NOW
        assert coverage == {
            "targets": 5,
            "attributed": 2,
            "unchecked": 1,
            "editors_covered": 2,
            "editors_unavailable": 1,
            "editors_unchecked": 2,
            "prose_targets": 5,
            "prose_measured": 2,
            "prose_unchecked": 1,
            "history_targets": 5,
            "history_dated": 1,
            "history_unchecked": 2,
            "strip_targets": 4,
            "strip_charted": 2,
            "strip_unchecked": 1,
        }

    @staticmethod
    def test_regrading_keeps_current_attribution() -> None:
        """Keep the exact score after a change of grade."""
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            articles = _save_prose(runtime)
            _save_authorship(runtime, articles)
            tables = current_authorship.load(
                runtime, include_editor_attempts=True
            )
            changed = articles.filter(pl.col("page_id") == 1).with_columns(
                pl.lit("BL").alias("grade"),
            )
            coverage = statistics._contributor_coverage(tables, changed)
        assert coverage["targets"] == 1
        assert coverage["attributed"] == 1
        assert coverage["unchecked"] == 0
        assert coverage["editors_covered"] == 1


class ArticleStatisticsSliceTests(TestCase):
    """Resume fair maintenance work from bounded coverage receipts."""

    def setUp(self) -> None:
        """Use a real coverage file and controlled source workers."""
        self.runtime = Path(self.enterContext(TemporaryDirectory()))
        self.receipt = self.runtime / statistics._RECEIPT
        self.workers = Mock()
        self.coverage = self.enterContext(
            patch.object(statistics, "_backfill_coverage"),
        )
        self.ready = self.enterContext(
            patch.object(statistics, "completed", return_value=True),
        )
        self.source = self.enterContext(
            patch.object(statistics, "observed_at", return_value=_NOW),
        )
        self.fetch = self.enterContext(
            patch.object(
                statistics,
                "fetch_outcome",
                return_value="succeeded",
            ),
        )
        self.enabled = self.enterContext(
            patch.object(statistics, "enabled", return_value=True),
        )
        self.clock = Mock(UTC=dt.UTC)
        self.clock.datetime.now.return_value = _NOW
        self.enterContext(patch.object(statistics, "dt", self.clock))
        self.enterContext(
            patch.object(
                statistics,
                "collect_article_inputs",
                self.workers.collect,
            ),
        )
        self.enterContext(
            patch.object(
                statistics,
                "refresh_assessment_histories",
                self.workers.strips,
            ),
        )

    def _read(self) -> dict[str, object]:
        """Return the last atomically committed slice receipt."""
        return read_json_object(self.receipt, statistics._RECEIPT_BYTES)

    def _save(self, value: dict) -> None:
        """Seed a receipt from a previous invocation or generation."""
        atomic_json(self.receipt, value, max_bytes=statistics._RECEIPT_BYTES)

    def test_advances_one_pending_group_and_reuses_terminal_receipt(
        self,
    ) -> None:
        """Rotate work and resume from disk between worker calls."""
        self.coverage.side_effect = [
            ({**_COMPLETE, "prose_unchecked": 1}, _NOW),
            (
                {**_COMPLETE, "prose_unchecked": 1, "history_unchecked": 2},
                _NOW,
            ),
            (
                {**_COMPLETE, "prose_unchecked": 1, "strip_unchecked": 2},
                _NOW,
            ),
            ({**_COMPLETE, "strip_unchecked": 2}, _NOW),
            (_COMPLETE, _NOW),
        ]
        expected = [
            ("quality-analysis", "quality-authorship", False),
            ("quality-authorship", "quality-analysis", False),
            ("quality-analysis", ARTICLE_ASSESSMENT_HISTORY, False),
            (ARTICLE_ASSESSMENT_HISTORY, None, True),
        ]
        for group, next_group, done in expected:
            statistics.advance(self.runtime, _CYCLE)
            saved = self._read()
            assert saved["group"] == group
            assert saved["next_group"] == next_group
            assert saved["done"] is done
            assert saved["cohort_observed_at"] == _NOW.isoformat()
            assert saved["cycle"] == _CYCLE.isoformat()
            assert saved["measurement_contract"] == prose_contract("zhwiki")
        assert statistics.backfill_complete(self.runtime, _CYCLE)
        statistics.advance(self.runtime, _CYCLE)
        assert self.workers.mock_calls == [
            call.collect("quality-analysis"),
            call.collect("quality-authorship"),
            call.collect("quality-analysis"),
            call.strips(),
        ]
        assert self.coverage.call_count == len(expected) + 1

    def test_unchanged_history_needs_no_collection_in_later_cycles(
        self,
    ) -> None:
        """Read coverage once per new cohort and reuse the result."""
        self.coverage.return_value = (_COMPLETE, _NOW)
        statistics.advance(self.runtime, _CYCLE)
        assert statistics.backfill_complete(self.runtime, _CYCLE)
        statistics.advance(self.runtime, _CYCLE)
        self.coverage.assert_called_once_with(self.runtime)
        following = _CYCLE + dt.timedelta(minutes=15)
        observation = following + dt.timedelta(seconds=2)
        self.source.return_value = observation
        self.clock.datetime.now.return_value = observation
        self.coverage.return_value = (_COMPLETE, observation)
        assert not statistics.backfill_complete(self.runtime, following)
        statistics.advance(self.runtime, following)
        statistics.advance(self.runtime, following)
        assert statistics.backfill_complete(self.runtime, following)
        assert not self.workers.mock_calls
        assert self.coverage.call_count == 2
        assert self._read()["cohort_observed_at"] == observation.isoformat()

    def test_later_cycle_advances_only_changed_group(self) -> None:
        """Previous completion cannot mask new contributor targets."""
        self.coverage.side_effect = [
            (_COMPLETE, _NOW),
            ({**_COMPLETE, "unchecked": 1}, _NOW + dt.timedelta(minutes=15)),
            (_COMPLETE, _NOW + dt.timedelta(minutes=15)),
        ]
        statistics.advance(self.runtime, _CYCLE)
        following = _CYCLE + dt.timedelta(minutes=15)
        self.clock.datetime.now.return_value = _NOW + dt.timedelta(minutes=15)
        self.source.return_value = _NOW + dt.timedelta(minutes=15)
        statistics.advance(self.runtime, following)
        assert statistics.backfill_complete(self.runtime, following)
        assert self.workers.mock_calls == [call.collect("quality-authorship")]

    def test_stale_cohort_rotates_without_certifying_completion(self) -> None:
        """Keep making progress when saved coverage lags a cycle."""
        self.coverage.return_value = (_COMPLETE, _PREVIOUS)
        for _worker in _ALL_WORKERS:
            statistics.advance(self.runtime, _CYCLE)
            assert not statistics.backfill_complete(self.runtime, _CYCLE)
        assert self.workers.mock_calls == _ALL_WORKERS
        assert self._read()["next_group"] == "quality-analysis"

    def test_completion_is_bound_to_the_exact_source(self) -> None:
        """Reject a different SQL completion even in the same slot."""
        self.source.return_value = None
        statistics.advance(self.runtime, _CYCLE)
        self.coverage.assert_not_called()
        assert not self.receipt.exists()
        self.source.return_value = _NOW
        self.coverage.return_value = (_COMPLETE, _NOW)
        statistics.advance(self.runtime, _CYCLE)
        assert statistics.backfill_complete(self.runtime, _CYCLE)
        self.source.return_value = _NOW - dt.timedelta(seconds=1)
        assert not statistics.backfill_complete(self.runtime, _CYCLE)
        statistics.advance(self.runtime, _CYCLE)
        assert not self._read()["done"]

    def test_corrupted_receipt_recovers_from_saved_evidence(self) -> None:
        """Recover counts without launching any history workers."""
        self._save(_COMPLETE)
        self.receipt.write_text("{", encoding="utf-8")
        self.coverage.return_value = (_COMPLETE, _NOW)
        statistics.advance(self.runtime, _CYCLE)
        assert statistics.backfill_complete(self.runtime, _CYCLE)
        assert not self.workers.mock_calls

    def test_waits_for_current_cycle_and_committed_foreground_inputs(
        self,
    ) -> None:
        """Defer for paused, late, and unready work."""
        statistics.advance(self.runtime, _CYCLE - dt.timedelta(minutes=15))
        for minute in (0, 1, 58, 59):
            self.clock.datetime.now.return_value = _NOW.replace(minute=minute)
            statistics.advance(self.runtime, _CYCLE)
        self.clock.datetime.now.return_value = _NOW
        self.enabled.return_value = False
        statistics.advance(self.runtime, _CYCLE)
        self.enabled.return_value = True
        self.ready.return_value = False
        statistics.advance(self.runtime, _CYCLE)
        self.ready.return_value = True
        self.fetch.return_value = "running"
        statistics.advance(self.runtime, _CYCLE)
        assert not self.workers.mock_calls
        self.coverage.assert_not_called()
        assert not self.receipt.exists()
        self.ready.assert_called_with(
            self.runtime,
            f"fetch-{PROJECT_REFRESH}",
            _CYCLE,
        )
        self.fetch.assert_called_once_with(self.runtime, _CYCLE)

    def test_crossing_cycle_only_checkpoints_progress(self) -> None:
        """Avoid completing from inputs that expire during a slice."""
        self.clock.datetime.now.side_effect = [
            _NOW,
            _NOW + dt.timedelta(minutes=15),
        ]
        self.coverage.side_effect = [
            ({**_COMPLETE, "prose_unchecked": 1}, _NOW),
            (_COMPLETE, _NOW),
        ]
        self.fetch.return_value = "failed"
        statistics.advance(self.runtime, _CYCLE)
        self.workers.collect.assert_called_once_with("quality-analysis")
        assert self._read()["group"] == "quality-analysis"
        assert not statistics.backfill_complete(self.runtime, _CYCLE)

    def test_failed_worker_preserves_rotation_and_retries(self) -> None:
        """Let later streams progress even when one worker fails."""
        self.workers.collect.side_effect = OSError("source unavailable")
        self.coverage.return_value = (
            {
                **_COMPLETE,
                "prose_unchecked": 1,
                "strip_unchecked": 1,
                "unchecked": 1,
            },
            _NOW,
        )
        with self.assertLogs(statistics.__name__, level="ERROR"):
            statistics.advance(self.runtime, _CYCLE)
        assert self._read()["next_group"] == ARTICLE_ASSESSMENT_HISTORY
        statistics.advance(self.runtime, _CYCLE)
        assert self.workers.mock_calls == [
            call.collect("quality-analysis"),
            call.strips(),
        ]
        assert self._read()["next_group"] == "quality-authorship"
        self.workers.collect.side_effect = None
        statistics.advance(self.runtime, _CYCLE)
        self.workers.collect.assert_called_with("quality-authorship")
        assert self._read()["next_group"] == "quality-analysis"

    def test_missing_cohort_identity_is_remeasured(self) -> None:
        """Remeasure coverage when a receipt lacks its source clock."""
        self._save({
            **_COMPLETE,
            "done": True,
            "observed_at": _NOW.isoformat(),
        })
        assert not statistics.backfill_complete(self.runtime, _CYCLE)
        self.coverage.return_value = (_COMPLETE, _NOW)
        statistics.advance(self.runtime, _CYCLE)
        assert statistics.backfill_complete(self.runtime, _CYCLE)
        assert not self.workers.mock_calls
        self.coverage.assert_called_once_with(self.runtime)

    def test_completion_requires_a_nonempty_cohort_and_integer_zeroes(
        self,
    ) -> None:
        """Verify source and completion clocks and typed counts."""
        complete = {
            **_COMPLETE,
            "done": True,
            "cycle": _CYCLE.isoformat(),
            "observed_at": _NOW.isoformat(),
            "cohort_observed_at": _NOW.isoformat(),
            "measurement_contract": prose_contract("zhwiki"),
        }
        self._save(complete)
        assert statistics.backfill_complete(self.runtime, _CYCLE)
        invalid = (
            {"done": False},
            {"prose_targets": 0},
            {"prose_targets": True},
            {"strip_unchecked": False},
            {"prose_unchecked": 0.0},
            {"unchecked": 1},
            {"history_unchecked": None},
            {"editors_unchecked": 1},
            {"observed_at": "invalid"},
            {"measurement_contract": "earlier-parser"},
            {"cycle": _PREVIOUS.isoformat()},
            {
                "cohort_observed_at": (
                    _NOW - dt.timedelta(minutes=15)
                ).isoformat()
            },
            {
                "cohort_observed_at": _PREVIOUS.isoformat(),
                "cycle": _CYCLE.isoformat(),
            },
        )
        for overrides in invalid:
            with self.subTest(overrides=overrides):
                self._save({**complete, **overrides})
                assert not statistics.backfill_complete(self.runtime, _CYCLE)
