"""Define Toolforge services and expose their installed schedules."""

from __future__ import annotations

import datetime as dt
import re
from shlex import quote
from typing import TYPE_CHECKING

from shared.config import (
    ARTICLE_REFRESH_MINUTES,
    COLLECTION_DEFINITIONS,
    REFRESH_MINUTE,
    TASK_DEFINITIONS,
)
from shared.support.files import atomic_json, read_json_object
from shared.toolforge.state import (
    ACTIVE_PATH,
    GROUPED_PATH,
    REFRESH_ACTIVE,
    SCHEDULES_PATH,
    article_data_cycle,
    article_data_deadline,
    completed,
    hour,
    midnight,
    pageviews_completed_until,
)

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

JOB_DEFINITIONS = COLLECTION_DEFINITIONS | TASK_DEFINITIONS
JOB_NAME_ENV = "ARANAMI_TOOLFORGE_JOB_NAME"
PROJECT_SNAPSHOT = "project-data"
PROJECT_REFRESH = "project-refresh"
PAGE_CACHE = "page-cache"
DATA_FETCH = "data-fetch"
REPORT_UPDATE = "report-update"
PAGEVIEWS = "pageviews"
RETRY_CRON = "0 * * * *"
HUB = "hub"
WEB = "web"
WEBSERVICE = "webservice"
WEBSERVICE_PORT = 8080
ARTICLE_STATISTICS = "article-statistics"
PROJECT_REVISIONS = "project-revisions"
ARTICLE_ASSESSMENT_HISTORY = "article-assessment-history"
ARTICLE_DATA = "article-data"
ARTICLE_HISTORY = "article-history-refresh"
ARTICLE_METADATA = "article-metadata"
MAINTENANCE = "data-maintenance"
WEBSITE_FETCH = "website-fetch"
WEBSITE_PAGEVIEWS = "website-pageviews"
WEBSITE_BADGES = "website-badges"
TALK_REVISIONS = "talk-revisions"
WEB_QUERY = "web-query"
FETCH_WORKLOADS = (
    WEBSITE_FETCH,
    "newsletter-history",
    WEBSITE_PAGEVIEWS,
    WEBSITE_BADGES,
)
REPORT_WORKLOADS = (
    "dyks",
    "newsletter-daily",
    "website",
    "assessment_log",
    "assessment_lists",
    "enwp_key_articles",
    "new_pages",
    "pexbot",
)
ARTICLE_WORKLOADS = (
    "quality-analysis",
    "quality-authorship",
)
_PLANNED = frozenset({
    *FETCH_WORKLOADS,
    *REPORT_WORKLOADS,
    ARTICLE_DATA,
    PROJECT_REFRESH,
    PROJECT_SNAPSHOT,
    WEB_QUERY,
    PAGE_CACHE,
})
REFRESH_CRON = f"{REFRESH_MINUTE} * * * *"
WORKLOAD_SERVICES = {
    **dict.fromkeys(
        (
            *JOB_DEFINITIONS,
            *FETCH_WORKLOADS,
            *(
                f"fetch-{name}"
                for name in (*TASK_DEFINITIONS, "newsletter-daily")
            ),
            TALK_REVISIONS,
            ARTICLE_DATA,
            ARTICLE_METADATA,
            "article-statistics-output",
        ),
        HUB,
    ),
    ARTICLE_STATISTICS: MAINTENANCE,
    PROJECT_REVISIONS: MAINTENANCE,
    ARTICLE_ASSESSMENT_HISTORY: MAINTENANCE,
}
_IMAGE = "python3.13"
_SCHEDULE_BYTES = 16 * 1024
_KIB = 1024
_MEMORY_UNITS = {"": 1, "Ki": _KIB, "Mi": _KIB**2, "Gi": _KIB**3}
_MEMORY_LIMIT = re.compile(r"([0-9]{1,12})(Ki|Mi|Gi)?")
_CPU_LIMIT = re.compile(r"([0-9]{1,9}(?:\.[0-9]{1,9})?)(m)?")
WEB_MEMORY = 256
WEB_CPU = 3000
WEBSERVICE_MEMORY = 2048
WEBSERVICE_CPU = 3000
HUB_MEMORY = 4096
HUB_CPU = 3000
MAINTENANCE_MEMORY = 1280
MAINTENANCE_CPU = 3000
CONTINUOUS_SERVICES = (WEB, WEBSERVICE, HUB, MAINTENANCE)


def daily_work(name: str) -> bool:
    """Return whether a workload uses a midnight confirmation."""
    definition = JOB_DEFINITIONS.get(name)
    return definition is not None and definition.hour == "0"


def every_refresh(name: str) -> bool:
    """Return whether the workload is eligible on each quarter hour."""
    definition = JOB_DEFINITIONS.get(name)
    return (
        name == PROJECT_SNAPSHOT
        or definition is None
        or definition.minute == REFRESH_MINUTE
    )


