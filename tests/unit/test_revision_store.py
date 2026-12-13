"""Verify exact saved revisions through the raw store."""

# ruff: file-ignore[pytest-unittest-raises-assertion]

import datetime as dt
import json
from contextlib import chdir, nullcontext
from functools import partial
from hashlib import sha1
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import polars as pl
from sqlalchemy import create_engine

from data import project_base, revisions
from data.project_revision_archive import ProjectRevisionArchive
from data.revisions import TALK_INVENTORY_SCHEMA, RevisionStore
from runtime.fetch import talk_revisions
from runtime.fetch.project_observations import project_cycle
from shared.project_base import (
    CATEGORY_SCHEMA,
    MEMBER_SCHEMA,
    PAGES_SCHEMA,
    ProjectBase,
)
from shared.sources import assessment_history
from shared.sources.quarry.projects import query_pages_by_wikiproject
from shared.sources.revisions import RevisionContent, revision_text_cache
from shared.support.files import atomic_json, read_json_object


def _inventory(rows: list[tuple]) -> pl.DataFrame:
    """Build a typed fixture for an exact replica inventory.

    Returns:
        Ordered talk revision rows with current head and visibility.
    """
    return pl.DataFrame(rows, schema=TALK_INVENTORY_SCHEMA, orient="row")


def _source_page(
    page: int, revision: int, stamp: dt.datetime, body: str
) -> dict:
    """Format a public body as a verified Action API response.

    Returns:
        A single-page revision batch with a correct SHA-1 digest.
    """
    return {
        "query": {
            "pages": [
                {
                    "pageid": page,
                    "title": f"Page {page}",
                    "revisions": [
                        {
                            "revid": revision,
                            "parentid": 0,
                            "timestamp": stamp.isoformat(),
                            "sha1": sha1(
                                body.encode(), usedforsecurity=False
                            ).hexdigest(),
                            "slots": {"main": {"content": body}},
                        }
                    ],
                }
            ]
        },
    }


def _observation(
    project: str, stamp: dt.datetime, observed: dt.datetime
) -> ProjectBase:
    """Observe identical numeric IDs on both configured wikis.

    Returns:
        A project statement with an article and its related talk.
    """
    rows = pl.DataFrame(
        [
            {
                "page_id": 11,
                "page_title": "Game",
                "page_namespace": 0,
                "page_revision": 21,
                "page_parent_id": 0,
                "page_deleted": 0,
                "page_is_redirect": 0,
                "page_rev_timestamp": stamp,
                "talk_page_id": 12,
                "talk_revision": 22,
                "talk_parent_id": 0,
                "talk_deleted": 0,
                "talk_rev_timestamp": stamp,
                "membership_project": project,
            }
        ],
        schema=MEMBER_SCHEMA,
    )
    return ProjectBase(
        observed_at=observed,
        members=rows,
        categories=pl.DataFrame(schema=CATEGORY_SCHEMA),
    )


