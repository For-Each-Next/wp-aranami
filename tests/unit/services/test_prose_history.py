"""Exercise historical prose measurement with an offline archive."""

# Exact fixture identities define the pinned ranges being verified.
# ruff: file-ignore[magic-value-comparison]

from __future__ import annotations

import datetime as dt
import json
from contextlib import chdir, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

import polars as pl
from sqlalchemy import create_engine
from wiki_fixtures import OfflineSite

from data import project_revision_database as database, revision_invalidations
from data.articles import prose_measurements
from data.project_revision_archive import ProjectRevisionArchive
from runtime.backfills import prose_history
from runtime.services.__main__ import main as launch
from tasks import prose

_NOW = dt.datetime(2026, 12, 18, 10, 5, tzinfo=dt.UTC)
_DATABASE = "s12345__aranami_project_revisions"


class TestProseHistory(TestCase):
    """Verify a replayable scan over both project catalogues."""

    def setUp(self) -> None:
        """Pin a local mirror and provide offline wiki sites."""
        self.runtime = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(chdir(self.runtime))
        self.clock = self.enterContext(mock.patch.object(prose_history, "dt"))
        self.clock.time = dt.time
        self.clock.datetime.now.return_value = _NOW
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        self.enterContext(
            mock.patch.object(database, "_engine", return_value=engine)
        )
        self.enterContext(
            mock.patch.object(
                prose_history.pywikibot, "Site", side_effect=OfflineSite
            )
        )
        (self.runtime / "state").mkdir()
        database.activate(self.runtime, _DATABASE)
        self.archives = {
            wiki: database.for_wiki(self.runtime, wiki)
            for wiki in ("zhwiki", "enwiki")
        }

    def _write(
        self,
        wiki: str,
        revision: int,
        body: str | None,
        *,
        namespace: int = 0,
        model: str = "wikitext",
    ) -> None:
        """Archive an exact available or hidden main slot."""
        status = "hidden" if body is None else "available"
        self.archives[wiki].put_batch([
            {
                "revision_id": revision,
                "page_id": revision + 100,
                "namespace": namespace,
                "title": "Earlier project member",
                "timestamp": _NOW,
                "observed_ns": revision,
                "status": status,
                "hidden_fields": ["text"] if body is None else [],
                "slots": {
                    "main": {
                        "status": status,
                        "model": model,
                        "text": body,
                    }
                },
            }
        ])

    def _measurements(self, wiki: str, *revisions: int) -> pl.DataFrame:
        """Return stored counts under the current parser contract."""
        return prose_measurements.matching(
            self.runtime,
            pl.DataFrame({
                "page_id": [revision + 100 for revision in revisions],
                "article_revision_id": list(revisions),
                "measurement_contract": [prose.contract(wiki)]
                * len(revisions),
            }),
            wiki=wiki,
        )

    def test_activation_measures_only_the_pinned_public_wikitext(self) -> None:
        """Use the public article slot under exact wiki IDs."""
        self._write("zhwiki", 11, "測試")
        self._write("zhwiki", 12, "", model="wikitext")
        self._write("zhwiki", 13, "Talk text", namespace=1)
        self._write("zhwiki", 14, None)
        self._write("zhwiki", 15, "{}", model="json")
        self._write("enwiki", 11, "Quick game.")
        assert not prose_history.pending(self.runtime)
        output = StringIO()
        with redirect_stdout(output):
            launch(["--remeasure-prose-history"])
        initial = json.loads(output.getvalue())
        assert _DATABASE not in output.getvalue()
        assert initial["wikis"]["zhwiki"]["through"] == 15
        self._write("zhwiki", 16, "Later archive row")
        prose_history.advance(self.runtime, should_yield=lambda: False)
        assert not prose_history.pending(self.runtime)
        output = StringIO()
        with redirect_stdout(output):
            launch(["--prose-history-status"])
        report = json.loads(output.getvalue())
        assert report["compatible"]
        assert report["wikis"]["zhwiki"] == {
            "contract": prose.contract("zhwiki"),
            "after": 15,
            "through": 15,
            "measured": 2,
            "unavailable": 1,
            "unmeasurable": 0,
            "out_of_scope": 2,
        }
        assert self._measurements("zhwiki", 11, 12, 13, 14, 15, 16).select(
            "article_revision_id", "source_bytes", "prose_characters"
        ).rows() == [(11, 6, 2), (12, 0, 0)]
        assert self._measurements("enwiki", 11).select(
            "article_revision_id", "source_bytes", "prose_words"
        ).rows() == [(11, 11, 2)]
        assert prose_history.start(self.runtime) == report

    def test_scan_advances_beyond_body_and_catalogue_batches(self) -> None:
        """Finish successive read batches within one eligible window."""
        for revision in range(1, 56):
            self._write("zhwiki", revision, "測試")
        prose_history.start(self.runtime)
        original = ProjectRevisionArchive.read_many
        read_sizes = []

        def observe(archive: ProjectRevisionArchive, ids: list[int]) -> dict:
            """Record the mirror reads before decoding them.

            Returns:
                The requested archived revisions.
            """
            read_sizes.append(len(ids))
            return original(archive, ids)

        with (
            mock.patch.object(prose_history, "_CATALOG_ROWS", 51),
            mock.patch.object(ProjectRevisionArchive, "read_many", observe),
        ):
            prose_history.advance(self.runtime, should_yield=lambda: False)
        assert read_sizes == [50, 1, 4]
        assert not prose_history.pending(self.runtime)
        finished = prose_history.status(self.runtime)["wikis"]["zhwiki"]
        assert (
            finished["after"]
            == finished["through"]
            == finished["measured"]
            == 55
        )

    def test_resume_and_parser_restart(self) -> None:
        """Resume a saved cursor and require a new start after edits."""
        self._write("zhwiki", 2, "前")
        self._write("zhwiki", 4, "後")
        prose_history.start(self.runtime)

        def enough() -> bool:
            """Return whether the first catalogue page has committed."""
            record = prose_history.status(self.runtime)
            return bool(record["wikis"]["zhwiki"]["after"])

        with mock.patch.object(prose_history, "_CATALOG_ROWS", 1):
            prose_history.advance(self.runtime, should_yield=enough)
        checkpoint = prose_history.start(self.runtime)["wikis"]["zhwiki"]
        assert (checkpoint["after"], checkpoint["measured"]) == (2, 1)
        with mock.patch.object(
            prose, "measure", wraps=prose.measure
        ) as measure:
            prose_history.advance(self.runtime, should_yield=lambda: False)
            measure.assert_called_once()
        with mock.patch.object(prose, "contract", return_value="f" * 64):
            assert not prose_history.pending(self.runtime)
            assert not prose_history.status(self.runtime)["compatible"]
            assert (
                prose_history.start(self.runtime)["wikis"]["zhwiki"]["after"]
                == 0
            )

    def test_failed_archive_read_does_not_stop_the_other_wiki(self) -> None:
        """Retry an unreadable frame without claiming its revision."""
        self._write("enwiki", 10, "One.")
        self._write("zhwiki", 10, "甲")
        prose_history.start(self.runtime)
        original = ProjectRevisionArchive.read_many

        def read(archive: ProjectRevisionArchive, ids: list[int]) -> dict:
            if archive.wiki == "enwiki":
                message = "Unreadable frame."
                raise OSError(message)
            return original(archive, ids)

        with (
            mock.patch.object(ProjectRevisionArchive, "read_many", read),
            self.assertLogs(prose_history.__name__, level="WARNING"),
        ):
            prose_history.advance(self.runtime, should_yield=lambda: False)
        windows = prose_history.status(self.runtime)["wikis"]
        assert windows["enwiki"]["after"] == 0
        assert windows["zhwiki"]["after"] == 10
        prose_history.advance(self.runtime, should_yield=lambda: False)
        assert not prose_history.pending(self.runtime)

    def test_visibility_change_discards_the_uncommitted_prefix(self) -> None:
        """Keep the cursor when visibility changes before saving."""
        self._write("zhwiki", 10, "甲")
        checkpoint = prose_history.start(self.runtime)
        original = prose.measure

        def measure(site: OfflineSite, text: str) -> dict:
            revision_invalidations.notify(self.runtime)
            return original(site, text)

        with mock.patch.object(prose, "measure", measure):
            prose_history.advance(self.runtime, should_yield=lambda: False)
        assert prose_history.status(self.runtime) == checkpoint
        assert self._measurements("zhwiki", 10).is_empty()
        self.clock.datetime.now.return_value = _NOW.replace(hour=0, minute=1)
        prose_history.advance(self.runtime, should_yield=lambda: False)
        assert prose_history.status(self.runtime) == checkpoint
