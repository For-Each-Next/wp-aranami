"""Verify shared DYK facts and isolated previews offline."""

# Tests intentionally inspect the report's acquisition boundary.
# ruff: file-ignore[private-member-access]

import datetime as dt
from contextlib import chdir
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import polars as pl
from test_dyks import _OfflineSite  # ruff: ignore[import-private-name]

from data import project_base
from data.reports import ReportStore, report_key
from data.runtime.report_inputs import load_inputs, save_inputs
from runtime.fetch.project_observations import project_cycle
from runtime.reporting import dyks as job
from runtime.reporting.context import Destination
from shared.config import TASK_DEFINITIONS
from shared.project_base import CATEGORY_SCHEMA, MEMBER_SCHEMA, ProjectBase
from shared.sources.dyk import TalkPage
from shared.sources.quarry import Replica
from shared.support.cache import clear_runtime_cache
from shared.support.regions import managed_region
from tasks.zhwiki import dyk_milestones, dyks
from updater.services.zhwiki.dyks import update_text

_TEXT = (
    "{{DYKtalk|date=2024-01-05}}"
    "{{DYKEntry/archive|article=Example|author=Writer|nominator=Voter"
    "|timestamp=1704067200|question='''[[Example|Which game]]'''?}}"
)
_ALIASES = {
    "Article history": ("Template:Article history",),
    "DYKtalk": ("Template:DYKtalk",),
}


def _base(observed: dt.datetime) -> ProjectBase:
    """Create a complete DYK talk head in the shared project snapshot.

    Returns:
        One assessed article with both the page and talk revision.
    """
    return ProjectBase(
        observed,
        pl.DataFrame(
            [
                {
                    "page_id": 1,
                    "page_namespace": 0,
                    "page_title": "Example",
                    "page_revision": 80,
                    "page_deleted": 0,
                    "talk_page_id": 11,
                    "talk_revision": 100,
                    "talk_deleted": 0,
                    "membership_project": "电子游戏",
                    "pa_class": "优良",
                    "pa_importance": "高",
                }
            ],
            schema=MEMBER_SCHEMA,
        ),
        pl.DataFrame(
            [{"page_id": 11, "name": "推薦的新條目"}],
            schema=CATEGORY_SCHEMA,
        ),
    )


