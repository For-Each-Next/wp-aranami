"""Localize independent runtime observations.

Pass a validated envelope to ``status_context``. The presentation does
not infer a successful task or publication from another domain.
"""

from __future__ import annotations

import datetime as dt
import operator
from typing import TYPE_CHECKING

from webservice.job_history import (
    REPORTS_PAGE_SIZE,
    edit_summary,
    history_context,
)
from webservice.presentation import (
    catalog,
    duration,
    failure_description,
    grouped_number,
    local_url,
    observed_time,
    timestamp,
    title_url,
    utc_time,
    wiki_link,
)

if TYPE_CHECKING:
    from webservice.presentation import Interface, Record

_SOURCE_URL = "https://github.com/For-Each-Next/wp-aranami"
_STATUS_LINKS = (
    ("account", "https://toolsadmin.wikimedia.org/tools/id/aranami"),
    ("maintainers", "https://ldap.toolforge.org/group/tools.aranami"),
    ("kubernetes", "https://k8s-status.toolforge.org/namespaces/tool-aranami"),
    (
        "grafana",
        (
            "https://grafana.wmcloud.org/d/TJuKfnt4z/kubernetes-namespace"
            "?orgId=1&var-namespace=tool-aranami"
        ),
    ),
    ("sal", "https://sal.toolforge.org/tools.aranami"),
    ("toolviews", "https://lp-tools.toolforge.org/toolviews/#tools=aranami"),
)


def task_name(interface: Interface, identifier: str) -> str:
    """Localize a known task name.

    Returns:
        Authored text or the unfamiliar identifier unchanged.
    """
    key = f"routine.{identifier}"
    return interface.text(key) if key in catalog() else identifier


def _state(interface: Interface, domain: str, value: str) -> str:
    return interface.text(f"observability.{domain}.{value}")


def _services(interface: Interface, status: Record) -> list[Record]:
    """Separate lifecycle and heartbeat freshness.

    Returns:
        Service rows with their independently observed schedules.
    """
    rows = []
    for item in status.get("services", {}).values():
        schedules = item.get("schedules", {})
        rows.append({
            "name": interface.text(
                f"observability.service_name.{item['service_id']}",
            )
            if f"observability.service_name.{item['service_id']}" in catalog()
            else item["service_id"],
            "state": _state(interface, "service", item["lifecycle"]),
            "freshness": _state(interface, "freshness", item["freshness"]),
            "fresh": item["freshness"] == "current",
            "expires": (
                timestamp(item["heartbeat_at"]) + dt.timedelta(seconds=90)
            ).isoformat()
            if item["freshness"] == "current"
            and item["lifecycle"] != "stopped"
            else None,
            "observed": observed_time(item.get("heartbeat_at")),
            "started": observed_time(item.get("started_at")),
            "scheduled": [
                {
                    "name": task_name(interface, name),
                    "next": observed_time(
                        task.get("next_run_at")
                        if item["freshness"] == "current"
                        and item["lifecycle"] == "running"
                        and task.get("state") == "scheduled"
                        else None,
                    ),
                }
                for group in schedules.values()
                for name, task in group.items()
            ],
        })
    return rows


def _datasets(interface: Interface, status: Record) -> list[Record]:
    """Describe accepted datasets using their own observations.

    Returns:
        Dataset freshness, observation, storage, and coverage rows.
    """
    return [
        {
            "id": row["dataset_id"],
            "name": task_name(interface, row["name"]),
            "scope": " / ".join(
                filter(None, (row.get("site"), row.get("project"))),
            ),
            "state": _state(interface, "freshness", row["freshness"]),
            "observed": observed_time(row.get("observed_at")),
            "committed": observed_time(row.get("committed_at")),
            "coverage": " \u2013 ".join(
                interface.date(value)
                for value in dict.fromkeys((
                    row.get("coverage_start"),
                    row.get("coverage_end"),
                ))
                if value
            )
            or interface.text("ops.unavailable"),
            "generation": row.get("generation"),
        }
        for row in status.get("datasets", {}).values()
    ]


