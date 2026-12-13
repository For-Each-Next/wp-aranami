"""Catch up missing video-game pageview reports with one save per date.

Call :func:`run` directly for this routine or let the package runner
coordinate it with the other project reports.
"""

from __future__ import annotations

import datetime as dt
import logging
from typing import TYPE_CHECKING

import polars as pl
from dateutil.relativedelta import relativedelta

from data.reports import report_key
from data.runtime.completion import (
    completed_until,
    identity,
    latest_required_date,
    record_completion,
)
from data.runtime.progress import report_progress
from runtime.fetch.project_observations import project_cycle
from runtime.reporting import ProposedEdit, job_run
from runtime.reporting.context import read_destination
from shared.config import PAGEVIEWS_START_HOUR, TASK_DEFINITIONS
from shared.sources.wiki import read_pages
from tasks.zhwiki import pageviews as data
from updater.edit_summary import (
    EditSummary,
    article_mention,
    format_summary_number,
)
from updater.services.zhwiki import pageviews

if TYPE_CHECKING:
    from collections.abc import Sequence

    from pywikibot.site import BaseSite

    from data.pageview_types import PageviewData
    from runtime.reporting import JobContext

logger = logging.getLogger(__name__)

REPORT_TITLE = TASK_DEFINITIONS["pageviews"].pages["report"]
PROJECT = "电子游戏"
PROJECT_PERIODS = (
    pageviews.ReportPeriod("daily", "日瀏覽量", relativedelta(days=1), 50),
    pageviews.ReportPeriod("weekly", "周瀏覽量", relativedelta(days=7), 50),
    pageviews.ReportPeriod(
        "monthly",
        "月瀏覽量",
        relativedelta(months=1),
        100,
    ),
    pageviews.ReportPeriod(
        "quarterly",
        "季瀏覽量",
        relativedelta(months=3),
        100,
    ),
    pageviews.ReportPeriod("yearly", "年瀏覽量", relativedelta(years=1), 200),
)
TASK_FORCES = (
    pageviews.TaskForce("宝可梦工作组", "宝可梦工作组", "pokemon"),
    pageviews.TaskForce("我的世界", "我的世界工作组", "minecraft"),
    pageviews.TaskForce(
        "史克威尔艾尼克斯工作组",
        "史克威尔艾尼克斯工作组",
        "se",
    ),
    pageviews.TaskForce("世嘉工作组", "世嘉工作组", "sega"),
    pageviews.TaskForce("任天堂工作组", "任天堂工作组", "nintendo"),
    pageviews.TaskForce("米哈游工作组", "米哈游工作组", "mihoyo"),
)
TASK_FORCE_PERIOD = pageviews.ReportPeriod(
    "monthly",
    "",
    relativedelta(months=1),
    50,
)
REPORT_SETTINGS = pageviews.ReportSettings(
    project=PROJECT,
    periods=PROJECT_PERIODS,
    task_forces=TASK_FORCES,
    task_force_period=TASK_FORCE_PERIOD,
    project_heading="專題總瀏覽量",
    task_force_heading="工作組月瀏覽量",
    project_tag="vg",
)


def _utc_now() -> dt.datetime:
    """Read actual time independently of a caller's report anchor.

    Returns:
        Current aware UTC instant for completion verification.
    """
    return dt.datetime.now(dt.UTC)


def _summary_counts(report: pageviews.PageviewReport) -> str:
    """Read daily totals while preserving unknown pageview counts.

    Args:
        report: Prepared report retaining complete population totals.

    Returns:
        Project-wide article totals and any complete daily view count.
    """
    if report.result is None:
        return ""
    totals = report.result.tables.get("totals")
    project = report.result.metadata.get("project")
    if totals is None or project is None:
        return ""
    daily = totals.filter(
        (pl.col("project") == project) & (pl.col("period") == "daily"),
    )
    if daily.height != 1:
        return ""
    facts = daily.row(0, named=True)
    count = facts["article_count"]
    noun = "article" if count == 1 else "articles"
    text = f"{format_summary_number(count)} {noun}"
    views = facts.get("total_views")
    if views is not None and facts.get("observed_articles") == count:
        view_noun = "view" if views == 1 else "views"
        text += f" and {format_summary_number(views)} daily {view_noun}"
    return text


