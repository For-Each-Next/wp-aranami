"""Verify all-time recognition retention and honest coverage."""

# Fixture counts describe exact storage contracts.
# ruff: file-ignore[magic-value-comparison, pytest-unittest-raises-assertion]

from __future__ import annotations

import datetime as dt
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import polars as pl

from data.articles import history_store, milestone_store as store
from shared.assessment_profiles import assessment_profile
from tasks.articles import milestones


def events() -> pl.DataFrame:
    """Return old DYK, dated quality, and undated status."""
    return pl.DataFrame({
        "page_id": [1, 2, 3, 4],
        "title": ["Old DYK", "GA", "Bplus", "Unknown"],
        "talk_page_id": [11, 12, 13, 14],
        "revision_id": [101, 102, 103, 104],
        "kind": ["dyk", "quality", "quality", "quality"],
        "date": [
            dt.date(2006, 1, 1),
            dt.date(2025, 1, 1),
            dt.date(2025, 2, 1),
            None,
        ],
        "grade": [None, "GA", "Bplus", "FA"],
        "action": ["appeared", "added", "added", "added"],
        "parameter": ["dyk1", "action1", "action2", "assessment"],
    })


class RecognitionStoreTests(TestCase):
    """Keep records whose evidence remains incomplete."""

    def setUp(self) -> None:
        """Allocate isolated durable recognition storage."""
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "records.parquet"

    def test_all_time_inventory_includes_unattributed_rows(
        self,
    ) -> None:
        """Include old DYK and unknown dates in incomplete coverage."""
        rows = store.sync_events(events(), self.path)
        counts = store.coverage(rows)
        assert counts["total"] == 4
        assert counts["completed"] == 0
        assert counts["missing_dates"] == 1
        assert counts["missing_contributors"] == 1
        assert (
            rows.filter(pl.col("grade") == "Bplus")["nominator_status"].item()
            == "not_applicable"
        )

    def test_undated_bplus_does_not_consume_other_grade_lookup_budget(
        self,
    ) -> None:
        """Keep Bplus out of the date lookup budget."""
        unknown = events().filter(pl.col("date").is_null())
        selected = pl.concat([
            unknown.with_columns(
                pl.lit("Bplus").alias("grade"),
                pl.lit("Bplus unknown").alias("title"),
                pl.lit(5, dtype=pl.Int64).alias("page_id"),
            ),
            unknown,
        ])
        with patch.object(
            milestones,
            "lookup_milestone",
            return_value={
                "status": "unresolved",
                "reason": "fixture",
                "lookup_cursor": "",
            },
        ) as lookup:
            milestones.enrich_milestones(
                selected,
                object(),
                path=self.path,
                max_requests=1,
            )
        lookup.assert_called_once()
        assert lookup.call_args.args[1]["grade"] == "FA"
        bplus = store.load(self.path).filter(pl.col("grade") == "Bplus")
        assert bplus["date"].to_list() == [None]
        assert bplus["date_status"].to_list() == ["pending"]

    def test_same_source_skips_recalculation_and_rewrite(self) -> None:
        """Keep the exact saved checkpoint when no input changed."""
        rows = store.sync_events(events(), self.path)
        with (
            patch.object(store, "load", wraps=store.load) as read,
            patch.object(store, "stage_table", side_effect=AssertionError),
        ):
            result = store.sync_events(events(), self.path)
        read.assert_called_once_with(self.path)
        assert result.equals(rows)

    def test_rollback_resets_only_the_affected_cursor(self) -> None:
        """A restored lower revision changes the lookup source too."""
        rows = store.sync_events(events(), self.path)
        old = rows.filter(pl.col("page_id") == 1).row(0, named=True)
        store.merge_save(
            self.path,
            store.apply_lookup(
                old, {"lookup_cursor": "next", "status": "pending"}
            ),
        )
        revised = events().with_columns(
            pl
            .when(pl.col("page_id") == 1)
            .then(50)
            .otherwise(pl.col("revision_id"))
            .alias("revision_id")
        )
        refreshed = store.sync_events(revised, self.path)
        changed = refreshed.filter(pl.col("page_id") == 1)
        assert changed["lookup_cursor"].item() == "{}"
        assert changed["revision_id"].item() == 50
        assert refreshed.filter(pl.col("page_id") != 1).equals(
            rows.filter(pl.col("page_id") != 1)
        )

    def test_withdrawn_sources_purge_credit_and_cursor_evidence(self) -> None:
        """Remove only events relying on restricted revision proofs."""
        rows = store.sync_events(
            events().with_columns(
                pl.when(pl.col("page_id") == 2).then(200).alias("oldid"),
            ),
            self.path,
        )
        for page, evidence in (
            (
                3,
                {
                    "sources": [
                        {
                            "title": "Wikipedia:Proof",
                            "revision_id": 300,
                            "url": "https://zh.wikipedia.org/w/index.php?oldid=300",
                        }
                    ]
                },
            ),
            (4, {"lookup_cursor": '{"proof":{"revision_id":400}}'}),
        ):
            row = rows.filter(pl.col("page_id") == page).row(0, named=True)
            store.merge_save(self.path, store.apply_lookup(row, evidence))
        store.invalidate(self.path, {200: 2, 300: 3, 400: 4})
        assert store.load(self.path)["page_id"].to_list() == [1]
        with patch.object(store, "stage_table", side_effect=AssertionError):
            store.invalidate(self.path, {400: 4})
        store.invalidate(self.path, {101: 11})
        assert store.load(self.path).is_empty()
        assert store.sync_events(events(), self.path).height == 4

    def test_badge_provenance_follows_actual_assessment_source(self) -> None:
        """Identify talk, subject and separate public assessment IDs."""
        stamp = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
        members = pl.DataFrame({
            "page_id": [1, 2, 3, 4],
            "page_revision": [11, 12, 13, 14],
            "page_deleted": [0] * 4,
            "talk_page_id": [21, 22, 23, 24],
            "talk_revision": [31, 32, 33, 34],
            "talk_deleted": [0, 0, 0, 1],
            "pa_page_revision": [31, 12, 53, 34],
            "full_title": ["One", "Two", "Three", "Four"],
            "pa_class": ["特色列表"] * 4,
        })
        rows = store.sync_current_assessments(
            members,
            self.path,
            observed_at=stamp,
            profile=assessment_profile("zhwiki", "电子游戏"),
        ).sort("page_id")
        assert rows["date"].null_count() == 3
        assert rows["page_id"].to_list() == [1, 2, 3]
        assert rows["revision_id"].to_list() == [31, None, None]
        assert rows["talk_page_id"].to_list() == [21, None, None]
        assert [links[0]["title"] for links in rows["sources"].to_list()] == [
            "Talk:One",
            "Two",
            "Special:PermanentLink/53",
        ]
        store.invalidate(self.path, {53: 23})
        assert store.load(self.path).sort("page_id")["page_id"].to_list() == [
            1,
            2,
        ]

    def test_unchanged_merge_reads_once_and_preserves_saved_bytes(
        self,
    ) -> None:
        """Keep unchanged evidence and its durable checkpoint."""
        rows = store.sync_events(events(), self.path)
        payload = self.path.read_bytes()
        modified = self.path.stat().st_mtime_ns
        with patch.object(store, "load", wraps=store.load) as read:
            result = store.merge_save(self.path, rows)
        read.assert_called_once_with(self.path)
        assert result.equals(rows)
        assert self.path.read_bytes() == payload
        assert self.path.stat().st_mtime_ns == modified

    def test_unchanged_facts_with_new_checkpoint_are_persisted(self) -> None:
        """Keep new observation times even when article facts match."""
        rows = store.sync_events(events(), self.path)
        observed = rows["updated_at"].max() + dt.timedelta(seconds=1)
        refreshed = rows.with_columns(
            pl
            .lit(observed.isoformat())
            .str.to_datetime(time_zone="UTC")
            .alias("updated_at"),
        )
        store.merge_save(self.path, refreshed)
        assert store.load(self.path)["updated_at"].min() == observed

    def test_symlinked_parent_cannot_create_a_store_lock(self) -> None:
        """Reject unsafe write paths before creating their lock file."""
        records = store.sync_events(events(), self.path)
        target = self.path.parent / "target"
        target.mkdir()
        linked = self.path.parent / "linked"
        linked.symlink_to(target, target_is_directory=True)
        with self.assertRaises(OSError):
            store.merge_save(linked / "recognition.parquet", records)
        assert list(target.iterdir()) == []

    def test_explicit_evidence_completes_fields_without_inventing_declarations(
        self,
    ) -> None:
        """Require source credits and computed quality authors."""
        rows = store.sync_events(events(), self.path)
        dyk = rows.filter(pl.col("kind") == "dyk").row(0, named=True)
        updated = store.apply_lookup(
            dyk,
            {
                "nominator": "Nominator",
                "question": "Which game?",
                "contributors": ["Writer"],
                "nomination_link": "Wikipedia:DYK#Old DYK",
                "status": "complete",
            },
        )
        rows = store.merge_save(self.path, updated)
        assert (
            rows.filter(pl.col("kind") == "dyk")["status"].item() == "complete"
        )
        assert (
            rows.filter(pl.col("kind") == "dyk")["main_author"].item() is None
        )
        ga = rows.filter(pl.col("grade") == "GA").row(0, named=True)
        rows = store.merge_save(
            self.path,
            store.apply_lookup(
                ga,
                {
                    "authors": ["Writer"],
                    "status": "unresolved",
                    "reason": "nomination_missing",
                },
            ),
        )
        assert (
            rows.filter(pl.col("grade") == "GA")["status"].item()
            == "unresolved"
        )
        assert store.coverage(rows)["completed"] == 1

    def test_refresh_never_erases_known_credits_or_source_revisions(
        self,
    ) -> None:
        """Retain discoveries absent from unchanged talk text."""
        rows = store.sync_events(events(), self.path)
        row = rows.filter(pl.col("kind") == "dyk").row(0, named=True)
        store.merge_save(
            self.path,
            store.apply_lookup(
                row,
                {
                    "contributors": ["Writer"],
                    "question": "Which game?",
                    "status": "pending",
                    "lookup_cursor": "continue_here",
                },
            ),
        )
        rows = store.sync_events(events(), self.path)
        row = rows.filter(pl.col("kind") == "dyk").row(0, named=True)
        assert row["contributors"] == ["Writer"]
        assert row["lookup_cursor"] == "continue_here"
        assert row["sources"][0]["revision_id"] == 101

    def test_resolved_unknown_identity_merges_later_dated_history(
        self,
    ) -> None:
        """Resolve dates without duplicate recognition records."""
        raw = events().filter(pl.col("date").is_null())
        row = store.sync_events(raw, self.path).row(0, named=True)
        store.merge_save(
            self.path,
            store.apply_lookup(
                row,
                {
                    "date": dt.date(2020, 1, 1),
                    "nominator": "Nominator",
                    "status": "pending",
                },
            ),
        )
        later = raw.with_columns(
            pl.lit(dt.date(2020, 1, 1)).alias("date"),
            pl.lit(200).alias("revision_id"),
        )
        rows = store.sync_events(later, self.path)
        assert rows.height == 1
        assert len(rows["sources"].item()) == 2
        projected = store.project(raw, rows)
        assert projected["date"].item() == dt.date(2020, 1, 1)
        assert projected["nominator"].item() == "Nominator"

    def test_badge_without_history_keeps_unknown_listing_date(self) -> None:
        """Retain assessments without inventing promotion dates."""
        stamp = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
        rows = store.sync_current_assessments(
            pl.DataFrame({
                "page_id": [1],
                "full_title": ["Unknown date"],
                "pa_class": ["特色列表"],
            }),
            self.path,
            observed_at=stamp,
            profile=assessment_profile("zhwiki", "电子游戏"),
        )
        assert rows["date"].item() is None
        assert rows["assessment_observed_at"].item() == stamp
        assert rows["status"].item() != "complete"

    def test_fresh_computed_authors_win_over_retained_authors(self) -> None:
        """Use current saved contributor evidence during projection."""
        raw = events().filter(pl.col("grade") == "GA")
        rows = store.sync_events(
            raw.with_columns(
                pl.lit(["Old"]).alias("authors"),
            ),
            self.path,
        )
        fresh = raw.with_columns(pl.lit(["Current"]).alias("authors"))
        assert store.project(fresh, rows)["authors"].item().to_list() == [
            "Current",
        ]

    def test_generic_actions_preserve_explicit_nomination_provenance(
        self,
    ) -> None:
        """Retain review and homepage events in one durable table."""
        source = {
            "title": "Wikipedia:Good article nominations",
            "revision_id": 99,
            "url": "https://zh.wikipedia.org/w/index.php?oldid=99",
        }
        rows = pl.DataFrame(
            {
                "page_id": [8, 8, 8],
                "title": ["Game"] * 3,
                "date": [dt.date(2026, 1, 1)] * 3,
                "kind": ["review", "news", "history"],
                "action": ["nominated", "appeared", "appeared"],
                "action_type": ["GAN", "ITN", "OTD"],
                "sources": [[source]] * 3,
            },
            schema_overrides={"sources": store.SCHEMA["sources"]},
        )
        saved = store.sync_events(rows, self.path)
        assert saved.height == 3
        assert saved["sources"].to_list() == [[source]] * 3
        assert store.read_events(self.path).height == 3

    def test_incomplete_milestone_schema_is_rejected(self) -> None:
        """Reject incomplete records while preserving their bytes."""
        legacy = self.path.with_name("legacy.parquet")
        rows = store.sync_events(events(), legacy)
        rows.drop(
            "action_type",
            "question",
            "question_status",
            "occurred_at",
            "oldid",
        ).write_parquet(legacy)
        original = legacy.read_bytes()
        with self.assertRaises(ValueError):
            store.load(legacy)
        assert legacy.read_bytes() == original

    def test_inventory_keeps_events_erased_from_newer_talk_revision(
        self,
    ) -> None:
        """Retain old events without membership filters."""
        path = self.path.with_name("history.parquet")
        source = {
            "page_id": 9,
            "title": "Departed",
            "talk_page_id": 10,
            "revision_id": 11,
            "observed_at": dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
            "contract": "a" * 64,
            "events": [
                {
                    "kind": "dyk",
                    "date": dt.date(2006, 1, 1),
                    "action": "appeared",
                    "parameter": "dykdate",
                },
            ],
        }
        history_store.merge_save(
            path,
            pl.DataFrame([source], schema=history_store.SCHEMA),
        )
        source.update(
            revision_id=12,
            events=[],
            observed_at=dt.datetime(2026, 1, 2, tzinfo=dt.UTC),
        )
        history_store.merge_save(
            path,
            pl.DataFrame([source], schema=history_store.SCHEMA),
        )
        retained = (
            history_store
            .read_versions(path)
            .explode("events", empty_as_null=False)
            .unnest("events")
        )
        assert retained.height == 1
        assert retained["revision_id"].item() == 11
        assert store.sync_events(retained, self.path).height == 1

    def test_invalid_credit_cannot_replace_durable_records(self) -> None:
        """Reject unsafe account fields before atomic persistence."""
        row = store.sync_events(events(), self.path).row(0, named=True)
        original = self.path.read_bytes()
        with self.assertRaises(ValueError):
            store.merge_save(
                self.path,
                store.apply_lookup(row, {"nominator": "Bad|name"}),
            )
        assert self.path.read_bytes() == original