def _publications(interface: Interface, status: Record) -> list[Record]:
    """Show independent publication attempts and confirmed saves.

    Returns:
        Destination rows with revision links only for confirmed saves.
    """
    rows = []
    for record in status.get("publications", {}).values():
        outcome = _state(interface, "publication", record["outcome"])
        url = title_url(record["title"], record["site"])
        if record["outcome"] == "saved" and record.get("revision_id"):
            outcome = wiki_link(
                url + "?oldid=" + str(record["revision_id"]),
                outcome,
            )
        rows.append({
            "task_id": record["task_id"],
            "title": record["title"],
            "target": wiki_link(url, record["title"]),
            "result": outcome,
            "started": observed_time(record.get("started_at")),
            "saved": observed_time(record.get("last_confirmed_save_at")),
            "duration": duration(record.get("duration_seconds"), interface),
            "failure": failure_description(
                record.get("failure") or {}, interface
            ),
        })
    return rows


def _report_schedule(
    interface: Interface,
    service: Record,
    identifier: str,
    configured: Record,
) -> Record:
    """Describe observed scheduler times and configured launches.

    Returns:
        Next observed check or the reason that its time is unavailable.
    """
    configured_at = configured.get("next_run_at")
    if configured.get("state") == "paused":
        return {
            "time": observed_time(None),
            "label": interface.text("ops.schedule_paused"),
            "expires": None,
        }
    if configured_at:
        return {
            "time": observed_time(configured_at, seconds=False),
            "label": interface.text("ops.schedule_configured"),
            "expires": configured_at,
        }
    schedule = (
        service
        .get("schedules", {})
        .get("routines", {})
        .get(
            identifier,
            {},
        )
    )
    next_at = None
    state = "missing"
    if service and service.get("freshness") != "current":
        state = "stale"
    elif service.get("lifecycle") in {"stopped", "draining"}:
        state = "stopped"
    elif service.get("lifecycle") == "paused":
        state = "paused"
    elif service.get("lifecycle") == "running":
        state = schedule.get("state", "missing")
        if schedule.get("queued_since"):
            state = "idle"
        elif state == "scheduled":
            next_at = schedule.get("next_run_at")
        elif schedule and state == "missing":
            state = "unscheduled"
    return {
        "time": observed_time(next_at, seconds=False),
        "label": interface.text(
            f"ops.schedule_{state if state != 'scheduled' else 'missing'}",
        ),
        "expires": (
            timestamp(service["heartbeat_at"]) + dt.timedelta(seconds=90)
        ).isoformat()
        if next_at
        else None,
    }


def _report_coverage(
    interface: Interface,
    runs: list[Record],
) -> str | None:
    """Describe the confirmed data date independently of run times.

    Args:
        interface: Selected language for report status text.
        runs: Retained executions belonging to this routine.

    Returns:
        Confirmed data date, when available. Later failures preserve it.
    """
    days = [
        run["report_date"]
        for run in runs
        if run["outcome"] == "succeeded" and run.get("report_date")
    ]
    return interface.date(max(days)) if days else None


def _publication_outcome(
    interface: Interface,
    run: Record,
    definition: Record,
    attempts: list[Record],
) -> str:
    """Describe publication using only observations for this execution.

    Returns:
        The confirmed result or an explicit unknown publication outcome.
    """
    outcomes = {row["title"]: row["outcome"] for row in attempts}
    expected = set(definition.get("pages", {}).values())
    edits = run.get("updated_count") or list(outcomes.values()).count("saved")
    if edits:
        return interface.text(
            "reports.outcome.saved_one"
            if edits == 1
            else "reports.outcome.saved_many",
            count=grouped_number(edits),
        )
    if outcomes and expected <= outcomes.keys():
        states = set(outcomes.values())
        if states == {"unchanged"} and run["outcome"] == "succeeded":
            return interface.text("reports.outcome.unchanged")
        if states <= {"unchanged", "failed", "deferred"} and states & {
            "failed",
            "deferred",
        }:
            return interface.text("reports.outcome.unpublished")
    return interface.text(
        "reports.outcome.zero_confirmed"
        if run.get("updated_count") == 0
        else "reports.outcome.unknown",
    )


