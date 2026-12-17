"""Verify B attribution, durable retries and revision coverage."""

# Keep explicit test quantities and filesystem boundary assertions.
# ruff: file-ignore[magic-value-comparison, pytest-unittest-raises-assertion]

from __future__ import annotations

import datetime as dt
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import polars as pl

from data import revision_invalidations
from data.articles import (
    authorship_store,
    current_authorship as store,
    rating_history as assessment_inference,
)
from data.parquet_preview import preview_path
from data.paths import artifact_path
from data.reports import ReportResult, ReportStore
from data.revisions import RevisionStore
from data.runtime.dataset_updates import public_path
from shared.sources.quarry.revisions import ArticleRevision
from shared.sources.revisions import RevisionContent
from tasks.articles import current_authorship as collector, local_authorship

_NOW = dt.datetime(2026, 11, 10, 12, tzinfo=dt.UTC)


def _membership(
    identities: tuple[tuple[int, int, str], ...] = ((1, 30, "乙"),),
) -> pl.DataFrame:
    """Build replica identities with exact current revisions.

    Returns:
        Current project rows suitable for B/BL cohort preparation.
    """
    return pl.DataFrame([
        {
            "page_id": page_id,
            "page_title": f"Game {page_id}",
            "page_revision": revision,
            "page_namespace": 0,
            "page_is_redirect": 0,
            "pa_class": grade,
            "talk_page_id": page_id + 100,
            "talk_revision": page_id + 200,
        }
        for page_id, revision, grade in identities
    ])


def _inference(membership: pl.DataFrame) -> pl.DataFrame:
    """Build a proved literal range independent of effective classes.

    Returns:
        Latest talk-range boundaries with an earlier non-B predecessor.
    """
    return pl.DataFrame(
        [
            {
                "page_id": row["page_id"],
                "subject_rev_id": row["page_revision"],
                "talk_page_id": row["talk_page_id"],
                "class": row["pa_class"],
                "scanned_talk_rev_id": row["talk_revision"],
                "parser_version": "fixture",
                "banner_entry_talk_rev_id": row["talk_revision"] - 1,
                "banner_entry_timestamp": _NOW,
                "banner_prior_talk_rev_id": row["talk_revision"] - 2,
                "banner_transition_status": "proven",
                "status": "partial",
                "reason": "historical_auto_class_unverified",
                "observed_at": _NOW,
            }
            for row in membership.iter_rows(named=True)
            if row["pa_class"] in {"乙", "乙级列表"}
        ],
        schema=assessment_inference.INFERENCE_SCHEMA,
    )


def _members(
    membership: pl.DataFrame,
    observed_at: dt.datetime,
) -> pl.DataFrame:
    """Build resolved listing cutoffs for store-only tests.

    Returns:
        Valid dated members without running acquisition.
    """
    return store.prepare_membership(
        membership,
        observed_at,
        _inference(membership),
    ).with_columns(
        membership.filter(pl.col("pa_class").is_in(["乙", "乙级列表"]))[
            "page_revision"
        ].alias("revision_id"),
        pl.lit(_NOW - dt.timedelta(days=1)).alias("article_timestamp"),
    )


def _evidence(
    page_id: int = 1,
    revision: int = 30,
    shares: tuple[tuple[str, str | None, int], ...] = (("1", "Writer", 100),),
) -> pl.DataFrame:
    """Build complete current-revision byte evidence.

    Returns:
        One typed retained success with an explicit denominator.
    """
    total = sum(count for _, _, count in shares)
    return pl.DataFrame(
        [
            {
                "page_id": page_id,
                "revision_id": revision,
                "contract": store.CONTRACT,
                "eligible_bytes": total,
                "revision_timestamp": _NOW - dt.timedelta(days=1),
                "fetched_at": _NOW,
                "contributors": [
                    {
                        "editor": editor,
                        "name": name,
                        "tokens": 1,
                        "bytes": count,
                        "characters": count,
                        "prose_characters": count,
                        "raw_bytes": count,
                        "share": count / total,
                    }
                    for editor, name, count in shares
                ],
                "contribution_days": [
                    {
                        "editor": editor,
                        "day": _NOW.date() - dt.timedelta(days=1),
                        "raw_bytes": count,
                        "prose_characters": count,
                    }
                    for editor, name, count in shares
                    if name and editor.isdecimal() and count * 10 >= total
                ],
            },
        ],
        schema=store.EVIDENCE_SCHEMA,
    )


