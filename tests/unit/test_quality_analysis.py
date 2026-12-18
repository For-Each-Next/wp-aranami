"""Verify quality cohorts, retained measurements and provenance."""

# Keep source IDs and summary coverage explicit.
# ruff: file-ignore[magic-value-comparison,private-member-access,pytest-unittest-raises-assertion]

from __future__ import annotations

import datetime as dt
import hashlib
import subprocess  # ruff: ignore[suspicious-subprocess-import] - Static interpreter probe.
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import polars as pl
from wiki_fixtures import OfflineSite

from data import revision_invalidations
from data.articles import (
    history_store,
    prose_measurements,
    quality_analysis as store,
)
from data.reports import ReportResult, ReportStore
from data.revisions import RevisionStore
from shared.sources.revisions import RevisionContent
from tasks.articles import quality_analysis as collector
from tasks.zhwiki.article_history import extract_events

_NOW = dt.datetime(2026, 11, 13, 12, tzinfo=dt.UTC)
_DAY = dt.date(2020, 1, 2)


def _membership() -> pl.DataFrame:
    """Prepare one quality article and one Bplus project member.

    Returns:
        Shared current replica-shaped identities without source bodies.
    """
    return pl.DataFrame([
        {
            "page_id": identifier,
            "full_title": f"Game {identifier}",
            "page_namespace": 0,
            "page_is_redirect": 0,
            "page_revision": identifier + 100,
            "page_deleted": 0,
            "talk_deleted": 0,
            "page_length": 1000,
            "talk_page_id": identifier + 200,
            "talk_revision": identifier + 300,
            "pa_class": grade,
            "pa_importance": importance,
        }
        for identifier, grade, importance in (
            (1, "典范", "高"),
            (2, "乙上", None),
        )
    ])


def _history() -> pl.DataFrame:
    """Prepare exact source heads with dated successful quality events.

    Returns:
        Current talk snapshots including first-class Bplus history.
    """
    return pl.DataFrame(
        [
            {
                "page_id": identifier,
                "title": f"Game {identifier}",
                "talk_page_id": identifier + 200,
                "revision_id": identifier + 300,
                "contract": "fixture",
                "observed_at": _NOW,
                "events": [
                    {
                        "kind": "quality",
                        "date": _DAY,
                        "grade": grade,
                        "action": "added",
                        "parameter": "action1",
                        "oldid": 50,
                        "nominator": None,
                        "main_author": None,
                        "nomination_link": None,
                        "contributors": None,
                        "action_type": None,
                        "question": None,
                    },
                ],
            }
            for identifier, grade in ((1, "FA"), (2, "Bplus"))
        ],
        schema=history_store.SCHEMA,
    )


def _members() -> pl.DataFrame:
    """Prepare current articles without fetching visible text.

    Returns:
        Complete typed quality cohort with pending measurements.
    """
    return collector.prepare_membership(_membership(), _history(), _NOW)


def _measured(frame: pl.DataFrame, characters: int = 100) -> pl.DataFrame:
    """Attach known metrics to the supplied exact revision rows.

    Returns:
        A bounded update with independently observed measurement time.
    """
    return frame.with_columns(
        pl.lit(characters).alias("prose_characters"),
        pl.lit(400).alias("prose_bytes"),
        pl.lit(_NOW).alias("measured_at"),
        pl.lit(_NOW).alias("attempted_at"),
    ).cast(store.ARTICLE_SCHEMA)


def _body(page: int, revision: int, text: str) -> RevisionContent:
    """Construct an exact visible article body for an offline fixture.

    Returns:
        Verified source fields with the actual wikitext digest.
    """
    digest = hashlib.sha1(text.encode(), usedforsecurity=False).hexdigest()
    return RevisionContent(page, f"Game {page}", revision, _NOW, digest, text)


