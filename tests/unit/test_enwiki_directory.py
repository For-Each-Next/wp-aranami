"""Exercise English directory collection from offline revisions."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import polars as pl
from wiki_fixtures import OfflineSite

from data import project_data
from data.articles import enwiki_directory as store
from shared.sources.revisions import RevisionContent
from tasks.enwiki import directory


class EnglishDirectoryCollectionTests(TestCase):
    """Verify the path from saved English members to published facts."""

    def test_collect_and_reuse_public_revision(self) -> None:
        """Score English words and keep each source's own identity."""
        runtime = Path(self.enterContext(TemporaryDirectory()))
        site = OfflineSite("en", "wikipedia")
        stamp = dt.datetime(2026, 12, 1, tzinfo=dt.UTC)
        members = pl.DataFrame(
            [
                {
                    "page_id": 17,
                    "rev_id": 28,
                    "page_title": "Arcade",
                    "page_namespace": 0,
                    "page_is_redirect": 0,
                    "pa_class": "GA",
                }
            ],
            schema=project_data.SCHEMA,
        )
        word_count = 250
        text = "arcade " * word_count + "<ref>further words</ref>"
        content = RevisionContent(17, "Arcade", 28, stamp, "", text)
        self.enterContext(
            patch.object(
                directory,
                "chinese_counterparts",
                return_value=pl.DataFrame({
                    "page_id": [17],
                    "zh_title": ["街机"],
                    "zh_class": ["丙"],
                }),
            )
        )
        self.enterContext(
            patch.object(
                directory, "first_revisions", return_value={17: (9, stamp)}
            )
        )
        self.enterContext(
            patch.object(
                directory,
                "revision_text_visibility",
                return_value=pl.DataFrame({
                    "page_id": [17],
                    "revision_id": [28],
                    "text_visible": [True],
                }),
            )
        )
        bodies = self.enterContext(
            patch.object(
                directory, "read_revision_contents", return_value={28: content}
            )
        )
        tokens = self.enterContext(
            patch.object(
                directory.wikiwho,
                "range_tokens",
                return_value=pl.DataFrame(
                    [
                        ("83", 9, "arcade " * word_count),
                        ("22", 10, "<ref>further words</ref>"),
                    ],
                    schema=directory.wikiwho.TOKEN_SCHEMA,
                    orient="row",
                ),
            )
        )
        self.enterContext(
            patch.object(
                directory.wikiwho,
                "usernames",
                return_value={"83": "Arcade Lead"},
            )
        )
        for _ in range(2):
            directory.refresh(
                site, members, stamp, runtime, should_yield=lambda: False
            )
        tokens.assert_called_once_with("Arcade", 17, 28, language="en")
        assert [
            invocation.args[1].to_list()
            for invocation in bodies.call_args_list
        ] == [[28], [28]]
        details = store.read(runtime, "details").row(0, named=True)
        assert (details["zh_title"], details["zh_class"]) == ("街机", "丙")
        assert store.read(runtime, "prose")["prose_words"].item() == word_count
        assert store.read(runtime, "credits")["authors"].to_list() == [
            [{"editor": "83", "name": "Arcade Lead", "words": word_count}]
        ]
