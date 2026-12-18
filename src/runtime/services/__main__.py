"""Launch the Toolforge jobs or emit their definitions."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import socket
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from shared.toolforge.jobs import (
    HUB,
    JOB_NAME_ENV,
    MAINTENANCE,
    job_definitions,
    job_name,
    save_installed_schedules,
)
from shared.toolforge.state import article_data_cycle
lazy from data.project_revision_database import activate
lazy from runtime.backfills import prose_history, revision_migration
lazy from runtime.services import (
    hub,
    maintenance,
    workloads,
)

if TYPE_CHECKING:
    from collections.abc import Sequence


def _launcher_args(
    argv: Sequence[str] | None,
) -> argparse.Namespace:
    """Parse the arguments for launcher and worker invocations.

    Returns:
        The selected invocation's arguments.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "name",
        nargs="?",
        choices=(HUB, MAINTENANCE),
    )
    mode.add_argument("--manifest", action="store_true")
    mode.add_argument("--record-schedules", action="store_true")
    mode.add_argument(
        "--activate-project-revisions",
        metavar="PRIVATE_DATABASE",
        help="initialize and select the provisioned project revision database",
    )
    mode.add_argument(
        "--migrate-project-revisions",
        action="store_true",
        help="index the selected archive and start idle frame compaction",
    )
    mode.add_argument(
        "--remeasure-prose-history",
        action="store_true",
        help="start or resume an idle pass over archived article revisions",
    )
    mode.add_argument(
        "--prose-history-status",
        action="store_true",
        help="report the historical prose measurement checkpoint",
    )
    mode.add_argument(
        "--worker",
        nargs=3,
        metavar=("PHASE", "WORKLOAD", "CYCLE"),
        help=argparse.SUPPRESS,
    )
    maintenance_mode = parser.add_mutually_exclusive_group()
    maintenance_mode.add_argument(
        "--continuous",
        action="store_true",
        help="run data-maintenance on a continuous UTC clock",
    )
    maintenance_mode.add_argument(
        "--talk-backfill",
        type=dt.date.fromisoformat,
        metavar="YYYY-MM-DD",
        help="recover the talk revision inventory for a UTC capture date",
    )
    args = parser.parse_args(argv)
    if (args.continuous or args.talk_backfill is not None) and (
        args.name != MAINTENANCE
    ):
        parser.error(
            "--continuous and --talk-backfill require data-maintenance.",
        )
    if args.worker:
        phase, name, selected = args.worker
        try:
            cycle = dt.datetime.fromisoformat(selected)
        except ValueError:
            parser.error("Workers require a UTC cycle timestamp.")
        if (
            phase not in {"fetch", "analyze", "audit"}
            or cycle.utcoffset() != dt.timedelta(0)
            or cycle != article_data_cycle(cycle)
        ):
            parser.error("Workers require a known phase and UTC quarter.")
        args.worker = phase, name, cycle
    return args


def _capture_job_name(service: str | None) -> None:
    """Pass the matching Toolforge launcher identity to its workers."""
    if service is None or not os.environ.get("TOOL_DATA_DIR"):
        return
    name = job_name(service)
    pattern = rf"{re.escape(name)}-(?:[a-z0-9]{{8,10}}-)?[a-z0-9]{{5}}"
    if re.fullmatch(pattern, socket.gethostname()):
        os.environ[JOB_NAME_ENV] = name


def main(argv: Sequence[str] | None = None) -> None:
    """Launch the selected Toolforge job, worker or manifest command."""
    args = _launcher_args(argv)
    _capture_job_name(args.name)
    if args.manifest:
        tool = Path(
            os.environ.get("ARANAMI_TOOL_DIR", "/data/project/aranami"),
        )
        definitions = job_definitions(tool)
        print(json.dumps(definitions, indent=2))  # ruff: ignore[print]
    elif args.record_schedules:
        save_installed_schedules(Path.cwd(), json.load(sys.stdin))
    elif args.activate_project_revisions:
        activate(Path.cwd(), args.activate_project_revisions)
    elif args.migrate_project_revisions:
        result = revision_migration.start(Path.cwd())
        print(json.dumps(result, indent=2))  # ruff: ignore[print]
    elif args.remeasure_prose_history or args.prose_history_status:
        action = (
            prose_history.start
            if args.remeasure_prose_history
            else prose_history.status
        )
        print(json.dumps(action(Path.cwd()), indent=2))  # ruff: ignore[print]
    elif args.worker:
        workloads.run_workload(*args.worker)
    elif args.name == MAINTENANCE:
        if args.continuous:
            maintenance.run_service()
        else:
            maintenance.run(talk_backfill=args.talk_backfill)
    elif args.name == HUB:
        hub.run()


if __name__ == "__main__":
    main()