def _report_notes(
    interface: Interface, run: Record, event: Record, attempts: list[Record]
) -> list[str]:
    """Retain explanations that add to the report outcome.

    Returns:
        Distinct execution and publication notes for the selected run.
    """
    edit_count = edit_summary(run.get("updated_count"), interface)
    reasons = (
        failure_description(row.get("failure") or {}, interface)
        for row in attempts
    )
    return list(
        dict.fromkeys(
            note
            for note in (*event["notes"], *reasons)
            if note and note != edit_count
        )
    )


def _report_runs(status: Record, definitions: Record) -> Record:
    """Select retained executions of configured on-wiki reports.

    Returns:
        Saved report executions indexed by run identity.
    """
    return {
        run["run_id"]: run
        for run in status.get("executions", {}).values()
        if run["task_id"] in definitions and run["kind"] == "report"
    }


def _latest_run(runs: list[Record]) -> Record | None:
    """Find the most recent actual start regardless of outcome.

    Returns:
        The latest retained run, or none for an unobserved report.
    """
    return max(runs, key=operator.itemgetter("started_at"), default=None)


def _run_context(
    interface: Interface,
    status: Record,
    run: Record,
    now: dt.datetime,
    *,
    details: bool,
) -> Record:
    """Localize one retained run outside the overview's history window.

    Returns:
        The selected run and its localized observations.
    """
    return history_context(
        interface,
        {**status, "executions": {run["run_id"]: run}},
        now,
        recent_only=False,
        details=details,
    )["events"][0]


def _report_targets(
    definition: Record,
    name: str,
) -> list[Record]:
    """Describe the wiki destinations for a configured report.

    Returns:
        Links to the report's targets.
    """
    pages = list(definition.get("pages", {}).values())
    targets = pages or definition.get("prefixes", [])
    return [
        {
            "url": title_url(title),
            "label": chr(ord("a") + index) if len(targets) > 1 else name,
            "title": title,
        }
        for index, title in enumerate(targets)
    ]


def report_detail_context(  # ruff: ignore[too-many-arguments]
    interface: Interface,
    status: Record,
    definitions: Record,
    now: dt.datetime,
    *,
    report: str | None,
    run_id: str | None,
) -> Record | None:
    """Read one configured report or a retained execution.

    Returns:
        The requested details, or none for an unavailable selection.
    """
    runs = _report_runs(status, definitions)
    if report is not None:
        if report not in definitions:
            return None
        run = _latest_run([
            item for item in runs.values() if item["task_id"] == report
        ])
    else:
        run = runs.get(run_id)
        if run is None:
            return None
    identifier = report if report is not None else run["task_id"]
    publications = {
        key: value
        for key, value in status.get("publications", {}).items()
        if value["task_id"] == identifier
    }
    event = (
        _run_context(interface, status, run, now, details=True)
        if run
        else None
    )
    if event:
        attempts = [
            row
            for row in publications.values()
            if row["run_id"] == run["run_id"]
        ]
        event["publication"] = _publication_outcome(
            interface,
            run,
            definitions[identifier],
            attempts,
        )
        event["notes"] = _report_notes(interface, run, event, attempts)
        event["finished"] = observed_time(run.get("finished_at"))
        event["coverage"] = _report_coverage(
            interface,
            [
                row
                for row in runs.values()
                if row["task_id"] == identifier
                and row["started_at"] <= run["started_at"]
            ],
        )
        event["previous_coverage"] = run[
            "outcome"
        ] != "succeeded" or not run.get("report_date")
    return {
        "identifier": f"report-details-{report}"
        if report is not None
        else f"job-history-{run_id}",
        "task": task_name(interface, identifier),
        "event": event,
        "publications": _publications(
            interface,
            {
                "publications": publications,
            },
        )
        if report is not None
        else None,
    }