class QualityVisibilityTests(TestCase):
    """Use exact source restrictions to remove affected measurements."""

    @staticmethod
    def test_uses_authoritative_visibility_without_queries() -> None:
        """Withhold missing or hidden text using the base flags."""
        members = _membership().with_columns(
            pl.Series("page_deleted", [4, None], dtype=pl.Int64),
            pl.Series("talk_deleted", [1, 0], dtype=pl.Int64),
        )
        with (
            patch(
                "shared.sources.quarry.revisions.revision_text_visibility",
                side_effect=AssertionError,
            ),
            patch.object(
                collector.prose,
                "read_revision_contents",
                side_effect=AssertionError,
            ),
        ):
            visibility = collector.observe_heads(OfflineSite("zh"), members)
            assert set(visibility.unavailable.rows()) == {(201, 301), (2, 102)}
            assert visibility.public.rows() == [(1, 101)]

    @staticmethod
    def test_invalidation_drops_only_matching_evidence() -> None:
        """Clear one article and a changed historical cutoff."""
        members = _members()
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            store.checkpoint(
                runtime,
                members=members,
                updates=_measured(members),
                observed_at=_NOW,
            )
            store.invalidate_history(runtime, {2}, restricted={101: 1})
            clock, current = store.load_cohort(runtime)
            assert clock == _NOW
            assert current["listed_oldid"].to_list() == [50, None]
            assert current["prose_characters"].to_list() == [None, 100]
            store.invalidate_history(runtime, set(), restricted={301: 201})
            assert store.load_articles(runtime)["listed_date"].to_list() == [
                None,
                _DAY,
            ]

    @staticmethod
    def test_same_head_restrictions_drop_only_matching_metrics() -> None:
        """Clear hidden prose and an unrelated talk's listing facts."""
        members = _members()
        restricted = pl.DataFrame({
            "page_id": [1, 202],
            "revision_id": [101, 302],
        })
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            store.checkpoint(runtime, members=members, observed_at=_NOW)
            previous = store.checkpoint(
                runtime,
                updates=_measured(members),
                observed_at=_NOW,
            )
            assert previous["prose_characters"].to_list() == [100, 100]
            updated = store.checkpoint(
                runtime,
                members=members,
                observed_at=_NOW,
                unavailable_revisions=restricted,
            ).sort("page_id")
            report = ReportStore(runtime / "data/parsed")
            assert report.read(store._KEY, previous=True) is None
        assert updated["prose_characters"].to_list() == [None, 100]
        assert updated["source_bytes"].to_list() == [None, 1000]
        assert updated["listed_date"].to_list() == [_DAY, None]


