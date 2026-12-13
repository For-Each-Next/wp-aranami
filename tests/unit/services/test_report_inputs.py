"""Verify the typed handoff and analysis's saved-input entry point."""

# Keep exception assertions consistent with unittest.
# ruff: file-ignore[pytest-unittest-raises-assertion]

import datetime as dt
from contextlib import chdir
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

import polars as pl

from data.observations import PAGE_INPUT_SCHEMA
from data.pageview_types import PageviewData, RankingData
from data.reports import ReportResult, ReportStore
from data.revision_invalidations import notify, restriction_identity
from data.runtime.completion import new_pages_identity, record_completion
from data.runtime.report_inputs import load_inputs, save_inputs
from runtime.reporting import new_pages
from runtime.services import workloads

_HOUR = dt.datetime(2026, 11, 21, 19, tzinfo=dt.UTC)


class TestReportInputs(TestCase):
    """Exercise Parquet transfers without external source clients."""

    @staticmethod
    def test_ranking_round_trip() -> None:
        """Preserve nullable typed rows, dates, and metadata."""
        rows = pl.DataFrame({"page_id": [5, 6], "count": [10, None]})
        prepared = PageviewData(
            _HOUR.date(),
            (RankingData("project", "daily", rows, None, None, 2, 10),),
            ReportResult(
                "pageviews",
                {"rankings": rows},
                metadata={"through": _HOUR.date(), "at": _HOUR},
            ),
        )
        with TemporaryDirectory() as directory:
            root = Path(directory)
            save_inputs(root, "pageviews", _HOUR, prepared)
            read = load_inputs(root, "pageviews", _HOUR)
        assert read.data_date == prepared.data_date
        assert read.rankings[0].rows.equals(rows)
        assert read.result.metadata == prepared.result.metadata
        assert read.result.tables["rankings"].equals(rows)
        assert read.result.tables["rankings"] is read.rankings[0].rows

    def test_quarter_retry_order_and_recovery(self) -> None:
        """Replace retried inputs while rejecting stale collectors."""
        cycle = _HOUR + dt.timedelta(minutes=15)
        following = cycle + dt.timedelta(minutes=15)
        with TemporaryDirectory() as directory:
            root = Path(directory)
            save_inputs(root, "dyks", cycle, ("first", 42))
            save_inputs(root, "dyks", cycle, ("second", 43))
            with self.assertRaisesRegex(RuntimeError, "Superseded"):
                save_inputs(root, "dyks", _HOUR, ("older", 41))
            assert load_inputs(root, "dyks", cycle) == ("second", 43)
            cache = ReportStore(
                root / "cache" / ".toolforge-inputs",
                keep_previous=False,
            )
            selection = cache.selection_path("inputs/zhwiki/dyks")
            selection.write_bytes(b"broken")
            with self.assertLogs("data.reports", level="WARNING"):
                save_inputs(root, "dyks", following, ("next", 44))
            assert load_inputs(root, "dyks", following) == ("next", 44)
            with self.assertRaisesRegex(FileNotFoundError, "Missing dyks"):
                load_inputs(root, "dyks", cycle)

    def test_visibility_change_rejects_cached_and_inflight_proposals(
        self,
    ) -> None:
        """Refresh the source before using restricted observations."""
        with TemporaryDirectory() as directory:
            root = Path(directory)
            epoch = restriction_identity(root)
            save_inputs(root, "dyks", _HOUR, "initial", epoch=epoch)
            notify(root)
            with self.assertRaisesRegex(FileNotFoundError, "Missing dyks"):
                load_inputs(root, "dyks", _HOUR)
            with self.assertRaisesRegex(RuntimeError, "visibility changed"):
                save_inputs(root, "dyks", _HOUR, "pending", epoch=epoch)
            save_inputs(root, "dyks", _HOUR, "reconciled")
            assert load_inputs(root, "dyks", _HOUR) == "reconciled"

    def test_completed_report_needs_no_source_calls(self) -> None:
        """Honor a confirmed deferral until the readiness boundary."""
        observed = _HOUR + dt.timedelta(minutes=12)
        boundary = dt.datetime(2026, 11, 22, tzinfo=dt.UTC)
        with (
            TemporaryDirectory() as directory,
            chdir(directory),
            mock.patch.object(
                workloads, "_utc_now", return_value=observed
            ) as clock,
            mock.patch.object(workloads.pywikibot, "Site") as site,
            mock.patch.object(new_pages, "read_pages") as source,
            mock.patch.object(new_pages, "run") as report,
        ):
            runtime = Path(directory)
            assert (
                record_completion(
                    new_pages_identity(),
                    routine="new_pages",
                    through=dt.date(2026, 11, 20),
                    now=observed,
                    confirmed_save=True,
                    dry=False,
                )
                == boundary
            )
            deferral = new_pages.fetch(mock.Mock(), observed)
            assert deferral == boundary
            save_inputs(
                runtime,
                "new_pages",
                _HOUR,
                (deferral, [], pl.DataFrame(schema=PAGE_INPUT_SCHEMA)),
            )
            workloads.run_workload("analyze", "new_pages", _HOUR)
            clock.return_value = boundary
            with self.assertRaisesRegex(
                RuntimeError,
                "newer eligible report",
            ):
                workloads.run_workload("analyze", "new_pages", _HOUR)
        site.assert_not_called()
        source.assert_not_called()
        report.assert_not_called()
