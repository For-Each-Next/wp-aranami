"""Join saved status with independent execution and dataset evidence."""

from __future__ import annotations

from typing import TYPE_CHECKING

from data.runtime.dataset_updates import planned_updates, read_updates
from data.runtime.status import read_execution_jobs, read_status

if TYPE_CHECKING:
    from pathlib import Path

    from data.runtime.status import StatusReadCache


def read_live_status(
    runtime: Path,
    *,
    cache: StatusReadCache | None = None,
) -> dict:
    """Read complete status for consumers of saved dataset progress.

    Args:
        runtime: Runtime home containing the independent observations.
        cache: Optional cache for the saved status generation.

    Returns:
        Status with saved execution ownership and dataset evidence.
    """
    status = read_status(runtime, cache=cache)
    executions = status["executions"]
    if executions and (jobs := read_execution_jobs(runtime)):
        status["executions"] = {
            run_id: {**row, "job_name": jobs[run_id]}
            if run_id in jobs
            else row
            for run_id, row in executions.items()
        }
    updates = read_updates(runtime.absolute())
    updates["planned"] = planned_updates(runtime.absolute(), status)
    return {**status, "dataset_updates": updates}
