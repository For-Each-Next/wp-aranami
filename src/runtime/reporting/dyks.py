"""Run the Chinese video-game project's DYK routine independently."""

from __future__ import annotations

from typing import TYPE_CHECKING

from data.reports import report_key
from runtime.reporting import ProposedEdit, job_run
from runtime.reporting.context import read_destination
from shared.config import TASK_DEFINITIONS
from shared.sources.wiki import (
    preloaded_revision_id,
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
lazy from data import project_base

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
    discussions = {
        (kind, title): target for kind, title, target in changes.discussions
    }
    for kind, label, titles in (
        ("new", "Add nominee ", changes.new),
        ("passed", "Record pass for ", changes.passed),
        ("failed", "Record failure for ", changes.failed),
        ("removed", "Remove ", changes.removed),
    ):
        items = []
        for title in titles:
            item = article_mention(title)
            if target := discussions.get((kind, title)):
                item += f" ([[{target}|talk]])"
            items.append(item)
        summary.add_group(label, items)
    return summary.render()


def _collect(
    site: BaseSite,
    today: dt.date,
    title: str,
    *,
    dry: bool,
    observed_at: dt.datetime | None = None,
) -> Inputs:
    """Collect DYK source observations.

    Returns:
        The original report text, revision and normalized data.
    """
    if observed_at is not None:
        source = read_destination(site, title)
        original, revision = source.text, source.revision_id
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
            **({"observed_at": observed_at} if observed_at else {}),
        ),
    )


def fetch(
    site: BaseSite,
    now: dt.datetime,
    *,
    cycle: dt.datetime,
) -> Inputs:
    """Read observations for the scheduled DYK report.

    Returns:
        The destination baseline and prepared DYK facts.

    Raises:
        ValueError: The selected cycle has no committed observation.
    """
    observed = project_base.observed_at(site.dbName(), cycle=cycle)
    if observed is None or observed > now:
        message = "DYK requires a committed observation for its source cycle."
        raise ValueError(message)
    return _collect(
        site,
        observed.date(),
        _TARGET,
        dry=False,
        observed_at=observed,
    )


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
        inputs: Source observations retained for this refresh cycle.

    Raises:
        ValueError: The retained cycle has since been superseded.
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
        if inputs is not None:
            selected = project_base.observed_at(active.site.dbName())
            if (
                selected is None
                or report.result.provenance.get("observed_at")
                != selected.isoformat()
            ):
                message = "Superseded DYK input cycle."
                raise ValueError(message)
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
