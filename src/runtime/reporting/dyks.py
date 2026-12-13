"""Run the Chinese video-game project's DYK routine independently."""

from __future__ import annotations

from typing import TYPE_CHECKING

from data.reports import report_key
from runtime.reporting import ProposedEdit, job_run
from shared.config import TASK_DEFINITIONS
from shared.sources.wiki import (
    preloaded_revision_id,
    read_current_pages,
    read_pages,
)
from tasks.zhwiki import dyks as data
from updater.edit_summary import (
    EditSummary,
    article_mention,
    format_summary_number,
    summary_change,
)
from updater.services.zhwiki.dyks import update_text

if TYPE_CHECKING:
    import datetime as dt

    from pywikibot.site import BaseSite

    from runtime.reporting import JobContext

_TARGET = TASK_DEFINITIONS["dyks"].pages["report"]
Inputs = tuple[str, int | None, data.PreparedDyk]


def _content_summary(changes: data.DykChanges) -> str:
    """Format runtime counts and nomination outcomes.

    Args:
        changes: Backend-prepared totals and changed article titles.

    Returns:
        Article and nominee totals followed by change counts and
        optional title groups, without implying a report date.
    """
    articles, nominees = changes.articles, changes.nominees
    article_delta = (
        summary_change(changes.added_articles, len(changes.removed))
        if changes.added_articles is not None
        else ""
    )
    nominee_delta = (
        summary_change(len(changes.new), changes.removed_nominees)
        if changes.removed_nominees is not None
        else ""
    )
    base = (
        f"{format_summary_number(articles)} "
        f"{'article' if articles == 1 else 'articles'}{article_delta} "
        f"and {format_summary_number(nominees)} "
        f"{'nominee' if nominees == 1 else 'nominees'}{nominee_delta}."
    )
    summary = EditSummary(base)
    for label, titles in (
        ("Add nominee ", changes.new),
        ("Record pass for ", changes.passed),
        ("Record failure for ", changes.failed),
        ("Remove ", changes.removed),
    ):
        summary.add_group(label, [article_mention(title) for title in titles])
    return summary.render()


def _collect(
    site: BaseSite,
    today: dt.date,
    title: str,
    *,
    dry: bool,
    reuse_revision: bool = False,
) -> Inputs:
    """Collect DYK source observations.

    Returns:
        The original report text, revision and normalized data.

    Raises:
        ValueError: The scheduled destination has no readable wikitext.
    """
    if reuse_revision:
        source = read_current_pages(site, [title])[0]
        if source.revision is None or source.redirect:
            message = f"Missing readable DYK destination: {title}."
            raise ValueError(message)
        original, revision = source.revision.text, source.revision.revision_id
    else:
        page = read_pages(site, [title])[0]
        original, revision = page.text, preloaded_revision_id(page)
    return (
        original,
        revision,
        data.prepare_report(
            original,
            site,
            today,
            project="电子游戏",
            report_title=title,
            original_revision=revision,
            persist=not dry,
        ),
    )


def fetch(site: BaseSite, now: dt.datetime) -> Inputs:
    """Read observations for the scheduled DYK report.

    Returns:
        The destination baseline and prepared DYK facts.
    """
    return _collect(site, now.date(), _TARGET, dry=False, reuse_revision=True)


def run(
    *,
    title: str = _TARGET,
    dry: bool = False,
    context: JobContext | None = None,
    inputs: Inputs | None = None,
) -> None:
    """Update completed DYK listings, candidates, and chart data.

    Args:
        title: Destination with managed lists and chart data.
        dry: Write proposed edits locally without wiki publication.
        context: Shared context, or ``None`` for a standalone run.
        inputs: Source observations retained by the hourly fetch job.
    """
    with (
        job_run("dyks", dry=dry, context=context) as active,
        active.report_attempt(title),
    ):
        original_text, original_revision, report = (
            inputs
            if inputs is not None
            else _collect(active.site, active.today, title, dry=active.dry)
        )
        text = (
            original_text
            if report.content_unchanged is True
            else update_text(original_text, report)
        )
        confirmed = active.publish(
            ProposedEdit(
                site=active.site,
                title=title,
                text=text,
                summary=_content_summary(report.changes),
                original_text=original_text,
                original_revision=original_revision,
                report_key=(
                    report_key("dyk", active.site.dbName(), title)
                    if report.result is not None
                    else None
                ),
                result=report.result,
            ),
        )
        data.record_publication(
            report,
            active.site,
            title,
            original_revision,
            active.confirmed_revision(title),
            confirmed=confirmed is True,
            dry=active.dry,
        )
