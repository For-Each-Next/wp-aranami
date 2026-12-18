"""Verify replica selection and saved article timeline collection."""

# Fixture timestamps and revisions are deliberately exact.
# ruff: file-ignore[magic-value-comparison,pytest-unittest-raises-assertion]

from __future__ import annotations

import datetime as dt
import hashlib
from dataclasses import replace
from pathlib import Path
from shutil import copytree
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
    insert,
    update,
)
from wiki_fixtures import OfflineSite

from data import revision_invalidations
from data.articles import (
    assessment_history,
    quality_details,
    revision_history,
    revision_timeline as store,
)
from shared.sources import revisions as content
from shared.sources.quarry import Replica, revisions
from shared.sources.revisions import RevisionContent
from shared.support.parquet import frame_digest, parquet_metadata
from tasks import prose
from tasks.articles import revision_timeline as collector, source_history


class _TimelineFixture(TestCase):
    """Prepare a local replica and isolated article history."""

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
        self.available: dict[int, RevisionContent] = {}
        self.bodies = self.enterContext(
            patch.object(content, "_download", side_effect=self._download),
        )

    def _download(
        self,
        _site: OfflineSite,
        batch: list[int],
        *_args: object,
        **_kwargs: object,
    ) -> tuple[dict[int, RevisionContent | None], set[int]]:
        """Simulate a fresh API response and exercise durable retention.

        Returns:
            Exact fixture records or a missing public sample.
        """
        return {
            key: (
                replace(self.available[key], read_started_ns=time_ns())
                if key in self.available
                else None
            )
            for key in batch
        }, set()

    @staticmethod
    def _body(
        page_id: int, revision: int, at: dt.datetime, text: str
    ) -> RevisionContent:
        """Build a verifiable archived body.

        Returns:
            An exact source body matching its main slot hash.
        """
        return RevisionContent(
            page_id,
            "Game",
            revision,
            at,
            hashlib.sha1(text.encode(), usedforsecurity=False).hexdigest(),
            text,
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


class ArticleRevisionSelectionTests(_TimelineFixture):
    """Exercise the matching public revision identities."""

    def test_editor_history_observes_exact_head_and_public_visibility(
        self,
    ) -> None:
        """Keep visible minor edits through the exact head."""
        self._append([
            (10, 7, b"20260101000000", 0, 100),
            (11, 7, b"20260101000001", 4, 110),
            (12, 7, b"20260101000001", 0, 120),
            (13, 7, b"20260101000001", 0, 130),
            (14, 7, b"20260101000001", 0, 140),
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
            for revision, actor in [(11, 2), (12, 1), (13, 3), (14, 4)]:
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
            self.site, {7: 13, 39: 10}
        )
        assert editors.rows() == [(7, 13, ["Original", "Recent"])]
        counts = revisions.article_revision_editors(
            self.site, {7: 13, 39: 10}, include_edit_counts=True
        )
        assert counts.rows() == [(7, 13, ["Original", "Recent"], [2, 1])]
        history = revisions.article_replay_history(self.site, 7, 13)
        assert [row.revision_id for row in history] == [10, 11, 12, 13]
        assert [row.user_hidden for row in history] == [
            False,
            True,
            False,
            False,
        ]
        assert [row.user for row in history] == [
            "Original",
            None,
            "Original",
            "Recent",
        ]

    def test_blank_actor_is_uncredited_in_history_and_fallback(self) -> None:
        """Clear both actor fields without dropping public edits."""
        self._append([
            (10, 7, b"20260101000000", 0, 100),
            (11, 7, b"20260101000001", 0, 110),
            (20, 39, b"20260101000000", 0, 120),
            (21, 39, b"20260101000001", 1, 125),
        ])
        with self.engine.begin() as connection:
            connection.execute(
                insert(self.actor),
                [
                    {"actor_id": 1, "actor_user": 1, "actor_name": b""},
                    {"actor_id": 2, "actor_user": None, "actor_name": b"~123"},
                ],
            )
            connection.execute(
                update(self.revision)
                .where(self.revision.c.rev_id.in_([11, 21]))
                .values(rev_actor=2)
            )
        heads = {7: 11, 39: 21}
        assert revisions.article_revision_editors(self.site, heads).rows() == [
            (7, 11, ["~123"]),
            (39, 21, ["~123"]),
        ]
        assert revisions.article_revision_editors(
            self.site, heads, include_edit_counts=True
        ).rows() == [(7, 11, ["~123"], [1]), (39, 21, [], [])]
        assert revisions.article_revision_creators(
            self.site, heads
        ).rows() == [
            (7, 11, None),
            (39, 21, None),
        ]
        history = revisions.article_replay_history(self.site, 7, 11)
        assert [(row.user_id, row.user) for row in history] == [
            (None, None),
            (None, "~123"),
        ]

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

    def test_last_editor_requires_public_matching_project_head(self) -> None:
        """Match the observation, page and revision before use."""
        now = dt.datetime(2026, 9, 4, tzinfo=dt.UTC)
        members = pl.DataFrame({
            "page_id": [7, 8, 9, 10, 11, 12],
            "page_revision": [15, 16, 17, 18, 19, 20],
            "page_user": [
                "Visible",
                "Stale",
                "Hidden",
                "",
                "Private",
                "Unverified",
            ],
            "page_deleted": [0, 0, 4, 0, 1, None],
            "page_rev_timestamp": [now] * 6,
        })
        articles = pl.DataFrame({
            "page_id": [7, 8, 9, 10, 11, 12],
            "article_revision_id": [15, 17, 17, 18, 19, 20],
        })
        with patch.object(
            quality_details.project_base,
            "project_members",
            return_value=(now, members),
        ):
            details, years = quality_details.presentation(
                self.runtime, articles, observed_at=now
            )
            stale, _ = quality_details.presentation(
                self.runtime,
                articles,
                observed_at=now + dt.timedelta(seconds=1),
            )
        assert years.is_empty()
        assert not stale
        assert details == {
            "7": {"latest_at": now.isoformat(), "last_editor": "Visible"},
            "9": {"latest_at": now.isoformat()},
            "10": {"latest_at": now.isoformat()},
        }


class ArticleRevisionTimelineTests(_TimelineFixture):
    """Exercise daily and annual counts and exact-head persistence."""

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
        with (
            patch.object(
                source_history,
                "article_histories",
                wraps=revisions.article_histories,
            ) as source,
            patch.object(collector, "article_revision_years") as aggregate,
        ):
            self._refresh(15)
            self._refresh(15)
        aggregate.assert_not_called()
        source.assert_called_once_with(self.site, {39: 21, 7: 15})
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
        assert store.edit_days(self.runtime, 7, head=15).rows() == [
            (dt.date(2009, 1, 2), 1),
            (dt.date(2009, 9, 1), 2),
            (dt.date(2011, 1, 1), 1),
            (dt.date(2011, 3, 4), 1),
        ]
        self._append([
            (22, 7, b"20090101000000", 0, 1),
            (23, 7, b"20120304000000", 4, 456),
        ])
        with patch.object(
            source_history,
            "article_histories",
            wraps=revisions.article_histories,
        ) as source:
            self._refresh(23)
        assert source.call_args.kwargs["anchor"].revision_id == 15
        assert store.edit_days(self.runtime, 7, head=15) is None
        assert store.edit_days(
            self.runtime,
            7,
            head=23,
            period=(dt.date(2009, 9, 1), dt.date(2011, 1, 1)),
        ).rows() == [(dt.date(2009, 9, 1), 2), (dt.date(2011, 1, 1), 1)]
        assert store.edit_days(
            self.runtime,
            7,
            head=23,
            period=(dt.date.min, dt.date(2008, 12, 31)),
        ).is_empty()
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
        details, years = quality_details.presentation(
            self.runtime,
            pl.DataFrame({
                "page_id": [7, 39],
                "article_revision_id": [15, 21],
            }),
            observed_at=dt.datetime.now(dt.UTC),
        )
        assert set(details) == {"39"}
        assert years.to_dicts() == [{"page_id": 39, "creation_year": 2023}]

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
        assert store.edit_days(self.runtime, 7, head=10).rows() == [
            (dt.date(2009, 1, 2), 1)
        ]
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
        assert store.edit_days(self.runtime, 7, head=15) is None
        assert store.edit_days(
            self.runtime, 7, wiki="enwiki", head=15
        ).rows() == [(dt.date(2009, 1, 2), 1), (dt.date(2011, 1, 1), 1)]
        assert store.edit_years(
            self.runtime,
            pl.DataFrame({"page_id": [7], "head": [15]}),
            wiki="enwiki",
        )["year"].to_list() == [2009, 2011]

    def test_merges_edits_on_the_same_day_only_once(self) -> None:
        """Coalesce a same-second tail and isolate the next UTC day."""
        self._append([
            (10, 7, b"20240229235959", 0, 10),
            (11, 7, b"20240229235959", 0, 11),
            (12, 7, b"20240229235959", 1, 12),
            (15, 7, b"20240301000000", 0, 15),
            (21, 39, b"20230502010203", 0, None),
        ])
        with self.engine.begin() as connection:
            for revision, parent in ((11, 10), (12, 11), (15, 12)):
                connection.execute(
                    update(self.revision)
                    .where(self.revision.c.rev_id == revision)
                    .values(rev_parent_id=parent),
                )
        self._refresh(10)
        self._refresh(15)
        self._refresh(15)
        leap = dt.date(2024, 2, 29)
        assert store.edit_days(
            self.runtime, 7, head=15, period=(leap, leap)
        ).rows() == [(leap, 3)]
        assert store.edit_days(self.runtime, 7, head=15).rows() == [
            (leap, 3),
            (dt.date(2024, 3, 1), 1),
        ]
        with self.assertRaises(ValueError):
            store.edit_days(
                self.runtime, 7, head=15, period=(dt.date(2024, 3, 1), leap)
            )

    def test_rebuilds_annual_only_indexes_from_local_history(self) -> None:
        """Keep charts during a bounded, restartable migration."""
        self._append([
            (10, 7, b"20110102000000", 0, 10),
            (15, 7, b"20110102000001", 0, 15),
            (21, 39, b"20230502010203", 0, None),
        ])
        self._refresh(15)
        original = store.load(self.runtime, 7)
        path = store.path_for(self.runtime, 7)
        annual = pl.read_parquet(path).drop("days")
        annual.write_parquet(
            path,
            metadata=parquet_metadata(
                annual,
                contract="zhwiki-video-games-article-revision-timeline:2",
                metadata={"sha256": frame_digest(annual)},
            ),
        )
        assert store.load(self.runtime, 7) == original
        assert store.edit_days(self.runtime, 7, head=15) is None
        with (
            patch.object(
                source_history, "prime_histories", return_value=set()
            ) as prime,
            patch.object(collector, "ARTICLE_TIMELINE_BATCH_SIZE", 4),
            patch.object(collector, "article_revision_years") as fallback,
            patch.object(collector, "dt", UTC=dt.UTC) as clock,
        ):
            clock.datetime.now.return_value = dt.datetime(
                2026, 1, 1, tzinfo=dt.UTC
            )
            collector.refresh(
                self.site,
                pl.DataFrame({
                    "page_id": [7, 39, 100, 101, 102, 103],
                    "page_namespace": [0] * 6,
                    "page_is_redirect": [False] * 6,
                    "pa_class": ["丙", *(["典范"] * 5)],
                    "rev_id": [15, 21, 1000, 1001, 1002, 1003],
                }),
                runtime=self.runtime,
                batch_limit=1,
            )
            assert list(prime.call_args.args[1]) == [100, 101, 102, 39]
            assert store.edit_days(self.runtime, 39, head=21).rows() == [
                (dt.date(2023, 5, 2), 1),
            ]
            assert store.load(self.runtime, 7) == original
            assert store.edit_days(self.runtime, 7, head=15) is None
        with patch.object(source_history, "article_histories") as source:
            self._refresh(15)
            self._refresh(15)
        source.assert_not_called()
        fallback.assert_not_called()
        assert store.load(self.runtime, 7) == original
        assert store.edit_days(self.runtime, 7, head=15).rows() == [
            (dt.date(2011, 1, 2), 2),
        ]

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
        self.available = {
            10: self._body(
                7,
                10,
                dt.datetime(2009, 1, 2, tzinfo=dt.UTC),
                "<!-- No prose -->",
            ),
            11: self._body(
                7,
                11,
                dt.datetime(2009, 2, 3, tzinfo=dt.UTC),
                "中文 ABC 123\n==参考资料==\n不計算",
            ),
            12: self._body(
                39,
                12,
                dt.datetime(2010, 1, 2, tzinfo=dt.UTC),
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

    def test_english_grade_change_reuses_words_at_the_same_head(self) -> None:
        """Use one prose count for the same article or list revision."""
        self._append([(15, 7, b"20110102000000", 0, 100)])
        self.available = {
            15: self._body(
                7,
                15,
                dt.datetime(2011, 1, 2, tzinfo=dt.UTC),
                "Lead words. {{Example|The remake added a second route.}}"
                "<ref>skip it</ref>",
            ),
        }
        site = OfflineSite("en", "wikipedia")
        membership = pl.DataFrame({
            "page_id": [7],
            "page_namespace": [0],
            "page_is_redirect": [False],
            "rev_id": [15],
        })
        measure = self.enterContext(
            patch.object(prose, "measure", wraps=prose.measure)
        )
        for grade in ("GA", "List", "GA"):
            collector.refresh(
                site,
                membership.with_columns(pl.lit(grade).alias("pa_class")),
                runtime=self.runtime,
                batch_limit=1,
            )
            assert store.load(self.runtime, 7, wiki="enwiki", head=15)[
                "prose"
            ] == [
                {"at": "2011-01-02T00:00:00+00:00", "count": 8},
            ]
        self.bodies.assert_called_once()
        measure.assert_called_once()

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

    def test_unchanged_archive_rebuilds_projection_without_new_requests(
        self,
    ) -> None:
        """Recover charts from durable facts without reparsing."""
        self._append([
            (15, 7, b"20110102000000", 0, 50),
            (21, 39, b"20230502010203", 0, None),
        ])
        self.available = {
            15: self._body(
                7, 15, dt.datetime(2011, 1, 2, tzinfo=dt.UTC), "文字"
            ),
        }
        members = pl.DataFrame({
            "page_id": [7, 39],
            "page_namespace": [0, 0],
            "page_is_redirect": [False, False],
            "pa_class": ["丙", "典范"],
            "page_revision": [15, 21],
            "page_deleted": [0, 0],
        })
        with (
            patch.object(prose, "measure", wraps=prose.measure) as measured,
            patch.object(
                source_history,
                "article_histories",
                wraps=revisions.article_histories,
            ) as histories,
            patch.object(collector, "article_revision_years") as annual,
            patch.object(collector, "revision_text_visibility") as visibility,
        ):
            collector.refresh(self.site, members, runtime=self.runtime)
            paths = list((self.runtime / "data").rglob("*.parquet"))
            versions = [path.stat().st_ino for path in paths]
            collector.refresh(self.site, members, runtime=self.runtime)
            assert versions == [path.stat().st_ino for path in paths]
            restored = self.runtime / "restart"
            copytree(self.runtime / "data", restored / "data")
            store.invalidate_history(restored, {7})
            assert store.load(restored, 7) is None
            assert store.load(restored, 39) is not None
            collector.refresh(self.site, members, runtime=restored)
            assert store.load(restored, 7) == store.load(self.runtime, 7)
        histories.assert_called_once()
        annual.assert_not_called()
        visibility.assert_not_called()
        self.bodies.assert_called_once()
        measured.assert_called_once()

    def test_same_head_reconciliation_applies_import_and_transfer(
        self,
    ) -> None:
        """Detect imported older edits and remove reassigned samples."""
        self._append([
            (15, 7, b"20110102000000", 0, 50),
            (21, 39, b"20230502010203", 0, None),
        ])
        self._refresh(15)
        self._append([(30, 7, b"20050501000000", 0, 1)])
        self._reconcile(7, 15)
        self._refresh(15)
        assert store.load(self.runtime, 7)["years"] == [
            {"year": 2005, "edits": 1},
            {"year": 2011, "edits": 1},
        ]
        self._append([(31, 7, b"20110103000000", 0, 51)])
        with self.engine.begin() as connection:
            connection.execute(
                update(self.revision)
                .where(self.revision.c.rev_id == 31)
                .values(rev_parent_id=15),
            )
        with patch.object(
            store, "commit", wraps=store.commit
        ) as update_series:
            self._refresh(31)
        assert update_series.call_args.args[1]["after"].to_list() == [15]
        assert store.load(self.runtime, 7)["years"] == [
            {"year": 2005, "edits": 1},
            {"year": 2011, "edits": 2},
        ]
        with self.engine.begin() as connection:
            connection.execute(
                update(self.revision)
                .where(self.revision.c.rev_id == 30)
                .values(rev_page=39),
            )
        self._reconcile(7, 31)
        self._reconcile(39, 21)
        self._refresh(31)
        assert store.load(self.runtime, 7)["years"] == [
            {"year": 2011, "edits": 2},
        ]
        assert store.load(self.runtime, 39)["years"] == [
            {"year": 2005, "edits": 1},
            {"year": 2023, "edits": 1},
        ]

    def _reconcile(self, page_id: int, head: int) -> None:
        """Replace the public prefix just as a rotating check would."""
        current = revisions.article_histories(self.site, {page_id: head})
        revision_history.update(
            self.runtime,
            "zhwiki",
            page_id,
            lambda _: current[page_id],
        )

    def test_hidden_and_restored_samples_invalidate_exact_page(self) -> None:
        """Revoke chart measurements at unchanged heads."""
        self._append([
            (10, 7, b"20100102000000", 0, 50),
            (15, 7, b"20110102000000", 0, None),
            (21, 39, b"20230502010203", 0, None),
        ])
        self.available = {
            10: self._body(
                7, 10, dt.datetime(2010, 1, 2, tzinfo=dt.UTC), "中文"
            ),
        }
        self._refresh(15)
        assert store.load(self.runtime, 7)["prose"][0]["count"] == 2
        for flag in (1, 0):
            with self.engine.begin() as connection:
                connection.execute(
                    update(self.revision)
                    .where(self.revision.c.rev_id == 10)
                    .values(rev_deleted=flag),
                )
            self._reconcile(7, 15)
            assert store.load(self.runtime, 7) is None
            assert store.edit_days(self.runtime, 7, head=15) is None
            self._refresh(15)
            assert store.edit_days(self.runtime, 7, head=15).rows() == [
                (dt.date(2010, 1, 2), 1),
                (dt.date(2011, 1, 2), 1),
            ]
            if flag:
                assert store.load(self.runtime, 7)["prose"] == []
                assert store.load(self.runtime, 7)["sizes"] == []
        assert self.bodies.call_count == 2
        assert store.load(self.runtime, 7)["prose"][0]["count"] == 2

    def test_aggregate_fallback_includes_imports_without_double_count(
        self,
    ) -> None:
        """Handle pages larger than the retained-history row bound."""
        self._append([
            (15, 7, b"20110102000000", 0, 50),
            (21, 39, b"20230502010203", 0, None),
            (30, 7, b"20010101000000", 0, 23),
        ])
        with patch.object(
            source_history, "prime_histories", return_value={7, 39}
        ):
            self._refresh(15)
            self._append([(31, 7, b"20120101000000", 0, 51)])
            self._refresh(31)
        assert store.load(self.runtime, 7)["years"] == [
            {"year": 2001, "edits": 1},
            {"year": 2011, "edits": 1},
            {"year": 2012, "edits": 1},
        ]
        assert store.edit_days(self.runtime, 7, head=31).rows() == [
            (dt.date(2001, 1, 1), 1),
            (dt.date(2011, 1, 2), 1),
            (dt.date(2012, 1, 1), 1),
        ]

    def test_defers_an_incomplete_day_aggregate(self) -> None:
        """Save complete pages and retry the cut-off page next pass."""
        self._append([
            (10, 7, b"20240102000000", 0, 10),
            (11, 7, b"20240102000000", 0, 11),
            (15, 7, b"20240103000000", 1, 15),
            (20, 39, b"20240103010203", 0, None),
            (21, 39, b"20240104010203", 0, 21),
        ])
        with (
            patch.object(revisions, "_MAX_ARTICLE_HISTORY", 2),
            patch.object(
                source_history, "prime_histories", return_value={7, 39}
            ),
        ):
            self._refresh(15)
            assert store.load(self.runtime, 39) is None
            assert store.edit_days(self.runtime, 7, head=15).rows() == [
                (dt.date(2024, 1, 2), 2),
                (dt.date(2024, 1, 3), 1),
            ]
            assert store.load(self.runtime, 7)["sizes"] == [
                {"at": "2024-01-02T00:00:00+00:00", "bytes": 11},
            ]
            self._refresh(15)
            assert store.edit_days(self.runtime, 39, head=21).rows() == [
                (dt.date(2024, 1, 3), 1),
                (dt.date(2024, 1, 4), 1),
            ]

    def test_rejects_missing_duplicate_or_mismatched_days(self) -> None:
        """Keep the previous shard when a day summary is invalid."""
        self._append([
            (10, 7, b"20110102000000", 0, 10),
            (15, 7, b"20110102000001", 0, 15),
        ])
        self._refresh(15)
        original = pl.read_parquet(store.path_for(self.runtime, 7))
        rows = original.drop("reconciled_at").with_columns(
            pl.lit(0, dtype=pl.Int64).alias("after")
        )
        day = dt.date(2011, 1, 2)
        count = {"day": day, "edits": 1}
        for values in (
            None,
            [],
            [count],
            [count, count],
            [{"day": dt.date(2011, 1, 3), "edits": 2}],
        ):
            with self.subTest(values=values), self.assertRaises(ValueError):
                store.commit(
                    self.runtime,
                    rows.with_columns(
                        pl.lit(
                            values, dtype=store.UPDATE_SCHEMA["days"]
                        ).alias("days")
                    ),
                )
        assert store.edit_days(self.runtime, 7, head=15).rows() == [(day, 2)]

    def test_repairs_damaged_index_without_losing_chart(self) -> None:
        """Detect daily edits shifted within a valid yearly total."""
        self._append([
            (10, 7, b"20110102000000", 0, 10),
            (11, 7, b"20110102000001", 0, 11),
            (15, 7, b"20110103000000", 0, 15),
        ])
        self._refresh(15)
        history = store.load(self.runtime, 7)
        path = store.path_for(self.runtime, 7)
        metadata = pl.read_parquet_metadata(path)
        metadata.pop("ARROW:schema", None)
        first, last = dt.date(2011, 1, 2), dt.date(2011, 1, 3)
        damaged = pl.read_parquet(path).with_columns(
            pl.lit(
                [{"day": first, "edits": 1}, {"day": last, "edits": 2}],
                dtype=store.UPDATE_SCHEMA["days"],
            ).alias("days")
        )
        damaged.write_parquet(path, metadata=metadata)
        assert store.load(self.runtime, 7) == history
        with self.assertRaises(ValueError):
            store.edit_days(self.runtime, 7, head=15)
        with self.assertLogs(
            "data.articles.revision_timeline", level="WARNING"
        ):
            self._refresh(15)
        assert store.edit_days(self.runtime, 7, head=15).rows() == [
            (first, 2),
            (last, 1),
        ]
        damaged.write_parquet(path, metadata=metadata)
        store.invalidate_history(self.runtime, {7})
        assert store.load(self.runtime, 7) is None
        assert store.edit_days(self.runtime, 7, head=15) is None

    def test_base_restriction_expires_a_recent_prose_sample(self) -> None:
        """Drop a hidden head before its scheduled sample check."""
        self._append([(15, 7, b"20110102000000", 0, 50)])
        self.available = {
            15: self._body(
                7, 15, dt.datetime(2011, 1, 2, tzinfo=dt.UTC), "文字"
            ),
        }
        members = pl.DataFrame({
            "page_id": [7],
            "page_namespace": [0],
            "page_is_redirect": [False],
            "pa_class": ["丙"],
            "page_revision": [15],
            "page_deleted": [0],
        })
        with patch.object(collector, "revision_text_visibility") as source:
            collector.refresh(self.site, members, runtime=self.runtime)
            assert store.load(self.runtime, 7)["prose"][0]["count"] == 2
            with self.engine.begin() as connection:
                connection.execute(
                    update(self.revision)
                    .where(self.revision.c.rev_id == 15)
                    .values(rev_deleted=1)
                )
            collector.refresh(
                self.site,
                members.with_columns(pl.lit(1).alias("page_deleted")),
                runtime=self.runtime,
            )
        source.assert_not_called()
        self.bodies.assert_called_once()
        assert store.load(self.runtime, 7)["prose"] == []
        assert store.load(self.runtime, 7)["sizes"] == []

    def test_rejects_modified_counts_and_rebuilds_from_history(self) -> None:
        """Detect content damage even when Parquet remains readable."""
        self._append([(15, 7, b"20110102000000", 0, 50)])
        self._refresh(15)
        path = store.path_for(self.runtime, 7)
        metadata = pl.read_parquet_metadata(path)
        metadata.pop("ARROW:schema", None)
        damaged = pl.read_parquet(path).with_columns(pl.col("edits") + 1)
        damaged.write_parquet(path, metadata=metadata)
        with self.assertRaises(ValueError):
            store.load(self.runtime, 7)
        with self.assertLogs(
            "data.articles.revision_timeline",
            level="WARNING",
        ):
            self._refresh(15)
        assert store.load(self.runtime, 7)["years"] == [
            {"year": 2011, "edits": 1}
        ]

    def test_restriction_during_source_read_defers_publication(self) -> None:
        """Preserve concurrent restrictions during collection."""
        self._append([
            (15, 7, b"20110102000000", 0, 50),
            (21, 39, b"20230502010203", 0, None),
        ])
        prime = source_history.prime_histories

        def interrupt(*args: object, **kwargs: object) -> set[int]:
            result = prime(*args, **kwargs)
            revision_invalidations.notify(self.runtime)
            return result

        with patch.object(source_history, "prime_histories", interrupt):
            self._refresh(15)
        assert store.load(self.runtime, 7) is None
        with patch.object(source_history, "article_histories") as histories:
            self._refresh(15)
        histories.assert_not_called()
        assert store.load(self.runtime, 7)["years"] == [
            {"year": 2011, "edits": 1},
        ]

    def test_detail_links_require_matching_project_clock(self) -> None:
        """Use one cohort for links and annual metadata."""
        self._append([(15, 7, b"20110102000000", 0, 50)])
        self._refresh(15)
        observed_at = dt.datetime.now(dt.UTC)
        links = pl.DataFrame({
            "page_id": [7, 39],
            "english_title": ["Game", "Other"],
            "english_grade": ["GA", "B"],
        })
        with patch.object(
            quality_details.project_links,
            "counterparts",
            return_value=links,
        ) as selected:
            details, years = quality_details.presentation(
                self.runtime,
                pl.DataFrame({"page_id": [7], "article_revision_id": [15]}),
                observed_at=observed_at,
            )
        selected.assert_called_once_with(
            self.runtime,
            "zhwiki",
            observed_at=observed_at,
        )
        assert set(details) == {"7"}
        assert details["7"]["english_grade"] == "GA"
        assert details["7"]["years"] == [{"year": 2011, "edits": 1}]
        assert years.rows() == [(7, 2011)]

    def test_rejects_corrupt_saved_parquet(self) -> None:
        """Reject corrupt Parquet for an otherwise known page."""
        path = store.path_for(self.runtime, 7)
        path.parent.mkdir(parents=True)
        path.write_bytes(b"invalid")
        with self.assertRaises(pl.exceptions.PolarsError):
            store.load(self.runtime, 7)
        self._append([(15, 7, b"20110102000000", 0, 50)])
        with self.assertLogs(
            "data.articles.revision_timeline", level="WARNING"
        ):
            self._refresh(15)
        assert store.load(self.runtime, 7)["years"] == [
            {"year": 2011, "edits": 1},
        ]


class ArticleDetailProjectionTests(_TimelineFixture):
    """Check the saved history in Article List details."""

    def test_detail_trends_are_prepared_for_matching_article_and_talk(
        self,
    ) -> None:
        """Keep saved prose and grade spans only at matching heads."""
        self._append([
            (15, 7, b"20110102000000", 0, 50),
            (21, 39, b"20230502000000", 0, 60),
        ])
        self._refresh(15)
        stamp = dt.datetime(2011, 1, 2, tzinfo=dt.UTC)
        next_stamp = dt.datetime(2023, 5, 2, tzinfo=dt.UTC)
        observed = dt.datetime(2025, 1, 1, tzinfo=dt.UTC)
        store.commit_prose(
            self.runtime,
            pl.DataFrame(
                [
                    (7, 15, stamp, False, observed, 10),
                    (39, 21, next_stamp, False, observed, 25),
                ],
                schema=store.PROSE_SCHEMA,
                orient="row",
            ),
            wiki="zhwiki",
        )
        assessment_history.commit(
            self.runtime,
            assessment_history.AssessmentHistory(
                7,
                100,
                101,
                stamp,
                observed,
                "b" * 64,
                (
                    assessment_history.AssessmentSpan(
                        stamp, observed, "优良", "listed"
                    ),
                ),
            ),
        )
        articles = pl.DataFrame({
            "page_id": [7, 39],
            "article_revision_id": [15, 21],
            "talk_page_id": [100, None],
            "talk_revision_id": [101, None],
        })
        details, _ = quality_details.presentation(
            self.runtime, articles, observed_at=observed
        )
        assert details["7"]["prose"] == [
            {"at": stamp.isoformat(), "count": 10}
        ]
        assert details["39"]["prose"] == [
            {"at": next_stamp.isoformat(), "count": 25}
        ]
        assert details["7"]["assessment_trend"]["spans"] == [
            {
                "start": stamp.isoformat(),
                "end": observed.isoformat(),
                "grade": "GA",
            }
        ]
        changed, _ = quality_details.presentation(
            self.runtime,
            articles.with_columns(pl.lit(102).alias("talk_revision_id")),
            observed_at=observed,
        )
        assert "assessment_trend" not in changed["7"]
        assert changed["7"]["prose"] == details["7"]["prose"]


class ArticleTimelineSchedulingTests(_TimelineFixture):
    """Verify bounded progress across quarter-hour cycles."""

    def test_unavailable_heads_cannot_block_later_day_rebuilds(self) -> None:
        """Rotate repair slots even when a full batch fails."""
        members = pl.DataFrame({"page_id": range(1, 42)}).with_columns(
            pl.lit(0).alias("page_namespace"),
            pl.lit(value=False).alias("page_is_redirect"),
            (pl.col("page_id") + 100).alias("rev_id"),
        )
        annual = members.head(16).select(
            "page_id",
            pl.col("rev_id").alias("head"),
            pl.col("rev_id").alias("maximum_id"),
            pl.lit(None, dtype=pl.Datetime(time_zone="UTC")).alias(
                "reconciled_at"
            ),
            pl.lit(value=True).alias("needs_days"),
            pl.lit(value=False).alias("aggregate"),
        )
        start = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
        with (
            patch.object(store, "heads", return_value=annual),
            patch.object(collector, "dt", UTC=dt.UTC) as clock,
            patch.object(
                source_history, "prime_histories", return_value=set()
            ) as prime,
        ):
            for language, grade in (("zh", "丙"), ("en", "GA")):
                site = OfflineSite(language, "wikipedia")
                scope = members.with_columns(pl.lit(grade).alias("pa_class"))
                for minutes in (0, 14, 15, 120, 225):
                    clock.datetime.now.return_value = start + dt.timedelta(
                        minutes=minutes
                    )
                    collector.refresh(
                        site, scope, runtime=self.runtime, batch_limit=1
                    )
                    prime.assert_called_once()
                    pages = list(prime.call_args.args[1])
                    assert pages[3::4] == [
                        (minutes // 15 + index) % 16 + 1 for index in range(8)
                    ]
                    assert [page for page in pages if page > 16] == list(
                        range(17, 41)
                    )
                    prime.reset_mock()