class CurrentAuthorshipStoreTests(TestCase):
    """Preserve revision facts without inventing dated recognition."""

    @staticmethod
    def test_retry_significant_editor_with_unassigned_bytes() -> None:
        """Match the directory's assigned-byte share threshold."""
        row = _evidence(shares=(("1", "A", 90), ("2", "B", 10))).to_dicts()[0]
        row["eligible_bytes"] = 200
        for editor in row["contributors"]:
            editor["share"] = editor["bytes"] / row["eligible_bytes"]
        row["contributors"][1]["prose_characters"] = None
        evidence = pl.DataFrame([row], schema=store.EVIDENCE_SCHEMA)
        assert authorship_store.complete_contributor_evidence(
            evidence
        ).is_empty()

    def test_invalid_days_leave_previous_evidence_available(self) -> None:
        """Require unique dates, registered owners and matching sums."""
        runtime = Path(self.enterContext(TemporaryDirectory()))
        original = _evidence(shares=(("1", "Author", 91), ("2", "Minor", 9)))
        store.checkpoint(runtime, evidence=original)
        row = original.to_dicts()[0]
        row["creation_timestamp"] = _NOW - dt.timedelta(days=2)
        row["creation_revision"] = 1
        day = row["contribution_days"][0]
        for days in (
            [],
            [day, day],
            [{**day, "day": None}],
            [{**day, "day": _NOW.date()}],
            [{**day, "day": _NOW.date() - dt.timedelta(days=3)}],
            [{**day, "editor": "2"}],
            [{**day, "editor": "0|192.0.2.1"}],
            [{**day, "raw_bytes": 0}],
            [{**day, "raw_bytes": 92}],
            [{**day, "prose_characters": 90}],
            [{**day, "prose_characters": None}],
        ):
            with (
                self.subTest(days=days),
                self.assertRaisesRegex(ValueError, "[Cc]ontribution day"),
            ):
                store.checkpoint(
                    runtime,
                    evidence=pl.DataFrame(
                        [{**row, "contribution_days": days}],
                        schema=store.EVIDENCE_SCHEMA,
                    ),
                )
        assert store.load(runtime)["evidence"].equals(original)

    def test_invalid_edit_counts_preserve_previous_observation(self) -> None:
        """Require one positive count per distinct public editor."""
        runtime = Path(self.enterContext(TemporaryDirectory()))
        targets = pl.DataFrame(
            [(1, 30, "Game 1", "B", _NOW)],
            schema=store.TARGET_SCHEMA,
            orient="row",
        )
        original = pl.DataFrame(
            [(1, 30, ["Author", "Minor"], [3, 1])],
            schema=store.EDITOR_SCHEMA,
            orient="row",
        )
        store.checkpoint(runtime, targets=targets, editors=original)
        for names, counts in (
            (["Author", "Minor"], [3]),
            (["Author", "Minor"], [0, 1]),
            (["Author", "Minor"], [None, 1]),
            (["Author", "Author"], [3, 1]),
        ):
            with (
                self.subTest(names=names, counts=counts),
                self.assertRaisesRegex(ValueError, "editors or counts"),
            ):
                store.checkpoint(
                    runtime,
                    editors=pl.DataFrame(
                        [(1, 30, names, counts)],
                        schema=store.EDITOR_SCHEMA,
                        orient="row",
                    ),
                )
        assert store.load(runtime)["editors"].equals(original)

    def test_editor_counts_expire_on_restriction_and_rollback(self) -> None:
        """Bind counts to the primary generation and epoch."""
        runtime = Path(self.enterContext(TemporaryDirectory()))
        primary = ReportStore(runtime / "data/parsed", flat_name="authorship")
        key = "articles/current-authorship/b-class"
        targets = pl.DataFrame(
            [(1, 30, "Game 1", "B", _NOW)],
            schema=store.TARGET_SCHEMA,
            orient="row",
        )
        editors = pl.DataFrame(
            [(1, 30, ["Author"], [3])],
            schema=store.EDITOR_SCHEMA,
            orient="row",
        )
        store.checkpoint(runtime, targets=targets, editors=editors)
        legacy = primary.read(key)
        assert legacy is not None
        assert legacy.tables["editors"].equals(editors.drop("edit_counts"))
        assert store.load(runtime)["editors"].equals(editors)

        sidecar = ReportStore(runtime / "state").read("article-editor-counts")
        assert sidecar is not None
        path = artifact_path(sidecar.path, "editors.parquet")
        with self.assertRaisesRegex(ValueError, "public Parquet"):
            preview_path(path.relative_to(runtime).as_posix())
        assert public_path(path, runtime) is None

        old_epoch = revision_invalidations.restriction_identity(runtime)
        revision_invalidations.notify(runtime)
        store.checkpoint(runtime, editors=editors, editor_epoch=old_epoch)
        assert store.load(runtime)["editors"].rows() == [
            (1, 30, ["Author"], None)
        ]

        store.checkpoint(runtime, editors=editors)
        assert store.load(runtime)["editors"].equals(editors)
        primary.write(
            key,
            ReportResult(family="current-authorship", tables=legacy.tables),
            "",
            run_id="a" * 32,
            started_at=dt.datetime.now(dt.UTC) + dt.timedelta(seconds=1),
            target={"site": "zhwiki"},
        )
        assert store.load(runtime)["editors"].rows() == [
            (1, 30, ["Author"], None)
        ]

    @staticmethod
    def test_score_versions_invalidate_only_dependent_results() -> None:
        """Preserve scores with matching dependency versions."""
        with TemporaryDirectory() as temporary:
            runtime = Path(temporary)
            tables = store.empty_tables()
            tables["editors"] = tables["editors"].drop("edit_counts")
            tables["evidence"] = pl.concat([
                _evidence(1, 31),
                _evidence(2, 32).with_columns(
                    pl.lit("retired-score").alias("contract"),
                ),
            ])
            tables["members"] = _members(_membership(), _NOW)
            selection = ReportStore(
                runtime / "data/parsed", flat_name="authorship"
            )
            selection.write(
                "articles/current-authorship/b-class",
                ReportResult(family="current-authorship", tables=tables),
                "",
                run_id="b" * 32,
                started_at=_NOW,
                target={"site": "zhwiki"},
            )
            current = store.load(runtime)
            assert current["evidence"].equals(_evidence(1, 31))
            assert current["members"].equals(tables["members"])

    @staticmethod
    def test_same_revision_changes_template_policy() -> None:
        """An article reclassified as a list must remeasure prose."""
        with TemporaryDirectory() as temporary:
            runtime = Path(temporary)
            targets = pl.DataFrame(
                [(1, 31, "Game", "B", _NOW)],
                schema=store.TARGET_SCHEMA,
                orient="row",
            )
            store.checkpoint(
                runtime, targets=targets, evidence=_evidence(1, 31)
            )
            updated = store.checkpoint(
                runtime,
                targets=targets.with_columns(pl.lit("BL").alias("grade")),
            )
            assert updated["evidence"].is_empty()
            revised = _evidence(1, 31).with_columns(
                pl.lit(store.LIST_CONTRACT).alias("contract")
            )
            store.checkpoint(runtime, evidence=revised)
            assert store.load(runtime)["evidence"].equals(revised)

    @staticmethod
    def test_history_change_purges_dependent_facts_and_allows_repair() -> None:
        """Revoke editor facts across affected article heads."""
        with TemporaryDirectory() as temporary:
            runtime = Path(temporary)
            membership = _membership(((1, 31, "乙"), (2, 32, "乙")))
            targets = pl.DataFrame(
                [(1, 31, "One", "B", _NOW), (2, 32, "Two", "B", _NOW)],
                schema=store.TARGET_SCHEMA,
                orient="row",
            )
            editors = pl.DataFrame(
                [(1, 31, ["Original"], [2]), (2, 32, ["Stable"], [1])],
                schema=store.EDITOR_SCHEMA,
                orient="row",
            )
            store.checkpoint(
                runtime,
                members=_members(membership, _NOW),
                targets=targets,
                evidence=pl.concat([
                    _evidence(1, 30),
                    _evidence(1, 31),
                    _evidence(2, 32),
                ]),
                editors=editors,
            )
            store.save_creators(
                runtime,
                pl.DataFrame(
                    [(1, 31, "Original", _NOW), (2, 32, "Stable", _NOW)],
                    schema=store.CREATOR_SCHEMA,
                    orient="row",
                ),
            )
            store.invalidate_history(runtime, {1})
            current = store.load(runtime)
            assert current["evidence"].equals(_evidence(2, 32))
            assert current["editors"].equals(editors.tail(1))
            assert current["targets"].equals(targets)
            assert current["members"]["revision_id"].to_list() == [None, 32]
            assert store.load_creators(runtime)["creator"].to_list() == [
                "Stable"
            ]
            for slug, key in (
                ("authorship", "b-class"),
                ("article-creators", "creators"),
            ):
                report = ReportStore(runtime / "data/parsed", flat_name=slug)
                assert (
                    report.read(
                        f"articles/current-authorship/{key}", previous=True
                    )
                    is None
                )
            repaired = store.checkpoint(runtime, evidence=_evidence(1, 31))
            assert repaired["evidence"].height == 2

    @staticmethod
    def test_only_current_b_articles_and_lists_enter_the_cohort() -> None:
        """Resolve audited B/BL aliases and exclude other classes."""
        membership = _membership((
            (1, 10, "乙"),
            (2, 20, "乙级列表"),
            (3, 30, "乙級列表"),
            (4, 40, "B"),
            (5, 50, "BL"),
            (6, 60, "乙上"),
            (7, 70, "丙"),
        ))
        members = store.prepare_membership(membership, _NOW)
        assert members["page_id"].to_list() == [1, 2, 3, 4, 5, 7]
        assert members["grade"].to_list() == ["B", "BL", "BL", "B", "BL", "C"]
        for field in ("page_namespace", "page_is_redirect"):
            excluded = membership.with_columns(pl.lit(1).alias(field))
            assert store.prepare_membership(excluded, _NOW).is_empty()

    @staticmethod
    def test_article_edits_reuse_saved_listing_revision() -> None:
        """Keep the historical cutoff after later article edits."""
        with TemporaryDirectory() as temporary:
            runtime = Path(temporary)
            store.checkpoint(
                runtime,
                members=_members(_membership(), _NOW),
                evidence=_evidence(),
            )
            revised = _membership(((1, 31, "乙"),))
            store.checkpoint(
                runtime,
                members=store.prepare_membership(
                    revised,
                    _NOW,
                    _inference(revised),
                ),
            )
            tables = store.load(runtime)
            assert tables["members"]["revision_id"].to_list() == [30]
            assert tables["evidence"]["revision_timestamp"].to_list() == [
                _NOW - dt.timedelta(days=1),
            ]
            assert store.pending_cutoffs(tables).is_empty()
            # A newer talk head can retain the same completed B range.
            newer = revised.with_columns(pl.lit(999).alias("talk_revision"))
            proof = _inference(newer).with_columns(
                pl.lit(200).alias("banner_entry_talk_rev_id"),
                pl.lit(199).alias("banner_prior_talk_rev_id"),
            )
            store.checkpoint(
                runtime,
                members=store.prepare_membership(newer, _NOW, proof),
            )
            retained = store.load(runtime)
            assert retained["members"]["revision_id"].item() == 30
            assert retained["members"]["article_timestamp"].item() == (
                _NOW - dt.timedelta(days=1)
            )
            assert store.pending_cutoffs(retained).is_empty()
            changed = revised.with_columns(pl.lit(999).alias("talk_revision"))
            store.checkpoint(
                runtime,
                members=store.prepare_membership(changed, _NOW),
            )
            tables = store.load(runtime)
            assert tables["members"]["revision_id"].to_list() == [None]
            assert tables["evidence"]["revision_id"].to_list() == [30]

    @staticmethod
    def test_new_parser_provenance_keeps_the_same_proved_article_cutoff() -> (
        None
    ):
        """Keep revision evidence across a parser metadata refresh."""
        with TemporaryDirectory() as temporary:
            runtime = Path(temporary)
            membership = _membership()
            original = _members(membership, _NOW)
            store.checkpoint(runtime, members=original, evidence=_evidence())
            revised = original.with_columns(
                pl.lit("new-parser:identical-boundary").alias(
                    "banner_contract",
                ),
                pl.lit(None, dtype=pl.Int64).alias("revision_id"),
                pl.lit(None, dtype=pl.Datetime("us", "UTC")).alias(
                    "article_timestamp",
                ),
            )
            store.checkpoint(runtime, members=revised)
            tables = store.load(runtime)
            assert tables["members"]["revision_id"].item() == 30
            assert tables["members"][
                "article_timestamp"
            ].item() == _NOW - dt.timedelta(days=1)
            assert (
                tables["members"]["banner_contract"].item()
                == "new-parser:identical-boundary"
            )
            assert store.pending_cutoffs(tables).is_empty()
            assert tables["evidence"].equals(_evidence())

    @staticmethod
    def test_changed_or_unknown_boundary_never_reuses_the_article_cutoff() -> (
        None
    ):
        """Invalidate old cutoffs when any defining identity changes."""
        variants = (
            pl.lit(999, dtype=pl.Int64).alias("talk_page_id"),
            pl.lit("BL").alias("grade"),
            pl.lit(199, dtype=pl.Int64).alias("listing_talk_revision"),
            pl.lit(_NOW - dt.timedelta(seconds=1)).alias("listing_timestamp"),
            pl.lit(None, dtype=pl.Int64).alias("listing_talk_revision"),
        )
        for variant in variants:
            with TemporaryDirectory() as temporary:
                runtime = Path(temporary)
                original = _members(_membership(), _NOW)
                store.checkpoint(
                    runtime,
                    members=original,
                    evidence=_evidence(),
                )
                revised = original.with_columns(
                    variant,
                    pl.lit("new-parser").alias("banner_contract"),
                    pl.lit(None, dtype=pl.Int64).alias("revision_id"),
                    pl.lit(None, dtype=pl.Datetime("us", "UTC")).alias(
                        "article_timestamp",
                    ),
                )
                if revised["listing_talk_revision"].item() is None:
                    revised = revised.with_columns(
                        pl.lit(None, dtype=pl.Datetime("us", "UTC")).alias(
                            "listing_timestamp",
                        ),
                    )
                store.checkpoint(runtime, members=revised)
                after = store.load(runtime)
                assert after["members"]["revision_id"].item() is None
                assert after["members"]["article_timestamp"].item() is None
                assert after["evidence"]["revision_id"].to_list() == [30]

    @staticmethod
    def test_durable_retry_order_moves_past_failed_members() -> None:
        """Give unattempted replica cutoffs priority after restart."""
        with TemporaryDirectory() as temporary:
            runtime = Path(temporary)
            membership = _membership(((1, 10, "乙"), (2, 20, "乙级列表")))
            store.checkpoint(
                runtime,
                members=_members(membership, _NOW).with_columns(
                    (
                        pl.col("listing_timestamp")
                        - pl.duration(
                            days=(pl.col("page_id") == 1).cast(pl.Int64),
                        )
                    ).alias("listing_timestamp"),
                    pl.lit(None, dtype=pl.Int64).alias("revision_id"),
                    pl.lit(None, dtype=pl.Datetime("us", "UTC")).alias(
                        "article_timestamp",
                    ),
                ),
            )
            assert store.pending_cutoffs(store.load(runtime))[
                "page_id"
            ].to_list() == [
                2,
                1,
            ]
            store.checkpoint(
                runtime,
                attempts=pl.DataFrame(
                    [(2, None, _NOW)],
                    schema=store.ATTEMPT_SCHEMA,
                    orient="row",
                ),
            )
            assert store.pending_cutoffs(store.load(runtime))[
                "page_id"
            ].to_list() == [
                1,
                2,
            ]
            store.checkpoint(runtime, evidence=_evidence(1, 10))
            assert store.pending_cutoffs(store.load(runtime))[
                "page_id"
            ].to_list() == [1, 2]

    def test_invalid_evidence_leaves_selected_complete_generation(
        self,
    ) -> None:
        """Reject malformed shares without losing a retained success."""
        with TemporaryDirectory() as temporary:
            runtime = Path(temporary)
            store.checkpoint(
                runtime,
                members=_members(_membership(), _NOW),
                evidence=_evidence(),
            )
            with self.assertRaises(ValueError):
                store.checkpoint(
                    runtime,
                    evidence=_evidence().with_columns(
                        pl.lit(1, dtype=pl.UInt32).alias("eligible_bytes"),
                    ),
                )
            assert store.load(runtime)["evidence"].equals(_evidence())


