"""Verify replica selection and saved article timeline collection."""

# Fixture timestamps and revisions are deliberately exact.
# ruff: file-ignore[magic-value-comparison,pytest-unittest-raises-assertion]

from __future__ import annotations

import datetime as dt
from pathlib import Path
from tempfile import TemporaryDirectory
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
    insert,
    update,
)
from wiki_fixtures import OfflineSite

from data.articles import quality_details, revision_timeline as store
from shared.sources.quarry import Replica, revisions
from shared.sources.revisions import RevisionContent
from tasks.articles import revision_timeline as collector


class ArticleRevisionTimelineTests(TestCase):
    """Exercise annual metadata selection and exact-head persistence."""

    def setUp(self) -> None:
        """Use a local database with the required source fields."""
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.runtime = Path(temporary.name)
        self.site = OfflineSite("zh", "wikipedia")
        self.engine = create_engine("sqlite+pysqlite://")
        self.addCleanup(self.engine.dispose)
        schema = MetaData()
        self.page = Table(
            "page",
            schema,
            Column("page_id", Integer, primary_key=True),
            Column("page_latest", Integer),
            Column("page_namespace", Integer, default=0),
            Column("page_is_redirect", Integer, default=0),
        )
        self.revision = Table(
            "revision",
            schema,
            Column("rev_id", Integer, primary_key=True),
            Column("rev_page", Integer),
            Column("rev_timestamp", LargeBinary),
            Column("rev_deleted", Integer),
            Column("rev_len", Integer),
            Column("rev_parent_id", Integer, default=0),
            Column("rev_actor", Integer, default=1),
            Column("rev_comment_id", Integer, default=1),
            Column("rev_minor_edit", Integer, default=0),
        )
        self.actor = Table(
            "actor",
            schema,
            Column("actor_id", Integer, primary_key=True),
            Column("actor_user", Integer),
            Column("actor_name", LargeBinary),
        )
        self.comment = Table(
            "comment",
            schema,
            Column("comment_id", Integer, primary_key=True),
            Column("comment_text", LargeBinary),
        )
        schema.create_all(self.engine)
        with self.engine.begin() as connection:
            db = connection.connection.driver_connection
            db.create_function(
                "lpad",
                3,
                lambda value, width, pad: str(value).rjust(width, pad),
            )
            db.create_function("concat", -1, lambda *parts: "".join(parts))
            connection.execute(
                insert(self.page),
                [
                    {"page_id": 7, "page_latest": 15},
                    {"page_id": 39, "page_latest": 21},
                ],
            )
        adapter = Replica("zhwiki")
        adapter._engine = self.engine  # ruff: ignore[private-member-access]
        self.enterContext(
            patch.object(revisions, "_replica", return_value=adapter),
        )
        self.bodies = self.enterContext(
            patch.object(collector, "read_revision_contents", return_value={}),
        )

    def _append(
        self,
        rows: list[tuple[int, int, bytes, int, int | None]],
    ) -> None:
        """Populate public and redacted revision observations."""
        names = [
            "rev_id",
            "rev_page",
            "rev_timestamp",
            "rev_deleted",
            "rev_len",
        ]
        with self.engine.begin() as connection:
            connection.execute(
                insert(self.revision),
                [dict(zip(names, row, strict=True)) for row in rows],
            )

    def _refresh(self, first: int, second: int = 21) -> None:
        """Collect any changed heads in a mixed-grade fixture cohort."""
        collector.refresh(
            self.site,
            pl.DataFrame({
                "page_id": [7, 39],
                "page_namespace": [0, 0],
                "page_is_redirect": [False, False],
                "pa_class": ["丙", "典范"],
                "rev_id": [first, second],
            }),
            runtime=self.runtime,
        )

    def test_editor_history_observes_exact_head_and_public_visibility(
        self,
    ) -> None:
        """Keep visible minor edits through the exact head."""
        self._append([
            (10, 7, b"20260101000000", 0, 100),
            (11, 7, b"20260101000001", 4, 110),
            (12, 7, b"20260101000001", 0, 120),
            (13, 7, b"20260101000001", 0, 130),
        ])
        with self.engine.begin() as connection:
            connection.execute(
                insert(self.actor),
                [
                    {"actor_id": user, "actor_user": user, "actor_name": name}
                    for user, name in enumerate(
                        [b"Original", b"Suppressed", b"Recent", b"Future"], 1
                    )
                ],
            )
            for revision, actor in [(11, 2), (12, 3), (13, 4)]:
                connection.execute(
                    update(self.revision)
                    .where(
                        self.revision.c.rev_id == revision,
                    )
                    .values(
                        rev_actor=actor, rev_minor_edit=int(revision == 12)
                    )
                )
        editors = revisions.article_revision_editors(
            self.site, {7: 12, 39: 10}
        )
        assert editors.rows() == [(7, 12, ["Original", "Recent"])]
        history = revisions.article_replay_history(self.site, 7, 12)
        assert [row.revision_id for row in history] == [10, 11, 12]
        assert [row.user for row in history] == ["Original", None, "Recent"]

    def test_creator_requires_the_first_public_root_of_the_exact_page(
        self,
    ) -> None:
        """Keep the creator distinct from later and unproved authors."""
        self._append([
            (10, 7, b"20260101000000", 0, 100),
            (11, 7, b"20260101000000", 0, 110),
            (20, 39, b"20260101000000", 4, 100),
            (21, 39, b"20260101000001", 0, 110),
            (30, 42, b"20260101000001", 0, 100),
        ])
        with self.engine.begin() as connection:
            connection.execute(
                insert(self.actor),
                [
                    {
                        "actor_id": 1,
                        "actor_user": 1,
                        "actor_name": b"Original",
                    },
                    {"actor_id": 2, "actor_user": 2, "actor_name": b"Later"},
                ],
            )
            for revision, parent in [(11, 10), (21, 20), (30, 25)]:
                connection.execute(
                    update(self.revision)
                    .where(self.revision.c.rev_id == revision)
                    .values(rev_parent_id=parent, rev_actor=2),
                )
        creators = revisions.article_revision_creators(
            self.site, {7: 11, 39: 21, 42: 30, 45: 10}
        )
        assert creators.rows() == [
            (7, 11, "Original"),
            (39, 21, None),
            (42, 30, None),
        ]

    def test_retains_exact_samples_all_edits_and_incremental_history(
        self,
    ) -> None:
        """Count redacted edits, keep zero, and resume exact heads."""
        self._append([
            (10, 7, b"20090102030405", 0, 0),
            (11, 7, b"20090901000000", 0, 900),
            (12, 7, b"20090901000000", 0, 800),
            (13, 7, b"20110101000000", 1, 123),
            (15, 7, b"20110304000000", 0, None),
            (21, 39, b"20230502010203", 0, None),
        ])
        with patch.object(
            collector,
            "article_revision_years",
            wraps=revisions.article_revision_years,
        ) as source:
            self._refresh(15)
            self._refresh(15)
        source.assert_called_once_with(self.site, {39: (21, 0), 7: (15, 0)})
        assert list(source.call_args.args[1]) == [39, 7]
        history = store.load(self.runtime, 7)
        assert history is not None
        assert history["created_at"] == "2009-01-02T03:04:05+00:00"
        assert history["sizes"] == [
            {"at": "2009-01-02T03:04:05+00:00", "bytes": 0},
            {"at": "2009-09-01T00:00:00+00:00", "bytes": 800},
        ]
        assert history["years"] == [
            {"year": 2009, "edits": 3},
            {"year": 2011, "edits": 2},
        ]
        self._append([
            (22, 7, b"20090101000000", 0, 1),
            (23, 7, b"20120304000000", 4, 456),
        ])
        with patch.object(
            collector,
            "article_revision_years",
            wraps=revisions.article_revision_years,
        ) as source:
            self._refresh(23)
        source.assert_called_once_with(self.site, {7: (23, 15)})
        history = store.load(self.runtime, 7)
        assert history is not None
        assert history["created_at"] == "2009-01-01T00:00:00+00:00"
        assert history["years"] == [
            {"year": 2009, "edits": 4},
            {"year": 2011, "edits": 2},
            {"year": 2012, "edits": 1},
        ]
        assert history["sizes"] == [
            {"at": "2009-01-01T00:00:00+00:00", "bytes": 1},
            {"at": "2009-09-01T00:00:00+00:00", "bytes": 800},
            {"at": "2012-03-04T00:00:00+00:00", "bytes": 456},
        ]
        assert store.load(self.runtime, 39) == {
            "created_at": "2023-05-02T01:02:03+00:00",
            "sizes": [],
            "prose": [],
            "years": [{"year": 2023, "edits": 1}],
        }
        assert store.edit_years(
            self.runtime,
            pl.DataFrame({
                "page_id": [7, 39],
                "head": [15, 21],
            }),
        )["page_id"].to_list() == [39]
        assert quality_details.creation_years(
            self.runtime,
            pl.DataFrame({
                "page_id": [7, 39],
                "article_revision_id": [15, 21],
            }),
            {},
        ).to_dicts() == [{"page_id": 39, "creation_year": 2023}]

    def test_missing_heads_and_backwards_changes_preserve_consistency(
        self,
    ) -> None:
        """Omit incomplete scans and verify backwards heads."""
        self._append([
            (10, 7, b"20090102000000", 0, 10),
            (15, 7, b"20110101000000", 0, 15),
        ])
        self._refresh(15)
        original = store.load(self.runtime, 7)
        assert original is not None
        assert store.load(self.runtime, 39) is None
        self._refresh(31)
        self._refresh(10)
        assert store.load(self.runtime, 7) == original
        with self.engine.begin() as connection:
            connection.execute(
                update(self.page)
                .where(self.page.c.page_id == 7)
                .values(page_latest=10),
            )
        self._refresh(10)
        assert store.load(self.runtime, 7) == {
            "created_at": "2009-01-02T00:00:00+00:00",
            "sizes": [{"at": "2009-01-02T00:00:00+00:00", "bytes": 10}],
            "prose": [],
            "years": [{"year": 2009, "edits": 1}],
        }

    def test_english_timeline_is_scoped_to_wiki_and_snapshot_head(
        self,
    ) -> None:
        """Isolate English rows and require the selected head."""
        self._append([
            (10, 7, b"20090102000000", 0, 10),
            (15, 7, b"20110101000000", 0, 15),
        ])
        collector.refresh(
            OfflineSite("en", "wikipedia"),
            pl.DataFrame({
                "page_id": [7],
                "page_namespace": [0],
                "page_is_redirect": [False],
                "pa_class": ["GA"],
                "rev_id": [15],
            }),
            runtime=self.runtime,
            batch_limit=1,
        )
        history = store.load(self.runtime, 7, wiki="enwiki", head=15)
        assert history is not None
        assert history["years"] == [
            {"year": 2009, "edits": 1},
            {"year": 2011, "edits": 1},
        ]
        assert store.load(self.runtime, 7, wiki="enwiki", head=10) is None
        assert store.load(self.runtime, 7) is None

    def test_backfills_exact_public_prose_in_unchanged_timeline(self) -> None:
        """Measure known text and omit unproved or hidden samples."""
        self._append([
            (10, 7, b"20090102000000", 0, 10),
            (11, 7, b"20090203000000", 0, 30),
            (12, 7, b"20100102000000", 0, 90),
            (15, 7, b"20110102000000", 1, 10),
            (21, 39, b"20230502010203", 0, None),
        ])
        with patch.object(collector, "_collect_prose"):
            self._refresh(15)
        self.bodies.return_value = {
            10: RevisionContent(
                7,
                "Game",
                10,
                dt.datetime(2009, 1, 2, tzinfo=dt.UTC),
                "",
                "<!-- No prose -->",
            ),
            11: RevisionContent(
                7,
                "Game",
                11,
                dt.datetime(2009, 2, 3, tzinfo=dt.UTC),
                "",
                "中文 ABC 123\n==参考资料==\n不計算",
            ),
            12: RevisionContent(
                39,
                "Other",
                12,
                dt.datetime(2010, 1, 2, tzinfo=dt.UTC),
                "",
                "不同頁面",
            ),
        }
        with patch.object(collector, "article_revision_years") as edits:
            self._refresh(15)
            self._refresh(15)
        edits.assert_not_called()
        self.bodies.assert_called_once()
        assert set(self.bodies.call_args.args[1]) == {10, 11, 12}
        assert store.load(self.runtime, 7)["prose"] == [
            {"at": "2009-01-02T00:00:00+00:00", "count": 0},
            {"at": "2009-02-03T00:00:00+00:00", "count": 6},
        ]

    def test_english_list_policy_changes_at_the_same_head(self) -> None:
        """Recalculate words under the new template policy."""
        self._append([(15, 7, b"20110102000000", 0, 100)])
        self.bodies.return_value = {
            15: RevisionContent(
                7,
                "Game",
                15,
                dt.datetime(2011, 1, 2, tzinfo=dt.UTC),
                "",
                "Words count {{Example|one two}}<ref>skip it</ref>",
            ),
        }
        site = OfflineSite("en", "wikipedia")
        membership = pl.DataFrame({
            "page_id": [7],
            "page_namespace": [0],
            "page_is_redirect": [False],
            "rev_id": [15],
        })
        for grade, count in [("GA", 2), ("List", 4), ("GA", 2)]:
            collector.refresh(
                site,
                membership.with_columns(pl.lit(grade).alias("pa_class")),
                runtime=self.runtime,
                batch_limit=1,
            )
            assert store.load(self.runtime, 7, wiki="enwiki", head=15)[
                "prose"
            ] == [
                {"at": "2011-01-02T00:00:00+00:00", "count": count},
            ]

    def test_rechecks_visibility_without_clearing_counts_on_read_failure(
        self,
    ) -> None:
        """Remove a restricted count while preserving edit history."""
        self._append([(15, 7, b"20110102000000", 0, 50)])
        with patch.object(collector, "_collect_prose"):
            self._refresh(15)
        store.commit_prose(
            self.runtime,
            pl.DataFrame(
                [
                    {
                        "page_id": 7,
                        "revision_id": 15,
                        "at": dt.datetime(2011, 1, 2, tzinfo=dt.UTC),
                        "list_prose": False,
                        "checked_at": dt.datetime(2025, 1, 2, tzinfo=dt.UTC),
                        "count": 50,
                    }
                ],
                schema=store.PROSE_SCHEMA,
            ),
            wiki="zhwiki",
        )
        with patch.object(
            collector, "revision_text_visibility", side_effect=OSError
        ):
            self._refresh(15)
        assert store.load(self.runtime, 7)["prose"][0]["count"] == 50
        with self.engine.begin() as connection:
            connection.execute(
                update(self.revision)
                .where(self.revision.c.rev_id == 15)
                .values(rev_deleted=1),
            )
        self._refresh(15)
        history = store.load(self.runtime, 7)
        assert history["prose"] == []
        assert history["years"] == [{"year": 2011, "edits": 1}]
        self.bodies.assert_not_called()

    def test_rejects_corrupt_saved_parquet(self) -> None:
        """Reject corrupt Parquet for an otherwise known page."""
        path = store.path_for(self.runtime, 7)
        path.parent.mkdir(parents=True)
        path.write_bytes(b"invalid")
        with self.assertRaises(pl.exceptions.PolarsError):
            store.load(self.runtime, 7)
