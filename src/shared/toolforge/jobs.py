"""Define Toolforge services and expose their installed schedules."""

from __future__ import annotations

import datetime as dt
import re
from shlex import quote
from typing import TYPE_CHECKING

from shared.config import (
    ARTICLE_REFRESH_MINUTES,
    COLLECTION_DEFINITIONS,
    TASK_DEFINITIONS,
)
from shared.support.files import atomic_json, read_json_object
from shared.toolforge.state import (
    ACTIVE_PATH,
    GROUPED_PATH,
    HOURLY_ACTIVE,
    SCHEDULES_PATH,
    article_data_cycle,
    completed,
    hour,
    midnight,
    pageviews_completed_until,
)

if TYPE_CHECKING:
    from pathlib import Path

JOB_DEFINITIONS = COLLECTION_DEFINITIONS | TASK_DEFINITIONS
JOB_NAME_ENV = "ARANAMI_TOOLFORGE_JOB_NAME"
PROJECT_SNAPSHOT = "project-data"
PROJECT_HOURLY = "project-hourly"
DATA_FETCH = "data-fetch"
REPORT_UPDATE = "report-update"
PAGEVIEWS = "pageviews"
PAGEVIEWS_CHECK_CRON = "0 * * * *"
HUB = "hub"
WEB = "web"
WEBSERVICE = "webservice"
WEBSERVICE_PORT = 8080
QUERY_SERVER = "query-server"
ARTICLE_STATISTICS = "article-statistics"
PROJECT_REVISIONS = "project-revisions"
ARTICLE_ASSESSMENT_HISTORY = "article-assessment-history"
ARTICLE_DATA = "article-data"
ARTICLE_HISTORY = "article-history-refresh"
ARTICLE_METADATA = "article-metadata"
MAINTENANCE = "data-maintenance"
WEBSITE_FETCH = "website-fetch"
WEBSITE_PAGEVIEWS = "website-pageviews"
WEBSITE_REVIEWS = "website-reviews"
WEBSITE_BADGES = "website-badges"
TALK_REVISIONS = "talk-revisions"
WEB_QUERY = "web-query"
FETCH_WORKLOADS = (
    "newsletter-history",
    WEBSITE_FETCH,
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
ARTICLE_REFRESH_CRON = f"*/{ARTICLE_REFRESH_MINUTES} * * * *"
WORKLOAD_SERVICES = {
    PROJECT_SNAPSHOT: PROJECT_SNAPSHOT,
    PROJECT_HOURLY: DATA_FETCH,
    PAGEVIEWS: PAGEVIEWS,
    WEB_QUERY: WEB_QUERY,
    TALK_REVISIONS: HUB,
    ARTICLE_DATA: HUB,
    ARTICLE_METADATA: HUB,
    ARTICLE_STATISTICS: MAINTENANCE,
    PROJECT_REVISIONS: MAINTENANCE,
    ARTICLE_ASSESSMENT_HISTORY: MAINTENANCE,
    **dict.fromkeys(FETCH_WORKLOADS, DATA_FETCH),
    **dict.fromkeys(ARTICLE_WORKLOADS, DATA_FETCH),
    **dict.fromkeys(
        (f"fetch-{name}" for name in (*TASK_DEFINITIONS, "newsletter-daily")),
        DATA_FETCH,
    ),
    f"fetch-{PAGEVIEWS}": PAGEVIEWS,
    **dict.fromkeys(
        (*REPORT_WORKLOADS, "article-statistics-output"),
        REPORT_UPDATE,
    ),
}
_IMAGE = "python3.13"
_SCHEDULE_BYTES = 16 * 1024
_MAX_CRON_LENGTH = 120
_MAX_ZONE_LENGTH = 80
_KIB = 1024
_MEMORY_UNITS = {"": 1, "Ki": _KIB, "Mi": _KIB**2, "Gi": _KIB**3}
_MEMORY_LIMIT = re.compile(r"([0-9]{1,12})(Ki|Mi|Gi)?")
_CPU_LIMIT = re.compile(r"([0-9]{1,9}(?:\.[0-9]{1,9})?)(m)?")
_UTC_CRON = re.compile(
    r"([0-9]|[0-5][0-9]) (\*|[01]?[0-9]|2[0-3]) \* \* (\*|[0-6])",
)


WEB_MEMORY = 256
WEB_CPU = 3000
WEBSERVICE_MEMORY = 2048
WEBSERVICE_CPU = 3000
HUB_MEMORY = 4096
HUB_CPU = 3000
MAINTENANCE_MEMORY = 1280
MAINTENANCE_CPU = 3000
CONTINUOUS_SERVICES = dict.fromkeys((
    WEB,
    WEBSERVICE,
    HUB,
    QUERY_SERVER,
    MAINTENANCE,
))
# Phase deadlines in minutes, also used by the former job entry points.
LEGACY_SERVICES = {
    PROJECT_SNAPSHOT: 8,
    DATA_FETCH: 33,
    REPORT_UPDATE: 48,
    PAGEVIEWS: None,
    WEB_QUERY: 15,
}


def _next_launch(cron: str, now: dt.datetime) -> dt.datetime | None:
    """Calculate Aranami's next hourly or daily UTC launch.

    Returns:
        A UTC boundary, or none for other cron forms.
    """
    if cron == ARTICLE_REFRESH_CRON:
        next_start = article_data_cycle(now) + dt.timedelta(
            minutes=ARTICLE_REFRESH_MINUTES,
        )
        if next_start.hour == 0 and next_start.minute == 0:
            next_start += dt.timedelta(minutes=ARTICLE_REFRESH_MINUTES)
        return next_start
    match = _UTC_CRON.fullmatch(cron)
    if match is None:
        return None
    minute, hour_field, weekday = match.groups()
    launch = now.replace(minute=int(minute), second=0, microsecond=0)
    if hour_field == "*":
        return launch if launch > now else launch + dt.timedelta(hours=1)
    launch = launch.replace(hour=int(hour_field))
    if weekday != "*":
        days = (int(weekday) - (now.weekday() + 1) % 7) % 7
        return launch + dt.timedelta(days=days or (7 if launch <= now else 0))
    return launch if launch > now else launch + dt.timedelta(days=1)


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
    """Save the tool's actual CronJob schedules and continuous jobs.

    Args:
        runtime: Shared tool directory.
        installed: Kubernetes list obtained by the tool maintainer.

    Raises:
        TypeError: The input is not a Kubernetes list.
        ValueError: An installed job has invalid or duplicate metadata.
    """
    if not isinstance(installed, dict) or not isinstance(
        installed.get("items"),
        list,
    ):
        message = "Expected a Kubernetes job resource list."
        raise TypeError(message)
    known = {
        job_name(name)
        for name in (*JOB_DEFINITIONS, *LEGACY_SERVICES, MAINTENANCE)
    }
    jobs = {}
    continuous = {job_name(name) for name in CONTINUOUS_SERVICES}
    for item in installed["items"]:
        name = item["metadata"]["name"]
        spec = item["spec"]
        if name in continuous and item.get("kind") == "Deployment":
            cron = None
            zone = "Etc/UTC"
            suspended = spec.get("replicas", 1) == 0
            template = spec.get("template", {})
        elif name in known and item.get("kind", "CronJob") == "CronJob":
            cron = spec["schedule"]
            zone = spec.get("timeZone") or "Etc/UTC"
            suspended = spec.get("suspend", False)
            template = (
                spec.get("jobTemplate", {}).get("spec", {}).get("template", {})
            )
        else:
            continue
        if name in jobs:
            message = "Duplicate installed Toolforge schedule."
            raise ValueError(message)
        valid_cron = (
            isinstance(cron, str) and 0 < len(cron) <= _MAX_CRON_LENGTH
        ) or (cron is None and name in continuous)
        if (
            not valid_cron
            or not isinstance(zone, str)
            or not isinstance(suspended, bool)
            or not 0 < len(zone) <= _MAX_ZONE_LENGTH
        ):
            message = "Invalid installed Toolforge schedule."
            raise ValueError(message)
        jobs[name] = {
            "cron": " ".join(cron.split()) if cron is not None else None,
            "zone": zone,
            "suspended": suspended,
            **_container_limits(template),
        }
    atomic_json(
        runtime / SCHEDULES_PATH,
        {"schema": 1, "jobs": jobs},
        max_bytes=_SCHEDULE_BYTES,
    )


def _job_launch(
    now: dt.datetime,
    job: dict,
    *,
    not_before: dt.datetime | None,
) -> dt.datetime | None:
    """Read the next eligible launch of an installed UTC job.

    Returns:
        A useful UTC launch, or none when the job is suspended or its
        schedule is unsupported.
    """
    if job["suspended"] or job["zone"] not in {"UTC", "Etc/UTC"}:
        return None
    cron = job["cron"]
    if cron is None:
        return None
    if not_before is not None:
        now = max(now, not_before - dt.timedelta(microseconds=1))
    return _next_launch(cron, now)


def _read_installed_jobs(runtime: Path) -> dict:
    """Read saved definitions, treating an unavailable file as unknown.

    Returns:
        Observed Toolforge job definitions keyed by platform name.
    """
    try:
        saved = read_json_object(runtime / SCHEDULES_PATH, _SCHEDULE_BYTES)
        jobs = saved["jobs"]
    except OSError, ValueError, KeyError:
        return {}
    return jobs if saved.get("schema") == 1 and isinstance(jobs, dict) else {}


def _hub_cron(runtime: Path, name: str, now: dt.datetime) -> str:
    """Project the relevant task check on the hub's internal UTC clock.

    Returns:
        Cron expression for public launch estimates.
    """
    if name == PROJECT_SNAPSHOT and completed(runtime, name, midnight(now)):
        return "0 0 * * *"
    if name in {
        ARTICLE_DATA,
        ARTICLE_METADATA,
        TALK_REVISIONS,
        *ARTICLE_WORKLOADS,
    }:
        return ARTICLE_REFRESH_CRON
    return PAGEVIEWS_CHECK_CRON


def _hub_queue(
    runtime: Path,
    now: dt.datetime,
    new_pages_until: dt.datetime | None,
) -> dict[str, str]:
    """Project unfinished work admitted to the hub's current pass.

    Returns:
        Queue timestamps for work awaiting its own execution receipt.
    """
    cycle = hour(now)
    if now >= cycle + dt.timedelta(minutes=58) or not completed(
        runtime,
        HOURLY_ACTIVE,
        cycle,
    ):
        return {}
    checkpoints = {PROJECT_SNAPSHOT: (PROJECT_SNAPSHOT, midnight(cycle))}
    checkpoints.update(
        (
            task,
            (
                f"fetch-{task}",
                midnight(cycle) if task == WEBSITE_BADGES else cycle,
            ),
        )
        for task in (PROJECT_HOURLY, *FETCH_WORKLOADS)
    )
    for task in REPORT_WORKLOADS:
        if task == "new_pages" and new_pages_until is not None:
            continue
        definition = JOB_DEFINITIONS.get(task)
        checkpoint = (
            midnight(cycle) if definition and definition.hour == "0" else cycle
        )
        checkpoints[task] = (task, checkpoint)
    return {
        task: cycle.isoformat()
        for task, (receipt, checkpoint) in checkpoints.items()
        if not completed(runtime, receipt, checkpoint)
    }


def _valid_cron(owner: str, cron: object) -> bool:
    """Check the recorded schedule against the owner's supported modes.

    Returns:
        Whether the service type matches, including weekly maintenance
        installations awaiting migration.
    """
    if cron is None:
        return owner in CONTINUOUS_SERVICES
    return isinstance(cron, str) and (
        owner not in CONTINUOUS_SERVICES or owner == MAINTENANCE
    )


def installed_schedules(
    runtime: Path,
    now: dt.datetime,
    *,
    new_pages_until: dt.datetime | None = None,
) -> dict[str, object]:
    """Read the last observed Toolforge schedule from shared storage.

    Args:
        runtime: Directory containing schedules and workload receipts.
        now: Aware time for determining which work is eligible.
        new_pages_until: Next UTC trigger after confirmed coverage.

    Returns:
        Enabled time and job plans, or an empty mapping in legacy mode.
    """
    try:
        active_since = dt.datetime.fromtimestamp(
            (runtime / ACTIVE_PATH).stat().st_mtime,
            dt.UTC,
        )
    except FileNotFoundError:
        return {}
    now = now.astimezone(dt.UTC)
    jobs = _read_installed_jobs(runtime)
    grouped = (runtime / GROUPED_PATH).is_file()
    merged = grouped and job_name(HUB) in jobs
    queue = _hub_queue(runtime, now, new_pages_until) if merged else {}
    not_before = {
        "new_pages": new_pages_until,
        PAGEVIEWS: pageviews_completed_until(runtime, now)
        if grouped
        else None,
    }
    split_web = job_name(WEBSERVICE) in jobs
    query_service = WEBSERVICE if split_web else QUERY_SERVER

    def schedules(
        definitions: dict,
        *,
        workloads: bool = False,
    ) -> dict[str, dict]:
        """Build launch times for known installed jobs.

        Returns:
            Valid installed definitions keyed by application task ID.
        """
        result = {}
        for name, definition in definitions.items():
            owner = WORKLOAD_SERVICES[name] if grouped and workloads else name
            if merged and workloads and owner in LEGACY_SERVICES:
                owner = query_service if owner == WEB_QUERY else HUB
            identifier = job_name(owner)
            job = jobs.get(identifier)
            if (
                not isinstance(job, dict)
                or "cron" not in job
                or not _valid_cron(owner, job["cron"])
                or not isinstance(job.get("zone"), str)
                or not isinstance(job.get("suspended"), bool)
            ):
                continue
            cron = job["cron"]
            if owner == HUB and workloads:
                cron = _hub_cron(runtime, name, now)
            suspended = job["suspended"]
            launch = _job_launch(
                now,
                {**job, "cron": cron},
                not_before=not_before.get(name),
            )
            daily = (
                grouped
                and workloads
                and getattr(definition, "hour", None) == "0"
            )
            receipt = f"fetch-{name}" if name in FETCH_WORKLOADS else name
            if daily and launch and completed(runtime, receipt, midnight(now)):
                launch = midnight(now).replace(
                    minute=launch.minute,
                ) + dt.timedelta(days=1)
            result[name] = {
                "job_name": identifier,
                "state": "paused"
                if suspended
                else "continuous"
                if cron is None
                else "scheduled",
                "next_run_at": launch.isoformat() if launch else None,
                "cron": cron,
                "zone": job["zone"],
                "memory_limit_bytes": job.get("memory_limit_bytes")
                if type(job.get("memory_limit_bytes")) is int
                else None,
                "cpu_limit": job.get("cpu_limit")
                if type(job.get("cpu_limit")) in {int, float}
                else None,
            }
            if not suspended and workloads and name in queue:
                result[name]["queued_since"] = queue[name]
        return result

    collections = schedules(COLLECTION_DEFINITIONS, workloads=True)
    if grouped:
        continuous = dict.fromkeys(
            (WEB, WEBSERVICE, HUB) if split_web else (HUB, QUERY_SERVER),
        )
        services = schedules(
            {MAINTENANCE: None} | (continuous if merged else LEGACY_SERVICES),
        )
        collections.update(
            schedules(
                dict.fromkeys((
                    WEBSITE_FETCH,
                    PROJECT_HOURLY,
                    TALK_REVISIONS,
                    ARTICLE_METADATA,
                    ARTICLE_DATA,
                )),
                workloads=True,
            ),
        )
    else:
        services = {}
    return {
        "active_since": active_since.isoformat(),
        "collections": collections,
        "routines": schedules(TASK_DEFINITIONS, workloads=True),
        **({"services": services} if grouped else {}),
    }