class RevisionStoreTests(TestCase):  # ruff: ignore[too-many-public-methods]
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
        with (
            patch.object(talk_revisions, "revision_metadata") as lookup,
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
        present = {3: {"page_id": 13, "revision_id": 3, "text_visible": True}}
        with (
            patch.object(talk_revisions, "TALK_REVISION_BATCH_SIZE", 1),
            patch.object(talk_revisions, "_MAX_BATCHES", 1),
            patch.object(
                talk_revisions,
                "revision_metadata",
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
        assert archive.mirrored_texts({4: 12}, durable=True) == {4: None}
        assert archive.mirrored_texts({4: 11}, durable=True) == {4: body}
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
        assert archive.mirrored_texts({4: 11}, durable=True) == {4: None}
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
        members = members.with_columns(
            pl.lit(0, dtype=pl.Int64).alias("page_deleted"),
            pl.lit(0, dtype=pl.Int64).alias("page_parent_id"),
            pl.lit(now).alias("page_rev_timestamp"),
        )
        site.dbName.return_value = "zhwiki"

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
        site.simple_request.return_value.submit.side_effect = [
            _source_page(12, 5, now, "First version"),
            _source_page(12, 7, now, "New version"),
        ]
        edited_page = 12
        changed = members.with_columns(
            pl
            .when(pl.col("page_id") == edited_page)
            .then(7)
            .otherwise(pl.col("page_revision"))
            .alias("page_revision"),
        )
        with (
            patch.object(talk_revisions, "revision_metadata") as visibility,
            patch("shared.sources.revisions.revision_metadata") as sql,
        ):
            fill = talk_revisions._fill_revision_bodies  # ruff: ignore[private-member-access] - Check the bounded pass with saved state.
            fill(site, members, archive, None)
            assert site.simple_request.call_args.kwargs["revids"] == [5]
            fill(site, members, archive, None)
            site.simple_request.assert_called_once()
            fill(site, changed, archive, None)
            assert site.simple_request.call_args.kwargs["revids"] == [7]
            visibility.assert_not_called()
            sql.assert_not_called()
        assert archive.article_head_revisions().rows() == [
            (11, 4, True),
            (12, 7, True),
        ]
        assert archive.verified_text(4, page_id=11) == ""  # ruff: ignore[compare-to-empty-string] - A public empty body differs from a miss.
        assert archive.verified_text(5, page_id=12) == "First version"
        assert archive.verified_text(7, page_id=12) == "New version"

    def test_append_and_visibility_are_resolved_from_the_base(self) -> None:
        """Append and redact talk heads without another SQL read."""
        site = Mock()
        members = pl.DataFrame({
            "talk_page_id": [11],
            "talk_revision": [3],
            "talk_deleted": [0],
            "talk_parent_id": [0],
        })
        pages = pl.DataFrame(
            [
                {
                    "page_id": 13,
                    "page_latest": 7,
                    "page_namespace": 103,
                    "page_title": "电子游戏",
                    "deleted": 0,
                    "page_parent_id": 0,
                }
            ],
            schema=PAGES_SCHEMA,
        )

        def refresh(rows: pl.DataFrame) -> bool:
            """Advance the exact pair of member and central talks.

            Returns:
                Whether the selected heads were committed.
            """
            heads = talk_revisions._talk_heads(rows, pages, "zhwiki")  # ruff: ignore[private-member-access] - Verify source selection.
            return talk_revisions._refresh_current_talks(  # ruff: ignore[private-member-access] - Verify source updates.
                site, heads, self.store, None
            )

        with (
            patch.object(
                talk_revisions, "talk_revision_inventory"
            ) as inventory,
            patch.object(talk_revisions, "revision_metadata") as visibility,
        ):
            assert refresh(members)
            versions = dict(self.store.talk_visibility_versions().rows())
            assert set(versions) == {11, 13}
            edited = members.with_columns(
                pl.lit(6, dtype=pl.Int64).alias("talk_revision"),
                pl.lit(3, dtype=pl.Int64).alias("talk_parent_id"),
            )
            assert refresh(edited)
            assert (
                dict(self.store.talk_visibility_versions().rows()) == versions
            )
            body = "here"
            self.store.put_content({
                "revision_id": 6,
                "page_id": 11,
                "text": body,
                "sha1": sha1(body.encode(), usedforsecurity=False).hexdigest(),
            })
            self.store.record_talk_bodies([6])
            restricted = edited.with_columns(pl.lit(1).alias("talk_deleted"))
            assert refresh(restricted)
            after = dict(self.store.talk_visibility_versions().rows())
            assert after[11] != versions[11]
            assert after[13] == versions[13]
            assert self.store.verified_text(6) is None
            assert refresh(restricted)
            assert dict(self.store.talk_visibility_versions().rows()) == after
            assert refresh(edited)
            assert (
                dict(self.store.talk_visibility_versions().rows())[11]
                != after[11]
            )
            inventory.assert_not_called()
            visibility.assert_not_called()
            site.simple_request.assert_not_called()

    def test_moved_history_retires_the_former_owner(self) -> None:
        """Invalidate transfers outside the selected talk group."""
        self.store.record_talk_inventory(
            [11], _inventory([(11, 3, True, 0, 3)])
        )
        old = dict(self.store.talk_visibility_versions().rows())
        invalidated = Mock()
        self.store.record_talk_inventory(
            [13],
            _inventory([(13, 3, True, 0, 3)]),
            invalidate=invalidated,
        )
        assert invalidated.call_args.args[0].rows() == [(11, 3)]
        assert (
            dict(self.store.talk_visibility_versions().rows())[11] != old[11]
        )
        assert self.store.talk_inventory().select(
            "page_id", "revision_id"
        ).rows() == [(13, 3)]

    def test_assessment_scans_reuse_local_talk_metadata(self) -> None:
        """Read confirmed bodies locally after restart."""
        self.store.record_talk_inventory(
            [11],
            _inventory([(11, 3, True, 0, 4), (11, 4, True, 3, 4)]),
        )
        site = Mock()
        site.dbName.return_value = "zhwiki"
        stamp = dt.datetime.now(dt.UTC)
        for revision in [3, 4]:
            text = f"content {revision}"
            self.store.put_content({
                "revision_id": revision,
                "page_id": 11,
                "text": text,
                "timestamp": stamp.isoformat(),
                "title": "Talk:Test",
                "sha1": sha1(text.encode(), usedforsecurity=False).hexdigest(),
            })
        self.store.record_talk_bodies([3, 4])
        restarted = RevisionStore(self.root)
        with (
            revision_text_cache(None, factory=lambda _wiki: restarted),
            patch.object(assessment_history, "talk_revision_rows") as history,
            patch("shared.sources.revisions.revision_metadata") as lookup,
        ):
            rows = list(
                assessment_history.read_talk_revision_batches(
                    site,
                    {11: 4},
                    budget=Mock(admit=Mock(return_value=True)),
                )
            )
            assert [
                [(owner, row.text) for owner, row in group] for group in rows
            ] == [[(11, "content 4"), (11, "content 3")]]
            history.assert_not_called()
            lookup.assert_not_called()
            site.simple_request.assert_not_called()

    def test_cycle_reuses_scoped_subjects_and_talks(self) -> None:
        """Reuse the pinned base without further SQL."""
        runtime = self.root.parent
        stamp = dt.datetime(2026, 11, 23, 12, tzinfo=dt.UTC)
        sites = {language: Mock() for language in ("zh", "en")}
        for code, site in sites.items():
            site.dbName.return_value = code + "wiki"
            site.simple_request.return_value.submit.side_effect = [
                {
                    "query": {
                        "pages": [
                            *_source_page(11, 21, stamp, code + " article")[
                                "query"
                            ]["pages"],
                            *_source_page(12, 22, stamp, code + " talk")[
                                "query"
                            ]["pages"],
                        ]
                    }
                },
            ]
        with (
            chdir(runtime),
            patch.object(talk_revisions, "configure_pywikibot"),
            patch.object(
                talk_revisions,
                "collection_run",
                return_value=nullcontext(Mock()),
            ),
            patch.object(
                talk_revisions.pywikibot,
                "Site",
                side_effect=lambda code, _family: sites[code],
            ),
            patch(
                "shared.sources.quarry.Replica.query",
                side_effect=AssertionError("Duplicate SQL"),
            ),
        ):
            for cycle in [stamp, stamp + dt.timedelta(minutes=15)]:
                for language, project in talk_revisions.PROJECT_DATA_SCOPES:
                    project_base.capture(
                        language + "wiki",
                        cycle,
                        partial(_observation, project, stamp, cycle),
                    )
                with project_cycle(now=cycle):
                    assert talk_revisions.refresh_inputs(
                        cycle,
                        membership_reader=partial(
                            query_pages_by_wikiproject,
                            include_titles=False,
                        ),
                    )
        for code, site in sites.items():
            store = RevisionStore.for_wiki(runtime, code + "wiki")
            assert store.verified_text(21) == code + " article"
            assert store.verified_text(22) == code + " talk"
            assert [
                call.kwargs["revids"]
                for call in site.simple_request.call_args_list
            ] == [[21, 22]]

    def test_unverified_mirror_body_retries_without_losing_neighbors(
        self,
    ) -> None:
        """Commit good heads and retry only a failed historical slot."""
        site = Mock()
        site.dbName.return_value = "enwiki"
        stamp = dt.datetime(2026, 11, 23, 12, tzinfo=dt.UTC)
        members = _observation("Video games", stamp, stamp).members
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        archive = ProjectRevisionArchive(engine, "enwiki")
        archive.initialize()
        store = RevisionStore(
            self.root, wiki="enwiki", project_archive=archive
        )
        store.record_talk_inventory(
            [12], _inventory([(12, 20, True, 0, 22), (12, 22, True, 20, 22)])
        )

        talk, head = 12, 22

        def page(owner: int, revision: int, *, invalid: bool = False) -> dict:
            """Return an API page with optional digest drift."""
            source = _source_page(owner, revision, stamp, "body")
            item = source["query"]["pages"][0]
            row = item["revisions"][0]
            row.update(
                size=4,
                roles=["main"],
                tags=[],
                userid=1,
                user="Editor",
                comment="",
                parentid=20 if revision == head else 0,
            )
            row["slots"]["main"].update(
                contentmodel="wikitext",
                contentformat="text/x-wiki",
                size=4,
                sha1="a" * 40 if invalid else row["sha1"],
            )
            return {**item, "ns": int(owner == talk)}

        fill = talk_revisions._fill_revision_bodies  # ruff: ignore[private-member-access] - Exercise a complete collection slice.
        with (
            patch.object(RevisionStore, "mirror_targets", side_effect=dict),
            patch("shared.sources.project_revision_records._request") as api,
            patch(
                "shared.sources.revisions._rest_revision_response",
                return_value={},
            ) as rest,
        ):
            api.side_effect = [
                {
                    "query": {
                        "pages": [
                            page(11, 21),
                            page(talk, 20, invalid=True),
                            page(talk, head),
                        ]
                    }
                },
                {"query": {"pages": [page(talk, 20)]}},
            ]
            with self.assertLogs(talk_revisions.__name__, "WARNING") as logs:
                fill(site, members, store, None)
            assert "retry: [20]" in logs.output[0]
            reopened = RevisionStore(
                self.root, wiki="enwiki", project_archive=archive
            )
            assert reopened.article_head_revisions().rows() == [(11, 21, True)]
            assert reopened.talk_inventory().select(
                "revision_id", "body_retained"
            ).rows() == [(20, False), (22, True)]
            assert archive.read(20) is None
            assert reopened.verified_text(21) == "body"
            assert reopened.verified_text(22) == "body"
            fill(site, members, reopened, None)
            assert reopened.verified_text(20) == "body"
            assert reopened.talk_inventory()["body_retained"].all()
            assert [set(call.args[1]) for call in api.call_args_list] == [
                {20, 21, 22},
                {20},
            ]
            rest.assert_called_once_with(site, 20)
            site.simple_request.assert_not_called()

    def test_body_audit_repairs_corruption_and_deduplicates(self) -> None:
        """Repair damaged files when heads stay unchanged."""
        site = Mock()
        site.dbName.return_value = "zhwiki"
        stamp = dt.datetime(2026, 11, 23, 12, tzinfo=dt.UTC)
        members = _observation("电子游戏", stamp, stamp).members
        self.store.put_content({
            "page_id": 11,
            "revision_id": 21,
            "text": "Body",
            "sha1": sha1(b"Body", usedforsecurity=False).hexdigest(),
        })
        self.store.path(21, "wikitext.gz").write_bytes(b"corrupt")
        self.store.select_article_revisions(
            pl.DataFrame({"page_id": [11], "revision_id": [21]}),
            pl.Series([21]),
        )
        self.store.record_article_bodies([21])
        site.simple_request.return_value.submit.return_value = _source_page(
            11, 21, stamp, "Body"
        )
        fill = talk_revisions._fill_revision_bodies  # ruff: ignore[private-member-access] - Audit a retained file.
        fill(site, members, self.store, None)
        assert self.store.verified_text(21) == "Body"
        fill(site, members, self.store, None)
        site.simple_request.assert_called_once()

    def test_newer_history_does_not_replace_pinned_heads(self) -> None:
        """Retry pages that changed after the project statement."""
        site = Mock()
        rows = _inventory([(11, 3, True, 0, 5), (11, 5, True, 3, 5)])
        expected = rows.select(
            "page_id", "revision_id", "text_visible", "parent_id"
        ).head(1)
        cursor = self.root / "pending.parquet"
        with patch.object(
            talk_revisions, "talk_revision_inventory", return_value=rows
        ):
            scan = talk_revisions._scan_inventory  # ruff: ignore[private-member-access] - Check head conflicts.
            assert not scan(site, [11], self.store, cursor, heads=expected)
            assert self.store.talk_inventory().is_empty()
            assert scan(site, [11], self.store, cursor, heads=rows.tail(1))
            assert self.store.observed_talk_heads().rows() == [(11, 5, True)]

    def test_recovery_uses_the_requested_snapshot_for_both_wikis(self) -> None:
        """Manual recovery uses the requested immutable captures."""
        boundary = dt.date(2026, 11, 23)
        members = pl.DataFrame({"talk_page_id": [11]})
        snapshot = SimpleNamespace(tables={"members": members})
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
            ) as read,
            patch.object(talk_revisions.pywikibot, "Site"),
            patch.object(talk_revisions, "page_info", return_value=[{}]),
            patch.object(
                talk_revisions,
                "archive",
                return_value=talk_revisions.ScanProgress(complete=True),
            ) as archive,
        ):
            talk_revisions.run(boundary)
        read.assert_any_call("zhwiki", "电子游戏", boundary, runtime=runtime)
        read.assert_any_call(
            "enwiki", "Video games", boundary, runtime=runtime
        )
        assert [item.args[1] for item in archive.call_args_list] == [
            [11],
            [11],
        ]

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
