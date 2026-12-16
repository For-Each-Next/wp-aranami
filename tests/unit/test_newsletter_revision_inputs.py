"""Verify newsletter annual rankings and revision metadata."""

# Test inputs define specific revision IDs and expected calendar years.
# ruff: file-ignore[private-member-access, magic-value-comparison, pytest-unittest-raises-assertion]

from __future__ import annotations

import datetime as dt
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import polars as pl
from pywikibot.exceptions import NoPageError

from data.homepage_metadata import GameReleases, NewsletterMetadata
from shared.sources.wiki import WikiReader
from tasks.zhwiki import homepage
from tasks.zhwiki.newsletter import annual, newpages, refresh

_FIRST = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
_STOP = dt.datetime(2026, 11, 1, tzinfo=dt.UTC)


class HomepageSubjectTests(TestCase):
    """Reuse exact display subjects independently of their targets."""

    def setUp(self) -> None:
        """Select a private table for each independent writer."""
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.path = directory / "homepage.parquet"

    def test_subject_restart_change_and_failure(self) -> None:
        """Parse once and commit only successful subject inventories."""
        title = "Template:Dyk"
        source = {"revision": 42, "text": "{{Dyk/auto|0='''[[Game]]'''}}"}
        with patch.object(
            homepage, "_dyk_subjects", wraps=homepage._dyk_subjects
        ) as parse:
            with homepage.saved_subjects(self.path):
                homepage.bulletin_subjects(title, source).clear()
                assert homepage.bulletin_subjects(title, source) == ["Game"]
            previous = self.path.stat().st_mtime_ns
            with homepage.saved_subjects(self.path):
                assert homepage.bulletin_subjects(title, source) == ["Game"]
            assert self.path.stat().st_mtime_ns == previous
            parse.assert_called_once()
            source["revision"] = 43
            with (
                self.assertRaisesRegex(ValueError, "Expected one Dyk"),
                homepage.saved_subjects(self.path),
            ):
                homepage.bulletin_subjects(title, source | {"text": "bad"})
            assert self.path.stat().st_mtime_ns == previous
            with homepage.saved_subjects(self.path):
                assert homepage.bulletin_subjects(title, source) == ["Game"]
            assert parse.call_count == 3
            assert pl.read_parquet(self.path)["revision_id"].to_list() == [43]

    def test_reuse_preserves_current_redirect_resolution(self) -> None:
        """Use one exact subject for a schedule and a past display."""
        start = _FIRST.date()
        end = start + dt.timedelta(days=1)
        source = "{{Wikipedia:典范条目/Game}}"
        reader = Mock(
            spec=WikiReader, side_effect=[source, NoPageError(Mock())]
        )
        reader.revision_id.return_value = 11
        reader.resolve.return_value = "Former"
        with patch.object(
            homepage, "_scheduled_subject", wraps=homepage._scheduled_subject
        ) as parse:
            with homepage.saved_subjects(self.path):
                slots = homepage.collect_featured_schedule(
                    start, end, {"Former"}, reader, url=str
                )
                assert slots[0]["title"] == "Former"
            reader.resolve.return_value = "Current"
            with homepage.saved_subjects(self.path):
                past = homepage.collect_featured(
                    start,
                    end,
                    {"Current"},
                    reader,
                    url=str,
                    resolve=reader.resolve,
                    read_at=Mock(return_value=source),
                )
                assert past[0]["title"] == "Current"
            parse.assert_called_once()
            assert list(reader.prime_history.call_args.args[0]) == [
                (
                    "Wikipedia:典范条目/2026年1月1日",
                    _FIRST + dt.timedelta(days=1),
                )
            ]


