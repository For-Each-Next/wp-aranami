"""Verify task execution times and independent publication evidence."""

from __future__ import annotations

import datetime as dt
import unittest

from status_fixtures import status_snapshot

from shared.config import routine_configuration
from webservice.pages import render_live_update, render_monitor
from webservice.presentation import Interface
from webservice.status_view import report_detail_context


class RoutineUpdateTimeTests(unittest.TestCase):
    """Keep current attempts separate from confirmed saves."""

    def setUp(self) -> None:
        """Provide saved execution and publication facts."""
        self.status = status_snapshot()
        self.now = dt.datetime(2026, 10, 18, 12, 0, 30, tzinfo=dt.UTC)
        self.run = self.status["executions"]["0" * 32]
        self.publication = self.status["publications"]["target"]

    def _context(self) -> dict:
        """Prepare the active report detail view for the fixed clock.

        Returns:
            The Pageviews run and its publication details.
        """
        context = report_detail_context(
            Interface("en"),
            self.status,
            routine_configuration()["routines"],
            self.now,
            report="pageviews",
            run_id=None,
        )
        assert context is not None
        return context

    def test_execution_stages_cannot_replace_publication_facts(self) -> None:
        """Keep missing publication evidence explicitly unknown."""
        self.publication.update(
            last_confirmed_save_at=None,
            outcome="unconfirmed",
        )
        self.run["stages"].append({
            "time": "2026-10-18T12:00:00Z",
            "kind": "saved",
            "title": "Another target",
        })
        assert not self._context()["publications"][0]["saved"]["known"]

    def test_running_clock_requires_a_current_owner(self) -> None:
        """Advance timers only for a freshly observed process."""
        self.run.update(
            outcome="running",
            finished_at=None,
            duration_seconds=None,
        )
        row = self._context()["event"]
        assert row["timer_start"] == "2026-10-18T11:59:47Z"
        assert row["duration"] == "43 sec…"
        self.status["services"]["scheduler"]["freshness"] = "stale"
        row = self._context()["event"]
        assert row["timer_start"] is None
        assert row["duration"] == "—"

    def test_unrelated_service_cannot_keep_execution_timer_alive(self) -> None:
        """Reject unrelated process evidence for an execution timer."""
        self.run.update(
            outcome="running",
            duration_seconds=None,
            boot_id="f" * 32,
        )
        assert self._context()["event"]["timer_start"] is None

    def test_page_and_live_results_reference_the_same_execution(self) -> None:
        """Link both views to the same retained execution."""
        target = "report-details-pageviews"
        self.status["as_of"] = self.now.isoformat()
        for output in (
            render_monitor(self.status, "en", now=self.now),
            render_live_update(self.status, {}, "en")["html"],
        ):
            assert output.count(f'id="{target}"') == 1
            assert 'href="/monitor/?report=pageviews&amp;lang=en"' in output
            assert '<ul class="job-stages">' not in output
        details = render_monitor(
            self.status,
            "en",
            now=self.now,
            report="pageviews",
        )
        assert '<ul class="job-stages">' in details


if __name__ == "__main__":
    unittest.main()
