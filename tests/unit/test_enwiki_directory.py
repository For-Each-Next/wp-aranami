"""Exercise English directory collection from offline revisions."""

from __future__ import annotations

import datetime as dt
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import polars as pl
from wiki_fixtures import OfflineSite

from data import project_data
from data.articles import assessment_comparison, enwiki_directory as store
from data.articles.authorship_store import HIDDEN_EDITOR
from shared.sources import revisions
from shared.sources.quarry.revisions import ArticleRevision
from shared.sources.revisions import RevisionContent
from shared.support.cache import ParquetCache
from tasks.articles import local_authorship
from tasks.enwiki import directory

_STAMP = dt.datetime(2026, 12, 1, tzinfo=dt.UTC)
_MAIN_WORDS = 250
_SECONDARY_WORDS = 50


def _words(prefix: str, count: int) -> str:
    """Create distinct words for two attributed spans.

    Returns:
        A paragraph with the requested number of words.
    """
    return (
        " ".join(
            f"{prefix}{chr(97 + index // 26)}{chr(97 + index % 26)}"
            for index in range(count)
        )
        + "."
    )


def _replay_history() -> tuple[
    list[ArticleRevision], dict[int, RevisionContent]
]:
    """Supply a restoration, a separate contribution, and a citation.

    Returns:
        Exact public history and its download responses.
    """
    main = _words("arcade", _MAIN_WORDS - 3)
    original = "A familiar passage."
    secondary = _words("game", _SECONDARY_WORDS)
    restored = f"{main}\n\n{original}\n\n{secondary}"
    history = []
    bodies = {}
    for revision, parent, user, name, text in (
        (9, 0, 83, "Arcade Lead", f"{main}\n\n{original}"),
        (10, 9, 91, "Temporary", f"{main}\n\nOne alternate ending."),
        (11, 10, 25, "Second", restored),
        (
            28,
            11,
            22,
            "Citation editor",
            restored + "\n\n<ref>further words</ref>",
        ),
    ):
        stamp = _STAMP - dt.timedelta(days=28 - revision)
        history.append(
            ArticleRevision(
                revision,
                stamp,
                parent,
                text_visible=True,
                user_id=user,
                user=name,
                comment="",
                minor=False,
            )
        )
        bodies[revision] = RevisionContent(
            17,
            "Arcade",
            revision,
            stamp,
            hashlib.sha1(text.encode(), usedforsecurity=False).hexdigest(),
            text,
            parent,
        )
    return history, bodies


