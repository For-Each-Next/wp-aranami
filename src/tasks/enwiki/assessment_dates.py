"""Prove English Video games ratings from exact talk revisions."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
from dataclasses import dataclass, replace
from time import monotonic
from typing import TYPE_CHECKING

import mwparserfromhell
import polars as pl
from mwparserfromhell.nodes import Template, Text
from pywikibot.exceptions import Error
from pywikibot.site import Namespace
from sqlalchemy.exc import SQLAlchemyError

from data.articles import enwiki_assessment_dates as store
from shared.assessment_profiles import assessment_profile
from shared.sources.assessment_history import (
    HistoryBudget,
    read_talk_revision_batches,
)
from shared.sources.wiki import template_aliases
from shared.support.templates import active_templates, template_page
from tasks.articles.b_entry import AssessmentRevision, EntryProgress, advance
from tasks.enwiki.quality_dates import QUALITY_TARGETS, extract_milestone

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from pywikibot import Page
    from pywikibot.site import BaseSite

    from shared.sources.assessment_history import HistoricalRevision

_LOG = logging.getLogger(__name__)
_PROFILE = assessment_profile("enwiki", "Video games")
_CLASS_ORDER = {
    label.raw_value: label.order
    for label in _PROFILE.classes
    if label.is_article
}
_PROJECT = "Template:WikiProject Video games"
_SHELL = "Template:WikiProject banner shell"
_RETRY = dt.timedelta(hours=6)
_LIMIT = 32
_TIME_BUDGET = 14
_COMPLETE = ("contiguous_transition", "earliest_visible")


def _title(template: Template, site: BaseSite) -> Page | None:
    """Read a literal local template title.

    Returns:
        The local template page, or none for an unrecognized title.
    """
    name = str(template.name).strip()
    prefix, separator, _ = name.partition(":")
    if (
        not name
        or name.startswith(("#", ":"))
        or template.name.filter_templates()
        or (
            separator
            and site.namespaces.lookup_name(prefix) != Namespace.TEMPLATE
        )
    ):
        return None
    return template_page(name, site)


def _literal_class(template: Template) -> str | None:
    """Read a plain class parameter using the English profile.

    Returns:
        The raw grade, a blank parameter, or none for ambiguity.
    """
    values = [
        param.value
        for param in template.params
        if str(param.name).strip() == "class"
    ]
    if not values:
        return ""
    if len(values) != 1 or any(
        not isinstance(node, Text) for node in values[0].nodes
    ):
        return None
    raw = str(values[0]).strip()
    if not raw:
        return ""
    grade = _PROFILE.resolve(raw, "class")
    return grade.raw_value if grade is not None else None


@dataclass(frozen=True, slots=True)
class _Banners:
    """Keep one source site's resolved project and shell aliases."""

    site: BaseSite
    project: frozenset[Page]
    shells: frozenset[Page]
    identity: str

    def grade(self, text: str | None, target: str) -> str | None:
        """Resolve a supported class in the active English talk header.

        Disagreement or constructs requiring expansion leave it unknown.

        Returns:
            The source grade, a known absent marker, or none.
        """
        if text is None:
            return None
        lead = mwparserfromhell.parse(text).get_sections(
            include_headings=False,
        )[0]
        projects = []
        shells = []
        for template in active_templates(lead):
            title = _title(template, self.site)
            if title in self.project:
                projects.append(template)
            elif title in self.shells:
                shells.append(template)
        if not projects:
            return "not-listed"
        if len(projects) != 1 or len(shells) > 1:
            return None
        [project] = projects
        shell = shells[0] if shells else None
        body = shell.get("1", None) if shell is not None else None
        inherits = body is not None and any(
            node is project for node in body.value.nodes
        )
        if not inherits and not any(node is project for node in lead.nodes):
            return None
        inherited = _literal_class(shell) if inherits else ""
        direct = _literal_class(project)
        if (
            direct is None
            or inherited is None
            or (direct and inherited and direct != inherited)
        ):
            return None
        resolved = direct or inherited
        # A potential implicit List grade leaves the boundary unknown.
        return None if not resolved and target == "List" else resolved