def job_name(name: str) -> str:
    """Return the Toolforge name for a configured workload.

    Args:
        name: Report or collection identifier.

    Returns:
        A DNS-compatible job name with the tool prefix.
    """
    return f"aranami-{name.replace('_', '-')}"


def job_definitions(runtime: Path) -> list[dict[str, object]]:
    """Generate a Jobs Framework configuration for this tool.

    Args:
        runtime: Shared tool directory containing the selected source.

    Returns:
        Continuous Toolforge jobs.
    """
    scripts = runtime / "app/scripts/toolforge"
    shared = {"mount": "all", "no-filelog": True}

    def launcher(name: str, *arguments: str) -> dict[str, object]:
        """Use the pinned entry point for a background job.

        Returns:
            Shared job parameters and its command.
        """
        command = " ".join(
            map(quote, (str(scripts / "run-job.sh"), name, *arguments)),
        )
        return {
            **shared,
            "image": _IMAGE,
            "name": job_name(name),
            "command": f"exec sh {command}",
        }

    return [
        {
            **shared,
            "image": "node22",
            "name": job_name(WEB),
            "command": f"exec sh {quote(str(scripts / 'run-frontend.sh'))}",
            "continuous": True,
            "port": 8000,
            "publish": "/",
            "health-check-http": "/healthz",
            "mem": f"{WEB_MEMORY}Mi",
            "cpu": WEB_CPU / 1000,
        },
        {
            **launcher(HUB),
            "continuous": True,
            "mem": f"{HUB_MEMORY}Mi",
            "cpu": HUB_CPU / 1000,
        },
        {
            **shared,
            "image": _IMAGE,
            "name": job_name(WEBSERVICE),
            "command": (
                f"exec sh {quote(str(scripts / 'run-web.sh'))} --webservice"
            ),
            "continuous": True,
            "port": WEBSERVICE_PORT,
            "health-check-http": "/healthz",
            "mem": f"{WEBSERVICE_MEMORY}Mi",
            "cpu": WEBSERVICE_CPU / 1000,
        },
        {
            **launcher(MAINTENANCE, "--continuous"),
            "continuous": True,
            "mem": f"{MAINTENANCE_MEMORY}Mi",
            "cpu": MAINTENANCE_CPU / 1000,
        },
    ]


def _container_limits(template: dict) -> dict[str, int | float | None]:
    """Read the ordinary Toolforge quantities from the job container.

    Returns:
        Observed limits in bytes and CPU cores.
    """
    resources = next(
        (
            container.get("resources", {}).get("limits", {})
            for container in template.get("spec", {}).get("containers", [])
            if container.get("name") == "job"
        ),
        {},
    )
    memory = _MEMORY_LIMIT.fullmatch(str(resources.get("memory", "")))
    cpu = _CPU_LIMIT.fullmatch(str(resources.get("cpu", "")))
    return {
        "memory_limit_bytes": int(memory[1]) * _MEMORY_UNITS[memory[2] or ""]
        if memory
        else None,
        "cpu_limit": float(cpu[1]) / (1000 if cpu[2] else 1) if cpu else None,
    }


def save_installed_schedules(runtime: Path, installed: dict) -> None:
    """Record observed Toolforge service limits and suspension state.

    Args:
        runtime: Shared tool directory.
        installed: Kubernetes resource list from the tool maintainer.

    Raises:
        TypeError: The input is not a Kubernetes resource list.
        ValueError: An installed service has invalid or duplicate data.
    """
    if not isinstance(installed, dict) or not isinstance(
        installed.get("items"), list
    ):
        message = "Expected a Kubernetes job resource list."
        raise TypeError(message)
    jobs = {}
    known = {job_name(name) for name in CONTINUOUS_SERVICES}
    for item in installed["items"]:
        name = item["metadata"]["name"]
        if name not in known or item.get("kind") != "Deployment":
            continue
        spec = item["spec"]
        replicas = spec.get("replicas", 1)
        if name in jobs or type(replicas) is not int or replicas < 0:
            message = "Invalid installed Toolforge service."
            raise ValueError(message)
        jobs[name] = {
            "cron": None,
            "zone": "Etc/UTC",
            "suspended": replicas == 0,
            **_container_limits(spec.get("template", {})),
        }
    atomic_json(
        runtime / SCHEDULES_PATH,
        {"schema": 1, "jobs": jobs},
        max_bytes=_SCHEDULE_BYTES,
    )


def _read_installed_jobs(runtime: Path) -> dict:
    """Read saved definitions, treating an unavailable file as unknown.

    Returns:
        Observed Toolforge job definitions keyed by platform name.
    """
    try:
        saved = read_json_object(runtime / SCHEDULES_PATH, _SCHEDULE_BYTES)
        jobs = saved["jobs"]
    except OSError, ValueError, KeyError, RecursionError:
        return {}
    return jobs if saved.get("schema") == 1 and isinstance(jobs, dict) else {}


