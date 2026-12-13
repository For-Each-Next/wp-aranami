"""Publish observed Chinese video-game project assessment changes."""

from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

from data.project_data import read_snapshot
from data.reports import report_key
from runtime.reporting import ProposedEdit, job_run
from runtime.reporting.context import read_destination
from shared.config import TASK_DEFINITIONS
from shared.sources.wiki import preloaded_revision_id, read_pages
from tasks.project_assessments import get_snapshot
from tasks.zhwiki.assessment_log import latest_report_date, prepare_data
from updater.services.zhwiki.assessment_log import (
    build_edit_summary,
    update_text,
)

if TYPE_CHECKING:
    from pywikibot.site import BaseSite

    from runtime.reporting import JobContext

_TARGET = TASK_DEFINITIONS["assessment_log"].pages["report"]
type Inputs = tuple[str, int, dt.date]


def fetch(site: BaseSite, now: dt.datetime) -> Inputs:
    """Read the report baseline selected by the project refresh.

    Returns:
        Original wikitext, its revision and the daily capture boundary.
    """
    revision = read_destination(site, _TARGET)
    return revision.text, revision.revision_id, now.astimezone(dt.UTC).date()


def run(
    *,
    title: str = _TARGET,
    dry: bool = False,
    context: JobContext | None = None,
    inputs: Inputs | None = None,
) -> None:
    """Publish departures, new assessments, reassessments, and renames.

    Args:
        title: Caller-selected destination containing a managed range.
        dry: Retain a preview without advancing live snapshots.
        context: Shared execution context, or omit to run independently.
        inputs: Retained destination and daily snapshot boundary.

    Raises:
        FileNotFoundError: The scheduled daily snapshot is missing.
    """
    with job_run("assessment_log", dry=dry, context=context) as active:
        active.register_targets([title])
        with active.report_attempt(title):
            if inputs is not None:
                original_text, revision, boundary = inputs
                saved = read_snapshot("zhwiki", "电子游戏", boundary)
                if saved is None:
                    message = f"Missing daily project snapshot for {boundary}."
                    raise FileNotFoundError(message)
            else:
                saved = get_snapshot(
                    active.site,
                    "电子游戏",
                    observed_at=dt.datetime.now(dt.UTC),
                    dry=active.dry,
                )
                page = read_pages(active.site, [title])[0]
                original_text = page.text
                revision = preloaded_revision_id(page)
            data = prepare_data(
                active.site,
                "电子游戏",
                title,
                original_text,
                dry=active.dry,
                snapshot=saved,
            )
            text = update_text(original_text, data)
            publication_date = latest_report_date(
                text,
                through=data.report_date,
            )
            confirmed = active.publish(
                ProposedEdit(
                    site=active.site,
                    title=title,
                    text=text,
                    summary=build_edit_summary(data),
                    tags=("assessment-log",),
                    original_text=original_text,
                    original_revision=revision,
                    report_key=report_key(
                        "assessment-log",
                        active.site.dbName(),
                        title,
                    ),
                    result=data.result,
                ),
            )
            if confirmed:
                active.confirm_report_date(publication_date)
