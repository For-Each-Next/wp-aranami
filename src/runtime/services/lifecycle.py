"""Own Toolforge clocks and bounded workers from a pinned generation."""

from __future__ import annotations

import datetime as dt
import logging
import os
import signal
import subprocess  # ruff: ignore[suspicious-subprocess-import] - Fixed local worker.
import sys
from contextlib import ExitStack
from pathlib import Path
from threading import Event
from typing import TYPE_CHECKING

from apscheduler.schedulers.background import BackgroundScheduler

from data.collection_leases import collection_lease
from data.runtime.logs import open_run_log
from shared.toolforge.state import ACTIVE_PATH, GROUPED_PATH

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import FrameType

_LOGGER = logging.getLogger(__name__)
_SOURCE_CHECK_SECONDS = 5


def enabled(runtime: Path) -> bool:
    """Check the shared scheduler selection.

    Returns:
        Whether grouped services may admit new work.
    """
    return (runtime / ACTIVE_PATH).is_file() and (
        runtime / GROUPED_PATH
    ).is_file()


def run_worker(
    phase: str,
    name: str,
    cycle: dt.datetime,
    seconds: float | None,
) -> None:
    """Run an isolated workload and reap its descendants.

    Raises:
        subprocess.CalledProcessError: The workload failed.
        subprocess.TimeoutExpired: The workload exceeded its deadline.
    """
    command = [
        sys.executable,
        "-B",
        "-m",
        "runtime.services",
        "--worker",
        phase,
        name,
        cycle.isoformat(),
    ]
    with subprocess.Popen(command, start_new_session=True) as worker:  # ruff: ignore[subprocess-without-shell-equals-true]
        try:
            result = worker.wait(timeout=seconds)
        except subprocess.TimeoutExpired:
            os.killpg(worker.pid, signal.SIGKILL)
            raise
        if result:
            raise subprocess.CalledProcessError(result, command)


def _wait_for_stop(runtime: Path, stopped: Event) -> None:
    """Wait for a signal or a new source generation."""
    selected = runtime / "app"
    if not selected.is_symlink():
        stopped.wait()
        return
    source = Path(__file__).resolve().parents[3]
    while not stopped.wait(_SOURCE_CHECK_SECONDS):
        if selected.is_dir() and selected.resolve() != source:
            _LOGGER.info("A new Aranami source is selected. Draining updates.")
            return


def run_clock(
    name: str,
    schedule: Callable[[BackgroundScheduler, dt.datetime, Event], None],
) -> None:
    """Own a UTC scheduler and drain its active workers on exit.

    Args:
        name: Toolforge service identity.
        schedule: Register callbacks with the start time and stop event.

    Raises:
        RuntimeError: Another instance owns the clock in this runtime.
    """
    runtime = Path.cwd()
    with (
        open_run_log(),
        collection_lease(runtime, f"{name}-service") as acquired,
        ExitStack() as resources,
    ):
        if not acquired:
            message = f"Another Aranami {name} already owns its UTC clock."
            raise RuntimeError(message)
        started = dt.datetime.now(dt.UTC)
        stopped = Event()

        def stop(_signum: int, _frame: FrameType | None) -> None:
            """Ask the main thread to drain the scheduler."""
            stopped.set()

        for kind in (signal.SIGINT, signal.SIGTERM):
            old_handler = signal.signal(kind, stop)
            resources.callback(signal.signal, kind, old_handler)
        scheduler = BackgroundScheduler(timezone=dt.UTC)
        schedule(scheduler, started, stopped)
        scheduler.start()
        _LOGGER.info("Aranami %s started its UTC clock.", name)
        try:
            _wait_for_stop(runtime, stopped)
        finally:
            stopped.set()
            scheduler.pause()
            scheduler.shutdown(wait=True)
            _LOGGER.info("Aranami %s finished its active updates.", name)