def _checkpoint(runtime: Path, name: str, cycle: dt.datetime) -> bool:
    """Return whether the workload receipt covers this cycle."""
    receipt = (
        f"fetch-{name}"
        if name in {*FETCH_WORKLOADS, ARTICLE_DATA, PROJECT_REFRESH, WEB_QUERY}
        else name
    )
    return completed(
        runtime, receipt, midnight(cycle) if daily_work(name) else cycle
    )


def _launch(
    name: str,
    now: dt.datetime,
    *,
    confirmed: bool,
    not_before: dt.datetime | None,
) -> tuple[str, dt.datetime]:
    """Calculate the next live refresh or eligible daily retry.

    Returns:
        Projected cron expression and earliest UTC launch.
    """
    cycle = article_data_cycle(now)
    if confirmed and daily_work(name):
        return "0 0 * * *", midnight(cycle) + dt.timedelta(days=1)
    if name in ARTICLE_WORKLOADS:
        check = cycle + dt.timedelta(minutes=2)
        if check <= now:
            check += dt.timedelta(minutes=ARTICLE_REFRESH_MINUTES)
        return f"{JOB_DEFINITIONS[name].minute} * * * *", check
    if every_refresh(name):
        return REFRESH_CRON, cycle + dt.timedelta(
            minutes=ARTICLE_REFRESH_MINUTES
        )
    retry = hour(cycle) + dt.timedelta(hours=1)
    return RETRY_CRON, max(retry, not_before or retry)


def installed_schedules(
    runtime: Path,
    now: dt.datetime,
    *,
    new_pages_until: dt.datetime | None = None,
) -> dict[str, object]:
    """Project eligible work from the hub clock and saved receipts.

    Args:
        runtime: Directory containing schedules and workload receipts.
        now: Aware time for determining which work is eligible.
        new_pages_until: Next UTC trigger after confirmed coverage.

    Returns:
        Service and task schedules while the hub is enabled.
    """
    try:
        active_since = dt.datetime.fromtimestamp(
            (runtime / ACTIVE_PATH).stat().st_mtime, dt.UTC
        )
    except FileNotFoundError:
        return {}
    if not (runtime / GROUPED_PATH).is_file():
        return {}
    now = now.astimezone(dt.UTC)
    cycle = article_data_cycle(now)
    jobs = _read_installed_jobs(runtime)
    running = now < article_data_deadline(cycle) and completed(
        runtime, REFRESH_ACTIVE, cycle
    )
    not_before = {
        "new_pages": new_pages_until,
        PAGEVIEWS: pageviews_completed_until(runtime, now),
    }

    def schedules(names: Iterable[str], *, workloads: bool = False) -> dict:
        """Build projections for configured jobs with an active owner.

        Returns:
            One record per observed service or workload.
        """
        result = {}
        for name in names:
            owner = WORKLOAD_SERVICES[name] if workloads else name
            identifier = job_name(owner)
            job = jobs.get(identifier)
            if (
                not isinstance(job, dict)
                or job.get("cron") is not None
                or not isinstance(job.get("zone"), str)
                or job["zone"] not in {"UTC", "Etc/UTC"}
                or not isinstance(job.get("suspended"), bool)
            ):
                continue
            cron = launch = None
            queued = False
            if workloads:
                confirmed = (running or daily_work(name)) and _checkpoint(
                    runtime, name, cycle
                )
                cron, launch = _launch(
                    name,
                    now,
                    confirmed=confirmed,
                    not_before=not_before.get(name),
                )
                queued = (
                    running
                    and name in _PLANNED
                    and not confirmed
                    and (cycle.minute == 0 or every_refresh(name))
                    and not_before.get(name) is None
                )
            paused = job["suspended"]
            result[name] = {
                "job_name": identifier,
                "state": "paused"
                if paused
                else ("scheduled" if workloads else "continuous"),
                "next_run_at": launch.isoformat()
                if launch and not paused
                else None,
                "cron": cron,
                "zone": job["zone"],
                "memory_limit_bytes": job.get("memory_limit_bytes")
                if type(job.get("memory_limit_bytes")) is int
                else None,
                "cpu_limit": job.get("cpu_limit")
                if type(job.get("cpu_limit")) in {int, float}
                else None,
            }
            if queued and not paused:
                result[name]["queued_since"] = cycle.isoformat()
        return result

    return {
        "active_since": active_since.isoformat(),
        "collections": schedules(
            (
                *COLLECTION_DEFINITIONS,
                WEBSITE_FETCH,
                TALK_REVISIONS,
                ARTICLE_METADATA,
                ARTICLE_DATA,
            ),
            workloads=True,
        ),
        "routines": schedules(TASK_DEFINITIONS, workloads=True),
        "services": schedules(CONTINUOUS_SERVICES),
    }