def _edit_summary(report: pageviews.PageviewReport) -> str:
    """Group each top page's periods and link its title once.

    Args:
        report: Processed ranking text and its leading articles.

    Returns:
        English report date and complete period mentions that fit within
        MediaWiki's summary byte limit, with period-specific rank gains.
        Longer periods are omitted first when space is limited.
    """
    counts = _summary_counts(report)
    summary = EditSummary.daily(
        report.data_date,
        action=counts or "Update pageviews",
    )
    rankings: list[tuple[str, str, int | None]] = []
    for period, title, gain in (
        ("daily", report.daily_top, report.daily_top_gain),
        ("weekly", report.weekly_top, report.weekly_top_gain),
        ("monthly", report.monthly_top, report.monthly_top_gain),
        ("seasonal", report.quarterly_top, report.quarterly_top_gain),
        ("yearly", report.yearly_top, report.yearly_top_gain),
    ):
        if title is None:
            continue
        rankings.append((period, title, gain))
    clauses = [
        _top_clause(rankings[:retained])
        for retained in range(len(rankings), 0, -1)
    ]
    if clauses:
        summary.append(clauses[0], alternatives=clauses[1:])
    return summary.render()


def _top_clause(rankings: Sequence[tuple[str, str, int | None]]) -> str:
    """Group retained periods by leader with separate rank gains.

    Args:
        rankings: Observed leaders in increasing period order.

    Returns:
        Complete top-pages sentence linking each title once.
    """
    title_periods: dict[str, list[str]] = {}
    for period, title, gain in rankings:
        movement = (
            f" (▲{format_summary_number(gain)})"
            if gain is not None and gain > 0
            else ""
        )
        title_periods.setdefault(title, []).append(f"{period}{movement}")
    leaders = []
    for title, periods in title_periods.items():
        if len(periods) > 2:  # ruff: ignore[magic-value-comparison]
            period_text = f"{', '.join(periods[:-1])}, and {periods[-1]}"
        else:
            period_text = " and ".join(periods)
        noun = "ranking" if len(periods) == 1 else "rankings"
        leaders.append(
            f"{article_mention(title)} leads the {period_text} {noun}",
        )
    return f"{'. '.join(leaders)}."


def _report_cutoff(
    today: dt.date,
    started_at: dt.datetime,
) -> dt.date:
    """Limit the report anchor to data eligible at the UTC start time.

    Yesterday becomes eligible at UTC 19:00. Scheduled retries can
    finish earlier eligible dates across UTC midnight.

    Args:
        today: Requested report anchor date.
        started_at: Actual aware timestamp when this run began.

    Returns:
        Latest eligible data date before the requested report anchor.
    """
    available = latest_required_date("pageviews", started_at)
    requested = today - dt.timedelta(days=1)
    return min(requested, available)


type Inputs = tuple[str, int, dt.date, tuple[PageviewData, ...], dt.date]


