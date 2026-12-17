"""Publish all six video-game assessment lists with per-list logging."""

from __future__ import annotations

import logging
from dataclasses import replace
from typing import TYPE_CHECKING

from data.assessment_lists import AssessmentList
from data.observations import membership_observed_at
from data.reports import report_key
from data.runtime.report_membership import load_membership, save_membership
from runtime.reporting import ProposedEdit, job_run
from shared.config import TASK_DEFINITIONS
from shared.sources.wiki import (
    preloaded_revision_id,
    read_current_pages,
    read_pages,
)
from tasks.zhwiki.assessment_lists import (
    analyze,
    collect,
    prepare_data,
    read_assessments,
)
from updater.edit_summary import EditSummary
from updater.publisher import can_confirm_unchanged
from updater.services.zhwiki.assessment_lists import (
    prepare_report,
)
lazy from data import project_base

if TYPE_CHECKING:
    import datetime as dt
    from collections.abc import Mapping, Sequence

    import polars as pl
    from pywikibot import Page
    from pywikibot.site import BaseSite

    from runtime.reporting import JobContext

logger = logging.getLogger(__name__)
ASSESSMENT_LISTS = (
    (
        TASK_DEFINITIONS["assessment_lists"].pages["Bplus"],
        AssessmentList(
            "Category:乙上级电子游戏条目",
            icon_template="Bplus",
        ),
    ),
    (
        TASK_DEFINITIONS["assessment_lists"].pages["BPAN"],
        AssessmentList(
            "Category:请求乙上级评审的电子游戏条目",
            review_grade="bpan",
        ),
    ),
    (
        TASK_DEFINITIONS["assessment_lists"].pages["A"],
        AssessmentList(
            "Category:甲级电子游戏条目",
            icon_template="A",
        ),
    ),
    (
        TASK_DEFINITIONS["assessment_lists"].pages["AL"],
        AssessmentList(
            "Category:甲级列表级电子游戏条目",
            icon_template="AL",
        ),
    ),
    (
        TASK_DEFINITIONS["assessment_lists"].pages["ACC"],
        AssessmentList(
            "Category:请求甲级评审的电子游戏条目",
            review_grade="acc",
        ),
    ),
    (
        TASK_DEFINITIONS["assessment_lists"].pages["PPR"],
        AssessmentList(
            "Category:请求专题评审的电子游戏条目",
            review_grade="ppr",
        ),
    ),
)
type CategoryInputs = tuple[
    AssessmentList,
    dict[str, int | None],
    dict[str, str],
    str,
]
type ListInputs = tuple[str, int | None, CategoryInputs]
type Inputs = tuple[dt.datetime, pl.DataFrame, dict[str, ListInputs]]
type UnchangedList = tuple[ProposedEdit, Mapping[str, int | None]]


def fetch(site: BaseSite, now: dt.datetime) -> Inputs:
    """Read category inputs against the pinned project observation.

    Returns:
        The capture time, grades and each successfully read list.

    Raises:
        ValueError: There is no current observation for this cycle.
    """
    project = "电子游戏"
    message = "No committed assessment-list observation for this cycle."
    try:
        assessments = read_assessments(site, project)
    except FileNotFoundError as error:
        raise ValueError(message) from error
    observed_at = membership_observed_at(site.dbName(), project)
    if observed_at is None or observed_at > now:
        raise ValueError(message)
    titles = [title for title, _ in ASSESSMENT_LISTS]
    pages = read_current_pages(site, titles)
    snapshots = {}
    for (title, config), page in zip(ASSESSMENT_LISTS, pages, strict=True):
        if page.redirect or page.revision is None:
            continue
        try:
            snapshots[title] = (
                page.revision.text,
                page.revision.revision_id,
                collect(site, config, page.revision.text),
            )
        except Exception:
            logger.exception("Could not fetch assessment list %s.", title)
    return observed_at, assessments, snapshots


def _edit_summary(
    added: Sequence[str],
    removed: Sequence[str],
    count: int,
) -> str:
    """Describe changed articles within the shared summary byte limit.

    Args:
        added: New article titles.
        removed: Removed article titles.
        count: Current number of articles in the report.

    Returns:
        A summary with counts and as many changed links as fit.
    """
    return EditSummary.membership(added, removed, count).render()