class EnglishDirectoryCollectionTests(TestCase):
    """Verify the path from saved English members to published facts."""

    def test_first_prose_attempts_checkpoint_multiple_batches(self) -> None:
        """Resume from the rows measured before the prose deadline."""
        runtime = Path(self.enterContext(TemporaryDirectory()))
        batch_size = directory._PROSE_BATCH  # ruff: ignore[private-member-access] - Bound source batches.
        first_pass = batch_size + 1
        total = batch_size + 4
        scope = pl.DataFrame({"page_id": range(1, total + 1)}).with_columns(
            rev_id=pl.col("page_id") + 100,
            page_rev_timestamp=pl.lit(_STAMP),
            priority=pl.lit(0),
        )
        fetch = self.enterContext(
            patch.object(
                directory.prose,
                "_public_bodies",
                side_effect=lambda _site, _root, rows: dict.fromkeys(
                    rows["article_revision_id"], "A short game description."
                ),
            )
        )
        measure = self.enterContext(
            patch.object(
                directory.prose, "measure", wraps=directory.prose.measure
            )
        )
        clock = self.enterContext(
            patch.object(
                directory,
                "monotonic",
                side_effect=lambda: float(
                    directory._PROSE_SECONDS  # ruff: ignore[private-member-access] - Expire the selected time window.
                    if measure.call_count >= first_pass
                    else 0
                ),
            )
        )
        for expected in (first_pass, total):
            directory._measure_checkpoint(  # ruff: ignore[private-member-access] - Exercise the exact collector.
                OfflineSite("en", "wikipedia"),
                scope,
                _STAMP,
                runtime,
                "prose",
                should_yield=lambda: False,
            )
            assert (
                store.read(runtime, "prose")["prose_words"].count() == expected
            )
            clock.side_effect = None
            clock.return_value = 0
        assert [
            entry.args[2]["article_revision_id"].to_list()
            for entry in fetch.call_args_list
        ] == [
            list(range(101, 101 + batch_size)),
            list(range(101 + batch_size, 101 + total)),
            list(range(101 + first_pass, 101 + total)),
        ]

    def test_spare_prose_pass_after_rotation(self) -> None:
        """Keep measuring public revisions within the outer deadline."""
        runtime = Path(self.enterContext(TemporaryDirectory()))
        hidden_page = 5
        stop_after = 2
        members = pl.DataFrame({
            "page_id": range(1, hidden_page + 1)
        }).with_columns(
            rev_id=pl.col("page_id") + 100,
            page_rev_timestamp=pl.lit(_STAMP),
            page_title=pl.col("page_id").cast(pl.String),
            page_namespace=pl.lit(0),
            page_is_redirect=pl.lit(0),
            pa_class=pl.lit("GA"),
            page_deleted=(pl.col("page_id") == hidden_page).cast(pl.Int64),
        )
        store.checkpoint(
            runtime,
            "prose",
            pl.DataFrame(
                {
                    "page_id": [1],
                    "rev_id": [101],
                    "list_prose": [False],
                    "prose_words": [None],
                    "scope_at": [_STAMP],
                    "checked_at": [
                        dt.datetime.now(dt.UTC) - dt.timedelta(days=1)
                    ],
                },
                schema=store.empty("prose").schema,
            ),
        )
        ordinary = Mock(return_value=[])
        stages = (
            (directory, "_details_checkpoint"),
            (directory, "_comparison_checkpoint"),
            (directory, "refresh_quality_annotations"),
            (directory, "_participation_checkpoint"),
            (directory, "_measure_attribution"),
            (directory.revision_timeline, "refresh"),
            (directory.assessment_dates, "refresh"),
            (directory.quality_history, "refresh"),
        )
        for owner, name in stages:
            self.enterContext(patch.object(owner, name, ordinary))
        measure = self.enterContext(
            patch.object(
                directory.prose, "measure", wraps=directory.prose.measure
            )
        )

        def bodies(
            _site: OfflineSite, _runtime: Path, rows: pl.DataFrame
        ) -> dict[int, str]:
            """Check collector order and return public article text.

            Returns:
                Text keyed by the requested revision IDs.
            """
            if measure.call_count:
                assert ordinary.call_count == len(stages) + 1
            return dict.fromkeys(
                rows["article_revision_id"], "A short game description."
            )

        fetch = self.enterContext(
            patch.object(directory.prose, "_public_bodies", side_effect=bodies)
        )
        self.enterContext(
            patch.object(
                directory,
                "monotonic",
                side_effect=lambda: float(
                    directory._PROSE_SECONDS  # ruff: ignore[private-member-access] - Expire the regular prose window.
                    if measure.call_count
                    else 0
                ),
            )
        )
        directory.refresh(
            OfflineSite("en", "wikipedia"),
            members,
            _STAMP,
            runtime,
            should_yield=lambda: measure.call_count >= stop_after,
            categories=pl.DataFrame(),
        )
        assert [
            entry.args[2]["article_revision_id"].to_list()
            for entry in fetch.call_args_list
        ] == [[102, 103, 104], [103, 104]]
        assert store.read(runtime, "prose").filter(
            pl.col("prose_words").is_not_null()
        )["page_id"].to_list() == [2, 3]

    def test_hidden_editor_bytes_keep_complete_proof(self) -> None:
        """Count measured work apart from known editors."""
        runtime = Path(self.enterContext(TemporaryDirectory()))
        history, _ = _replay_history()
        local = local_authorship.LocalAuthorship(
            pl.DataFrame(
                [
                    ("83", _STAMP.date(), 9, "Public"),
                    (HIDDEN_EDITOR, _STAMP.date(), 11, "hidden"),
                    (HIDDEN_EDITOR, _STAMP.date(), 11, "text"),
                ],
                schema=local_authorship.TOKEN_SCHEMA,
                orient="row",
            ),
            "Public hidden text",
            {"83": "Arcade Lead"},
            history[0],
            history[-1],
        )
        proof = directory._authorship(  # ruff: ignore[private-member-access]
            OfflineSite("en", "wikipedia"), local
        )
        row = {
            **proof,
            "page_id": 17,
            "rev_id": 28,
            "list_prose": False,
            "scope_at": _STAMP,
            "checked_at": _STAMP,
        }
        store.checkpoint(
            runtime,
            "attribution",
            pl.DataFrame([row], schema=store.empty("attribution").schema),
        )
        saved = store.read(runtime, "attribution").row(0, named=True)
        assert saved["total"] == {
            "editors": 1,
            "words": 3,
            "bytes": 16,
            "raw_bytes": 16,
        }
        assert saved["other"] == {
            "editors": 0,
            "words": 2,
            "bytes": 10,
            "raw_bytes": 10,
        }
        assert [row["editor"] for row in saved["contributors"]] == ["83"]
        assert [row["editor"] for row in saved["contribution_days"]] == ["83"]

    def test_collect_and_reuse_public_revision(self) -> None:
        """Resume stored history and credit the editor who wrote it."""
        self.enterContext(
            patch.object(directory, "dt", Mock(wraps=dt))
        ).datetime.now.return_value = _STAMP
        runtime = Path(self.enterContext(TemporaryDirectory()))
        site = OfflineSite("en", "wikipedia")
        members = pl.DataFrame(
            [
                {
                    "page_id": 17,
                    "rev_id": 28,
                    "page_title": "Arcade",
                    "page_namespace": 0,
                    "page_is_redirect": 0,
                    "pa_class": "GA",
                    "page_rev_timestamp": _STAMP,
                }
            ],
            schema=project_data.SCHEMA,
        ).with_columns(page_deleted=pl.lit(0, dtype=pl.Int64))
        history, contents = _replay_history()
        self.enterContext(
            patch.object(
                directory.project_links,
                "counterparts",
                return_value=pl.DataFrame({
                    "page_id": [17],
                    "zh_title": ["街机"],
                    "zh_class": ["丙"],
                }),
            )
        )
        bodies = self.enterContext(
            patch.object(
                revisions,
                "_download",
                return_value=({28: contents[28]}, set()),
            )
        )
        categories = pl.DataFrame({
            "name": ["FA-Class_video_game_articles"],
            "page_namespace": [1],
            "article_page_id": [17],
            "page_id": [21],
            "page_title": ["Arcade"],
        })
        identity = {"page_id": [17], "revision_id": [28]}
        creator = self.enterContext(
            patch.object(
                directory,
                "creator_observations",
                return_value=pl.DataFrame({
                    **identity,
                    "creator": ["Arcade Creator"],
                    "created_at": [_STAMP],
                }),
            )
        )
        editors = self.enterContext(
            patch.object(
                directory,
                "editor_observations",
                return_value=pl.DataFrame({
                    **identity,
                    "public_editors": [
                        ["Arcade Creator", "Arcade Lead", "Second"]
                    ],
                }),
            )
        )
        self.enterContext(patch.object(directory.revision_timeline, "refresh"))
        self.enterContext(
            patch.object(directory, "refresh_quality_annotations")
        )
        self.enterContext(patch.object(directory.quality_history, "refresh"))
        self.enterContext(patch.object(directory.assessment_dates, "refresh"))
        exact_history = self.enterContext(
            patch.object(
                local_authorship,
                "article_history",
                return_value=history,
            )
        )
        self.enterContext(patch.object(local_authorship, "_BATCH_SIZE", 1))
        downloads = self.enterContext(
            patch.object(
                local_authorship,
                "read_revision_contents",
                side_effect=lambda _site, ids, **_options: {
                    revision: contents[revision] for revision in ids
                },
            )
        )
        directory.refresh(
            site,
            members,
            _STAMP,
            runtime,
            categories=categories,
            should_yield=lambda: False,
        )
        assert store.read(runtime, "attribution").is_empty()
        assert store.read(runtime, "credits").is_empty()
        for _ in range(2):
            directory.refresh(
                site,
                members,
                _STAMP,
                runtime,
                categories=categories,
                should_yield=lambda: False,
            )
        assert [call.args for call in exact_history.call_args_list] == [
            (site, 17, 28),
            (site, 17, 28),
        ]
        assert [call.args[1] for call in downloads.call_args_list] == [
            [revision.revision_id] for revision in history[:-1]
        ]
        creator.assert_called_once_with(
            site, {17: 28}, runtime=runtime, include_created_at=True
        )
        editors.assert_called_once_with(site, {17: 28}, runtime=runtime)
        assert store.author_activity_names(runtime)["name"].to_list() == [
            "Arcade Lead"
        ]
        assert [call.args[1] for call in bodies.call_args_list] == [[28]]
        details = store.read(runtime, "details").row(0, named=True)
        assert (details["zh_title"], details["zh_class"]) == ("街机", "丙")
        assert (
            store.read(runtime, "prose")["prose_words"].item()
            == _MAIN_WORDS + _SECONDARY_WORDS
        )
        assert store.read(runtime, "credits")["authors"].to_list() == [
            [{"editor": "83", "name": "Arcade Lead", "words": _MAIN_WORDS}]
        ]
        proof = store.read(runtime, "attribution").row(0, named=True)
        assert [
            (row["name"], row["words"]) for row in proof["contributors"]
        ] == [
            ("Arcade Lead", _MAIN_WORDS),
            ("Second", _SECONDARY_WORDS),
        ]
        assert proof["total"]["words"] == _MAIN_WORDS + _SECONDARY_WORDS
        assert proof["other"]["raw_bytes"] == len("<ref>furtherwords</ref>")
        assert proof["other"]["words"] == 0
        assert [
            (row["editor"], row["day"], row["words"])
            for row in proof["contribution_days"]
        ] == [
            ("25", history[2].timestamp.date(), _SECONDARY_WORDS),
            ("83", history[0].timestamp.date(), _MAIN_WORDS),
        ]
        assert (
            store.read(runtime, "creators")["creator"].item()
            == "Arcade Creator"
        )
        assert store.read(runtime, "editors")["public_editors"].to_list() == [
            ["Arcade Creator", "Arcade Lead", "Second"]
        ]
        assert assessment_comparison.read(runtime, wiki="enwiki")["rows"] == [
            {
                "page_id": 17,
                "title": "Arcade",
                "category_grades": ["FA"],
                "pageassessments_grade": "GA",
                "kind": "grade_mismatch",
            }
        ]

        store.invalidate_history(runtime, {17})
        assert store.author_activity_names(runtime).is_empty()
        for kind in ("attribution", "creators", "editors", "credits"):
            assert store.read(runtime, kind).is_empty()
        assert store.read(runtime, "prose").height == 1
        store.invalidate_text(runtime, {17})
        assert store.read(runtime, "prose").is_empty()

    @staticmethod
    def _legacy_credit(runtime: Path) -> pl.DataFrame:
        """Seed two retry ages under the previous contract.

        Returns:
            The saved undated English scores.
        """
        totals = {"words": 300, "raw_bytes": 970, "bytes": 900}
        editor = {"name": "Lead", "editor": "7", "share": 1.0, **totals}
        legacy = pl.DataFrame(
            [
                {
                    "page_id": page,
                    "rev_id": page + 100,
                    "list_prose": False,
                    "contributors": [editor],
                    "assigned_bytes": totals["bytes"],
                    "total": {"editors": 1, **totals},
                    "other": {"editors": 0, **dict.fromkeys(totals, 0)},
                    "scope_at": _STAMP - dt.timedelta(hours=8),
                    "checked_at": _STAMP - dt.timedelta(hours=age),
                }
                for page, age in ((11, 7), (12, 1))
            ],
            schema=store.empty("attribution").drop("contribution_days").schema,
        )
        ParquetCache(
            schema=legacy.schema,
            contract=f"enwiki-video-games-directory-attribution:1{store.CONTRACT}",
            max_rows=100,
            max_bytes=65536,
        ).write(store.path(runtime, "attribution"), legacy)
        return legacy

    def test_undated_credit_remains_visible_during_bounded_replay(
        self,
    ) -> None:
        """Keep undated scores through deferral and a bounded retry."""
        runtime = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(
            patch.object(directory, "dt", Mock(wraps=dt))
        ).datetime.now.return_value = _STAMP
        legacy = self._legacy_credit(runtime)
        before = store.read(runtime, "attribution")
        assert before.drop("contribution_days").equals(legacy)
        assert before["contribution_days"].to_list() == [None, None]
        scope = pl.DataFrame({"page_id": range(1, 13)}).with_columns(
            rev_id=pl.col("page_id") + 100,
            priority=pl.lit(0),
        )
        day = {
            "editor": "7",
            "day": legacy["scope_at"][0].date(),
            "words": legacy["total"][0]["words"],
            "raw_bytes": legacy["total"][0]["raw_bytes"],
        }
        scored = {**legacy.row(0, named=True), "contribution_days": [day]}
        replay = self.enterContext(
            patch.object(
                directory, "_measure_attribution", side_effect=[[], [scored]]
            )
        )
        for attempt in range(2):
            directory._measure_checkpoint(  # ruff: ignore[private-member-access] - Isolate this batch from the other collectors.
                OfflineSite("en", "wikipedia"),
                scope,
                _STAMP,
                runtime,
                "attribution",
                should_yield=lambda: False,
            )
            batch = replay.call_args.args[1]
            assert batch["page_id"].to_list() == [11, *range(1, 8)]
            if not attempt:
                assert store.read(runtime, "attribution").equals(before)
        after = store.read(runtime, "attribution")
        assert after["contribution_days"].to_list() == [[day], None]
        assert after["contributors"].equals(before["contributors"])
        for change in (
            {"words": 299},
            {"day": _STAMP.date() + dt.timedelta(days=1)},
            {"editor": "8"},
        ):
            row = after.row(0, named=True)
            row["contribution_days"] = [{**day, **change}]
            with (
                self.subTest(change=change),
                self.assertRaisesRegex(ValueError, "[Cc]ontribution day"),  # ruff: ignore[pytest-unittest-raises-assertion] - The suite uses unittest.
            ):
                store.checkpoint(
                    runtime,
                    "attribution",
                    pl.DataFrame([row], schema=after.schema),
                )
        assert store.read(runtime, "attribution").equals(after)

    def test_replay_failure_preserves_only_matching_undated_credit(
        self,
    ) -> None:
        """Keep scores through retry until invalidation."""
        runtime = Path(self.enterContext(TemporaryDirectory()))
        legacy = self._legacy_credit(runtime)
        self.enterContext(
            patch.object(directory, "dt", Mock(wraps=dt))
        ).datetime.now.return_value = _STAMP
        replay = self.enterContext(
            patch.object(
                local_authorship, "replay", side_effect=ValueError("pending")
            )
        )
        scope = legacy.select(store.KEY).with_columns(
            page_title=pl.lit("Arcade"),
            priority=pl.lit(0),
            list_prose=pl.col("page_id") == legacy["page_id"][1],
        )
        for _ in range(2):
            directory._measure_checkpoint(  # ruff: ignore[private-member-access] - Exercise the actual retry and writer paths in isolation.
                OfflineSite("en", "wikipedia"),
                scope,
                _STAMP,
                runtime,
                "attribution",
                should_yield=lambda: False,
            )
        replay.assert_called_once()
        after = store.read(runtime, "attribution")
        assert after["checked_at"].to_list() == [
            _STAMP,
            legacy["checked_at"][1],
        ]
        assert after["contribution_days"].null_count() == len(scope)
        assert after.drop("checked_at", "contribution_days").equals(
            legacy.drop("checked_at")
        )
        store.invalidate_history(runtime, {11})
        assert store.read(runtime, "attribution")["page_id"].to_list() == [12]
