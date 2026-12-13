"""Acquire one wiki's project base and freeze daily observations."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import TYPE_CHECKING

from data import assessment_lists, project_base, project_data
from data.runtime.status import record_dataset
from shared.config import PROJECT_DATA_TASKFORCES
lazy from data.articles import project_links, query_index
lazy from shared.sources.quarry.project_base import query_project_base
lazy from tasks.articles import quality_authors

if TYPE_CHECKING:
    import polars as pl
    from pywikibot.site import BaseSite

    from data.reports import ReportBundle
    from shared.project_base import ProjectBase


def refresh(
    wiki: str,
    projects: tuple[str, ...],
    cycle: dt.datetime,
    *,
    runtime: Path | None = None,
) -> ProjectBase:
    """Capture all configured scopes in one statement per database.

    Returns:
        The committed observation, including its SQL completion time.
    """
    root = runtime or Path.cwd()

    def load() -> ProjectBase:
        names = tuple(
            dict.fromkeys(
                name
                for project in projects
                for name in (
                    project,
                    *PROJECT_DATA_TASKFORCES.get((wiki, project), ()),
                )
            )
        )
        daily = project_base.needs_daily(wiki, cycle, runtime=root)
        return query_project_base(
            wiki,
            names,
            cycle.date(),
            daily=daily,
            extra_categories=assessment_lists.saved_categories(root)
            if daily and wiki == "zhwiki"
            else (),
            ids=query_index.relation_scope(root, wiki),
            activity_names=quality_authors.activity_names(root, wiki),
            extra_titles=project_links.external_titles(root)
            if wiki == "zhwiki"
            else (),
        )

    base = project_base.capture(wiki, cycle, load, runtime=root)
    quality_authors.record_activity(root, wiki, base)
    return base


def capture(  # ruff: ignore[too-many-arguments]
    site: BaseSite | str,
    project: str,
    boundary_date: dt.date,
    *,
    runtime: Path | None = None,
    dry: bool = False,
    observed_at: dt.datetime | None = None,
    repair_invalid: bool = False,
) -> ReportBundle:
    """Freeze the first complete observation for one UTC boundary.

    Args:
        site: Wiki identifier or caller's existing source client.
        project: Exact project name.
        boundary_date: UTC date following the completed day.
        runtime: Runtime home, or the caller's working directory.
        dry: Reuse saved facts or write isolated previews.
        observed_at: Aware job clock used to validate eligibility.
        repair_invalid: Allow replacing corrupt current-day captures.

    Returns:
        Verified facts with the Replica completion time.
    """
    wiki = site if isinstance(site, str) else site.dbName()

    def load_members(name: str) -> tuple[pl.DataFrame, dt.datetime]:
        day = dt.datetime.combine(boundary_date, dt.time(), dt.UTC)
        selected = project_base.project_members(
            wiki,
            name,
            runtime=runtime,
            cycle=day,
            daily=True,
        )
        if selected is None:
            message = f"No complete daily Replica observation for {wiki}."
            raise FileNotFoundError(message)
        completed, frame = selected
        return frame.rename({
            "page_revision": "rev_id",
            "talk_revision": "talk_page_rev",
        }), completed

    bundle = project_data.ensure_snapshot(
        wiki,
        project,
        boundary_date,
        load_members=load_members,
        runtime=runtime,
        dry=dry,
        observed_at=observed_at,
        repair_invalid=repair_invalid,
    )
    record_dataset(
        bundle.manifest, runtime=runtime, dry=dry, policy="midnight"
    )
    return bundle