def report_context(  # ruff: ignore[too-many-arguments] - Include native paging controls.
    interface: Interface,
    status: Record,
    definitions: Record,
    now: dt.datetime,
    *,
    history_page: int | None = None,
    history_size: int = REPORTS_PAGE_SIZE,
) -> Record:
    """Group on-wiki reports with independent run and publication facts.

    Args:
        interface: Selected locale and authored messages.
        status: Validated saved runtime observations.
        definitions: Configured on-wiki reports and their destinations.
        now: UTC rendering instant.
        history_page: Requested page, or zero to omit history.
            None retains all recent rows for direct callers.
        history_size: Maximum rows on each requested page.

    Returns:
        Report rows, on-wiki history and pagination facts.
        Collection tasks never appear in this report-only selection.
    """
    runs = _report_runs(status, definitions)
    selected = {**status, "executions": runs}
    history = (
        history_context(
            interface,
            selected,
            now,
            offset=max(0, (history_page or 0) - 1) * history_size,
            limit=None if history_page is None else history_size,
            details=False,
        )
        if history_page != 0
        else {"events": [], "history_total": 0, "history_offset": 0}
    )
    events = {row["run_id"]: row for row in history["events"]}
    publications = status.get("publications", {}).values()
    service = status.get("services", {}).get("scheduler", {})
    rows = []
    for identifier, definition in definitions.items():
        task_runs = [
            row for row in runs.values() if row["task_id"] == identifier
        ]
        run = _latest_run(task_runs)
        event = None
        if run is not None:
            event = events.get(run["run_id"])
            if event is None:
                event = _run_context(
                    interface, status, run, now, details=False
                )
        name = task_name(interface, identifier)
        attempts = [
            row
            for row in publications
            if run
            and row["task_id"] == identifier
            and row["run_id"] == run["run_id"]
        ]
        outcome = run["outcome"] if run else None
        rows.append({
            "identifier": identifier,
            "name": name,
            "targets": _report_targets(definition, name),
            "coverage": _report_coverage(interface, task_runs),
            "previous_coverage": outcome != "succeeded"
            or not run.get("report_date"),
            "publication": _publication_outcome(
                interface, run, definition, attempts
            )
            if run
            else interface.text("ops.no_record"),
            "status": interface.text(f"reports.outcome.{outcome}")
            if outcome in {"running", "failed", "deferred", "interrupted"}
            else None,
            "notes": _report_notes(interface, run, event, attempts)
            if event
            else [],
            "observed": observed_time(
                run["started_at"]
                if outcome == "running"
                else run.get("finished_at")
                if run
                else None,
            ),
            "running": outcome == "running",
            "schedule": _report_schedule(
                interface,
                service,
                identifier,
                status
                .get("toolforge_schedules", {})
                .get("routines", {})
                .get(identifier, {}),
            ),
            "detail_url": local_url(
                "/monitor/",
                report=identifier,
                lang=interface.message_locale,
                **(
                    {"page": history_page}
                    if history_page and history_page > 1
                    else {}
                ),
                **(
                    {"size": history_size}
                    if history_size != REPORTS_PAGE_SIZE
                    else {}
                ),
            ),
        })
    for event in history["events"]:
        run = runs[event["run_id"]]
        if run["outcome"] != "succeeded":
            continue
        event["result"] = interface.text("reports.history.completed")
        count = run.get("updated_count")
        if count is not None:
            summary = edit_summary(count, interface)
            event["edit_suffix"] = edit_summary(count, interface, history=True)
            event["notes"] = [
                note for note in event["notes"] if note != summary
            ]
    return {
        "routines": rows,
        "events": history["events"],
        "history_total": history["history_total"],
        "history_offset": history["history_offset"],
    }


