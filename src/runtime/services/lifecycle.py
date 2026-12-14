"""Own Toolforge clocks and bounded workers from a pinned generation."""

from __future__ import annotations

import datetime as dt
import logging
import os
import signal
import subprocess  # ruff: ignore[suspicious-subprocess-import] - Fixed local worker.
import sys
from contextlib import ExitStack, suppress
from pathlib import Path
from threading import Event
from time import monotonic
from typing import TYPE_CHECKING

from apscheduler.schedulers.background import BackgroundScheduler

from data.collection_leases import collection_lease
from data.runtime.logs import open_run_log
from shared.toolforge.state import ACTIVE_PATH, GROUPED_PATH

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import FrameType

_LOGGER = logging.getLogger(__name__)
_WORKER_DEADLINE = "ARANAMI_WORKER_MONOTONIC_DEADLINE"
_EXPECTED_VISIBILITY = "ARANAMI_WORKER_EXPECTED_VISIBILITY"
_SOURCE_CHECK_SECONDS = 5
_DRAIN_SECONDS = 15


def enabled(runtime: Path) -> bool:
    """Check the shared scheduler selection.

    Returns:
        Whether grouped services may admit new work.
    """
    return (runtime / ACTIVE_PATH).is_file() and (
        runtime / GROUPED_PATH
    ).is_file()


def worker_deadline() -> float | None:
    """Return the process supervisor's monotonic deadline if bounded."""
    deadline = os.environ.get(_WORKER_DEADLINE)
    return float(deadline) if deadline is not None else None


def expected_visibility() -> str | None:
    """Return the article visibility pinned for a recovery render."""
    return os.environ.get(_EXPECTED_VISIBILITY)


def run_worker(  # ruff: ignore[too-many-arguments] - The deadline and visibility guard are independent.
    phase: str,
    name: str,
    cycle: dt.datetime,
    seconds: float | None,
    *,
    stopped: Event | None = None,
    expected_epoch: tuple[int, ...] | None = None,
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
    environment = os.environ.copy()
    if expected_epoch is None:
        environment.pop(_EXPECTED_VISIBILITY, None)
    else:
        environment[_EXPECTED_VISIBILITY] = str(expected_epoch)
    deadline = None if seconds is None else monotonic() + seconds
    if deadline is None:
        environment.pop(_WORKER_DEADLINE, None)
    else:
        environment[_WORKER_DEADLINE] = str(deadline)
    with subprocess.Popen(  # ruff: ignore[subprocess-without-shell-equals-true]
        command,
        start_new_session=True,
        env=environment,
    ) as worker:
        try:
            result = _wait_worker(worker, deadline, stopped)
        except subprocess.TimeoutExpired:
            with suppress(ProcessLookupError):
                os.killpg(worker.pid, signal.SIGKILL)
            raise
        if result:
            raise subprocess.CalledProcessError(result, command)


def _wait_worker(
    worker: subprocess.Popen,
    deadline: float | None,
    stopped: Event | None,
) -> int:
    """Wait within the workload deadline and shutdown grace period.

    Returns:
        The child process exit status.

    Raises:
        subprocess.TimeoutExpired: The child exceeded either deadline.
    """
    if stopped is None:
        remaining = (
            None if deadline is None else max(0, deadline - monotonic())
        )
        return worker.wait(timeout=remaining)
    while not stopped.is_set():
        remaining = deadline - monotonic() if deadline is not None else None
        timeout = (
            _SOURCE_CHECK_SECONDS
            if remaining is None
            else min(
                _SOURCE_CHECK_SECONDS,
                max(0, remaining),
            )
        )
        try:
            return worker.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            if deadline is not None and monotonic() >= deadline:
                raise
    remaining = (
        deadline - monotonic() if deadline is not None else _DRAIN_SECONDS
    )
    return worker.wait(timeout=min(_DRAIN_SECONDS, max(0, remaining)))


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
