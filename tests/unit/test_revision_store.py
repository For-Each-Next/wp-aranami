"""Verify exact saved revisions through the raw store."""

# ruff: file-ignore[pytest-unittest-raises-assertion]

import datetime as dt
import json
from contextlib import nullcontext
from hashlib import sha1
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import polars as pl

from data import revisions
from data.revisions import TALK_INVENTORY_SCHEMA, RevisionStore
from runtime.fetch import talk_revisions
from shared.sources.revisions import RevisionContent
from shared.support.files import atomic_json, read_json_object


def _inventory(rows: list[tuple]) -> pl.DataFrame:
    """Build a typed fixture for an exact replica inventory.

    Returns:
        Ordered talk revision rows with current head and visibility.
    """
    return pl.DataFrame(rows, schema=TALK_INVENTORY_SCHEMA, orient="row")


class RevisionStoreTests(TestCase):
    """Keep verified and unavailable observations in shards."""

    def setUp(self) -> None:
        """Create an isolated runtime revision store."""
        self.root = Path(self.enterContext(TemporaryDirectory())) / "revisions"
        self.store = RevisionStore(self.root)

    def test_shard_paths_follow_the_low_two_bytes(self) -> None:
        """Spread new revision files across two hexadecimal levels."""
        assert self.store.path(256, "json") == self.root / "01/00/256.json"
        assert (
            self.store.path(65535, "wikitext.gz")
            == self.root / "FF/FF/65535.wikitext.gz"
        )

    def test_corrupt_text_and_unavailable_revisions_are_distinct(self) -> None:
        """Check the retained hash and keep explicit unavailability."""
        body = "Verified revision"
        revision = {
            "revision_id": 1,
            "page_id": 11,
            "sha1": sha1(body.encode(), usedforsecurity=False).hexdigest(),
            "text": body,
        }
        assert self.store.put_content(revision) == body
        assert self.store.verified_text(1) == body
        assert self.store.metadata(1)["source_bytes"] == len(body.encode())

        source = self.store.path(1, "wikitext.gz")
        source.write_text("corrupt")
        assert self.store.verified_text(1) is None
        assert self.store.metadata(1)["status"] == "available"

        self.store.unavailable(1)
        assert self.store.metadata(1)["status"] == "unavailable"
        assert self.store.verified_text(1) is None
        assert not source.exists()

    def test_single_level_text_is_reused_until_hidden(self) -> None:
        """Read existing files and remove them if visibility changes."""
        body = b"Earlier public revision"
        old = self.root / "01/1.wikitext"
        old.parent.mkdir(parents=True)
        old.write_bytes(body)
        old.with_suffix(".json").write_text(
            json.dumps({
                "schema": 1,
                "wiki": "zhwiki",
                "revision_id": 1,
                "status": "available",
                "sha1": sha1(body, usedforsecurity=False).hexdigest(),
            }),
            encoding="utf-8",
        )
        assert self.store.verified_text(1) == body.decode()
        self.store.unavailable(1)
        assert self.store.verified_text(1) is None
        assert not old.exists()

    def test_talk_archive_resumes_and_commits_the_parquet_index(self) -> None:
        """Resume from the saved revision and deduplicate index rows."""
        cursor = self.root / "cursor.json"
        site = Mock()
        with (
            patch.object(talk_revisions, "TALK_REVISION_BATCH_SIZE", 2),
            patch.object(talk_revisions, "_MAX_BATCHES", 1),
            patch.object(
                talk_revisions,
                "talk_revision_ids",
                side_effect=[[(11, 3), (11, 4)], [(13, 5)]],
            ) as source,
        ):
            options = {"backfill_deadline": monotonic() + 60}
            progress = talk_revisions.archive(
                site,
                [11, 13],
                self.store,
                cursor,
                **options,
            )
            assert (progress.page_id, progress.after, progress.complete) == (
                11,
                4,
                False,
            )
            assert self.store.talk_revisions().rows() == [(11, 3), (11, 4)]
            progress = talk_revisions.archive(
                site,
                [11, 13],
                self.store,
                cursor,
                **options,
            )
            source.assert_called_with(site, [11, 13], after=4, limit=2)
            assert (progress.pages, progress.revisions, progress.complete) == (
                2,
                3,
                True,
            )
            source.reset_mock()
            assert (
                talk_revisions.archive(
                    site,
                    [11, 13],
                    self.store,
                    cursor,
                    **options,
                )
                == progress
            )
            source.assert_not_called()
        self.store.record_talk_revisions([(11, 4)])
        index = self.store.talk_revisions()
        assert index.columns == ["page_id", "talk_page_rev"]
        assert index.rows() == [(11, 3), (11, 4), (13, 5)]

    def test_talk_archive_preserves_the_cursor_on_index_failure(self) -> None:
        """Keep the existing two-field cursor on index failure."""
        cursor = self.root / "cursor.json"
        previous = {"page_id": 11, "after": 4}
        atomic_json(cursor, previous, max_bytes=512)
        site = Mock()
        with (
            patch.object(
                talk_revisions,
                "talk_revision_ids",
                return_value=[(11, 5)],
            ) as source,
            patch.object(
                self.store,
                "record_talk_revisions",
                side_effect=OSError,
            ),
            self.assertRaises(OSError),
        ):
            talk_revisions.archive(site, [11, 13], self.store, cursor)
        source.assert_called_once_with(
            site,
            [11, 13],
            after=4,
            limit=talk_revisions.TALK_REVISION_BATCH_SIZE,
        )
        assert read_json_object(cursor, 512) == previous

    def test_history_versions_change_only_for_affected_talks(self) -> None:
        """Distinguish a normal append from changes to older facts."""
        rows = [(11, 4, True, 0, 4), (13, 6, True, 0, 6)]
        self.store.record_talk_inventory([11, 13], _inventory(rows))
        original = dict(self.store.talk_visibility_versions().rows())

        appended = [(11, 4, True, 0, 8), (11, 8, True, 4, 8)]
        self.store.record_talk_inventory([11], _inventory(appended))
        assert dict(self.store.talk_visibility_versions().rows()) == original

        imported = [*appended, (11, 9, True, 4, 8)]
        self.store.record_talk_inventory([11], _inventory(imported))
        changed = dict(self.store.talk_visibility_versions().rows())
        assert changed[11] != original[11]
        assert changed[13] == original[13]

        hidden = [(11, 4, False, 0, 8), *imported[1:]]
        self.store.record_talk_inventory([11], _inventory(hidden))
        versions = dict(self.store.talk_visibility_versions().rows())
        assert versions[11] != changed[11]
        assert versions[13] == original[13]
        self.store.record_talk_inventory([11], _inventory(hidden[1:]))
        removed = dict(self.store.talk_visibility_versions().rows())
        assert removed[11] != versions[11]
        self.store.record_talk_inventory([11], _inventory(imported))
        restored = dict(self.store.talk_visibility_versions().rows())
        assert restored[11] not in {removed[11], changed[11]}
        assert restored[13] == original[13]

    def test_inventory_slice_commits_only_complete_talks(self) -> None:
        """Keep prior evidence for an unfinished talk."""
        cursor = self.root / "pending.parquet"
        site = Mock()
        with (
            patch.object(talk_revisions, "TALK_REVISION_BATCH_SIZE", 2),
            patch.object(talk_revisions, "_MAX_BATCHES", 1),
            patch.object(
                talk_revisions,
                "talk_revision_inventory",
                side_effect=[
                    _inventory([(11, 3, True, 0, 3), (13, 4, True, 0, 5)]),
                    _inventory([(13, 5, True, 4, 5)]),
                ],
            ) as sql,
        ):
            scan = talk_revisions._scan_inventory  # ruff: ignore[private-member-access] - Exercise the checkpoint boundary.
            assert not scan(site, [11, 13], self.store, cursor)
            assert self.store.talk_visibility_versions()[
                "talk_page_id"
            ].to_list() == [11]
            assert scan(site, [11, 13], self.store, cursor)
        sql.assert_called_with(site, [13], after=4, limit=2)
        assert self.store.talk_revisions().rows() == [
            (11, 3),
            (13, 4),
            (13, 5),
        ]
        assert self.store.observed_talk_heads().rows() == [
            (11, 3, True),
            (13, 5, True),
        ]

    def test_missing_talk_revision_requires_exact_absence(self) -> None:
        """Retire a deleted body and retain a moved revision."""
        body = "source"
        for identifier, owner in ((3, 11), (4, 13)):
            self.store.put_content({
                "revision_id": identifier,
                "page_id": owner,
                "sha1": sha1(body.encode(), usedforsecurity=False).hexdigest(),
                "text": body,
            })
        self.store.record_talk_revisions([(11, 3), (11, 4)])
        self.store.record_talk_inventory(
            [11],
            _inventory([(11, 3, True, 0, 4), (11, 4, True, 3, 4)]),
        )
        before = self.store.talk_visibility_versions()
        site = Mock()
        site.dbName.return_value = "zhwiki"
        site.simple_request.return_value.submit.return_value = {
            "query": {"badrevids": {"3": {"revid": 3, "missing": True}}},
        }
        moved = {
            "page_id": 13,
            "title": "Talk:New owner",
            "timestamp": dt.datetime(2026, 11, 3, tzinfo=dt.UTC),
            "parent_id": 0,
            "text_visible": True,
        }
        exact = _inventory([]).select("page_id", "revision_id", "text_visible")
        with (
            patch.object(
                talk_revisions,
                "revision_text_visibility",
                return_value=exact,
            ),
            patch("shared.sources.revisions.revision_metadata") as lookup,
        ):
            reconcile = talk_revisions._reconcile_inventory  # ruff: ignore[private-member-access] - Exercise the deletion boundary.
            lookup.return_value = {3: {**moved, "page_id": 11}, 4: moved}
            with self.assertRaisesRegex(ValueError, "disagrees"):
                reconcile(site, self.store, [11], _inventory([]))
            assert self.store.talk_visibility_versions().equals(before)
            lookup.return_value = {4: moved}
            reconcile(site, self.store, [11], _inventory([]))
        assert self.store.verified_text(3) is None
        assert self.store.verified_text(4) == body
        assert site.simple_request.call_args.kwargs["revids"] == [3]
        assert self.store.talk_revisions().rows() == [(11, 3), (11, 4)]

    def test_conflicting_partial_scan_restarts_the_talk(self) -> None:
        """Keep the prior version and restart an inconsistent scan."""
        rows = [(13, 3, True, 0, 4), (13, 4, True, 3, 4)]
        self.store.record_talk_inventory([13], _inventory(rows))
        before = self.store.talk_visibility_versions()
        cursor = self.root / "pending.parquet"
        site = Mock()
        present = _inventory(rows[:1]).select(
            "page_id",
            "revision_id",
            "text_visible",
        )
        with (
            patch.object(talk_revisions, "TALK_REVISION_BATCH_SIZE", 1),
            patch.object(talk_revisions, "_MAX_BATCHES", 1),
            patch.object(
                talk_revisions,
                "revision_text_visibility",
                return_value=present,
            ),
            patch.object(
                talk_revisions,
                "talk_revision_inventory",
                side_effect=[
                    _inventory(rows[1:]),
                    _inventory([]),
                    _inventory(rows[:1]),
                ],
            ) as sql,
        ):
            scan = talk_revisions._scan_inventory  # ruff: ignore[private-member-access] - Exercise the checkpoint boundary.
            assert not scan(site, [13], self.store, cursor)
            with self.assertRaises(talk_revisions.InventoryChangedError):
                scan(site, [13], self.store, cursor)
            assert self.store.talk_visibility_versions().equals(before)
            assert not scan(site, [13], self.store, cursor)
        sql.assert_called_with(site, [13], after=0, limit=1)

    def test_article_coverage_migrates_cached_bodies_and_clears_restrictions(
        self,
    ) -> None:
        """Keep superseded archive text until a verified restriction."""
        archive = RevisionStore.for_wiki(self.root, "zhwiki")
        cache = archive.article_cache
        assert cache is not None
        body = "content"
        revision = {
            "revision_id": 4,
            "page_id": 11,
            "sha1": sha1(body.encode(), usedforsecurity=False).hexdigest(),
            "text": body,
        }
        selected = pl.DataFrame({"page_id": [11], "revision_id": [4]})
        revisions._ARTICLE_HEADS.write(  # ruff: ignore[private-member-access] - Seed the former coverage index contract.
            cache.root / "heads.parquet",
            selected.with_columns(body_retained=pl.lit(value=True)),
        )
        cache.put_content(revision)
        assert archive.verified_text(4, page_id=11) == body
        assert archive.article_head_revisions()["body_retained"].to_list() == [
            False,
        ]
        archive.select_article_revisions(selected, selected["revision_id"])
        assert not archive.reuse_article_body(4, 12)
        assert archive.reuse_article_body(4, 11)
        archive.record_article_bodies([4])
        assert archive.article_head_revisions().rows() == [(11, 4, True)]
        assert archive.path(4, "wikitext.gz").exists()
        assert cache.verified_text(4) is None
        current = selected.with_columns(
            pl.lit(5, dtype=pl.Int64).alias("revision_id"),
        )
        archive.select_article_revisions(current, current["revision_id"])
        assert archive.verified_text(4) == body

        cache.put_content(revision)
        archive.unavailable(4)
        assert archive.verified_text(4) is None
        assert cache.verified_text(4) is None
        assert archive.metadata(4)["page_id"] == revision["page_id"]

        restricted = archive.metadata(4)["restricted_at_ns"]
        stale = {**revision, "read_started_ns": restricted - 1}
        with self.assertRaises(PermissionError):
            archive.put_content(stale)
        cache.put_content(stale)
        assert archive.verified_text(4) is None
        assert not archive.reuse_article_body(4, 11)
        restored = {**revision, "read_started_ns": restricted + 1}
        assert archive.put_content(restored) == body
        assert archive.verified_text(4) == body

    def test_current_article_pass_downloads_only_missing_heads(self) -> None:
        """Archive each readable head and keep earlier revisions."""
        archive = RevisionStore.for_wiki(self.root, "zhwiki")
        site = Mock()
        members = pl.DataFrame({
            "page_id": [11, 12, 13, 14],
            "page_revision": [4, 5, None, 6],
            "page_namespace": [0, 0, 0, 0],
            "page_is_redirect": [False, False, False, True],
        })
        now = dt.datetime.now(dt.UTC)

        def content(
            page_id: int,
            revision_id: int,
            text: str,
        ) -> RevisionContent:
            """Build a verified exact API revision for the fixture.

            Returns:
                The visible article revision with its exact digest.
            """
            return RevisionContent(
                page_id,
                f"Article {page_id}",
                revision_id,
                now,
                sha1(text.encode(), usedforsecurity=False).hexdigest(),
                text,
            )

        assert archive.article_cache is not None
        archive.article_cache.put_content(content(11, 4, "").store_fields())
        visible = pl.DataFrame({
            "page_id": [11, 12, 12],
            "revision_id": [4, 5, 7],
            "text_visible": [True, True, True],
        })
        edited_page = 12
        changed = members.with_columns(
            pl
            .when(pl.col("page_id") == edited_page)
            .then(7)
            .otherwise(pl.col("page_revision"))
            .alias("page_revision"),
        )
        with (
            patch.object(
                talk_revisions,
                "revision_text_visibility",
                return_value=visible,
            ),
            patch.object(
                talk_revisions,
                "read_revision_contents",
                side_effect=[
                    {5: content(12, 5, "First version")},
                    {7: content(12, 7, "New version")},
                ],
            ) as fetch,
        ):
            fill = talk_revisions._fill_article_bodies  # ruff: ignore[private-member-access] - Check the bounded pass with saved state.
            fill(site, members, archive, None)
            fetch.assert_called_once_with(
                site,
                {5: 12},
                require_availability=True,
                use_cache=False,
            )
            fill(site, members, archive, None)
            fetch.assert_called_once()
            fetch.reset_mock()
            fill(site, changed, archive, None)
            fetch.assert_called_once_with(
                site,
                {7: 12},
                require_availability=True,
                use_cache=False,
            )
        assert archive.article_head_revisions().rows() == [
            (11, 4, True),
            (12, 7, True),
        ]
        assert archive.verified_text(4, page_id=11) == ""  # ruff: ignore[compare-to-empty-string] - A public empty body differs from a miss.
        assert archive.verified_text(5, page_id=12) == "First version"
        assert archive.verified_text(7, page_id=12) == "New version"

    def test_maintenance_uses_chinese_snapshot_for_assessments(self) -> None:
        """Advance grade history during scheduled maintenance."""
        now = dt.datetime(2026, 11, 23, 4, tzinfo=dt.UTC)
        observed = now.replace(hour=0, minute=1)
        members = pl.DataFrame({"talk_page_id": [11]})
        snapshot = SimpleNamespace(
            tables={"members": members},
            manifest={"finished_at": observed.isoformat()},
        )
        site = Mock()
        runtime = self.root.parent
        with (
            patch.object(talk_revisions.Path, "cwd", return_value=runtime),
            patch.object(talk_revisions, "configure_pywikibot"),
            patch.object(
                talk_revisions,
                "collection_run",
                return_value=nullcontext(),
            ),
            patch.object(
                talk_revisions,
                "read_snapshot",
                return_value=snapshot,
            ),
            patch.object(talk_revisions.pywikibot, "Site", return_value=site),
            patch.object(talk_revisions, "page_info", return_value=[{}]),
            patch.object(
                talk_revisions,
                "archive",
                return_value=talk_revisions.ScanProgress(complete=True),
            ),
            patch.object(
                talk_revisions.assessment_history,
                "refresh",
            ) as refresh,
            patch.object(
                talk_revisions.revision_timeline,
                "refresh",
            ) as timeline,
        ):
            talk_revisions.run(now)
            talk_revisions.run(now, backfill=observed.date())
        refresh.assert_called_once_with(
            site,
            members,
            runtime=runtime,
            observed_at=observed,
        )
        timeline.assert_called_once_with(site, members, runtime=runtime)

    def test_english_archive_indexes_only_latest_revisions(self) -> None:
        """Resume English scans while retaining earlier observations."""
        cursor = self.root / "latest.json"
        site = Mock(code="en")
        self.store.record_talk_revisions([(11, 2)])
        with (
            patch.object(talk_revisions, "_LATEST_PAGE_BATCH", 2),
            patch.object(talk_revisions, "_MAX_BATCHES", 1),
            patch.object(talk_revisions, "talk_revision_ids") as history,
            patch.object(
                talk_revisions,
                "latest_talk_revision_ids",
                side_effect=[[(11, 4), (13, 5)], [(17, 6)]],
            ) as latest,
        ):
            progress = talk_revisions.archive(
                site,
                [11, 13, 17],
                self.store,
                cursor,
            )
            assert (progress.page_id, progress.after, progress.complete) == (
                17,
                0,
                False,
            )
            latest.assert_called_once_with(site, [11, 13])
            progress = talk_revisions.archive(
                site,
                [11, 13, 17],
                self.store,
                cursor,
            )
            latest.assert_called_with(site, [17])
            history.assert_not_called()
        assert (progress.pages, progress.revisions, progress.complete) == (
            3,
            3,
            True,
        )
        assert self.store.talk_revisions().rows() == [
            (11, 2),
            (11, 4),
            (13, 5),
            (17, 6),
        ]