class QualityAnalysisStoreTests(TestCase):
    """Keep saved readers and selected generations reproducible."""

    @staticmethod
    def test_missing_reads_never_create_runtime_files() -> None:
        """Expose first-use absence without writing runtime files."""
        with TemporaryDirectory() as directory:
            root = Path(directory)
            clock, articles = store.load_cohort(root)
            assert clock is None
            assert articles.is_empty()
            assert store.quality_analysis_identity(root) == (None,)
            assert list(root.iterdir()) == []

    @staticmethod
    def test_exact_revision_and_policy_control_metric_reuse() -> None:
        """Reuse exact revisions with matching extraction rules."""
        with TemporaryDirectory() as directory:
            root = Path(directory)
            members = _members()
            store.checkpoint(root, members=members, observed_at=_NOW)
            store.checkpoint(
                root,
                updates=_measured(members),
                observed_at=_NOW,
            )
            revised = members.with_columns(pl.lit("Renamed").alias("title"))
            result = store.checkpoint(root, members=revised, observed_at=_NOW)
            assert result["prose_characters"].to_list() == [100, 100]
            revised = revised.with_columns(
                (pl.col("article_revision_id") + 1).alias(
                    "article_revision_id",
                ),
            )
            result = store.checkpoint(root, members=revised, observed_at=_NOW)
            assert result["prose_characters"].null_count() == 2
            store.checkpoint(root, updates=_measured(result), observed_at=_NOW)
            revised = revised.with_columns(
                pl.lit("different-prose-contract").alias(
                    "measurement_contract",
                ),
            )
            result = store.checkpoint(root, members=revised, observed_at=_NOW)
            assert result["prose_characters"].null_count() == 2
            with TestCase().assertRaises(ValueError):
                store.checkpoint(
                    root,
                    updates=_measured(members),
                    observed_at=_NOW,
                )

    @staticmethod
    def test_quantiles_use_linear_intervals_and_skip_unknowns() -> None:
        """Keep the chart's common summary expressions exact."""
        lengths = pl.DataFrame({"units": [100, 300, None]})
        row = lengths.select(*store.length_quantiles("units", "median")).row(
            0, named=True
        )
        assert row["median"] == 200
        assert row["central_68_low"] == 132
        assert row["central_68_high"] == 268

    @staticmethod
    def test_corrupt_cohort_is_rejected_instead_of_becoming_empty() -> None:
        """Reject invalid schemas despite valid storage hashes."""
        with TemporaryDirectory() as directory:
            root = Path(directory)
            tables = {"articles": _members().drop("article_revision_id")}
            ReportStore(root / "data/parsed").write(
                store._KEY,
                ReportResult(family="quality-analysis", tables=tables),
                "",
                run_id="a" * 32,
                started_at=_NOW,
                target={"site": "zhwiki", "title": "fixture"},
            )
            with TestCase().assertRaises(ValueError):
                store.load_cohort(root)
            with TestCase().assertLogs(store.__name__, level="WARNING"):
                store.checkpoint(root, members=_members(), observed_at=_NOW)
            assert store.load_cohort(root)[0] == _NOW

    @staticmethod
    def test_concurrent_restriction_blocks_old_measurements() -> None:
        """A delayed processor cannot restore withdrawn observations."""
        with TemporaryDirectory() as directory:
            root = Path(directory)
            members = _members()
            epoch = revision_invalidations.restriction_identity(root)
            store.checkpoint(root, members=members, observed_at=_NOW)
            revision_invalidations.notify(root)
            current = store.checkpoint(
                root,
                updates=_measured(members),
                observed_at=_NOW,
                epoch=epoch,
            )
            assert current["measured_at"].null_count() == current.height
            assert prose_measurements.matching(root, members).is_empty()

    @staticmethod
    def test_late_metric_update_preserves_newer_cohort_clock() -> None:
        """Keep the newer cohort clock through older worker updates."""
        with TemporaryDirectory() as directory:
            root = Path(directory)
            members = _members()
            newer = _NOW + dt.timedelta(hours=1)
            store.checkpoint(
                root,
                members=members.with_columns(
                    pl.lit(newer).alias("observed_at"),
                ),
                observed_at=newer,
            )
            store.checkpoint(
                root,
                updates=_measured(members),
                observed_at=_NOW,
            )
            clock, current = store.load_cohort(root)
            assert clock == newer
            assert current["prose_characters"].null_count() == current.height
            assert prose_measurements.matching(root, members).is_empty()


