"""Verify English promotion dates against captured talk heads."""

from __future__ import annotations

from contextlib import chdir
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import polars as pl
from wiki_fixtures import OfflineSite

from data import enwiki
from data.articles import enwiki_listing_dates as store
from shared.sources.dyk import TalkPage
from tasks.enwiki import quality_listing_dates as dates, talks


def _pages(*classes: str) -> pl.DataFrame:
    """Return the report selection in stable article ID order."""
    return pl.DataFrame(
        {"page_id": list(range(1, len(classes) + 1)), "en_class": classes},
        schema={"page_id": pl.Int64, "en_class": pl.String},
    )


def _revisions(*oldids: int | None) -> pl.DataFrame:
    """Return the captured talk heads for the selection."""
    return pl.DataFrame(
        {
            "page_id": list(range(1, len(oldids) + 1)),
            "talk_page_id": [
                identifier + 100 if oldid is not None else None
                for identifier, oldid in enumerate(oldids, start=1)
            ],
            "talk_page_rev": oldids,
            "talk_deleted": [0] * len(oldids),
        },
        schema={
            "page_id": pl.Int64,
            "talk_page_id": pl.Int64,
            "talk_page_rev": pl.Int64,
            "talk_deleted": pl.Int64,
        },
    )


class TestListingDates(TestCase):
    """Check exact source identities, reuse and recovery."""

    def setUp(self) -> None:
        """Select a temporary runtime and isolate template reads."""
        self.runtime = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(chdir(self.runtime))
        self.site = OfflineSite("en", "wikipedia")
        self.aliases = self.enterContext(
            patch.object(
                dates,
                "template_aliases",
                side_effect=lambda _site, title: (title,),
            )
        )
        self.reads = self.enterContext(patch.object(dates, "read_talk_pages"))
        self.reads.return_value = [
            TalkPage(101, 201, "{{GA|5 September 2026}}")
        ]

    def _listing(self, *classes: str, heads: pl.DataFrame) -> pl.DataFrame:
        """Return dates obtained from one captured membership."""
        return dates.listing_dates(
            _pages(*classes), site=self.site, talk_observations=heads
        )

    def test_unknown_dates_avoid_reparsing_and_rewriting(self) -> None:
        """Reuse known unknowns and fetch only changed talk heads."""
        self.reads.side_effect = [
            [
                TalkPage(101, 201, "{{GA|5 September 2026}}"),
                TalkPage(
                    102,
                    202,
                    "{{Article history|action1=FAC"
                    "|action1result=promoted|action1date=September 2026}}",
                ),
            ],
            [TalkPage(102, 203, "No milestone.")],
        ]
        first = self._listing("GA", "FA", heads=_revisions(201, 202))
        with (
            patch.object(store, "save") as save,
            patch.object(dates, "extract_milestone") as parse,
        ):
            second = self._listing("GA", "FA", heads=_revisions(201, 202))
            save.assert_not_called()
            parse.assert_not_called()
        third = self._listing("GA", "FA", heads=_revisions(201, 203))
        saved = store.load()
        expected = [date(2026, 9, 5), None]
        assert first["quality_date"].to_list() == expected
        assert second.equals(first)
        assert third.equals(first)
        assert [call.args[1] for call in self.reads.call_args_list] == [
            {101: 201, 102: 202},
            {102: 203},
        ]
        assert saved["oldid"].to_list() == [201, 203]
        assert saved["quality_date"].to_list() == expected

    def test_class_and_template_changes_invalidate_dates(self) -> None:
        """Reparse after a grade, alias or template revision changes."""
        text = (
            "{{Article history|action1=GAN|action1result=listed"
            "|action1date=1 January 2025|action2=FAC|action2result=promoted"
            "|action2date=2 February 2026}}"
        )
        self.reads.return_value = [TalkPage(101, 201, text)]
        heads = _revisions(201)
        ga = self._listing("GA", heads=heads)
        fa = self._listing("FA", heads=heads)
        self.aliases.side_effect = lambda _site, title: (title, "Template:AH")
        aliased = self._listing("FA", heads=heads)
        with patch.object(talks, "canonical_revision", return_value=100):
            revised = self._listing("FA", heads=heads)
        assert ga.item(0, "quality_date") == date(2025, 1, 1)
        assert fa.item(0, "quality_date") == date(2026, 2, 2)
        assert aliased.equals(fa)
        assert revised.equals(fa)
        expected_reads = 4
        assert self.reads.call_count == expected_reads

    def test_missing_talk_pages_and_pruning_do_not_read_text(self) -> None:
        """Keep absent talks distinct from unreadable revisions."""
        self._listing("GA", "FA", heads=_revisions(None, None))
        result = self._listing("GA", heads=_revisions(None))
        saved = store.load()
        assert result.to_dicts() == [{"page_id": 1, "quality_date": None}]
        assert saved["page_id"].to_list() == [1]
        assert saved["oldid"].to_list() == [None]
        self.reads.assert_not_called()

    def test_hidden_or_unknown_visibility_invalidates_evidence(self) -> None:
        """Retire restricted facts and permit exact restoration."""
        for value in (1, 9, None):
            heads = _revisions(201)
            self._listing("GA", heads=heads)
            blocked = heads.with_columns(
                talk_deleted=pl.lit(value, dtype=pl.Int64)
            )
            self.reads.reset_mock()
            result = self._listing("GA", heads=blocked)
            assert result["quality_date"].to_list() == [None]
            assert store.load().is_empty()
            self.reads.assert_not_called()
        self._listing("GA", heads=_revisions(201))
        self.reads.assert_called_once()

    def test_unavailable_source_remains_eligible(self) -> None:
        """Retry a missing body without caching a false parse result."""
        self.reads.side_effect = [
            [],
            [TalkPage(101, 201, "{{GA|5 September 2026}}")],
        ]
        first = self._listing("GA", heads=_revisions(201))
        assert first["quality_date"].to_list() == [None]
        assert store.load().is_empty()
        second = self._listing("GA", heads=_revisions(201))
        assert second["quality_date"].to_list() == [date(2026, 9, 5)]

    def test_empty_quality_selection_skips_external_reads(self) -> None:
        """Skip external reads for importance-only articles."""
        frame = self._listing("B", "Start", heads=_revisions(201, 202))
        assert frame.schema == {"page_id": pl.Int64, "quality_date": pl.Date}
        assert frame.is_empty()
        self.aliases.assert_not_called()
        self.reads.assert_not_called()

    def test_corruption_triggers_rebuild_from_selected_head(self) -> None:
        """Reject damaged evidence and repair from exact revisions."""
        path = store.path(self.runtime)
        path.parent.mkdir(parents=True)
        path.write_text("invalid parquet", encoding="utf-8")
        with self.assertLogs(dates.__name__, level="WARNING"):
            result = self._listing("GA", heads=_revisions(201))
        assert result["quality_date"].to_list() == [date(2026, 9, 5)]
        assert store.load(runtime=self.runtime)["oldid"].to_list() == [201]
        self.reads.assert_called_once()

    def test_failed_replacement_keeps_previous_snapshot(self) -> None:
        """Preserve the committed observation on an I/O failure."""
        self._listing("GA", heads=_revisions(201))
        frame = store.load()
        with (
            patch.object(Path, "replace", side_effect=OSError),
            self.assertRaises(OSError),  # ruff: ignore[pytest-unittest-raises-assertion]
        ):
            store.save(
                frame.with_columns(pl.lit(202, dtype=pl.Int64).alias("oldid"))
            )
        assert store.load().equals(frame)
        files = list((self.runtime / "data/parsed").glob("*.parquet"))
        assert files == [store.path(self.runtime)]

    def test_preview_reuses_facts_without_mutating_production(self) -> None:
        """Recheck changed heads in the isolated preview runtime."""
        self._listing("GA", heads=_revisions(201))
        self.reads.reset_mock()
        with enwiki.source_scope(dry=True):
            self._listing("GA", heads=_revisions(201))
            self.reads.assert_not_called()
            self.reads.return_value = [TalkPage(101, 202, "No result.")]
            self._listing("GA", heads=_revisions(202))
            assert store.load()["oldid"].to_list() == [202]
        assert store.load()["oldid"].to_list() == [201]
