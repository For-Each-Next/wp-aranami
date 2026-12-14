"""Verify resumable project histories with offline SQLite."""

# The fixtures use exact identifiers.
# ruff: file-ignore[magic-value-comparison,pytest-unittest-raises-assertion]

from __future__ import annotations

import datetime as dt
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time_ns
from unittest import TestCase
from unittest.mock import patch

import polars as pl
from sqlalchemy import (
    Column,
    Integer,
    LargeBinary,
    MetaData,
    Table,
    create_engine,
    delete,
    insert,
    update,
)
from wiki_fixtures import OfflineSite

from data.project_revision_archive import ProjectRevisionArchive
from data.revision_invalidations import restriction_identity
from runtime.fetch import project_revisions
from shared.sources.quarry import Replica, revisions
from shared.support.files import read_json_object

_OLDER = "20260101000000"
_NEWER = "20260102000000"


class ProjectRevisionCollectionTests(TestCase):
    """Verify project scope, visibility, and exact deferred work."""

    def setUp(self) -> None:
        """Build independent archive and replica databases."""
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.runtime = Path(temp.name)
        self.site = OfflineSite("zh", "wikipedia")
        archive_engine = create_engine("sqlite+pysqlite://")
        self.addCleanup(archive_engine.dispose)
        self.archive = ProjectRevisionArchive(archive_engine, "zhwiki")
        self.archive.initialize()

        self.engine = create_engine("sqlite+pysqlite://")
        self.addCleanup(self.engine.dispose)
        schema = MetaData()
        page = Table(
            "page",
            schema,
            Column("page_id", Integer, primary_key=True),
            Column("page_namespace", Integer),
            Column("page_title", LargeBinary),
        )
        self.revisions = Table(
            "revision",
            schema,
            Column("rev_id", Integer, primary_key=True),
            Column("rev_page", Integer),
            Column("rev_timestamp", LargeBinary),
            Column("rev_parent_id", Integer),
            Column("rev_deleted", Integer),
            Column("rev_len", Integer, default=100),
        )
        schema.create_all(self.engine)
        with self.engine.begin() as connection:
            connection.execute(
                insert(page),
                [
                    {"page_id": 1, "page_namespace": 0, "page_title": b"Game"},
                    {"page_id": 2, "page_namespace": 1, "page_title": b"Game"},
                    {
                        "page_id": 4,
                        "page_namespace": 10,
                        "page_title": b"Game",
                    },
                    {
                        "page_id": 8,
                        "page_namespace": 0,
                        "page_title": b"Former",
                    },
                ],
            )
            connection.execute(
                insert(self.revisions),
                [
                    {
                        "rev_id": 11,
                        "rev_page": 1,
                        "rev_timestamp": _OLDER.encode(),
                        "rev_parent_id": 0,
                        "rev_deleted": 0,
                    },
                    {
                        "rev_id": 12,
                        "rev_page": 1,
                        "rev_timestamp": _OLDER.encode(),
                        "rev_parent_id": 11,
                        "rev_deleted": 0,
                    },
                    {
                        "rev_id": 13,
                        "rev_page": 1,
                        "rev_timestamp": _NEWER.encode(),
                        "rev_parent_id": 12,
                        "rev_deleted": 0,
                    },
                    {
                        "rev_id": 21,
                        "rev_page": 2,
                        "rev_timestamp": _OLDER.encode(),
                        "rev_parent_id": 0,
                        "rev_deleted": 0,
                    },
                    {
                        "rev_id": 22,
                        "rev_page": 2,
                        "rev_timestamp": _NEWER.encode(),
                        "rev_parent_id": 21,
                        "rev_deleted": 0,
                    },
                    {
                        "rev_id": 41,
                        "rev_page": 4,
                        "rev_timestamp": _OLDER.encode(),
                        "rev_parent_id": 0,
                        "rev_deleted": 0,
                    },
                ],
            )
        replica = Replica("zhwiki")
        replica._engine = self.engine  # ruff: ignore[private-member-access]
        self.enterContext(
            patch.object(revisions, "_replica", return_value=replica),
        )
        self.fetch = self.enterContext(
            patch.object(
                project_revisions,
                "read_project_revision_records",
                side_effect=self._source,
            ),
        )
        self.members = pl.DataFrame({
            "page_id": [1, 4, 8],
            "page_namespace": [0, 10, 0],
            "page_is_redirect": [False, False, True],
            "page_rev_latest": [13, 41, 81],
            "talk_page_id": [2, None, None],
            "talk_page_latest": [22, None, None],
        })

    @staticmethod
    def _record(
        identifier: int,
        page_id: int,
        *,
        missing: bool = False,
    ) -> dict:
        """Build a complete public record or a confirmed absent ID.

        Returns:
            An exact record accepted by the archive.
        """
        content = f"source for {identifier}"
        stamp = dt.datetime.strptime(
            _NEWER if identifier in {13, 22} else _OLDER, "%Y%m%d%H%M%S"
        ).replace(
            tzinfo=dt.UTC,
        )
        title = {1: "Game", 2: "Talk:Game", 4: "Template:Game", 8: "Former"}
        return {
            "revision_id": identifier,
            "page_id": page_id,
            "namespace": None
            if missing
            else {1: 0, 2: 1, 4: 10, 8: 0}[page_id],
            "timestamp": None if missing else stamp.isoformat(),
            "title": None if missing else title[page_id],
            "parent_id": None
            if missing
            else {12: 11, 13: 12, 22: 21}.get(identifier, 0),
            "status": "missing" if missing else "available",
            "observed_ns": time_ns(),
            "hidden_fields": [],
            "comment": "Public summary",
            "user": "Editor",
            "user_id": 42,
            "slots": {}
            if missing
            else {
                "main": {
                    "status": "available",
                    "text": content,
                    "model": "wikitext",
                    "format": "text/x-wiki",
                    "sha1": hashlib.sha1(
                        content.encode(),
                        usedforsecurity=False,
                    ).hexdigest(),
                    "size": len(content),
                },
            },
        }

    def _source(
        self, _site: OfflineSite, requested: dict[int, int], **_options: object
    ) -> dict:
        """Supply requested records, including a deleted former edit.

        Returns:
            Complete source records keyed by exact requested IDs.
        """
        current = revisions.project_revision_observations(self.site, requested)
        return {
            identifier: self._record(
                identifier,
                page,
                missing=identifier not in current,
            )
            for identifier, page in requested.items()
        }

    def _refresh(self, *, historical: bool = True) -> bool:
        """Run one slice against the saved-format membership fixture.

        Returns:
            Whether the project traversal has finished.
        """
        return project_revisions.refresh(
            self.archive,
            self.site,
            self.members,
            runtime=self.runtime,
            should_yield=lambda: False,
            historical=historical,
        )

    def test_history_keyset_covers_equal_times_and_excludes_other_pages(
        self,
    ) -> None:
        """Preserve same-second edits and separate neighboring pages."""
        with patch.object(revisions, "PROJECT_REVISION_BATCH_SIZE", 2):
            selected = revisions.project_revision_history(
                self.site,
                [1, 2],
                after=(_OLDER, 11),
            )
        assert [row.revision_id for row in selected] == [12, 13]
        selected = revisions.project_revision_history(
            self.site,
            [1, 2],
            after=(_NEWER, 13),
        )
        assert [row.revision_id for row in selected] == [21, 22]

    def test_backfill_reads_daily_snapshot_revision_aliases(self) -> None:
        """Collect full histories from the daily snapshot reader."""
        self.members = self.members.rename({
            "page_rev_latest": "rev_id",
            "talk_page_latest": "talk_page_rev",
        })
        assert self._refresh()
        assert list(self.archive.known_revisions()) == [11, 12, 13, 21, 22]
        assert (
            self.archive.read(13)["slots"]["main"]["text"] == "source for 13"
        )
        assert (
            self.archive.read(22)["slots"]["main"]["text"] == "source for 22"
        )

    def test_chinese_backfill_keeps_batching_until_due_work_finishes(
        self,
    ) -> None:
        """Resume a busy Chinese article in the next window."""
        history = range(100, 140)
        with self.engine.begin() as connection:
            connection.execute(
                insert(self.revisions),
                [
                    {
                        "rev_id": identifier,
                        "rev_page": 1,
                        "rev_timestamp": _OLDER.encode(),
                        "rev_parent_id": 0,
                        "rev_deleted": 0,
                    }
                    for identifier in history
                ],
            )
        with (
            patch.object(revisions, "PROJECT_REVISION_BATCH_SIZE", 1),
            patch.object(project_revisions, "PROJECT_REVISION_BATCH_SIZE", 1),
        ):
            assert not project_revisions.refresh(
                self.archive,
                self.site,
                self.members,
                runtime=self.runtime,
                should_yield=lambda: self.fetch.call_count >= 5,
            )
            saved = self.archive.known_revisions()
            assert saved
            self.fetch.reset_mock()
            assert self._refresh()
        assert not any(
            saved.keys() & call.args[1].keys()
            for call in self.fetch.call_args_list
        )
        assert list(self.archive.known_revisions()) == [
            11,
            12,
            13,
            21,
            22,
            *history,
        ]

    def test_backfill_reuses_heads_and_retires_restricted_or_deleted_bodies(
        self,
    ) -> None:
        """Archive both histories and reconcile a former member."""
        assert self._refresh(historical=False)
        assert list(self.archive.known_revisions()) == [13, 22]
        assert self._refresh()
        assert list(self.archive.known_revisions()) == [11, 12, 13, 21, 22]
        assert set(self.fetch.call_args_list[-1].args[1]) == {11, 12, 21}
        self.archive.put_batch([self._record(81, 8)])
        with self.engine.begin() as connection:
            connection.execute(
                update(self.revisions)
                .where(self.revisions.c.rev_id == 12)
                .values(rev_deleted=6),
            )
            connection.execute(
                delete(self.revisions).where(self.revisions.c.rev_id == 13),
            )
        self.fetch.reset_mock()
        assert self._refresh()
        assert {
            identifier
            for call in self.fetch.call_args_list
            for identifier in call.args[1]
        } == {13, 81}
        retired = self.archive.metadata_many([12, 13, 81])
        assert retired[12]["comment"] is None
        assert retired[12]["user"] is None
        assert retired[12]["status"] == "available"
        assert retired[13]["status"] == retired[81]["status"] == "missing"

    def test_maintenance_yields_only_after_committing_restrictions(
        self,
    ) -> None:
        """Redact the head and checkpoint it before yielding to HTTP."""
        assert self._refresh()
        epoch = restriction_identity(self.runtime)
        with self.engine.begin() as connection:
            connection.execute(
                update(self.revisions)
                .where(self.revisions.c.rev_id == 13)
                .values(rev_deleted=4),
            )
        assert not project_revisions.refresh(
            self.archive,
            self.site,
            self.members,
            runtime=self.runtime,
            should_yield=lambda: False,
            publication_epoch=epoch,
        )
        assert restriction_identity(self.runtime) != epoch
        assert self.archive.metadata(13)["user"] is None
        progress = read_json_object(
            self.runtime
            / "state/toolforge-jobs/project-revisions-zhwiki.json",
            4096,
        )
        assert progress["heads"] is None
        assert progress["history"] == progress["visibility"] == 0
        assert self._refresh()

    def test_explicit_pending_row_is_checkpointed_and_later_retried(
        self,
    ) -> None:
        """Collect neighboring revisions while tracking a pending ID."""

        def unavailable(
            site: OfflineSite,
            requested: dict[int, int],
            *,
            deferred: set[int],
            **_options: object,
        ) -> dict:
            if 12 in requested:
                deferred.add(12)
            return self._source(
                site,
                {
                    key: value
                    for key, value in requested.items()
                    if key not in deferred
                },
            )

        self.fetch.side_effect = unavailable
        assert not self._refresh()
        assert list(self.archive.known_revisions()) == [11, 13, 21, 22]
        path = (
            self.runtime / "state/toolforge-jobs/project-revisions-zhwiki.json"
        )
        progress = read_json_object(path, 4096)
        assert progress["pending"]["12"][0] == 1
        assert progress["history"] is None
        self.fetch.side_effect = self._source
        with patch.object(
            project_revisions,
            "time_ns",
            return_value=progress["pending"]["12"][1],
        ):
            assert self._refresh()
        assert list(self.archive.known_revisions()) == [11, 12, 13, 21, 22]

    def test_failed_archive_write_does_not_checkpoint_source_batch(
        self,
    ) -> None:
        """Retry a failed transaction from the same scope cursor."""
        with (
            patch.object(
                self.archive,
                "put_batch",
                side_effect=OSError("Write failed"),
            ),
            self.assertRaises(ExceptionGroup),
        ):
            self._refresh(historical=False)
        path = (
            self.runtime / "state/toolforge-jobs/project-revisions-zhwiki.json"
        )
        progress = read_json_object(path, 4096)
        assert progress["heads"] == 0
        assert self.archive.known_revisions() == {}
        assert self._refresh(historical=False)
        assert list(self.archive.known_revisions()) == [13, 22]