class GameReleaseTests(TestCase):
    """Retain only verified historical article measurements."""

    def setUp(self) -> None:
        """Build a private temporary metadata directory."""
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.source = Mock()
        self.source.source_page_ids = {"Game": 10, "Unknown": 20}
        self.revisions = {"Game": 100, "Unknown": 200}
        self.source.revision_id.side_effect = self.revisions.get
        self.bodies = {"Game": "[[Category:2010年电子游戏]]", "Unknown": ""}
        self.source.at.side_effect = lambda title, _before: self.bodies[title]

    def _collect(self) -> list[dict]:
        """Reopen the durable store for a fresh pass.

        Returns:
            The selected annual subjects with nullable game metadata.
        """
        store = GameReleases(self.directory)
        result = annual.enrich_year_dyk(
            [{"title": title, "date": "2026-04-01"} for title in self.bodies],
            self.source.at,
            _STOP.date(),
            None,
            releases=(self.source, store),
        )
        store.commit()
        return result

    def test_restart_reuses_only_unchanged_visible_revisions(self) -> None:
        """Reparse changed sources and discard hidden results."""
        with patch.object(
            annual, "_game_release", wraps=annual._game_release
        ) as parse:
            original = self._collect()
            assert list(self.source.prime_history.call_args.args[0]) == [
                ("Game", _STOP),
                ("Unknown", _STOP),
            ]
            path = GameReleases(self.directory).path
            generation = path.stat().st_mtime_ns
            assert [row["release_year"] for row in original] == [2010, None]
            assert self._collect() == original
            assert path.stat().st_mtime_ns == generation
            assert parse.call_count == 2
            self.revisions["Game"] = 101
            self.bodies["Game"] = "[[Category:2011年电子游戏]]"
            assert self._collect()[0]["release_year"] == 2011
            assert parse.call_count == 3
            self.source.at.side_effect = NoPageError(Mock())
            assert all(row["is_game"] is None for row in self._collect())
            assert pl.read_parquet(path).is_empty()

    def test_register_restart_preserves_unknown_and_empty_days(self) -> None:
        """Keep grades and reporting periods outside parsing."""
        body = (
            "== 2026年 ==\n* 1月1日 - {{vgc|Game}}\n"
            "* 1月2日 - 無新條目\n* 1月3日 - ?"
        )
        with patch.object(newpages, "_daily", wraps=newpages._daily) as parse:
            for _ in range(2):
                store = NewsletterMetadata(self.directory)
                result = newpages._register("Game", body, (self.source, store))
                assert result["titles"].to_list() == [["Game"], [], None]
                store.commit()
            parse.assert_called_once()

    def test_changed_owner_and_corruption_rebuild_metadata(self) -> None:
        """Reject mismatched owners and changed content."""
        with patch.object(
            annual, "_game_release", wraps=annual._game_release
        ) as parse:
            self._collect()
            self.source.source_page_ids["Game"] = 11
            self._collect()
            assert parse.call_count == 3
            self.bodies["Game"] = "[[Category:1990年电子游戏]]"
            assert self._collect()[0]["release_year"] == 1990
            assert parse.call_count == 4
            GameReleases(self.directory).path.write_bytes(b"incomplete")
            with self.assertLogs("data.homepage_metadata", "WARNING"):
                assert self._collect()[0]["release_year"] == 1990
            assert parse.call_count == 6


class AnnualCountTests(TestCase):
    """Clip the selected reporting calendar using exact local heads."""

    def setUp(self) -> None:
        """Provide grades and complete or partial local years."""
        self.runtime = Path(self.enterContext(TemporaryDirectory()))
        self.members = pl.DataFrame({
            "page_id": [1, 2, 3, 4, 5, 6],
            "page_revision": [11, 22, 33, 44, 55, 66],
            "page_namespace": [0, 0, 0, 0, 0, 0],
            "page_is_redirect": [0, 0, 0, 0, 0, 1],
            "full_title": ["Game", "Idle", "Updated", "New", "Other", "Moved"],
            "pa_class": ["GA", "GA", "GA", "GA", "NA", "GA"],
        })
        prior = _FIRST.replace(year=2025)
        self.years = pl.DataFrame({
            "page_id": [1, 2, 3, 4],
            "year": [2026, 2025, 2026, 2026],
            "first_edit": [_FIRST, prior, _FIRST, _STOP],
            "last_edit": [_FIRST, prior, _STOP, _STOP],
            "edits": [5, 9, 7, 2],
        })
        self.timeline = self.enterContext(
            patch.object(
                refresh.revision_timeline,
                "edit_years",
                return_value=self.years,
            ),
        )
        self.fetch = self.enterContext(
            patch.object(refresh, "historical_revision_counts"),
        )

    def counts(self, stop: dt.date) -> pl.DataFrame:
        """Get a ranking at one exclusive daily cutoff.

        Returns:
            An ordered DataFrame of eligible edited articles.
        """
        return refresh._annual_counts(
            Mock(),
            self.runtime,
            self.members,
            _FIRST.date(),
            stop,
            article_classes=("GA",),
        )

    def test_complete_year_uses_local_heads_without_queries(self) -> None:
        """Select edited articles from complete timelines."""
        assert self.counts(dt.date(2027, 1, 1)).rows() == [
            (3, "Updated", 7),
            (1, "Game", 5),
            (4, "New", 2),
        ]
        assert self.timeline.call_args.args[1].rows() == [
            (1, 11),
            (2, 22),
            (3, 33),
            (4, 44),
        ]
        self.fetch.assert_not_called()

    def test_pending_pages_and_clipped_years_only(self) -> None:
        """Only fill histories missing the exact UTC interval."""
        self.timeline.return_value = self.years.filter(pl.col("page_id") != 1)
        self.fetch.return_value = pl.DataFrame({
            "page_id": [1, 3],
            "head": [11, 33],
            "revisions": [5, 4],
        })
        assert self.counts(_STOP.date()).rows() == [
            (1, "Game", 5),
            (3, "Updated", 4),
        ]
        assert self.fetch.call_args.args[1].to_list() == [11, 33]
        self.fetch.return_value = self.fetch.return_value.head(1)
        with self.assertRaisesRegex(ValueError, "coverage changed"):
            self.counts(_STOP.date())