def _service_expiry(service: Record) -> str | None:
    """Return the expiration for an active service's current heartbeat.

    Returns:
        The UTC deadline, or none for unavailable or terminal health.
    """
    heartbeat = timestamp(service.get("heartbeat_at"))
    if (
        heartbeat
        and service.get("freshness") == "current"
        and service.get("lifecycle") != "stopped"
    ):
        return (heartbeat + dt.timedelta(seconds=90)).isoformat()
    return None


def _uptime_labels(
    interface: Interface,
    started: str | None,
    now: dt.datetime,
    section: str,
    **fields: str,
) -> Record:
    """Format matching server-rendered and whole-second browser clocks.

    Returns:
        The displayed text and templates for ticking and expired uptime.
    """
    instant = timestamp(started)
    unknown = interface.text(f"{section}.uptime_unknown", **fields)
    if instant is None:
        return {
            "label": unknown,
            "started": None,
            "template": None,
            "compact_template": None,
            "unknown": unknown,
        }
    key = f"{section}.uptime"
    fields["since"] = utc_time(started)
    duration_template = interface.text(
        "duration.days",
        days="{days}",
        hours="{hours}",
        minutes="{minutes}",
        seconds="{seconds}",
    )
    elapsed = duration(
        max(0, int((now - instant).total_seconds())),
        interface,
        running=True,
    ).removesuffix("…")
    return {
        "label": interface.text(key, duration=elapsed, **fields),
        "started": started,
        "template": interface.text(key, duration=duration_template, **fields),
        "compact_template": interface.text(
            key, duration="{duration}", **fields
        ),
        "unknown": unknown,
    }


def uptime_context(
    interface: Interface,
    status: Record,
    version: str,
    now: dt.datetime,
) -> Record:
    """Present shared footer uptime from the web heartbeat.

    Returns:
        The localized footer and the expiry of its service observation.
    """
    service = status.get("services", {}).get("web", {})
    expires = _service_expiry(service)
    if expires is not None and now >= dt.datetime.fromisoformat(expires):
        expires = None
    started = service.get("started_at") if expires else None
    return {
        "clock_expires": expires,
        "footer": _uptime_labels(
            interface,
            started,
            now,
            "footer",
            version=version,
        ),
    }


def status_context(
    interface: Interface,
    status: Record,
    version: str,
    now: dt.datetime,
    *,
    history_limit: int | None = None,
) -> Record:
    """Present a validated status envelope with explicit missing facts.

    Args:
        interface: Selected locale and authored messages.
        status: Version-one saved observations read by the data layer.
        version: Running web source version.
        now: UTC rendering instant.
        history_limit: Optional bound on localized execution details;
            zero omits them and none preserves the complete direct view.

    Returns:
        Independent runtime domains and shared footer contexts.
    """
    services = _services(interface, status)
    return {
        **history_context(interface, status, now, limit=history_limit),
        **monitor_status_context(interface, status, version, now),
        "services": services,
        "datasets": _datasets(interface, status),
        "publications": _publications(interface, status),
    }


def monitor_status_context(
    interface: Interface,
    status: Record,
    version: str,
    now: dt.datetime,
    *,
    revision: str | None = None,
) -> Record:
    """Prepare the shared status display without execution details.

    Returns:
        Uptime, Toolforge links and saved status availability.
    """
    uptime = uptime_context(interface, status, version, now)
    return {
        "status_availability": _state(
            interface,
            "availability",
            status.get("availability", "missing"),
        ),
        "status_available": status.get("availability") == "available",
        **uptime,
        "server": {
            **_uptime_labels(
                interface, uptime["footer"]["started"], now, "server"
            ),
            "version": version,
            "version_parts": interface.text("server.version").split(
                "{release}", 1
            ),
            "version_url": f"{_SOURCE_URL}/commit/{revision}"
            if revision
            else f"{_SOURCE_URL}/releases/tag/v{version}",
            "links": [
                {"label": interface.text(f"server.links.{key}"), "url": url}
                for key, url in _STATUS_LINKS
            ],
        },
    }