def _aliases(site: BaseSite, budget: HistoryBudget) -> _Banners | None:
    """Resolve current aliases under the talk history budget.

    Returns:
        Current aliases and parser identity, when admitted.
    """
    names = []
    for target in (_PROJECT, _SHELL):
        if not budget.admit():
            return None
        names.append(sorted(set(template_aliases(site, target)) | {target}))
    project, shells = (
        frozenset(
            page for name in aliases if (page := template_page(name, site))
        )
        for aliases in names
    )
    parser = hashlib.sha256(
        json.dumps([
            "enwiki-video-games-banner:1",
            _PROFILE.identifier,
            names,
        ]).encode(),
    ).hexdigest()
    return _Banners(site, project, shells, parser)


def _candidate_rows(
    members: pl.DataFrame,
    retained: pl.DataFrame,
    parser: str,
    now: dt.datetime,
) -> pl.DataFrame:
    """Select due talks and preserve any same-class anchors.

    Returns:
        The bounded scan cohort with matching prior observations.
    """
    previous = retained.filter(pl.col("parser") == parser).drop("parser")
    head = pl.col("talk_page_rev")
    old = pl.col("talk_page_rev_previous")
    reason = pl.col("reason")
    due = (
        members
        .join(
            previous,
            on=["page_id", "pa_class", "talk_page_id"],
            how="left",
            suffix="_previous",
            validate="1:1",
        )
        .filter(
            old.is_null()
            | (old < head)
            | (
                (old == head)
                & ~reason.is_in((*_COMPLETE, "cohort_mismatch"))
                & (
                    (reason == "bounded_prefix")
                    | (pl.col("observed_at") <= now - _RETRY)
                )
            ),
        )
        .sort(
            "observed_at",
            pl.col("pa_class").replace_strict(_CLASS_ORDER),
            "page_id",
            nulls_last=False,
        )
    )
    continuations = due.filter(
        (old == head) & pl.col("cursor_revision").is_not_null()
    ).head(_LIMIT // 4)
    fresh = due.join(
        continuations.select("page_id"),
        on="page_id",
        how="anti",
        maintain_order="left",
    ).head(_LIMIT - continuations.height)
    return pl.concat([continuations, fresh])


def _initial(row: dict) -> EntryProgress:
    """Restore the cursor for the selected head.

    Returns:
        Prior progress for this head or a scan from its latest revision.
    """
    head = row["talk_page_rev"]
    if row["talk_page_rev_previous"] != head:
        return EntryProgress(row["pa_class"], head, expected_revision=head)
    return EntryProgress(
        row["pa_class"],
        head,
        entry_revision=row["cursor_revision"],
        entry_timestamp=row["cursor_at"],
        cursor_revision=row["cursor_revision"],
        cursor_timestamp=row["cursor_at"],
        expected_revision=row["expected_revision"],
    )


def _anchor(row: dict) -> int | None:
    """Select a reusable proof from the preceding snapshot.

    Returns:
        The older head revision when it has a complete assessment date.
    """
    previous = row["talk_page_rev_previous"]
    return (
        previous
        if previous is not None
        and previous < row["talk_page_rev"]
        and row["reason"] in _COMPLETE
        else None
    )


def _advance(
    revision: HistoricalRevision,
    state: EntryProgress,
    banners: _Banners,
    scope_at: dt.datetime,
) -> EntryProgress:
    """Consume an exact revision belonging to the snapshot.

    Returns:
        Updated progress, stopping at an inconsistent boundary.
    """
    if revision.timestamp > scope_at:
        return replace(state, reason="history_gap", stopped=True)
    return advance(
        state,
        AssessmentRevision(
            revision.revision_id,
            revision.parent_id,
            revision.timestamp,
            banners.grade(revision.text, state.target),
        ),
    )


def _milestone(
    revision: HistoricalRevision,
    target: str,
    site: BaseSite,
    scope_at: dt.datetime,
) -> dt.date | None:
    """Read an independent promotion from the exact talk head.

    Returns:
        An eligible promotion date, or none when unavailable.
    """
    if target not in QUALITY_TARGETS or revision.text is None:
        return None
    promotion = extract_milestone(revision.text, target, site=site)
    date = dt.date.fromisoformat(promotion.date) if promotion else None
    return date if date is not None and date <= scope_at.date() else None


def _scan(
    pending: pl.DataFrame,
    banners: _Banners,
    scope_at: dt.datetime,
    budget: HistoryBudget,
) -> pl.DataFrame:
    """Advance bounded histories and retain each observed prefix.

    Returns:
        The resumable evidence acquired for the selected subjects.
    """
    topics = {
        row["talk_page_id"]: row for row in pending.iter_rows(named=True)
    }
    states = {page: _initial(row) for page, row in topics.items()}
    milestones = {
        page: row["milestone_date"]
        for page, row in topics.items()
        if row["talk_page_rev_previous"] == row["talk_page_rev"]
    }
    anchors = {page: _anchor(row) for page, row in topics.items()}
    seen = set()
    missing: set[int] = set()
    try:  # ruff: ignore[too-many-statements-in-try-clause] - Preserve earlier results if a later source batch fails.
        for batch in read_talk_revision_batches(
            banners.site,
            {page: state.expected_revision for page, state in states.items()},
            budget=budget,
            stops=anchors,
            active=lambda page: (
                not states[page].stopped
                and states[page].expected_revision != anchors[page]
            ),
            missing=missing,
        ):
            if budget.should_yield is not None and budget.should_yield():
                break
            for page, revision in batch:
                state = states[page]
                if state.stopped or state.expected_revision == anchors[page]:
                    continue
                if (
                    revision.revision_id == state.selected_revision
                    and revision.timestamp <= scope_at
                ):
                    milestones[page] = _milestone(
                        revision,
                        state.target,
                        banners.site,
                        scope_at,
                    )
                states[page] = _advance(revision, state, banners, scope_at)
                seen.add(page)
    except Error, OSError, SQLAlchemyError, ValueError:
        _LOG.warning(
            "Could not finish an English talk-history batch.", exc_info=True
        )
    now = dt.datetime.now(dt.UTC)
    rows = []
    for page in seen | missing:
        state, old = states[page], topics[page]
        if page in missing:
            state = replace(state, reason="history_gap")
        elif state.expected_revision == anchors[page]:
            state = replace(
                state,
                cursor_revision=old["cursor_revision"],
                cursor_timestamp=old["cursor_at"],
                expected_revision=old["expected_revision"],
                reason=old["reason"],
            )
        rows.append({
            **{key: old[key] for key in store.KEY},
            "parser": banners.identity,
            "scope_at": scope_at,
            "observed_at": now,
            "cursor_revision": state.cursor_revision,
            "cursor_at": state.cursor_timestamp,
            "expected_revision": state.expected_revision,
            "reason": state.reason,
            "milestone_date": milestones.get(page),
        })
    return pl.DataFrame(rows, schema=store.SCHEMA)


def refresh(
    site: BaseSite,
    members: pl.DataFrame,
    scope_at: dt.datetime,
    runtime: Path,
    *,
    should_yield: Callable[[], bool],
) -> None:
    """Checkpoint a bounded slice of exact English talk histories.

    Raises:
        ValueError: The source client belongs to a different wiki.
    """
    if site.dbName() != "enwiki":
        message = "English project assessments require enwiki."
        raise ValueError(message)
    if should_yield() or members.is_empty():
        return
    members = (
        members
        .filter(
            pl.col("page_namespace") == 0,
            pl.col("page_is_redirect") == 0,
            pl.col("pa_class").is_in(_PROFILE.article_class_values),
        )
        .select(*store.KEY)
        .with_columns(pl.col("pa_class").cast(pl.String))
        .drop_nulls()
    )
    if members.is_empty():
        return
    budget = HistoryBudget(monotonic() + _TIME_BUDGET, should_yield)
    try:
        banners = _aliases(site, budget)
    except Error, OSError, SQLAlchemyError, ValueError:
        _LOG.warning(
            "English assessment aliases are unavailable.", exc_info=True
        )
        return
    if banners is None:
        return
    pending = _candidate_rows(
        members,
        store.read_progress(runtime),
        banners.identity,
        dt.datetime.now(dt.UTC),
    )
    if not pending.is_empty():
        store.checkpoint(runtime, _scan(pending, banners, scope_at, budget))
