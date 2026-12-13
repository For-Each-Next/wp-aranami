"""Measure a single isolated Toolforge workload and its source reads."""

from __future__ import annotations

import logging
import resource
import sys
from contextlib import contextmanager
from time import perf_counter
from typing import TYPE_CHECKING

from shared.support.activity import source_counts

if TYPE_CHECKING:
    import datetime as dt
    from collections.abc import Iterator

_LOG = logging.getLogger(__name__)


@contextmanager
def measure_work(
    phase: str,
    name: str,
    cycle: dt.datetime,
) -> Iterator[None]:
    """Log workload cost without retaining request bodies or SQL.

    Yields:
        An isolated source counter scope. Peak RSS covers this worker,
        including startup. CPU time includes completed child processes.
    """
    started = perf_counter()
    cpu = _cpu_seconds()
    succeeded = False
    with source_counts() as counts:
        try:
            yield
            succeeded = True
        finally:
            peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            _LOG.info(
                "%s %s cycle=%s success=%s elapsed=%.3fs cpu=%.3fs "
                "peak_rss_bytes=%d source_operations=%s",
                phase,
                name,
                cycle.isoformat(),
                succeeded,
                perf_counter() - started,
                _cpu_seconds() - cpu,
                peak if sys.platform == "darwin" else peak * 1024,
                dict(sorted(counts.items())),
            )


def _cpu_seconds() -> float:
    usage = resource.getrusage(resource.RUSAGE_SELF)
    children = resource.getrusage(resource.RUSAGE_CHILDREN)
    return (
        usage.ru_stime + usage.ru_utime + children.ru_utime + children.ru_stime
    )