class DykMilestoneTests(TestCase):
    """Share durable report facts and new inputs."""

    def setUp(self) -> None:
        """Prepare isolated durable paths and existing site metadata."""
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "milestones.parquet"
        redirect = patch.object(dyk_milestones, "MILESTONES_PATH", self.path)
        redirect.start()
        self.addCleanup(redirect.stop)
        self.site = _OfflineSite("zh", "wikipedia")
        self.pages = pl.DataFrame({
            "page_id": [1],
            "talk_page_id": [11],
            "title": ["Example"],
            "talk_revision": [100],
        })

    def retain(
        self,
        text: str = _TEXT,
        *,
        revision: int = 100,
        persist: bool = True,
    ) -> pl.DataFrame:
        """Parse a snapshot and optionally retain its evidence.

        Returns:
            Durable records or isolated preview facts.
        """
        return dyk_milestones.retain_snapshots(
            self.site,
            self.pages,
            [TalkPage(11, revision, text)],
            _ALIASES,
            persist=persist,
        )

    def test_fresh_inputs_and_credits_are_retained(self) -> None:
        """Retain dates, rich questions, and separate account roles."""
        records = self.retain()
        assert records["question"].to_list() == [
            "'''[[Example|Which game]]'''?",
        ]
        assert records["nominator"].to_list() == ["Voter"]
        assert records["contributors"].to_list() == [["Writer"]]
        prepared = dyk_milestones.dated_pages(records, self.pages)
        assert prepared["dyk_dates"].to_list() == [[date(2024, 1, 5)]]
        assert prepared.columns == ["talk_page_id", "dyk_dates"]

    def test_refresh_reuses_persistent_evidence_after_cache_clear(
        self,
    ) -> None:
        """Use SQL time and durable results over adjacent cycles."""
        cycle = dt.datetime(2026, 11, 21, 13, 15, tzinfo=dt.UTC)
        observed = cycle + dt.timedelta(seconds=7)
        root = Path(self.directory.name)
        original = "\n".join(
            managed_region(name, "old")
            for name in ("dyk", "dykn", "dyk-chart-x", "dyk-chart-y")
        )
        with (
            chdir(root),
            patch.object(
                project_base, "observed_at", return_value=observed
            ) as clock,
            patch.object(
                project_base, "read", return_value=_base(observed)
            ) as read,
            patch.object(
                job,
                "read_destination",
                return_value=Destination(original, 44, observed),
            ) as target,
            patch.object(
                dyks,
                "template_aliases",
                side_effect=lambda _site, title: (title,),
            ),
            patch.object(
                dyks,
                "read_talk_pages",
                return_value=[TalkPage(11, 100, _TEXT)],
            ) as download,
            patch.object(
                dyks, "current_title_revisions", return_value={}
            ) as board_lookup,
            patch.object(
                Replica, "query", side_effect=AssertionError("extra SQL")
            ) as query,
        ):
            with project_cycle(now=cycle):
                value = job.fetch(
                    self.site, observed + dt.timedelta(minutes=2), cycle=cycle
                )
            save_inputs(root, "dyks", cycle, value)
            _, _, first = load_inputs(root, "dyks", cycle)
            text = update_text(original, first)
            assert "2026-11-21 13:15:07 UTC" in text
            assert "Example" in text
            title = TASK_DEFINITIONS["dyks"].pages["report"]
            ReportStore().write(
                report_key("dyk", "zhwiki", title),
                first.result,
                text,
                run_id="a" * 32,
                started_at=observed,
                target={"site": "zhwiki", "title": title},
            )
            clear_runtime_cache()
            cycle += dt.timedelta(minutes=15)
            later = observed + dt.timedelta(minutes=15)
            clock.return_value = later
            read.return_value = _base(later)
            target.return_value = Destination(text, 45, observed)
            with (
                project_cycle(now=cycle),
                patch.object(
                    dyks,
                    "region_content",
                    side_effect=AssertionError("extra parse"),
                ),
                patch.object(
                    dyks,
                    "build_statistics",
                    side_effect=AssertionError("extra calculation"),
                ),
            ):
                _, _, second = job.fetch(
                    self.site, later + dt.timedelta(minutes=1), cycle=cycle
                )
        assert second.content_unchanged
        assert second.result.provenance["observed_at"] == later.isoformat()
        download.assert_called_once_with(self.site, [11])
        board_lookup.assert_called_once_with(
            self.site, [dyks._NOMINATION_BOARD]
        )
        query.assert_not_called()

    def test_preview_keeps_production_bytes_unchanged(self) -> None:
        """Keep preview facts without advancing durable evidence."""
        self.retain()
        before = self.path.read_bytes()
        preview = self.retain(
            _TEXT.replace("2024-01-05", "2025-01-05").replace(
                "1704067200",
                "1735689600",
            ),
            revision=101,
            persist=False,
        )
        assert self.path.read_bytes() == before
        assert set(preview["date"].to_list()) == {
            date(2024, 1, 5),
            date(2025, 1, 5),
        }

    def test_missing_fresh_credits_preserve_saved_evidence(self) -> None:
        """New revisions cannot erase verified questions."""
        self.retain()
        records = self.retain("{{DYKtalk|date=2024-01-05}}", revision=101)
        assert records["nominator"].to_list() == ["Voter"]
        assert records["question"].to_list() == [
            "'''[[Example|Which game]]'''?",
        ]

    def test_matching_durable_revision_skips_talk_download(self) -> None:
        """Reuse current milestone facts across consumers."""
        self.retain()
        with (
            patch.object(
                dyks,
                "template_aliases",
                side_effect=lambda _site, title: (title,),
            ),
            patch.object(dyks, "read_talk_pages") as read,
        ):
            result, checked = dyks._dated_pages(self.site, self.pages)
        read.assert_not_called()
        assert checked["has_events"].to_list() == [True]
        assert result["dyk_dates"].to_list() == [[date(2024, 1, 5)]]
        assert dyk_milestones.load()["nominator"].to_list() == ["Voter"]

    def test_changed_talk_preserves_earlier_appearance(self) -> None:
        """Refresh one head while preserving earlier appearances."""
        self.retain()
        fresh_text = _TEXT.replace("2024-01-05", "2025-01-05").replace(
            "1704067200",
            "1735689600",
        )
        updated = self.pages.with_columns(
            pl.lit(102, pl.Int64).alias("talk_revision")
        )
        with (
            patch.object(
                dyks,
                "template_aliases",
                side_effect=lambda _site, title: (title,),
            ),
            patch.object(
                dyks,
                "read_talk_pages",
                return_value=[TalkPage(11, 102, fresh_text)],
            ) as read,
        ):
            result, checked = dyks._dated_pages(self.site, updated)
            read.reset_mock()
            repeated, _ = dyks._dated_pages(self.site, updated, checked)
            read.assert_not_called()
            assert repeated.equals(result)
        assert result["dyk_dates"].to_list() == [
            [date(2024, 1, 5), date(2025, 1, 5)],
        ]
        assert dyk_milestones.load().filter(
            pl.col("date") == date(2025, 1, 5),
        )["revision_id"].to_list() == [102]

    def test_rejects_mismatched_or_unavailable_source(self) -> None:
        """Reject mixed generations after a source change."""
        with (
            patch.object(
                dyks,
                "template_aliases",
                side_effect=lambda _site, title: (title,),
            ),
            patch.object(dyks, "read_talk_pages") as read,
        ):
            for invalid in (
                [],
                [TalkPage(11, 101, _TEXT)],
                [TalkPage(12, 100, _TEXT)],
            ):
                read.return_value = invalid
                with self.assertRaisesRegex(  # ruff: ignore[pytest-unittest-raises-assertion]
                    ValueError,
                    "Replica snapshot",
                ):
                    dyks._dated_pages(self.site, self.pages)
        assert not self.path.exists()

    def test_negative_observation_survives_until_parser_changes(self) -> None:
        """Avoid repeated reads of known empty talk revisions."""
        with (
            patch.object(
                dyks,
                "template_aliases",
                side_effect=lambda _site, title: (title,),
            ),
            patch.object(
                dyks,
                "read_talk_pages",
                return_value=[TalkPage(11, 100, "None")],
            ) as read,
        ):
            first, checked = dyks._dated_pages(self.site, self.pages)
            assert first.is_empty()
            assert checked["has_events"].to_list() == [False]
            read.reset_mock()
            _, unchanged = dyks._dated_pages(self.site, self.pages, checked)
            assert unchanged.equals(checked)
            read.assert_not_called()
            with patch.object(dyks, "_PARSER_VERSION", "changed"):
                _, refreshed = dyks._dated_pages(
                    self.site, self.pages, checked
                )
            read.assert_called_once_with(self.site, [11])
            assert not refreshed.equals(checked)