class CurrentAuthorshipBackfillTests(TestCase):
    """Migrate retained credit within the normal replay budget."""

    @staticmethod
    def test_legacy_evidence_remains_available_until_backfill() -> None:
        """Fill missing dates on retry without retiring prior scores."""
        with (
            TemporaryDirectory() as temporary,
            patch.object(
                collector,
                "collect_revision",
                side_effect=[
                    local_authorship.ReplayDeferredError,
                    _evidence(),
                ],
            ) as collect,
        ):
            runtime = Path(temporary)
            tables = store.empty_tables()
            tables["editors"] = tables["editors"].drop("edit_counts")
            legacy = tables["evidence"] = _evidence().drop("contribution_days")
            ReportStore(runtime / "data/parsed", flat_name="authorship").write(
                "articles/current-authorship/b-class",
                ReportResult(family="current-authorship", tables=tables),
                "",
                run_id="c" * 32,
                started_at=_NOW,
                target={"site": "zhwiki"},
            )
            membership = _membership().with_columns(
                pl.col("page_title").alias("full_title")
            )
            for index in range(3):
                collector.refresh_current_versions(
                    Mock(),
                    membership,
                    runtime=runtime,
                    max_requests=1,
                    collect_creators=False,
                )
                saved = store.load(runtime)["evidence"]
                assert saved.drop("contribution_days").equals(legacy)
                if index == 0:
                    assert saved["contribution_days"].item() is None
                else:
                    assert saved.equals(_evidence())
            assert collect.call_count == 2

    @staticmethod
    def test_date_backfill_shares_slots_and_moves_past_slow_replays() -> None:
        """Let new heads and other undated scores advance."""
        membership = _membership(
            tuple((page, page * 10, "乙") for page in range(1, 7))
        ).with_columns(pl.col("page_title").alias("full_title"))
        undated = pl.concat([_evidence(5, 50), _evidence(6, 60)]).with_columns(
            pl.lit(
                None, dtype=store.EVIDENCE_SCHEMA["contribution_days"]
            ).alias("contribution_days")
        )
        with (
            TemporaryDirectory() as temporary,
            patch.object(collector, "dt", Mock(wraps=dt)) as clock,
            patch.object(
                collector,
                "collect_revision",
                side_effect=[
                    local_authorship.ReplayDeferredError,
                    local_authorship.ReplayDeferredError,
                    _evidence(6, 60),
                ],
            ) as collect,
        ):
            runtime = Path(temporary)
            store.checkpoint(runtime, evidence=undated)
            for minutes in (0, 15, 30):
                clock.datetime.now.return_value = _NOW + dt.timedelta(
                    minutes=minutes
                )
                collector.refresh_current_versions(
                    Mock(),
                    membership,
                    runtime=runtime,
                    max_requests=1,
                    collect_creators=False,
                    observed_at=_NOW,
                )
            assert [
                call.args[0]["page_id"] for call in collect.call_args_list
            ] == [5, 1, 6]
            saved = store.load(runtime)
            assert saved["attempts"].is_empty()
            evidence = saved["evidence"].sort("page_id")
            assert evidence.head(1).equals(undated.head(1))
            assert evidence.tail(1).equals(_evidence(6, 60))


