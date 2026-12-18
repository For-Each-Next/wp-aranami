"""Prepare newsletter facts from shared article and assessment evidence.

Scheduled acquisition owns source reads and immutable daily persistence.
Website requests read prepared facts through their observation store.
"""

from __future__ import annotations

import datetime as dt
from contextlib import suppress
from functools import cache, partial
from typing import TYPE_CHECKING

import polars as pl

from data import project_assessments, project_data
from data.articles import (
    history_store,
    homepage_archive,
    rating_history,
    revision_timeline,
)
from data.caching.dashboard_visibility import withheld_bulletins
from data.homepage_metadata import NewsletterMetadata
from data.newsletter import schema, traffic
from data.newsletter.historical import (
    FrameFigureSource,
    using_sources,
)
from data.newsletter.observations import save_observation
from data.observations import membership_observed_at
from data.revision_queue import settled_epoch
from shared.assessment_profiles import assessment_profile
from shared.newsletter import DYK_PROJECT_DATABASE_TITLES
from shared.sources.quarry.projects import (
    historical_revision_counts,
    query_project_intersections,
)
from tasks.articles.history_archive import retained_sources
from tasks.zhwiki.legacy.newsletter_figures import (
    audited_source,
    import_historical_data,
)
from tasks.zhwiki.newsletter import collection
from tasks.zhwiki.newsletter.newpages import creation_cohort
from tasks.zhwiki.newsletter.popularity import (
    PopularitySource,
    using_popularity_source,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from data.newsletter.historical import NewsletterFigureSource
    from shared.sources.wiki import WikiReader


def _article_counts(
    membership: pl.DataFrame,
    *,
    site_name: str = "zhwiki",
    project: str = "电子游戏",
) -> dict[str, int] | None:
    """Count observed articles and recognized assessment classes.

    Args:
        membership: Current replica rows or a retained daily snapshot.
        site_name: Wiki identity used for audited grade resolution.
        project: Exact project override or the site's general standard.

    Returns:
        Article totals and FA/FL/GA/Bplus counts, or none without class
        columns. Topics and DYK totals cannot be inferred from classes.
    """
    if not {"page_namespace", "pa_class"}.issubset(membership.columns):
        return None
    profile = assessment_profile(site_name, project)
    grade = profile.expression(
        pl.col("pa_class").fill_null("Unassessed"),
        "class",
        preserve_unknown=False,
    )
    article_codes = [
        label.code for label in profile.classes if label.is_article
    ]
    articles = membership.filter(pl.col("page_namespace") == 0)
    return articles.select(
        grade.is_in(article_codes).sum().alias("total"),
        *(
            (grade == code).sum().alias(code.lower())
            for code in ("FA", "FL", "GA", "Bplus")
        ),
    ).row(0, named=True)


def _annual_counts(  # ruff: ignore[too-many-arguments]
    read: WikiReader,
    runtime: Path | None,
    membership: pl.DataFrame,
    start: dt.date,
    stop: dt.date,
    *,
    article_classes: tuple[str, ...],
) -> pl.DataFrame:
    """Reuse exact timeline counts and fill only uncovered intervals.

    Returns:
        Edited articles ranked by descending edits and current title.

    Raises:
        ValueError: The dates or article history coverage are invalid.
    """
    if start != dt.date(start.year, 1, 1) or not (
        start <= stop <= dt.date(start.year + 1, 1, 1)
    ):
        message = "Annual revisions need a calendar year and UTC cutoff."
        raise ValueError(message)
    if start == stop:
        return pl.DataFrame(
            schema={
                "page_id": pl.Int64,
                "title": pl.String,
                "revisions": pl.Int64,
            }
        )
    pages = membership.filter(
        (pl.col("page_namespace") == 0)
        & (pl.col("page_is_redirect") == 0)
        & pl.col("pa_class").is_in(article_classes)
    ).select(
        "page_id",
        pl.col("page_revision").alias("head"),
        pl.col("full_title").alias("title"),
    )
    keys = pages.select("page_id", "head")
    pending = keys
    counts = pl.DataFrame(schema={"page_id": pl.Int64, "revisions": pl.Int64})
    if runtime is not None:
        years = revision_timeline.edit_years(runtime, keys)
        annual = years.filter(pl.col("year") == start.year)
        cutoff = dt.datetime.combine(stop, dt.time.min, dt.UTC)
        counts = annual.filter(pl.col("last_edit") < cutoff).select(
            "page_id", pl.col("edits").alias("revisions")
        )
        # Complete histories can record zero edits this year.
        clipped = annual.filter(
            (pl.col("first_edit") < cutoff) & (pl.col("last_edit") >= cutoff)
        )
        covered = years.join(clipped, on="page_id", how="anti")
        pending = keys.join(covered, on="page_id", how="anti")
    if not pending.is_empty():
        histories = historical_revision_counts(
            read.site, pending["head"], start, stop
        )
        verified = pending.join(
            histories, on=["page_id", "head"], validate="1:1"
        )
        if verified.height != pending.height:
            message = "Annual revision coverage changed during collection."
            raise ValueError(message)
        counts = pl.concat([counts, verified.drop("head")])
    return (
        pages
        .drop("head")
        .join(counts, on="page_id", validate="1:1")
        .filter(pl.col("revisions") > 0)
        .sort("revisions", "title", descending=[True, False])
    )


def _overview_at(
    read: WikiReader,
    day: dt.date,
    *,
    lookup: Callable[[dt.date], tuple[pl.DataFrame, str] | None] | None = None,
) -> tuple[dict[str, int], str] | None:
    """Read daily counts with their actual retained observation time.

    Args:
        read: Configured wiki identity for the internal report store.
        day: Exclusive UTC boundary, without a nearest-date fallback.
        lookup: Shared exact daily reader for this collection pass.

    Returns:
        Counts and their actual observation time, or none for an
        unobserved date. This function never collects missing history.
    """
    observation = lookup(day) if lookup else _assessments_at(read, day)
    if observation is None:
        return None
    members, observed_at = observation
    counts = _article_counts(members, site_name=read.site.dbName())
    return (counts, observed_at) if counts is not None else None


def _assessments_at(
    read: WikiReader,
    day: dt.date,
) -> tuple[pl.DataFrame, str] | None:
    """Read exact retained assessments with their observation time.

    Args:
        read: Configured wiki identity for the internal report store.
        day: Exclusive UTC date boundary. New snapshots use this date;
            legacy filenames identify the preceding completed day.

    Returns:
        Full assessment rows and observation time, or none when the date
        has no retained snapshot. Current grades never fill past dates.

    Raises:
        ValueError: The retained observation lacks its timestamp.
    """
    snapshot = (
        project_data.read_snapshot(read.site.dbName(), "电子游戏", day)
        if day >= project_data.ACTIVATION_DATE
        else project_assessments.read_snapshot(
            read.site.dbName(),
            "电子游戏",
            day - dt.timedelta(days=1),
        )
    )
    if snapshot is None:
        return None
    observed_at = snapshot.manifest.get("calculated_at")
    if not isinstance(observed_at, str) or not observed_at:
        message = "Assessment snapshot lacks an observation timestamp."
        raise ValueError(message)
    return snapshot.tables["members"], observed_at


def _add_creation_years(
    facts: dict,
    creations: pl.DataFrame | None,
    observed: dt.datetime,
) -> None:
    """Use the same first edits for the active January graphs."""
    if creations is None or creations.is_empty():
        return
    counts = dict(
        creations
        .filter(pl.col("created_at") <= observed)
        .group_by(pl.col("created_at").dt.year().alias("year"))
        .len()
        .iter_rows()
    )
    if not counts:
        return
    for key in (facts.get("lifecycle") or {}).get("active", ()):
        review = facts["issues"][key].get("year_review")
        if not review:
            continue
        end = min(review["year"], observed.year)
        rows = [
            {"year": year, "count": counts.get(year, 0)}
            for year in range(min(counts), end + 1)
        ]
        if rows:
            review.update(
                creation_years=rows,
                creation_observed_at=observed.isoformat(),
            )


def _add_bl_cohorts(
    facts: dict,
    membership: pl.DataFrame,
    proofs: pl.DataFrame,
    read: WikiReader,
    *,
    lookup: Callable[[dt.date], tuple[pl.DataFrame, str] | None] | None = None,
) -> None:
    """Count BL entries when every list at the cutoff has a proved date.

    Args:
        facts: Prepared issues to enrich before saving observations.
        membership: Current project membership for open annual periods.
        proofs: Saved listing boundaries tied to exact talk revisions.
        read: Wiki identity for closed-period assessment snapshots.
        lookup: Shared exact daily reader for this collection pass.
    """
    profile = assessment_profile(read.site.dbName(), "电子游戏")
    keys = ["page_id", "talk_page_id", "scanned_talk_rev_id"]
    dates = proofs.filter(
        (profile.expression("class", "class", preserve_unknown=False) == "BL")
        & (pl.col("banner_transition_status") == "proven"),
    ).select(*keys, pl.col("banner_entry_timestamp").dt.date().alias("date"))
    issues = facts.get("issues", {})
    active = (facts.get("lifecycle") or {}).get("active", issues)
    for key in active:
        issue = issues[key]
        review = issue.get("year_review") or {}
        rows = review.get("quality_year_ends")
        if not rows or rows[-1]["year"] != review.get("year"):
            continue
        if "BL" in rows[-1]["grades"]:
            continue
        through = dt.date.fromisoformat(review["observation_end"])
        boundary = (
            (lookup(through) if lookup else _assessments_at(read, through))
            if review["complete"]
            else None
        )
        if review["complete"] and boundary is None:
            continue
        assessed = boundary[0] if boundary else membership
        revision = (
            "talk_revision"
            if "talk_revision" in assessed.columns
            else "talk_page_rev"
        )
        if not {"talk_page_id", revision}.issubset(assessed.columns):
            continue
        grade = profile.expression("pa_class", "class", preserve_unknown=False)
        lists = (
            assessed
            .filter(
                (pl.col("page_namespace") == 0)
                & (pl.col("page_is_redirect") == 0)
                & (grade == "BL"),
            )
            .select(
                "page_id",
                "talk_page_id",
                pl.col(revision).alias("scanned_talk_rev_id"),
            )
            .join(dates, on=keys, how="left", validate="1:1")
        )
        if lists["date"].null_count() == 0:
            rows[-1]["grades"]["BL"] = lists.filter(
                pl.col("date").is_between(
                    dt.date(review["year"], 1, 1),
                    through,
                    closed="left",
                ),
            ).height


def collect_newsletter(  # ruff: ignore[too-many-arguments,too-many-locals]
    read: WikiReader,
    membership: pl.DataFrame,
    *,
    now: dt.datetime,
    observations_path: Path | None,
    article_history: pl.DataFrame,
    quality_history: pl.DataFrame,
    today_history_path: Path | None,
    homepage_path: Path | None = None,
    shared_homepage: dict | None = None,
) -> dict:
    """Collect newsletter facts and retain complete observations.

    Args:
        read: Read-only wiki evidence owner for this acquisition pass.
        membership: Complete current project assessment rows.
        now: Actual aware UTC acquisition clock.
        observations_path: Durable observations, or none for memory.
        article_history: Current-member article recognition evidence.
        quality_history: All retained article recognition evidence.
        today_history_path: Existing shared anniversary subject cache.
        homepage_path: Existing durable actual appearance ledger.
        shared_homepage: Saved current homepage and schedules.

    Returns:
        Complete prepared facts after successful durable capture, where
        configured. Existing daily observations remain immutable.

    Raises:
        ValueError: Revision visibility is unsettled or changes.
    """
    articles = membership.filter(pl.col("page_namespace") == 0).select(
        "page_id",
        "full_title",
    )
    dyk_projects = (
        query_project_intersections(
            read.site,
            "电子游戏",
            DYK_PROJECT_DATABASE_TITLES,
        )
        .join(articles, on="page_id", how="inner", validate="m:1")
        .select("full_title", "project")
    )
    prior_facts = (
        schema.read_newsletter_data(observations_path)
        if observations_path is not None
        else None
    )
    observed = membership_observed_at(read.site.dbName(), "电子游戏") or now
    appearances = (
        history_store.read_homepage(homepage_path)
        if homepage_path is not None
        else None
    )
    archive_through = (
        homepage_archive.read(
            homepage_path.with_name("homepage-archives.parquet"),
        )[1]
        if homepage_path is not None
        else None
    )
    anniversaries = retained_sources(today_history_path)
    profile = assessment_profile(read.site.dbName(), "电子游戏")
    list_titles = set(
        membership.filter(
            profile.expression(
                "pa_class",
                "class",
                preserve_unknown=False,
            ).is_in(["FL", "AL", "BL", "CL", "SL", "List"]),
        )["full_title"].to_list(),
    )
    runtime = None
    metadata = None
    providers: dict[str, NewsletterFigureSource] | None = None
    popularity = None
    monthly_popularity = None
    annual_popularity = traffic.read_annual
    if observations_path is not None:
        metadata = NewsletterMetadata(observations_path.parent)
        path = observations_path.absolute()
        runtime = (
            path.parents[3]
            if path.parts[-4:]
            == ("data", "parsed", "newsletter", "observations")
            else path.parent
        )
        dry = runtime.name == "dry-run"
        imported = import_historical_data(
            runtime.parent if dry else runtime,
            dry=dry,
        )
        popularity = PopularitySource(
            runtime.parent if dry else runtime,
            dry=dry,
        )
        monthly_popularity = partial(
            traffic.read_monthly,
            runtime=runtime.parent if dry else runtime,
            dry=dry,
        )
        annual_popularity = partial(
            traffic.read_annual,
            runtime=runtime.parent if dry else runtime,
            dry=dry,
        )
        providers = {
            "audited-metadata": audited_source(),
            "canonical": FrameFigureSource(
                "canonical-historical",
                imported.tables["figures"],
            ),
        }
    epoch = settled_epoch(runtime) if runtime is not None else ()
    creations = creation_cohort(read.site, membership, runtime)
    lookup = cache(partial(_assessments_at, read))
    with (
        using_sources(providers),
        using_popularity_source(
            popularity,
            monthly_pageviews=monthly_popularity,
        ),
    ):
        facts = collection.collect_source_facts(
            read,
            now=observed,
            current_counts=_article_counts(
                membership,
                site_name=read.site.dbName(),
            ),
            revision_counts=partial(
                _annual_counts,
                read,
                runtime,
                membership,
                article_classes=profile.article_class_values,
            ),
            annual_pageviews=annual_popularity,
            current_assessments=membership,
            creations=creations,
            dyk_projects=dyk_projects,
            overview_at=cache(partial(_overview_at, read, lookup=lookup)),
            assessments_at=lookup,
            prior_facts=prior_facts,
            members=set(articles["full_title"].to_list()),
            member_ids=set(articles["page_id"].to_list()),
            article_history=article_history,
            quality_history=quality_history,
            metadata=metadata,
            homepage_appearances=appearances,
            homepage_archive_through=archive_through,
            homepage_anniversaries=anniversaries,
            shared_homepage=shared_homepage,
            homepage_list_titles=list_titles,
            homepage_trending=True,
            withheld_news=partial(withheld_bulletins, runtime)
            if epoch
            else None,
        )
    if metadata is not None:
        metadata.commit()
    _add_creation_years(facts, creations, observed)
    if observations_path is not None and runtime is not None:
        with suppress(OSError, ValueError):
            proofs = rating_history.load(runtime)["inference"]
            _add_bl_cohorts(facts, membership, proofs, read, lookup=lookup)
        if settled_epoch(runtime) != epoch:
            message = "Revision visibility changed during newsletter capture."
            raise ValueError(message)
        save_observation(observations_path, facts, schema.valid_newsletter)
    return facts