def fetch(site: BaseSite, now: dt.datetime) -> Inputs | dt.datetime:
    """Read eligible traffic observations and their date anchor.

    Returns:
        The destination, available traffic and latest eligible date,
        or the next check for a current report.

    Raises:
        PageviewsDeferredError: No new day is ready to publish.
    """
    now = now.astimezone(dt.UTC)
    settings = REPORT_SETTINGS.source_settings()
    key = identity("pageviews", REPORT_TITLE, repr(REPORT_SETTINGS))
    needed = _report_cutoff(now.date(), now)
    next_run = completed_until(key, required_date=needed, now=now)
    if next_run is not None:
        return next_run
    revision = read_destination(site, REPORT_TITLE)
    state = data.inspect_destination(revision.text)
    target = needed
    prepared = []
    day = state.data_date
    with data.download_batch():
        while day < target:
            day += dt.timedelta(days=1)
            boundary = day + dt.timedelta(days=1)
            with project_cycle(now=now, boundary_date=boundary):
                try:
                    target = data.prepare_downloads(
                        site,
                        day,
                        target,
                        settings=settings,
                        history_days=state.history_days,
                        missing_percent=state.missing_percent,
                    )
                    prepared.append(
                        data.prepare_report(
                            site,
                            boundary,
                            settings=settings,
                            history_days=state.history_days,
                            missing_percent=state.missing_percent,
                            prefetch_stop=target + dt.timedelta(days=1),
                        ),
                    )
                except data.PageviewsDeferredError:
                    if not prepared:
                        raise
                    logger.exception("The remaining traffic dates will retry.")
                    break
    return (
        revision.text,
        revision.revision_id,
        state.data_date,
        tuple(prepared),
        needed,
    )


def _publish_day(
    active: JobContext,
    title: str,
    text: str,
    prepared: PageviewData,
    settings: pageviews.ReportSettings,
) -> str | None:
    """Publish one traffic report using its retained rankings.

    Returns:
        The confirmed destination text, or none for incomplete work.
    """
    report = pageviews.build_report(prepared, settings=settings)
    edit = ProposedEdit(
        site=active.site,
        title=title,
        text=pageviews.update_text(text, report),
        summary=_edit_summary(report),
        tags=("pageviews", report.data_date.isoformat()),
        original_text=text,
        report_key=report_key("pageviews", active.site.dbName(), title)
        if report.result is not None
        else None,
        result=report.result,
    )
    if not active.publish(edit) and not active.dry:
        return None
    active.confirm_report_date(report.data_date)
    return edit.text


def _run_saved(
    title: str,
    settings: pageviews.ReportSettings,
    inputs: Inputs,
    *,
    dry: bool,
    context: JobContext | None,
) -> dt.datetime | None:
    """Publish saved traffic rankings in chronological order.

    Returns:
        The next check following confirmed coverage, or none.

    Raises:
        ValueError: Saved reports skip a date or exceed the cutoff.
    """
    text, revision, current, pending, required = inputs
    if any(
        day.data_date != current + dt.timedelta(days=index)
        or day.data_date > required
        for index, day in enumerate(pending, 1)
    ):
        message = "Invalid saved Pageviews publication sequence."
        raise ValueError(message)
    with job_run("pageviews", dry=dry, context=context) as active:
        active.register_targets([title])
        if not pending:
            # A Replica marker alone cannot confirm live coverage.
            with active.report_attempt(title):
                confirmed = active.publish(
                    ProposedEdit(
                        site=active.site,
                        title=title,
                        summary="Verify Pageviews coverage",
                        text=text,
                        original_text=text,
                        original_revision=revision,
                    ),
                )
                if not confirmed:
                    return None
        active.confirm_report_date(current)
        for prepared in pending:
            with active.report_attempt(title):
                updated = _publish_day(active, title, text, prepared, settings)
                if updated is None:
                    return None
                text = updated
                current = prepared.data_date
        if current < required:
            active.defer(f"Pageviews coverage is through {current}.")
            return None
        return record_completion(
            identity("pageviews", title, repr(settings)),
            routine="pageviews",
            through=current,
            now=_utc_now(),
            started_at=active.started_at,
            confirmed_save=bool(pending),
            dry=active.dry,
        )


