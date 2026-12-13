"""Verify isolated workload accounting and error propagation."""

from __future__ import annotations

import datetime as dt
from unittest import TestCase
from unittest.mock import Mock

from runtime.observability.worker import measure_work
from shared.support.activity import activity_observer, report_activity


class WorkerCosts(TestCase):
    """Preserve source observability across nested execution scopes."""

    def test_workload_counter(self) -> None:
        """Count operations while keeping identities private."""
        observed = []
        with self.assertLogs("runtime.observability.worker") as logs:
            with measure_work("fetch", "sample", dt.datetime.now(dt.UTC)):
                report_activity("replica", "database_query")
                with activity_observer(lambda *args: observed.append(args)):
                    report_activity(
                        "mediawiki",
                        "revision_text",
                        wiki="enwiki",
                        target="Example title",
                        references=[("revision", 3), ("revision", 4)],
                    )
            with (
                self.assertRaises(TimeoutError),  # ruff: ignore[pytest-unittest-raises-assertion]
                measure_work("fetch", "sample", dt.datetime.now(dt.UTC)),
            ):
                Mock(side_effect=TimeoutError)()
        assert len(observed) == 1
        first, second = logs.output
        assert "Example title" not in first
        assert "'replica': 1" in first
        assert "'revision_ids': 2" in first
        assert "success=True" in first
        assert "success=False" in second
        assert "source_operations={}" in second