class CurrentAuthorshipCollectionTests(TestCase):
    """Collect exact revisions within a separate attempt budget."""

    def setUp(self) -> None:
        """Supply retained talk proofs and a bounded cutoff lookup."""
        super().setUp()
        self.inference = patch.object(
            collector.assessment_inference,
            "load",
            return_value={
                "inference": _inference(
                    _membership(((1, 10, "乙"), (2, 20, "乙"))),
                ),
            },
        )
        self.inference.start()
        self.addCleanup(self.inference.stop)
        self.lookup = patch.object(
            collector,
            "listing_observations",
            side_effect=lambda _site, cutoffs, **_options: {
                page_id: (page_id * 10, _NOW - dt.timedelta(days=1), False)
                for page_id in cutoffs
            },
        )
        self.lookup.start()
        self.addCleanup(self.lookup.stop)
        self.creator_lookup = self.enterContext(
            patch.object(
                collector,
                "creator_observations",
                side_effect=lambda _site, heads, **_options: pl.DataFrame(
                    [
                        (page, revision, "Creator")
                        for page, revision in heads.items()
                    ],
                    schema={
                        name: dtype
                        for name, dtype in store.CREATOR_SCHEMA.items()
                        if name != "observed_at"
                    },
                    orient="row",
                ),
            ),
        )
        self.editor_lookup = self.enterContext(
            patch.object(
                collector,
                "editor_observations",
                side_effect=lambda _site, heads, **_options: pl.DataFrame(
                    [
                        (page, revision, ["Editor"], [1])
                        for page, revision in heads.items()
                    ],
                    schema=store.EDITOR_SCHEMA,
                    orient="row",
                ),
            ),
        )

    @staticmethod
    def test_current_versions_only_collect_missing_exact_revisions() -> None:
        """Reuse evidence and request changed current revisions only."""
        with (
            TemporaryDirectory() as temporary,
            patch.object(
                collector,
                "collect_revision",
                side_effect=lambda member, _site, **_options: _evidence(
                    member["page_id"],
                    member["revision_id"],
                ),
            ) as collect,
        ):
            runtime = Path(temporary)
            store.checkpoint(runtime, evidence=_evidence(1, 30))
            membership = _membership((
                (1, 30, "乙"),
                (2, 40, "丙"),
            )).with_columns(
                pl.col("page_title").alias("full_title"),
            )
            for _ in range(2):
                collector.refresh_current_versions(
                    Mock(),
                    membership,
                    runtime=runtime,
                )
            assert [
                (call.args[0]["page_id"], call.args[0]["revision_id"])
                for call in collect.call_args_list
            ] == [(2, 40)]
            changed = membership.with_columns(
                pl
                .when(pl.col("page_id") == 1)
                .then(31)
                .otherwise(pl.col("page_revision"))
                .alias("page_revision"),
            )
            collector.refresh_current_versions(
                Mock(),
                changed,
                runtime=runtime,
            )
            assert collect.call_args.args[0]["revision_id"] == 31
            assert store.load(runtime)["evidence"].height == 3

    def test_public_editor_batches_keep_unknown_and_empty_distinct(
        self,
    ) -> None:
        """Keep collecting after missing heads."""
        membership = _membership(
            tuple((page_id, 30 + page_id, "乙") for page_id in range(1, 6)),
        ).with_columns(pl.col("page_title").alias("full_title"))
        unavailable = pl.DataFrame({"page_id": [5], "revision_id": [35]})

        def read(
            _site: object, heads: dict[int, int], **_options: object
        ) -> pl.DataFrame:
            """Simulate a missing head, an empty list and known editors.

            Returns:
                Verified rows from the requested exact heads.
            """
            return pl.DataFrame(
                [
                    (
                        page_id,
                        revision,
                        [] if page_id == 4 else ["Minor editor"],
                        [] if page_id == 4 else [4],
                    )
                    for page_id, revision in heads.items()
                    if page_id != 1
                ],
                schema=store.EDITOR_SCHEMA,
                orient="row",
            )

        self.editor_lookup.side_effect = read
        with (
            TemporaryDirectory() as temporary,
            patch.object(collector, "ARTICLE_TIMELINE_BATCH_SIZE", 2),
        ):
            runtime = Path(temporary)
            options = {
                "runtime": runtime,
                "time_budget": 10,
                "should_yield": lambda: False,
                "unavailable_revisions": unavailable,
            }
            for _ in range(2):
                collector.refresh_article_editor_histories(
                    Mock(), membership, **options
                )
            assert [
                call.args[1] for call in self.editor_lookup.call_args_list
            ] == [
                {1: 31, 2: 32},
                {3: 33, 4: 34},
            ]
            tables = store.load(runtime, include_editor_attempts=True)
            assert tables["editors"].sort("page_id").rows() == [
                (2, 32, ["Minor editor"], [4]),
                (3, 33, ["Minor editor"], [4]),
                (4, 34, [], []),
            ]
            assert tables["editor_attempts"].select(
                "page_id", "unavailable"
            ).sort("page_id").rows() == [(1, True), (5, True)]
            changed = membership.with_columns(
                pl
                .when(pl.col("page_id") == 2)
                .then(42)
                .otherwise(pl.col("page_revision"))
                .alias("page_revision"),
            )
            collector.refresh_article_editor_histories(
                Mock(), changed, **options
            )
            assert self.editor_lookup.call_args.args[1] == {2: 42}
            assert store.load(runtime)["editors"].select(
                *store.KEY,
            ).sort("page_id").rows() == [(2, 42), (3, 33), (4, 34)]

    def test_public_editor_retry_does_not_block_later_heads(self) -> None:
        """Keep legacy names during a failed count read until retry."""
        membership = _membership(
            ((1, 31, "乙"), (2, 32, "乙")),
        ).with_columns(pl.col("page_title").alias("full_title"))
        lookup = self.editor_lookup.side_effect
        clock = Mock(UTC=dt.UTC)
        clock.datetime.now.return_value = _NOW
        self.editor_lookup.side_effect = TimeoutError("Replica unavailable")
        with (
            TemporaryDirectory() as temporary,
            patch.object(collector, "ARTICLE_TIMELINE_BATCH_SIZE", 1),
            patch.object(collector, "dt", clock),
        ):
            runtime = Path(temporary)
            tables = store.empty_tables()
            tables["targets"] = pl.DataFrame(
                [(1, 31, "Game 1", "B", _NOW), (2, 32, "Game 2", "B", _NOW)],
                schema=store.TARGET_SCHEMA,
                orient="row",
            )
            tables["editors"] = pl.DataFrame(
                [(1, 31, ["Saved editor"], None)],
                schema=store.EDITOR_SCHEMA,
                orient="row",
            ).drop("edit_counts")
            ReportStore(runtime / "data/parsed", flat_name="authorship").write(
                "articles/current-authorship/b-class",
                ReportResult(family="current-authorship", tables=tables),
                "",
                run_id="c" * 32,
                started_at=_NOW,
                target={"site": "zhwiki"},
            )
            options = {
                "runtime": runtime,
                "time_budget": 10,
                "should_yield": lambda: False,
                "unavailable_revisions": pl.DataFrame(
                    schema=dict.fromkeys(store.KEY, pl.Int64)
                ),
            }
            with self.assertLogs(collector.__name__, level="WARNING"):
                collector.refresh_article_editor_histories(
                    Mock(), membership, **options
                )
            saved = store.load(runtime, include_editor_attempts=True)
            assert saved["editors"].rows() == [(1, 31, ["Saved editor"], None)]
            assert saved["editor_attempts"]["unavailable"].to_list() == [False]
            self.editor_lookup.side_effect = lookup
            collector.refresh_article_editor_histories(
                Mock(), membership, **options
            )
            assert self.editor_lookup.call_args.args[1] == {2: 32}
            clock.datetime.now.return_value = _NOW + dt.timedelta(hours=1)
            collector.refresh_article_editor_histories(
                Mock(), membership, **options
            )
            assert self.editor_lookup.call_args.args[1] == {1: 31}
            assert store.load_editor_attempts(runtime).is_empty()
            assert store.load(runtime)["editors"].sort("page_id").rows() == [
                (1, 31, ["Editor"], [1]),
                (2, 32, ["Editor"], [1]),
            ]

    def test_creator_checks_prioritize_new_heads_and_revisit_old_checks(
        self,
    ) -> None:
        """Checkpoint inspected unknowns and refresh old evidence."""
        with (
            TemporaryDirectory() as temporary,
            patch.object(
                collector,
                "collect_revision",
                side_effect=lambda member, _site, **_options: _evidence(
                    member["page_id"], member["revision_id"]
                ),
            ),
        ):
            runtime = Path(temporary)
            recent = dt.datetime.now(dt.UTC)
            store.save_creators(
                runtime,
                pl.DataFrame(
                    [
                        (1, 30, "Old", recent - dt.timedelta(days=2)),
                        (2, 40, None, recent),
                        (3, 50, "Old head", recent),
                    ],
                    schema=store.CREATOR_SCHEMA,
                    orient="row",
                ),
            )
            self.creator_lookup.side_effect = None
            self.creator_lookup.return_value = pl.DataFrame({
                "page_id": [3],
                "revision_id": [51],
                "creator": ["Original"],
            })
            membership = _membership(
                ((1, 30, "乙"), (2, 40, "丙"), (3, 51, "優良")),
            ).with_columns(pl.col("page_title").alias("full_title"))
            for _ in range(2):
                collector.refresh_current_versions(
                    Mock(), membership, runtime=runtime
                )
            assert self.creator_lookup.call_count == 1
            assert list(self.creator_lookup.call_args.args[1].items()) == [
                (3, 51),
                (1, 30),
            ]
            assert store.load_creators(runtime).drop("observed_at").rows() == [
                (1, 30, None),
                (2, 40, None),
                (3, 51, "Original"),
            ]

    def test_local_replay_resumes_archive_and_attributes_restored_text(
        self,
    ) -> None:
        """Keep authorship and reuse downloaded bodies."""
        history = [
            ArticleRevision(
                revision,
                _NOW + dt.timedelta(days=revision),
                revision - 1,
                text_visible=True,
                user_id=revision,
                user=name,
                comment="",
                minor=False,
            )
            for revision, name in enumerate(
                ["Original", "Replaced", "Restorer"], 1
            )
        ]
        texts = [
            "Alpha beta gamma.\n\nDelta epsilon.",
            "Alpha beta gamma.\n\nReplacement.",
            "Alpha beta gamma.\n\nDelta epsilon.\n\nNew finale.",
        ]
        contents = {
            row.revision_id: RevisionContent(
                10,
                "Replay",
                row.revision_id,
                row.timestamp,
                hashlib.sha1(text.encode(), usedforsecurity=False).hexdigest(),
                text,
                row.parent_id,
            )
            for row, text in zip(history, texts, strict=True)
        }
        with (
            TemporaryDirectory() as temporary,
            patch("urllib.request.urlopen") as api,
            patch.object(
                local_authorship,
                "article_history",
                return_value=history,
            ),
            patch.object(local_authorship, "_BATCH_SIZE", 1),
            patch.object(
                local_authorship,
                "read_revision_contents",
                side_effect=lambda _site, ids, **_options: {
                    key: contents[key] for key in ids
                },
            ) as read,
        ):
            runtime = Path(temporary)
            archive = RevisionStore.for_wiki(runtime, "zhwiki")
            site = Mock(**{"dbName.return_value": "zhwiki"})
            member = {
                "page_id": 10,
                "revision_id": 3,
                "title": "Replay",
                "grade": "B",
            }
            with self.assertRaisesRegex(
                local_authorship.ReplayDeferredError,
                "waiting for the revision archive",
            ):
                collector.collect_revision(member, site, archive=archive)
            evidence = collector.collect_revision(
                member, site, archive=archive
            )
            assert [call.args[1] for call in read.call_args_list] == [
                [1],
                [2],
                [3],
            ]
            assert archive.verified_text(2, page_id=10) == texts[1]
            assert evidence["contract"].item() == store.CONTRACT
            assert evidence["creation_revision"].item() == 1
            contributions = evidence.explode("contributors").unnest(
                "contributors"
            )
            assert contributions["name"].to_list() == ["Original", "Restorer"]
            assert contributions["tokens"].to_list() == [7, 3]
            assert [
                (item["editor"], item["day"], item["raw_bytes"])
                for item in evidence["contribution_days"].item()
            ] == [
                ("1", history[0].timestamp.date(), 28),
                ("3", history[2].timestamp.date(), 10),
            ]
            store.checkpoint(runtime, evidence=evidence)
            assert store.load(runtime)["evidence"].equals(evidence)
            budget = collector.HistoryBudget(
                should_yield=Mock(side_effect=[False, False, True])
            )
            with self.assertRaisesRegex(
                local_authorship.ReplayDeferredError,
                "ready for the next pass",
            ):
                collector.collect_revision(
                    member, site, archive=archive, budget=budget
                )
            collector.collect_revision(member, site, archive=archive)
            assert read.call_count == 3
            api.assert_not_called()

    @staticmethod
    def test_daily_scores_use_assigned_shares_and_keep_reference_bytes() -> (
        None
    ):
        """Merge same-day edits and preserve zero or unknown prose."""
        start = _NOW.date()
        end = start + dt.timedelta(days=1)
        scored = pl.DataFrame(
            [
                ("1", start, 4, 4, 2),
                ("1", start, 6, 6, 2),
                ("1", end, 0, 12, 0),
                ("2", end, 9, 9, 3),
                ("0|192.0.2.1", end, 81, 81, 27),
                (None, None, 100, 100, 20),
            ],
            schema=["editor", "day", "bytes", "raw_bytes", "prose_characters"],
            orient="row",
        ).with_columns(pl.col("bytes").alias("characters"))
        contributors = collector.revision_contributors(
            scored,
            200,
            names={"1": "Author", "2": "Minor", "0|192.0.2.1": "192.0.2.1"},
        )
        assert collector.contribution_days(scored, contributors) == [
            {
                "editor": "1",
                "day": start,
                "prose_characters": 4,
                "raw_bytes": 10,
            },
            {
                "editor": "1",
                "day": end,
                "prose_characters": 0,
                "raw_bytes": 12,
            },
        ]
        unknown = scored.with_columns(
            pl.lit(None, dtype=pl.UInt32).alias("prose_characters")
        )
        assert all(
            row["prose_characters"] is None
            for row in collector.contribution_days(unknown, contributors)
        )

    @staticmethod
    def test_stale_cohort_does_not_request_superseded_head() -> None:
        """Check the accepted revision before requesting credit."""
        earlier = _membership().with_columns(
            pl.col("page_title").alias("full_title"),
        )
        latest = earlier.with_columns(
            pl.lit(31, dtype=pl.Int64).alias("page_revision"),
        )
        with (
            TemporaryDirectory() as temporary,
            patch.object(collector, "collect_revision") as collect,
        ):
            runtime = Path(temporary)
            collector.refresh_current_versions(
                Mock(),
                latest,
                runtime=runtime,
                observed_at=_NOW,
                max_requests=0,
            )
            collector.refresh_current_versions(
                Mock(),
                earlier,
                runtime=runtime,
                observed_at=_NOW - dt.timedelta(minutes=5),
            )
            collect.assert_not_called()
            targets = store.load(runtime)["targets"]
            assert targets["revision_id"].to_list() == [31]

    @staticmethod
    def test_current_failures_rotate_without_retrying_warm_revisions() -> None:
        """Delay failed retries and admit changed heads promptly."""
        with (
            TemporaryDirectory() as temporary,
            patch.object(
                collector,
                "collect_revision",
                side_effect=ValueError("pending"),
            ) as collect,
        ):
            runtime = Path(temporary)
            membership = _membership((
                (1, 30, "乙"),
                (2, 40, "丙"),
            )).with_columns(
                pl.col("page_title").alias("full_title"),
            )
            for _ in range(2):
                collector.refresh_current_versions(
                    Mock(),
                    membership,
                    runtime=runtime,
                    max_requests=1,
                )
            assert [
                call.args[0]["page_id"] for call in collect.call_args_list
            ] == [1, 2]
            assert store.load(runtime)["attempts"].height == 2

            collector.refresh_current_versions(
                Mock(), membership, runtime=runtime
            )
            assert collect.call_count == 2

            changed = membership.with_columns(
                pl
                .when(pl.col("page_id") == 1)
                .then(31)
                .otherwise(pl.col("page_revision"))
                .alias("page_revision"),
            )
            collector.refresh_current_versions(
                Mock(), changed, runtime=runtime
            )
            assert collect.call_args.args[0]["revision_id"] == 31

            clock = Mock(UTC=dt.UTC)
            clock.datetime.now.return_value = dt.datetime.now(
                dt.UTC,
            ) + dt.timedelta(hours=1)
            with patch.object(collector, "dt", clock):
                collector.refresh_current_versions(
                    Mock(),
                    changed,
                    runtime=runtime,
                    max_requests=1,
                )
            assert collect.call_args.args[0]["revision_id"] == 40

    @staticmethod
    def test_hidden_current_revision_discards_cached_credits() -> None:
        """Require readable text before collecting credits again."""
        membership = _membership().with_columns(
            pl.col("page_title").alias("full_title"),
        )
        hidden = pl.DataFrame({"page_id": [1], "revision_id": [30]})
        with (
            TemporaryDirectory() as temporary,
            patch.object(
                collector,
                "collect_revision",
                return_value=_evidence(),
            ) as collect,
        ):
            runtime = Path(temporary)
            store.checkpoint(runtime, evidence=_evidence())
            collector.refresh_current_versions(
                Mock(),
                membership,
                runtime=runtime,
                unavailable_revisions=hidden,
            )
            collect.assert_not_called()
            assert store.load(runtime)["evidence"].is_empty()
            assert store.load(runtime)["targets"]["revision_id"].to_list() == [
                30,
            ]
            collector.refresh_current_versions(
                Mock(),
                membership,
                runtime=runtime,
                unavailable_revisions=hidden.clear(),
            )
            collect.assert_called_once()
            assert store.load(runtime)["evidence"].equals(_evidence())

    def test_current_timeout_leaves_revision_due(self) -> None:
        """Keep a revision due after a transport failure."""
        membership = _membership().with_columns(
            pl.col("page_title").alias("full_title"),
        )
        with (
            TemporaryDirectory() as temporary,
            patch.object(
                collector,
                "collect_revision",
                side_effect=[TimeoutError("Lookup timed out"), _evidence()],
            ) as collect,
        ):
            runtime = Path(temporary)
            with self.assertLogs(collector.__name__, level="WARNING"):
                collector.refresh_current_versions(
                    Mock(),
                    membership,
                    runtime=runtime,
                )
            saved = store.load(runtime)
            assert saved["targets"]["revision_id"].to_list() == [30]
            assert saved["attempts"].is_empty()
            collector.refresh_current_versions(
                Mock(),
                membership,
                runtime=runtime,
            )
            assert store.load(runtime)["evidence"][
                "revision_id"
            ].to_list() == [30]
        assert [
            entry.args[0]["revision_id"] for entry in collect.call_args_list
        ] == [30, 30]

    @staticmethod
    def test_cutoff_is_cached_across_edits_without_attribution() -> None:
        """Keep the cutoff article ID and its retained credit."""
        with (
            TemporaryDirectory() as temporary,
            patch.object(
                collector,
                "collect_revision",
            ) as collect,
            patch.object(
                collector,
                "listing_observations",
                return_value={1: (10, _NOW - dt.timedelta(days=1), False)},
            ) as lookup,
        ):
            runtime = Path(temporary)
            store.checkpoint(runtime, evidence=_evidence(revision=10))
            for revision in (30, 31):
                collector.refresh_rating_cutoffs(
                    Mock(),
                    _membership(((1, revision, "乙"),)),
                    runtime=runtime,
                    observed_at=_NOW,
                )
            lookup.assert_called_once()
            assert lookup.call_args.args[1] == {1: _NOW}
            collect.assert_not_called()
            tables = store.load(runtime)
            assert tables["members"]["revision_id"].to_list() == [10]
            assert tables["evidence"].equals(_evidence(revision=10))
            assert list(runtime.rglob("*.parquet"))

    @staticmethod
    def test_partial_history_does_not_trigger_cutoff_lookup() -> None:
        """Leave cutoffs unknown with incomplete history."""
        with (
            TemporaryDirectory() as temporary,
            patch.object(
                collector.assessment_inference,
                "load",
                return_value={
                    "inference": _inference(_membership()).with_columns(
                        pl.lit("partial").alias("banner_transition_status"),
                        pl.lit("bounded_prefix").alias("reason"),
                    ),
                },
            ),
            patch.object(collector, "listing_observations") as lookup,
        ):
            runtime = Path(temporary)
            collector.refresh_rating_cutoffs(
                Mock(),
                _membership(),
                runtime=runtime,
            )
            lookup.assert_not_called()
            tables = store.load(runtime)
            assert tables["members"]["page_id"].to_list() == [1]
            assert tables["members"]["revision_id"].to_list() == [None]
            assert tables["evidence"].is_empty()

    @staticmethod
    def test_priority_yield_keeps_original_membership_observation() -> None:
        """Stop before a request and retain the actual source clock."""
        with (
            TemporaryDirectory() as temporary,
            patch.object(
                collector,
                "listing_observations",
            ) as lookup,
        ):
            runtime = Path(temporary)
            collector.refresh_rating_cutoffs(
                Mock(),
                _membership(),
                runtime=runtime,
                observed_at=_NOW,
                should_yield=lambda: True,
            )
            lookup.assert_not_called()
            tables = store.load(runtime)
            assert tables["members"]["observed_at"].to_list() == [_NOW]
            assert tables["attempts"].is_empty()

    @staticmethod
    def test_zero_requests_updates_membership_without_querying() -> None:
        """Retain the pending cohort before the cutoff lookup."""
        with (
            TemporaryDirectory() as temporary,
            patch.object(collector, "listing_observations") as lookup,
        ):
            runtime = Path(temporary)
            collector.refresh_rating_cutoffs(
                Mock(),
                _membership(),
                runtime=runtime,
                max_requests=0,
            )
            lookup.assert_not_called()
            tables = store.load(runtime)
            assert tables["members"]["page_id"].to_list() == [1]
            assert tables["members"]["revision_id"].to_list() == [None]
            assert tables["evidence"].is_empty()

    @staticmethod
    def test_failures_rotate_and_successes_resume_without_requests() -> None:
        """Rotate retries for missing replica cutoff rows."""
        with TemporaryDirectory() as temporary:
            runtime = Path(temporary)
            membership = _membership(((1, 10, "乙"), (2, 20, "乙")))
            with patch.object(
                collector,
                "listing_observations",
                side_effect=lambda _site, cutoffs, **_options: dict.fromkeys(
                    cutoffs
                ),
            ) as lookup:
                for expected in (1, 2):
                    collector.refresh_rating_cutoffs(
                        Mock(),
                        membership,
                        runtime=runtime,
                        max_requests=1,
                    )
                    assert lookup.call_args.args[1] == {expected: _NOW}
            assert store.load(runtime)["attempts"][
                "revision_id"
            ].to_list() == [
                None,
                None,
            ]
            with patch.object(
                collector,
                "listing_observations",
                side_effect=[
                    {1: (10, _NOW, False), 2: None},
                    {2: (20, _NOW, False)},
                ],
            ) as lookup:
                collector.refresh_rating_cutoffs(
                    Mock(),
                    membership,
                    runtime=runtime,
                    max_requests=2,
                )
                assert lookup.call_args.args[1] == {1: _NOW, 2: _NOW}
                collector.refresh_rating_cutoffs(
                    Mock(),
                    membership,
                    runtime=runtime,
                    max_requests=2,
                )
                assert lookup.call_args.args[1] == {2: _NOW}
                collector.refresh_rating_cutoffs(
                    Mock(),
                    membership,
                    runtime=runtime,
                    max_requests=2,
                )
                assert lookup.call_count == 2
            saved = store.load(runtime)
            assert saved["members"]["revision_id"].to_list() == [10, 20]
            assert saved["attempts"].is_empty()
            assert saved["evidence"].is_empty()

    @staticmethod
    def test_new_talk_boundary_reuses_an_already_cached_exact_revision() -> (
        None
    ):
        """Keep independent saved tokens when a cutoff changes."""
        with TemporaryDirectory() as directory:
            runtime = Path(directory)
            store.checkpoint(
                runtime,
                members=_members(_membership(), _NOW),
                evidence=_evidence(),
            )
            inference = _inference(_membership()).with_columns(
                pl.lit(199).alias("banner_entry_talk_rev_id"),
                pl.lit(198).alias("banner_prior_talk_rev_id"),
                pl.lit(_NOW - dt.timedelta(hours=1)).alias(
                    "banner_entry_timestamp",
                ),
            )
            with (
                patch.object(
                    collector.assessment_inference,
                    "load",
                    return_value={"inference": inference},
                ),
                patch.object(
                    collector,
                    "listing_observations",
                    return_value={1: (30, _NOW - dt.timedelta(days=1), False)},
                ) as lookup,
                patch.object(
                    local_authorship,
                    "article_history",
                ) as contents,
                patch.object(collector, "collect_revision") as tokens,
            ):
                collector.refresh_rating_cutoffs(
                    Mock(),
                    _membership(),
                    runtime=runtime,
                    observed_at=_NOW,
                )
            lookup.assert_called_once()
            contents.assert_not_called()
            tokens.assert_not_called()
            assert store.load(runtime)["evidence"].height == 1

    def test_hidden_target_never_falls_back_to_an_older_revision(
        self,
    ) -> None:
        """Keep a hidden target pending even with a public parent."""
        earlier = ArticleRevision(
            21,
            _NOW,
            0,
            text_visible=True,
            user_id=1,
            user="Editor",
            comment=None,
            minor=False,
        )
        target = ArticleRevision(
            30,
            _NOW,
            21,
            text_visible=False,
            user_id=None,
            user=None,
            comment=None,
            minor=False,
        )
        text = "Original public text."
        body = RevisionContent(
            1,
            "Game",
            21,
            _NOW,
            hashlib.sha1(text.encode(), usedforsecurity=False).hexdigest(),
            text,
            0,
        )
        with (
            TemporaryDirectory() as temporary,
            patch.object(
                local_authorship,
                "article_history",
                return_value=[earlier, target],
            ),
            patch.object(local_authorship, "read_revision_contents") as read,
        ):
            archive = RevisionStore.for_wiki(Path(temporary), "zhwiki")
            archive.put_content(body.store_fields())
            with self.assertRaisesRegex(ValueError, "exact saved target"):
                collector.collect_revision(
                    {"page_id": 1, "revision_id": 30, "title": "Game"},
                    Mock(**{"dbName.return_value": "zhwiki"}),
                    archive=archive,
                )
            read.assert_not_called()
            assert archive.metadata(30)["status"] == "unavailable"

    @staticmethod
    def test_exact_revision_content_is_scored_with_original_source_time() -> (
        None
    ):
        """Preserve revision provenance without assessment dates."""
        creation = ArticleRevision(
            21,
            _NOW,
            0,
            text_visible=True,
            user_id=1,
            user="First",
            comment=None,
            minor=False,
        )
        current = _NOW + dt.timedelta(hours=2)
        target = ArticleRevision(
            30,
            current,
            21,
            text_visible=True,
            user_id=2,
            user="Second",
            comment=None,
            minor=False,
        )
        tokens = pl.DataFrame(
            {
                "editor": ["1", None, "2"],
                "day": [creation.timestamp.date(), None, current.date()],
                "origin": [21, 21, 30],
                "text": ["aa", "甲", "b"],
            },
            schema=local_authorship.TOKEN_SCHEMA,
        )
        local = local_authorship.LocalAuthorship(
            tokens, "aa甲b", {"1": "First", "2": "Second"}, creation, target
        )
        with patch.object(collector, "replay", return_value=local):
            evidence = collector.collect_revision(
                {"page_id": 1, "revision_id": 30, "title": "Game"},
                Mock(),
                archive=Mock(),
            )
        assert evidence["revision_id"].to_list() == [30]
        assert evidence["revision_timestamp"].item() == current
        assert "date" not in evidence.columns
        assert evidence["eligible_bytes"].item() == 6
        assert [
            (row["editor"], row["share"])
            for row in evidence["contributors"].item()
        ] == [("1", 2 / 6), ("2", 1 / 6)]
