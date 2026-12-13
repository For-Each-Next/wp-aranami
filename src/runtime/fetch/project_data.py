"""Commit Replica observations and their daily and live views."""

from __future__ import annotations

import datetime as dt
import logging
from time import perf_counter

from data import project_data
from data.articles import assessment_comparison, current_assessments
from runtime.observability.collection_status import collection_run
from shared.config import PROJECT_DATA_SCOPES
from shared.project_base import ProjectBase, select_members
from shared.toolforge.jobs import PROJECT_REFRESH
from tasks import project_data as project_capture
lazy from tasks.articles import project_links

_LOGGER = logging.getLogger(__name__)


def _project(
    wiki: str,
    project: str,
    base: ProjectBase,
    *,
    repair_invalid: bool,
) -> None:
    """Derive both the immutable observation and live eligibility."""
    project_capture.capture(
        wiki,
        project,
        base.observed_at.date(),
        observed_at=base.observed_at,
        repair_invalid=repair_invalid,
    )
    if (wiki, project) == ("zhwiki", "电子游戏"):
        members = select_members(base.members, wiki, project)
        current_assessments.save(
            current_assessments.DEFAULT_PATH,
            members,
            observed_at=base.observed_at,
        )
        assessment_comparison.save(
            members,
            base.categories,
            category_observed_at=base.observed_at,
            pageassessments_observed_at=base.observed_at,
        )


def run(
    *,
    now: dt.datetime | None = None,
    repair_invalid: bool = False,
) -> None:
    """Capture each database once before dependent refresh workers.

    The storage lease serializes duplicate requests per UTC quarter.
    Independent database successes survive a failed peer and a retry.
    Each project's immutable daily file comes from its first successful
    observation even after a delayed restart.

    Raises:
        ValueError: The supplied clock lacks a timezone.
        ExceptionGroup: One or more required captures failed.
    """
    instant = now or dt.datetime.now(dt.UTC)
    if instant.utcoffset() is None:
        message = "Project refresh requires an aware clock."
        raise ValueError(message)
    instant = instant.astimezone(dt.UTC)
    if instant.date() < project_data.ACTIVATION_DATE:
        return
    scopes: dict[str, list[str]] = {}
    for language, project in PROJECT_DATA_SCOPES:
        scopes.setdefault(f"{language}wiki", []).append(project)
    failures = []
    with collection_run(PROJECT_REFRESH, trigger="scheduled") as execution:
        for wiki, projects in scopes.items():
            started = perf_counter()
            try:
                base = project_capture.refresh(wiki, tuple(projects), instant)
                _LOGGER.info(
                    "%s project observation %s, %d memberships in %.2fs.",
                    wiki,
                    base.observed_at.isoformat(),
                    base.members.height,
                    perf_counter() - started,
                )
                for project in projects:
                    _project(
                        wiki, project, base, repair_invalid=repair_invalid
                    )
                del base
            except Exception as error:
                _LOGGER.exception("Project refresh failed for %s.", wiki)
                failures.append(error)
                execution.fail(error)
        if failures:
            message = "Some project observations could not be committed."
            raise ExceptionGroup(message, failures)
        try:
            project_links.refresh(instant)
        except Exception:
            _LOGGER.exception("Project links will retry on the next refresh.")