def _publish_list(  # ruff: ignore[too-many-arguments] - Share manual and retained inputs.
    active: JobContext,
    title: str,
    config: AssessmentList,
    page: Page | None,
    assessments: pl.DataFrame | None = None,
    *,
    inputs: ListInputs | None = None,
    observed_at: dt.datetime | None = None,
    unchanged: list[UnchangedList] | None = None,
) -> None:
    """Publish a prepared list and cache its matching local identities.

    Args:
        active: Shared context selecting live publication or preview.
        title: Destination report title and local snapshot identity.
        config: Category and list-rendering configuration.
        page: Destination with preloaded text and revision ID.
        assessments: Current project grades and importance values.
        inputs: Original destination and fetched category observations.
        observed_at: Source time retained by the scheduled fetch.
        unchanged: Batch collection for unchanged scheduled proposals.
    """
    if inputs is None:
        original_text = page.text
        original_revision = preloaded_revision_id(page)
    else:
        original_text, original_revision, observations = inputs
    cached = load_membership(active.site, title, original_revision)
    data = (
        prepare_data(
            active.site,
            config,
            original_text,
            assessments=assessments,
            previous_members=cached,
        )
        if inputs is None
        else analyze(
            observations,
            original_text,
            assessments=assessments,
            previous_members=cached,
        )
    )
    report = prepare_report(data, original_text)
    result = report.result
    if result is not None and observed_at is not None:
        result = replace(
            result,
            provenance={
                **result.provenance,
                "observed_at": observed_at.isoformat(),
            },
        )
    edit = ProposedEdit(
        site=active.site,
        title=title,
        text=report.text,
        summary=_edit_summary(
            data.changes.added,
            data.changes.removed,
            data.changes.count,
        ),
        tags=("assessment-lists",),
        original_text=original_text,
        original_revision=original_revision,
        report_key=(
            report_key("assessment-lists", active.site.dbName(), title)
            if result is not None
            else None
        ),
        result=result,
    )
    if unchanged is not None and can_confirm_unchanged(edit):
        unchanged.append((edit, report.members))
        return
    confirmed = active.publish(edit)
    if confirmed is False and not active.dry:
        return
    if active.dry:
        save_membership(
            active.site,
            title,
            original_revision,
            data.preview_members,
        )
    else:
        save_membership(
            active.site,
            title,
            active.confirmed_revision(title),
            report.members,
        )
    logger.info("Completed assessment list %s", title)


def _confirm_unchanged_lists(
    active: JobContext,
    unchanged: list[UnchangedList],
    failures: list[Exception],
) -> None:
    """Verify each unchanged list in the batch."""
    confirmed, errors = active.publish_unchanged([
        edit for edit, _ in unchanged
    ])
    for edit, members in unchanged:
        if edit.title in confirmed:
            save_membership(
                active.site,
                edit.title,
                active.confirmed_revision(edit.title),
                members,
            )
            logger.info("Completed assessment list %s", edit.title)
    for title, error in errors.items():
        logger.error("Assessment list failed: %s", title, exc_info=error)
    failures.extend(errors.values())


def run(
    *,
    lists: Sequence[tuple[str, AssessmentList]] | None = None,
    dry: bool = False,
    context: JobContext | None = None,
    inputs: Inputs | None = None,
) -> None:
    """Construct and publish each assessment list independently.

    Args:
        lists: Destination titles and content configurations.
            Omit to use the routine defaults.
        dry: Write proposed edits locally instead of editing pages.
        context: Shared routine context, or omit to run independently.
        inputs: Retained assessment and category data.

    Raises:
        ExceptionGroup: If any list fails after remaining lists run.
        ValueError: The retained observation has been superseded.
    """
    with job_run(
        "assessment_lists",
        dry=dry,
        context=context,
    ) as active:
        selected_lists = ASSESSMENT_LISTS if lists is None else lists
        active.register_targets([title for title, _ in selected_lists])
        pages = {}
        observed = {}
        observed_at = None
        if inputs is None:
            titles = [title for title, _ in selected_lists]
            pages = dict(
                zip(titles, read_pages(active.site, titles), strict=True),
            )
            assessments = read_assessments(active.site, "电子游戏")
        else:
            observed_at, assessments, observed = inputs
            if observed_at != project_base.observed_at(active.site.dbName()):
                message = "Superseded assessment-list input cycle."
                raise ValueError(message)
        failures: list[Exception] = []
        unchanged = [] if inputs is not None and not active.dry else None
        for title, config in selected_lists:
            logger.info("Starting assessment list %s", title)
            try:
                with active.report_attempt(title):
                    _publish_list(
                        active,
                        title,
                        config,
                        pages.get(title),
                        assessments,
                        observed_at=observed_at,
                        unchanged=unchanged,
                        **(
                            {"inputs": observed[title]}
                            if inputs is not None
                            else {}
                        ),
                    )
            except Exception as error:  # Continue independent list updates.
                logger.exception(
                    "Assessment list failed: %s",
                    title,
                )
                failures.append(error)
        if unchanged:
            _confirm_unchanged_lists(active, unchanged, failures)
        if failures:
            message = "Assessment-list updates failed"
            raise ExceptionGroup(message, failures)
