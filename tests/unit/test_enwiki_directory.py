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
from shared.sources import revisions
from shared.sources.quarry.revisions import ArticleRevision
from shared.sources.revisions import RevisionContent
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
        stamp = _STAMP - dt.timedelta(seconds=28 - revision)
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