class QualityAnalysisCollectionTests(TestCase):
    """Reuse saved talk evidence while acquiring changed bodies."""

    @staticmethod
    def test_collection_lease_defers_rivals_and_releases_after_finish() -> (
        None
    ):
        """Defer rivals while permitting independent checkpoints."""
        pages = [_body(i, i + 100, "正文文字") for i in (1, 2)]
        with (
            TemporaryDirectory() as directory,
            patch.object(
                collector.history_store,
                "load",
                return_value=_history(),
            ) as history,
            patch.object(
                collector.prose,
                "read_revision_contents",
                return_value={page.revision_id: page for page in pages},
            ) as read,
            patch.object(
                collector.prose, "extract_prose", return_value="正文文字"
            ),
            patch.object(
                collector.prose, "count_chinese_units", return_value=2
            ),
        ):
            root = Path(directory)
            with store.collection_lease(root) as acquired:
                assert acquired
                store.checkpoint(root, members=_members(), observed_at=_NOW)
                collector.refresh_quality_analysis(
                    OfflineSite("zh", "wikipedia"),
                    _membership(),
                    runtime=root,
                    observed_at=_NOW,
                )
                read.assert_not_called()
                history.assert_not_called()
                with store.collection_lease(root) as rival:
                    assert not rival
            collector.refresh_quality_analysis(
                OfflineSite("zh", "wikipedia"),
                _membership(),
                runtime=root,
                observed_at=_NOW,
            )
            read.assert_called_once()
            assert (
                store.load_articles(root)["prose_characters"].null_count() == 0
            )

    @staticmethod
    def test_collection_lease_is_nonblocking_across_processes() -> None:
        """Release the OS lease when its owner finishes."""
        script = (
            "import fcntl, os, sys\n"
            "fd = os.open(sys.argv[1], os.O_RDWR | os.O_NOFOLLOW)\n"
            "try: fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
            "except BlockingIOError: sys.exit(23)\n"
        )
        with TemporaryDirectory() as directory:
            root = Path(directory)
            command = [
                sys.executable,
                "-B",
                "-c",
                script,
                str(root / "state/quality-analysis-collection.lock"),
            ]
            with store.collection_lease(root) as acquired:
                assert acquired
                result = subprocess.run(command, check=False, timeout=10)  # ruff: ignore[subprocess-without-shell-equals-true] - Static local interpreter and probe.
                assert result.returncode == 23
            result = subprocess.run(command, check=False, timeout=10)  # ruff: ignore[subprocess-without-shell-equals-true] - Static local interpreter and probe.
            assert result.returncode == 0

    @staticmethod
    def test_chart_and_cohort_reuse_the_same_prose() -> None:
        """Use a timeline fact even before the first cohort is built."""
        site = OfflineSite("zh")
        sample = _membership().head(1)
        with (
            TemporaryDirectory() as directory,
            patch.object(
                collector.history_store, "load", return_value=_history()
            ),
            patch.object(
                collector.prose,
                "read_revision_contents",
                return_value={101: _body(1, 101, "正文文字")},
            ) as read,
            patch.object(
                collector.prose, "measure", wraps=collector.prose.measure
            ) as measure,
        ):
            runtime = Path(directory)
            counts = collector.prose.measure_batch(
                site,
                runtime,
                sample.select(
                    "page_id",
                    pl.col("page_revision").alias("revision_id"),
                    pl.lit(value=False).alias("list_prose"),
                ),
                stopped=lambda: False,
            )
            collector.refresh_quality_analysis(
                site, sample, runtime=runtime, observed_at=_NOW
            )
            clock, rows = store.load_cohort(runtime)
            assert clock == _NOW
            assert (
                counts["count"].item() == rows["prose_characters"].item() == 4
            )
            read.assert_called_once()
            measure.assert_called_once()

    @staticmethod
    def test_unchanged_and_talk_only_edits_avoid_article_reads() -> None:
        """Reuse saved prose and keep the same generation selected."""
        site = OfflineSite("zh", "wikipedia")
        pages = [_body(i, i + 100, "正文文字") for i in (1, 2)]
        with (
            TemporaryDirectory() as directory,
            patch.object(
                collector.history_store,
                "load",
                return_value=_history(),
            ),
            patch.object(
                collector.prose,
                "read_revision_contents",
                return_value={page.revision_id: page for page in pages},
            ) as read,
            patch.object(
                collector.prose,
                "extract_prose",
                return_value="正文文字",
            ) as parse,
            patch.object(
                collector.prose, "count_chinese_units", return_value=2
            ),
        ):
            root = Path(directory)
            collector.refresh_quality_analysis(
                site,
                _membership(),
                runtime=root,
                observed_at=_NOW,
            )
            identity = store.quality_analysis_identity(root)
            collector.refresh_quality_analysis(
                site,
                _membership(),
                runtime=root,
                observed_at=_NOW,
            )
            assert store.quality_analysis_identity(root) == identity
            changed = _membership().with_columns(
                (pl.col("talk_revision") + 1).alias("talk_revision"),
            )
            collector.refresh_quality_analysis(
                site,
                changed,
                runtime=root,
                observed_at=_NOW + dt.timedelta(minutes=1),
            )
            read.assert_called_once()
            assert parse.call_count == 2
            assert store.quality_analysis_identity(root) != identity
            report = store.load_articles(root)
            assert (
                store.load_articles(root)["prose_characters"].null_count() == 0
            )
            assert report["listed_date"].count() == 0

    @staticmethod
    def test_stale_cohort_does_not_measure_the_newer_generation() -> None:
        """Keep later observations and skip older-worker requests."""
        newer = _NOW + dt.timedelta(minutes=1)
        with (
            TemporaryDirectory() as directory,
            patch.object(
                collector.history_store, "load", return_value=_history()
            ),
            patch.object(collector.prose, "read_revision_contents") as read,
        ):
            runtime = Path(directory)
            store.checkpoint(
                runtime,
                members=_members().with_columns(
                    pl.lit(newer).alias("observed_at")
                ),
                observed_at=newer,
            )
            identity = store.quality_analysis_identity(runtime)
            collector.refresh_quality_analysis(
                OfflineSite("zh"),
                _membership(),
                runtime=runtime,
                observed_at=_NOW,
            )
            read.assert_not_called()
            assert store.quality_analysis_identity(runtime) == identity

    @staticmethod
    def test_returning_measurements_preserve_zero_and_restrictions() -> None:
        """Reuse only exact public revision and parser identities."""
        site = OfflineSite("zh")
        members = _members().sort("page_id")
        measured = _measured(members).with_columns(
            pl.Series("prose_characters", [0, 7], dtype=pl.Int64),
            pl.Series("prose_bytes", [0, 21], dtype=pl.Int64),
            pl.Series("source_bytes", [0, 21], dtype=pl.Int64),
        )
        keys = members.select("page_id", "article_revision_id")
        distinct_policy = measured.with_columns(
            pl.lit("different-policy").alias("measurement_contract"),
        )
        hidden = keys.tail(1).rename({"article_revision_id": "revision_id"})
        returned = _NOW + dt.timedelta(minutes=2)
        with (
            TemporaryDirectory() as directory,
            patch.object(
                collector.history_store, "load", return_value=_history()
            ),
            patch.object(collector.prose, "read_revision_contents") as read,
            patch.object(collector.prose, "extract_prose") as parse,
            patch.object(RevisionStore, "verified_text") as raw,
        ):
            runtime = Path(directory)
            store.checkpoint(runtime, members=members, observed_at=_NOW)
            store.checkpoint(runtime, updates=measured, observed_at=_NOW)
            advanced = _NOW + dt.timedelta(minutes=1)
            store.checkpoint(
                runtime,
                members=members.head(0),
                observed_at=advanced,
            )
            assert prose_measurements.matching(
                runtime, distinct_policy
            ).is_empty()
            collector.refresh_quality_analysis(
                site,
                _membership(),
                runtime=runtime,
                observed_at=returned,
                visibility=collector.HeadVisibility(keys.head(1), hidden),
            )
            read.assert_not_called()
            parse.assert_not_called()
            raw.assert_not_called()
            current = store.load_articles(runtime).sort("page_id")
            assert current["prose_characters"].to_list() == [0, None]
            assert current["measured_at"].to_list() == [_NOW, None]
            assert prose_measurements.matching(runtime, members)[
                "page_id"
            ].to_list() == [1]

    @staticmethod
    def test_retained_and_missing_bodies_need_one_request() -> None:
        """Download only the missing revision."""
        site = OfflineSite("zh")
        membership = _membership()
        text = "PlayStation 5"
        digest = hashlib.sha1(text.encode(), usedforsecurity=False).hexdigest()
        stored = RevisionContent(1, "Game 1", 101, _NOW, digest, text)
        fallback = RevisionContent(2, "Game 2", 102, _NOW, digest, text)
        with (
            TemporaryDirectory() as directory,
            patch.object(
                collector.history_store, "load", return_value=_history()
            ),
            patch.object(
                collector.prose,
                "read_revision_contents",
                return_value={102: fallback},
            ) as read,
        ):
            runtime = Path(directory)
            RevisionStore.for_wiki(runtime, "zhwiki").put_content(
                stored.store_fields()
            )
            visibility = collector.observe_heads(site, membership)
            collector.refresh_quality_analysis(
                site,
                membership,
                runtime=runtime,
                observed_at=_NOW,
                visibility=visibility,
            )
            read.assert_called_once()
            assert list(read.call_args.args[1]) == [102]
            assert store.load_articles(runtime)[
                "prose_characters"
            ].to_list() == [4, 4]

    @staticmethod
    def test_failed_and_ahead_sources_remain_unknown_with_fair_retries() -> (
        None
    ):
        """Rotate pending sources and keep absent bodies unknown."""
        site = OfflineSite("zh", "wikipedia")
        ahead = Mock(page_id=1, revision_id=999, text="updated")
        with (
            TemporaryDirectory() as directory,
            patch.object(
                collector.history_store,
                "load",
                return_value=_history(),
            ),
            patch.object(
                collector.prose,
                "read_revision_contents",
                side_effect=[{101: ahead}, {}],
            ) as read,
        ):
            root = Path(directory)
            for _ in range(2):
                collector.refresh_quality_analysis(
                    site,
                    _membership(),
                    runtime=root,
                    observed_at=_NOW,
                    max_pages=1,
                )
            assert [call.args[1] for call in read.call_args_list] == [
                [101],
                [102],
            ]
            report = store.load_articles(root)
            assert report["prose_characters"].count() == 0

    @staticmethod
    def test_latest_action_order_and_exact_talk_head_select_dates() -> None:
        """Select listing dates by current-grade action order."""
        history = _history()
        row = history.row(0, named=True)
        event = row["events"][0]
        row["events"] = [
            {**event, "parameter": "action2", "date": dt.date(2024, 1, 1)},
            {**event, "parameter": "action7", "date": _DAY},
        ]
        history = pl.DataFrame([row], schema=history_store.SCHEMA)
        members = collector.prepare_membership(_membership(), history, _NOW)
        assert members["listed_date"].to_list() == [_DAY, None]
        row["events"].append({
            **event,
            "parameter": "action8",
            "action": "removed",
        })
        history = pl.DataFrame([row], schema=history_store.SCHEMA)
        members = collector.prepare_membership(_membership(), history, _NOW)
        assert members["listed_date"].null_count() == 2

    @staticmethod
    def test_nonquality_redirects_and_departed_members_leave_the_cohort() -> (
        None
    ):
        """Include Bplus and B while excluding current redirects."""
        membership = _membership()
        extra = membership.head(1).with_columns(
            pl.lit(3, dtype=pl.Int64).alias("page_id"),
            pl.lit("乙").alias("pa_class"),
        )
        membership = pl.concat([membership, extra]).with_columns(
            pl
            .when(pl.col("page_id") == 1)
            .then(1)
            .otherwise(0)
            .alias("page_is_redirect"),
        )
        members = collector.prepare_membership(membership, _history(), _NOW)
        assert members["page_id"].to_list() == [2, 3]
        assert members["grade"].to_list() == ["Bplus", "B"]

    @staticmethod
    def test_no_admitted_work_still_saves_full_nullable_membership() -> None:
        """Retain coverage when foreground work stops acquisition."""
        with (
            TemporaryDirectory() as directory,
            patch.object(
                collector.history_store,
                "load",
                return_value=_history(),
            ),
            patch.object(collector.prose, "read_revision_contents") as read,
        ):
            root = Path(directory)
            collector.refresh_quality_analysis(
                OfflineSite("zh", "wikipedia"),
                _membership(),
                runtime=root,
                observed_at=_NOW,
                should_yield=lambda: True,
            )
            read.assert_not_called()
            assert store.load_articles(root).height == 2

    @staticmethod
    def test_first_measurement_continues_across_api_batches() -> None:
        """Checkpoint completed rows when the time window expires."""
        site = OfflineSite("zh", "wikipedia")
        batch_size = collector._BATCH_SIZE
        total = batch_size + 4
        first_pass = batch_size + 1
        template = _membership().row(0, named=True)
        members = pl.DataFrame([
            {
                **template,
                "page_id": page,
                "full_title": f"Game {page}",
                "page_revision": page + 100,
                "talk_page_id": page + 200,
                "talk_revision": page + 300,
            }
            for page in range(1, total + 1)
        ])
        pages = {
            page + 100: _body(page, page + 100, "正文。")
            for page in range(1, total + 1)
        }
        with (
            TemporaryDirectory() as directory,
            patch.object(
                collector.history_store, "load", return_value=_history()
            ),
            patch.object(
                collector.prose,
                "read_revision_contents",
                side_effect=lambda _site, revisions, **_kwargs: {
                    revision: pages[revision] for revision in revisions
                },
            ) as read,
            patch.object(
                collector.prose, "measure", wraps=collector.prose.measure
            ) as measure,
            patch.object(
                collector,
                "monotonic",
                side_effect=lambda: float(measure.call_count >= first_pass),
            ) as clock,
        ):
            runtime = Path(directory)
            collector.refresh_quality_analysis(
                site,
                members,
                runtime=runtime,
                observed_at=_NOW,
                time_budget=1,
            )
            assert (
                store.load_articles(runtime)["prose_characters"].count()
                == first_pass
            )
            clock.side_effect = None
            clock.return_value = 0
            collector.refresh_quality_analysis(
                site,
                members,
                runtime=runtime,
                observed_at=_NOW,
                time_budget=1,
            )
            assert (
                store.load_articles(runtime)["prose_characters"].count()
                == total
            )
        assert [entry.args[1] for entry in read.call_args_list] == [
            list(range(101, 101 + batch_size)),
            list(range(101 + batch_size, 101 + total)),
            list(range(101 + first_pass, 101 + total)),
        ]

    def test_batch_outage_keeps_prose_requests_pending(self) -> None:
        """Require a source response before recording an attempt."""
        site = OfflineSite("zh", "wikipedia")
        membership = _membership()
        with (
            TemporaryDirectory() as directory,
            patch.object(
                collector.history_store,
                "load",
                return_value=_history(),
            ),
            patch.object(
                collector.prose,
                "read_revision_contents",
                side_effect=[
                    TimeoutError("revision source timed out"),
                    {101: None, 102: None},
                ],
            ) as read,
        ):
            runtime = Path(directory)
            with self.assertLogs(collector.__name__, level="WARNING"):
                collector.refresh_quality_analysis(
                    site,
                    membership,
                    runtime=runtime,
                    observed_at=_NOW,
                )
            assert (
                store.load_articles(runtime)["attempted_at"].null_count() == 2
            )
            collector.refresh_quality_analysis(
                site,
                membership,
                runtime=runtime,
                observed_at=_NOW,
            )
            assert (
                store.load_articles(runtime)["attempted_at"].null_count() == 0
            )
        assert [entry.args[1] for entry in read.call_args_list] == [
            [101, 102],
            [101, 102],
        ]

    @staticmethod
    def test_changed_article_only_fetches_its_new_revision() -> None:
        """Fetch only the changed article revision."""
        site = OfflineSite("zh", "wikipedia")
        pages = [_body(i, i + 100, "正文文字") for i in (1, 2)]
        updated = _body(1, 1001, "新增正文")
        with (
            TemporaryDirectory() as directory,
            patch.object(
                collector.history_store,
                "load",
                return_value=_history(),
            ),
            patch.object(
                collector.prose,
                "read_revision_contents",
                side_effect=[
                    {page.revision_id: page for page in pages},
                    {1001: updated},
                ],
            ) as read,
            patch.object(
                collector.prose, "extract_prose", return_value="正文文字"
            ),
            patch.object(
                collector.prose,
                "count_chinese_units",
                side_effect=[2, 2, 4],
            ),
        ):
            root = Path(directory)
            collector.refresh_quality_analysis(
                site,
                _membership(),
                runtime=root,
                observed_at=_NOW,
            )
            changed = _membership().with_columns(
                pl
                .when(pl.col("page_id") == 1)
                .then(1001)
                .otherwise(pl.col("page_revision"))
                .alias("page_revision"),
            )
            collector.refresh_quality_analysis(
                site, changed, runtime=root, observed_at=_NOW
            )
            assert [call.args[1] for call in read.call_args_list] == [
                [101, 102],
                [1001],
            ]
            assert store.load_articles(root)["prose_characters"].to_list() == [
                4,
                2,
            ]

    @staticmethod
    def test_future_latest_date_stays_unknown_without_older_fallback() -> None:
        """Keep a malformed latest date isolated to its article row."""
        history = _history()
        row = history.row(0, named=True)
        event = row["events"][0]
        row["events"].append({
            **event,
            "parameter": "action2",
            "date": _NOW.date() + dt.timedelta(days=1),
        })
        history = pl.DataFrame([row], schema=history_store.SCHEMA)
        members = collector.prepare_membership(_membership(), history, _NOW)
        assert members["listed_date"].null_count() == 2
        assert members["listed_oldid"].null_count() == 2

    @staticmethod
    def test_list_a_grade_reuses_shared_war_listing_evidence() -> None:
        """Match AL to the central A group for WAR actions."""
        membership = (
            _membership()
            .head(1)
            .with_columns(
                pl.lit("甲级列表").alias("pa_class"),
            )
        )
        row = _history().row(0, named=True)
        row["events"][0]["grade"] = "A"
        history = pl.DataFrame([row], schema=history_store.SCHEMA)
        members = collector.prepare_membership(membership, history, _NOW)
        assert members["grade"].item() == "AL"
        assert members["listed_date"].item() == _DAY

    @staticmethod
    def test_supplied_multiple_histories_recover_dates() -> None:
        """Recover later dates and preserve absent oldids."""
        site = OfflineSite("zh", "wikipedia")
        cases = (
            (
                "Girl's Garden",
                "article history",
                "2020年8月7日",
                61028288,
                dt.date(2020, 8, 7),
            ),
            (
                "刺激賽車",
                "article history",
                "2020-08-12",
                None,
                dt.date(2020, 8, 12),
            ),
            (
                "变形 (游戏)",
                "ArticleHistory",
                "2020年3月23日",
                64893713,
                dt.date(2020, 3, 23),
            ),
        )
        memberships, snapshots = [], []
        for identifier, (title, alias, recorded, oldid, _day) in enumerate(
            cases,
            1,
        ):
            row = _membership().row(0, named=True)
            row.update(
                page_id=identifier,
                full_title=title,
                pa_class="优良",
                talk_page_id=identifier + 200,
                talk_revision=identifier + 300,
            )
            memberships.append(row)
            text = (
                "{{Article history|dykdate=2019-01-01}}\n{{"
                + alias
                + "|action1=GAN|action1date="
                + recorded
                + "|action1result=listed|dykdate=|dykentry=PRNo"
                + ("|action1oldid=" + str(oldid) if oldid else "")
                + "}}"
            )
            snapshots.append({
                "page_id": identifier,
                "title": title,
                "talk_page_id": identifier + 200,
                "revision_id": identifier + 300,
                "observed_at": _NOW,
                "contract": "multiple-history-fixture",
                "events": extract_events(
                    text,
                    site,
                    ("Template:Article history", "Template:ArticleHistory"),
                    (),
                ),
            })
        members = collector.prepare_membership(
            pl.DataFrame(memberships),
            pl.DataFrame(snapshots, schema=history_store.SCHEMA),
            _NOW,
        ).sort("page_id")
        assert members["listed_date"].to_list() == [row[4] for row in cases]
        assert members["listed_oldid"].to_list() == [row[3] for row in cases]
        with TemporaryDirectory() as directory:
            root = Path(directory)
            store.checkpoint(root, members=members, observed_at=_NOW)
            assert store.load_articles(root)["listed_date"].count() == 3

    @staticmethod
    def test_independent_histories_use_chronological_order() -> None:
        """Compare independent tails with honest ambiguous outcomes."""
        row = _history().row(0, named=True)
        event = row["events"][0]
        for events, expected, oldid in (
            (
                [
                    {
                        **event,
                        "parameter": "action8",
                        "date": dt.date(2020, 1, 1),
                    },
                    {
                        **event,
                        "parameter": "history2_action1",
                        "date": dt.date(2024, 1, 1),
                    },
                ],
                dt.date(2024, 1, 1),
                50,
            ),
            (
                [
                    {
                        **event,
                        "parameter": "action8",
                        "date": dt.date(2024, 1, 1),
                    },
                    {
                        **event,
                        "parameter": "history2_action1",
                        "date": dt.date(2020, 1, 1),
                    },
                ],
                dt.date(2024, 1, 1),
                50,
            ),
            (
                [
                    event,
                    {
                        **event,
                        "parameter": "history2_action1",
                        "action": "removed",
                    },
                ],
                None,
                None,
            ),
            (
                [
                    event,
                    {**event, "parameter": "history2_action1", "oldid": 51},
                ],
                _DAY,
                None,
            ),
            (
                [
                    event,
                    {**event, "parameter": "history2_action1", "date": None},
                ],
                None,
                None,
            ),
            (
                [
                    {
                        **event,
                        "parameter": "action1",
                        "date": dt.date(2025, 1, 1),
                    },
                    {**event, "parameter": "action2", "date": None},
                    {
                        **event,
                        "parameter": "action3",
                        "date": dt.date(2020, 1, 1),
                    },
                    {
                        **event,
                        "parameter": "history2_action1",
                        "date": dt.date(2024, 1, 1),
                    },
                ],
                None,
                None,
            ),
        ):
            history = pl.DataFrame(
                [{**row, "events": events}],
                schema=history_store.SCHEMA,
            )
            members = collector.prepare_membership(
                _membership().head(1),
                history,
                _NOW,
            )
            assert members["listed_date"].item() == expected
            assert members["listed_oldid"].item() == oldid