def run(  # ruff: ignore[too-many-arguments,too-many-return-statements] - Share manual and scheduled entry points.
    *,
    dry: bool = False,
    context: JobContext | None = None,
    title: str = REPORT_TITLE,
    settings: pageviews.ReportSettings = REPORT_SETTINGS,
    automatic: bool = False,
    inputs: Inputs | None = None,
) -> dt.datetime | None:
    """Publish each missing complete day in chronological order.

    Callers can check the date cheaply. Current reports make no
    Pageviews API requests. Each catch-up run probes day availability
    before full histories, trying earlier end dates if the probes or
    site-wide availability checks fail. Missing individual records
    do not impose a percentage cutoff. Reuse retained observations
    between daily reports, saving in chronological order and counting
    missing historical values as provisional zeroes.
    Downloads for later report dates can fill these gaps. Historical
    gaps alone do not trigger another same-day attempt.
    Manual acquisition begins at UTC 19:00. Scheduled inputs can
    contain eligible dates from a previous cycle.
    The actual run time limits historical or future report
    anchors.
    Fail if no unpublished end date passes the daily availability guard.
    Stop at a required source failure or failed/unconfirmed save;
    the last confirmed on-wiki marker controls the next invocation.
    Dry runs construct sequential proposals without changing the wiki.

    Args:
        dry: Write proposed reports locally instead of editing.
        context: Shared routine context, or omit to run independently.
        title: Destination page whose checkpoint controls this run.
        settings: Project membership and ranking choices for this job.
        automatic: Skip source reads when a valid completion exists.
        inputs: Traffic observations retained for this report cycle.

    Returns:
        Next execution after confirming the latest eligible date.

    Raises:
        ValueError: If a generated report has an unexpected data date.
    """
    if inputs is not None:
        return _run_saved(title, settings, inputs, dry=dry, context=context)
    now = context.started_at if context is not None else _utc_now()
    now = now.astimezone(dt.UTC)
    ready = now.replace(
        hour=PAGEVIEWS_START_HOUR, minute=0, second=0, microsecond=0
    )
    if now < ready:
        return ready
    key = identity("pageviews", title, repr(settings))
    if automatic and context is None and not dry:
        next_run = completed_until(
            key,
            required_date=_report_cutoff(now.date(), now),
            now=now,
        )
        if next_run is not None:
            return next_run
    with (
        job_run("pageviews", dry=dry, context=context) as active,
        data.download_batch(),
    ):
        active.register_targets([title])
        page = read_pages(active.site, [title])[0]
        text = page.text
        state = data.inspect_destination(text)
        target = _report_cutoff(
            active.today,
            active.started_at,
        )
        current = state.data_date
        logger.info("Pageview report is at %s; target is %s", current, target)
        if current >= target:
            active.confirm_report_date(current)
            return record_completion(
                key,
                routine="pageviews",
                through=current,
                now=_utc_now(),
                started_at=active.started_at,
                confirmed_save=False,
                dry=active.dry,
            )
        while current < target:
            data_date = current + dt.timedelta(days=1)
            logger.info("Building pageview report for %s", data_date)
            with (
                active.report_attempt(title),
                project_cycle(
                    now=active.started_at,
                    boundary_date=data_date + dt.timedelta(days=1),
                    dry=active.dry,
                ),
            ):
                report_progress("preparing", report_date=data_date)
                try:
                    target = data.prepare_downloads(
                        active.site,
                        data_date,
                        target,
                        settings=settings.source_settings(),
                        history_days=state.history_days,
                        missing_percent=state.missing_percent,
                    )
                    prepared = data.prepare_report(
                        active.site,
                        data_date + dt.timedelta(days=1),
                        settings=settings.source_settings(),
                        history_days=state.history_days,
                        missing_percent=state.missing_percent,
                        prefetch_stop=target + dt.timedelta(days=1),
                        dry=active.dry,
                    )
                except data.PageviewsDeferredError as error:
                    logger.warning("%s", error)
                    active.defer(str(error), error=error)
                    return None
                if prepared.data_date != data_date:
                    message = (
                        "Generated Pageviews report has an unexpected date."
                    )
                    raise ValueError(message)
                updated = _publish_day(active, title, text, prepared, settings)
                if updated is None:
                    return None
                text = updated
                current = data_date
                logger.info("Completed pageview report for %s", data_date)
        return record_completion(
            key,
            routine="pageviews",
            through=current,
            now=_utc_now(),
            started_at=active.started_at,
            confirmed_save=True,
            dry=active.dry,
        )
